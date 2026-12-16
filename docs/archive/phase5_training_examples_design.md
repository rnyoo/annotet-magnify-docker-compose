# Phase 5 — Training Data as Few-Shot + Fixtures (design)

_Author: design pass, 2026-04-25. Scope: turn the analysis's `training_data` pass from an unused JSONB column into runtime artifacts — few-shot examples baked into agent system prompts and a `tests/fixtures.py` module. Fourth phase of the streamlining initiative; first non-CRITICAL gap (audit severity HIGH)._

---

## 1. Goal

The Training Data analysis pass produces 15+ NLU-style examples with `{text, intent, entities, label, confidence, notes}` (`frontend/magnify.html:1360-1363`). Today this data is:
- Stored on `analysis_results.training_data` (`backend/models.py:174`).
- Editable in Results → Training tab (`ResT` component).
- Exported in the GLiNER package (line 290).
- **Never injected into agent system prompts at generation OR at runtime.**

Phase 5 closes that gap: at `/export` time, each agent gets its relevant training examples appended to its `SYSTEM_PROMPT` as a few-shot block, and the zip ships a `tests/fixtures.py` module so the user can write tests against the same example set.

---

## 2. What we have to work with

### 2.1 Training example shape

```json
{
  "text": "Mark the user authentication task as completed",
  "intent": "UpdateTaskStatus",
  "entities": [{"text": "user authentication", "type": "feature", "start": 9, "end": 28}],
  "label": "task_management",
  "confidence": 0.95,
  "notes": ""
}
```

Critical observation: each example carries an `intent` name. **This is the join key.** Combined with the Phase 4A `INTENT_TO_AGENTS` mapping (`analysis_results.intent_routing.routing`), we can deterministically derive *which examples belong to which agent*.

### 2.2 Current agent system prompt path

- LLM-generated during spec-gen (`backend/routers/build_system.py:815`); stored on `Agent.system_prompt`.
- Embedded VERBATIM as a `SYSTEM_PROMPT` module constant in the agent's generated code (`backend/routers/build_system.py:1049`).
- No template seams today — it's a single text blob.

### 2.3 What's NOT in the export today

`backend/routers/export.py` emits zero test or fixture files. No `tests/`, no `fixtures/`, no `examples.py`.

---

## 3. Non-obvious decisions

Seven decisions that shape the implementation. Each has a recommendation.

### 3.1 Where do few-shot examples live in the exported zip?

| Option | How | Pros | Cons |
|---|---|---|---|
| **A. Inline per agent** | Append "## Examples" to each `agents/<name>_agent.py` SYSTEM_PROMPT directly. | Zero new files. | Duplication if multiple agents share an intent; hard to update; bloats every agent. |
| **B. Shared `domain/training_examples.py`** | One module with `TRAINING_EXAMPLES` + `examples_for_intent(name)` + `examples_for_agent(agent_name)` helpers. Agents reference via filtering. | Single source of truth; matches Phase 2 (entities) and Phase 4 (router) pattern; tests can import same module. | One extra import on every agent. |
| **C. Per-agent files** (`agents/<name>_examples.py`) | Pre-filtered per agent. | Clean per-agent separation. | More files; denormalized; harder to inspect total coverage. |

**Recommendation: B (shared module).** Consistent with existing zip layout (entities under `domain/`, router under `routing/`). One source of truth. Lets the test fixtures share the exact same data without re-deriving.

### 3.2 How does the few-shot block reach SYSTEM_PROMPT?

| Option | How | Pros | Cons |
|---|---|---|---|
| **A. Codegen-time inlining** | At `/export`, compute each agent's relevant examples and append a formatted block to the agent's `SYSTEM_PROMPT` string in the generated source. Pure text op, no LLM. | Zero runtime cost; deterministic; debuggable (just read the file). | Re-export needed when training data changes. |
| **B. Runtime composition** | Generated agent imports `examples_for_agent("Name")` and appends to base prompt at every invocation. | Picks up edits without regen. | Per-call cost (small); agent code is more complex. |
| **C. Spec-gen LLM weaving** | Pass the examples into the agent spec-gen LLM prompt and let it weave them in naturally. | LLM can phrase examples in spec context. | Costly LLM regen needed when training data changes; non-deterministic; mixes user edits with auto-content. |

**Recommendation: A (codegen-time inlining).** No new LLM calls; clean diff in the generated agent file showing exactly what got injected. Re-export is cheap (no model calls), and we already have `♻️ Force Regen` for spec/code regen if the user wants to push fresh examples through the LLM-generated spec.

### 3.3 Format of the few-shot block

| Option | Format |
|---|---|
| **A. JSONL** | `{"text": "...", "intent": "...", "slots": {...}}` lines |
| **B. Markdown dialog** | `Example 1:\nUser: ...\nIntent: ...\nSlots: ...` |
| **C. Compact `text → intent`** | Shortest form: just utterance + intent label |

**Recommendation: B (markdown dialog).** Most LLM-friendly for in-context learning. Maps cleanly:
```
## Few-Shot Examples (3)

### Example 1 (confidence 0.95)
User: Mark the user authentication task as completed
Intent: UpdateTaskStatus
Slots:
  - feature: "user authentication"
Notes: -

### Example 2 ...
```

Slots come from the existing `entities[]` array — `{type}: "{text}"`.

### 3.4 How many examples per agent?

| Option | How |
|---|---|
| **A. All matched** | Inject every example whose intent maps to this agent. |
| **B. Top-N by confidence** | E.g., top 5. |
| **C. Token-budget** | Fill until ~1500 tokens, then stop. |

**Recommendation: B with N=5, exposed as a module constant `MAX_EXAMPLES_PER_AGENT` in the codegen file** so power users can change it. Most lenses produce 15–20 training examples; with 5–6 agents and 1–2 intents each, top-5 keeps every agent's prompt under +400 chars. If 5 turns out too lean, it's a one-line tweak.

### 3.5 `tests/fixtures.py` shape

| Option | Format |
|---|---|
| **A. Dict by intent** | `INTENT_FIXTURES: dict[str, list[dict]] = {"UpdateTaskStatus": [{...}, ...]}` |
| **B. Flat list** | `FIXTURES: list[dict] = [...]` plus filter helpers |
| **C. pytest test cases** | Actually generate `def test_classify_<intent>():` functions |

**Recommendation: A + B helpers.** Emit:
```python
FIXTURES: list[dict] = [<every example>]
INTENT_FIXTURES: dict[str, list[dict]] = {<grouped>}
def fixtures_for_agent(agent_name: str) -> list[dict]: ...
```

User writes their own pytest tests against these. **Generating the test cases themselves is out of Phase 5 scope** — too opinionated. Magnify produces the data; users own the test strategy.

### 3.6 Frontend integration

| Option | Behavior |
|---|---|
| **A. None** | Pure backend codegen, no UI changes. |
| **B. Count badge in Agent Studio** | Each agent shows "📝 5 few-shot examples" |
| **C. Read-only Examples panel** | New tab in Agent editor showing what'll be baked in. |

**Recommendation: A for Phase 5.** Matches the Phase 2 (entities) and Phase 3 (orchestrator) pattern: the codegen runs invisibly at `/export`. Skip frontend churn unless we hit a quality issue. If users want visibility, **B** is a 30-min follow-up.

### 3.7 Examples whose intent has no agent mapping

`INTENT_TO_AGENTS` may not cover every intent (Phase 4A drops borderline mappings; users may rename intents after mapping). What do we do with examples whose intent has no mapping?

| Option | Behavior |
|---|---|
| **A. Drop them entirely** | They don't appear anywhere in the zip. |
| **B. Include in fixtures only** | Still in `tests/fixtures.py` for completeness; not in any agent SYSTEM_PROMPT. |
| **C. Warn at codegen** | Surface a warning in the `/export` response so user can re-map. |

**Recommendation: B + C.** Don't lose data; flag it. Same warnings list pattern we use for Phase 1.5 inferred skill links and Phase 4A unmapped intents.

---

## 4. Output structure

```
domain/
  __init__.py            # already emitted
  entities.py            # Phase 2
  relationships.py       # Phase 2
  training_examples.py   # NEW — TRAINING_EXAMPLES + helpers
agents/
  *_agent.py             # SYSTEM_PROMPT now ends with auto-injected few-shot block
tests/                   # NEW package
  __init__.py
  fixtures.py            # NEW — FIXTURES + INTENT_FIXTURES + helpers
```

### 4.1 `domain/training_examples.py` public surface

```python
TRAINING_EXAMPLES: list[dict]              # full list, normalized
INTENT_TO_AGENTS: dict[str, list[str]]      # re-import or duplicate? — see 5.1
MAX_EXAMPLES_PER_AGENT: int = 5

def examples_for_intent(intent: str) -> list[dict]: ...
def examples_for_agent(agent_name: str) -> list[dict]:
    """Top-N (by confidence) examples whose intent routes to this agent."""
def format_examples_block(examples: list[dict]) -> str:
    """Markdown dialog format, ready to append to a SYSTEM_PROMPT."""
```

### 4.2 Agent file shape after Phase 5

```python
# agents/project_analyzer_agent.py (post-Phase-5)
SYSTEM_PROMPT = """You are an expert Project Analyzer agent...

[full LLM-generated body]

## Few-Shot Examples (3)

### Example 1 (confidence 0.95)
User: Show me overdue tasks in the mobile project
Intent: SearchProjectTasks
Slots:
  - projectId: "mobile"
  - status: "overdue"
"""
```

### 4.3 `tests/fixtures.py` public surface

```python
FIXTURES: list[dict]
INTENT_FIXTURES: dict[str, list[dict]]
def fixtures_for_agent(agent_name: str) -> list[dict]: ...
```

---

## 5. Files touched

| File | Change |
|---|---|
| `backend/services/training_codegen.py` | **NEW.** Generates `domain/training_examples.py` + `tests/fixtures.py` from `analysis_results.training_data` + `intent_routing`. |
| `backend/routers/export.py` | Call `generate_training_modules(...)`; write `domain/training_examples.py`, `tests/__init__.py`, `tests/fixtures.py` into zip. Append few-shot block to each agent's SYSTEM_PROMPT *before* writing `agents/<name>.py` (text-level transformation of `Agent.generated_code`). |

### 5.1 The `INTENT_TO_AGENTS` duplication question

`routing/intent_router.py` already embeds `INTENT_TO_AGENTS`. Should `domain/training_examples.py` import from there or duplicate?

**Recommendation: import from `routing.intent_router`.** Avoids drift between two embedded literals; small import-graph price. Layout: `domain` already imports nothing fancy; this would be the first cross-package import. Acceptable given the alternative is silent divergence.

### 5.2 The "append to existing SYSTEM_PROMPT" trick

Each agent's `Agent.generated_code` already contains a `SYSTEM_PROMPT = """..."""` blob from a prior code-gen pass. We need to inject the few-shot block at zip-build time without re-running spec/code gen.

**Approach: regex-based string surgery on `generated_code` at export time.** Find `SYSTEM_PROMPT = """..."""` (or `'''...'''`), splice the few-shot block in before the closing triple-quote. Idempotent — if a block with `## Few-Shot Examples` already exists, replace it; else insert.

**Risk**: regex on Python source is fragile. If `generated_code` is missing, has unexpected formatting, or uses a different variable name, we silently skip. Add a warning to the export response when injection fails.

Alternative: emit a tiny shim per agent (`agents/<name>_prompt.py`) that wraps SYSTEM_PROMPT + examples. Cleaner but adds N files. **Stick with regex surgery + graceful skip + warning.**

---

## 6. Work plan (sub-phases)

Following the established pattern with sanity-check pauses:

- **5A — Codegen module** (~0.5 d). Build `backend/services/training_codegen.py` with `generate_training_modules()`. Unit-test against the live lens by exec'ing the generated module. **Pause**: review the generated `training_examples.py` — does the per-agent filtering look right? Are slot extractions clean?
- **5B — Export wiring + system-prompt injection** (~0.5 d). Wire into `export.py`. Implement the regex surgery for SYSTEM_PROMPT injection. Smoke-test: download a zip, grep one agent file for "## Few-Shot Examples", confirm count matches expectation. **Pause**: verify the appended block looks well-formed in 1–2 agent files.
- **5C — Validation + warnings polish** (~0.25 d). Surface unmapped-intent warnings; ensure idempotency (re-export doesn't double-append); confirm `tests/fixtures.py` imports cleanly.

**Total: ~1–1.5 days**, slightly under the audit's 1–2 day estimate (groundwork from Phases 2 and 4 makes the plumbing trivial).

---

## 7. Open questions

1. **Top-N count**: confirm `MAX_EXAMPLES_PER_AGENT = 5` is right, or prefer 3 / 8 / something else?
2. **Re-export idempotency**: should re-running `/export` re-inject the block (cleaner, but slow if we ever add LLM rephrasing later) or skip when the block already exists (faster but may go stale)? Recommendation: **always re-inject** (deterministic, current code is text-only — no LLM cost).
3. **Examples for unmapped intents**: confirm the recommendation — include in `tests/fixtures.py`, exclude from agent SYSTEM_PROMPTs, emit a warning?
4. **Frontend**: skip Phase 5 UI entirely (recommendation), or add the small "📝 N examples" badge in Agent Studio anyway?
5. **`INTENT_TO_AGENTS` source**: import from `routing.intent_router` (recommendation) or re-embed literal in `domain/training_examples.py`?

---

## 8. Recommended next step

Wait for sign-off on §3 decisions and §7 questions. Then ship **5A first** (pure codegen module + unit-test). It produces zero side effects until 5B wires it into the export, so it's the safest place to start.
