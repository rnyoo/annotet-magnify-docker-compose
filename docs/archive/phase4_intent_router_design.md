# Phase 4 — Intents as Runtime Router (design)

_Author: design pass, 2026-04-24. Scope: emit `routing/intent_router.py` so exported projects dispatch user input to the right agent(s) based on classified intent, instead of blindly running the full DAG for every request. Third and final audit-CRITICAL gap._

---

## 1. Goal

The audit flagged three CRITICAL/HIGH runtime gaps:
- **Entities** as shared types — shipped in Phase 2.
- **DAG** as runtime orchestrator — shipped in Phase 3.
- **Intents** as runtime router — this phase.

Today the exported `main.py` calls `Orchestrator.run(user_input={"query": "hello"})`, which executes the **entire** DAG for every user request. The 10–15 intents produced by Analysis Pass 2 (`intent`, `category`, `subCategory`, `description`, `exampleUtterances`, `slots`) are stored, visualized, exported to YAML — and then ignored at runtime.

Phase 4 emits `routing/intent_router.py` in the zip — a runtime classifier that takes a raw user message, classifies it against the intent taxonomy, extracts slots, and returns a dispatch decision the orchestrator can act on.

---

## 2. What we have to work with

### 2.1 Intent payload shape (`analysis_results.intents.intents[]`)

From `frontend/magnify.html:1333` (editor default) and the knowledge-package builder at line 309:

```json
{
  "intent": "ScheduleSprintPlanning",
  "category": "Planning",
  "subCategory": "Sprint Management",
  "description": "User wants to kick off or reschedule a sprint planning session",
  "exampleUtterances": [
    "Start sprint planning for next Monday",
    "Can we reschedule this week's planning?"
  ],
  "slots": ["sprint_id", "start_date"]
}
```

- 10–15 intents per lens, grouped into 3–5 categories.
- `exampleUtterances`: 2–5 example phrases — usable as few-shot or embedding anchors.
- `slots`: string field names, no types. (Types would live in `domain/entities.py` Phase 2A-enriched attributes, but slots aren't explicitly linked to entity fields today.)

### 2.2 Intent ↔ Agent linkage — **what we do NOT have**

Checked `backend/models.py:170`, analysis pipeline, and frontend schemas: **there is no explicit intent→agent mapping in the data model.** Agents have `name`, `role`, `skills[]`, `tools[]`, `inputFrom[]`, `outputTo[]`, `isCriticalPath`, `executionLevel` — but no `handlesIntents[]` field.

This is the core design tension for Phase 4: we can emit a classifier trivially, but without an intent→agent table we can't dispatch. Three ways to create the mapping (see §3.2).

### 2.3 Current runtime entrypoint

`backend/routers/export.py:168` — `_main_code()` emits:
```python
user_input = {"query": "hello"}
result = await ORCHESTRATOR.run(user_input=user_input)
```

The orchestrator runs every agent in topological order (`backend/services/orchestrator_codegen.py`). Every agent receives the same `user_input` via `AgentContext.user_input`. There is no concept of "this request only needs agents X and Y."

---

## 3. Non-obvious decisions

Six decisions that shape the module. Each has a recommendation but is open for override.

### 3.1 Classification technique

| Option | How | Pros | Cons |
|---|---|---|---|
| **A. LLM call** | One `messages.create` per request with the intent list + examples as context; model returns `{intent, confidence, slots}`. | Highest quality; handles paraphrase, mixed intents, out-of-scope gracefully; extracts slots in the same pass. | Adds 1 LLM call + ~1–2s latency per turn; costs money; requires `ANTHROPIC_API_KEY` even for trivial routing. |
| **B. Embedding match** | Precompute embeddings for `exampleUtterances`; at runtime embed user message, cosine-match top-k, return best. | Fast (~100ms), cheap after precompute, offline-capable if embeddings cached. | Requires an embedding model in the zip's deps (adds ~50MB if local, or another API); doesn't extract slots; ties break poorly for paraphrase. |
| **C. Keyword/heuristic** | Tokenize + fuzzy-match against intent names and utterance keywords. | Zero deps, instant, deterministic, debuggable. | Brittle on real phrasing; requires hand-tuning per lens; won't generalize across domains. |
| **D. Hybrid (heuristic → LLM fallback)** | Try keywords first; if no high-confidence match, fall back to LLM. | Fast path for common cases; LLM only for the hard ones. | Two code paths to maintain; threshold tuning is tricky. |

**Recommendation: A (LLM call), with the router function designed so the classifier is a pluggable `_classify(msg) -> IntentMatch` function.** Rationale:

- The exported zip already depends on `anthropic` and requires `ANTHROPIC_API_KEY`. Zero incremental deps.
- Slot extraction comes for free in the same call — otherwise we'd need a second pass.
- A user can swap in an embedding classifier later by editing one function.
- Magnify's users are building agentic systems, not latency-critical APIs — 1–2s routing is acceptable.

**Tradeoff accepted**: extra LLM call per turn. Mitigation: cache by message hash (LRU 1000) so repeated identical inputs skip the call.

### 3.2 Intent → Agent mapping

This is the heart of Phase 4. No existing field links intents to agents. Three ways to create one:

| Option | How | Pros | Cons |
|---|---|---|---|
| **A. New analysis pass** | Add a 12th pass that asks the LLM to map each intent to the agent(s) that handle it. Stored on `analysis_results.intent_routing` (new column or nested in `intents`). | Explicit, reviewable in Studio, one-shot generation. | Adds a pass (pipeline cost, UI surface), requires migration, duplicates info already implicit in agent roles. |
| **B. LLM inference at codegen** | During `/export`, call Claude once: "given these intents and agents, output a mapping." Cache on `analysis_results.intent_routing` or recompute each export. | No new analysis UI; one-time cost per export. | Still an LLM call; not reviewable by the user before zip download; no "edit in Studio" path. |
| **C. Heuristic inference at codegen** | For each intent, match against agents whose `role` or `description` most overlaps with the intent's description. Fallback: every intent → every level-0 (entrypoint) agent. | No LLM call at codegen; deterministic; zero UI changes. | Quality depends on agent role phrasing; may map everything to the same agent. |
| **D. Route to all level-0 agents** | Don't map intents to specific agents. Instead, the router just classifies the intent, attaches it to `AgentContext`, and lets every entrypoint agent decide if it cares. | Dead simple; zero mapping logic; agents get intent info as extra context. | Defeats the purpose — we're still running the full DAG, just with an intent label. |

**Recommendation: B (LLM inference at codegen) with one nuance — cache the mapping on `analysis_results.intent_routing` (new JSONB column) so the first `/export` populates it and subsequent exports reuse it.** Surface the mapping in a lightweight Studio tab as a review step (Phase 4B, small follow-up). Rationale:

- Avoids a full 12th analysis pass but still gives the user review/edit capability.
- Cached on the analysis record, so zip-regen is fast.
- The mapping is naturally `intent → [agent_name, ...]` — many-to-many because some intents require a multi-agent chain (e.g. "schedule a sprint" → Planner + Notifier).

**Alternative if user prefers less infra**: Option C (heuristic). Works if agent `role` fields are descriptive. Simpler to ship. Downside: lower quality on ambiguous intents.

**Explicitly out of scope**: Option A (new analysis pass). Would be correct long-term but is heavier than the phase budget.

### 3.3 Router topology — where does the router sit?

| Option | Flow | Pros | Cons |
|---|---|---|---|
| **A. Router BEFORE orchestrator (dispatch to agent subset)** | `intent → agent_list → orchestrator.run(subset=agent_list)`. Orchestrator only executes the subgraph needed for those agents + their upstream dependencies. | Respects DAG while pruning. Multi-agent intents still use orchestration. Minimal surface change. | Needs orchestrator support for "run only these agents + their ancestors." Small codegen change. |
| **B. Router REPLACES orchestrator** | `intent → single_agent → await agent.run(ctx)`. Orchestrator only used in "full DAG" mode. | Simpler runtime; one agent per turn is the most common case. | Loses the DAG for routed requests entirely. Multi-agent intents can't chain. Degrades Phase 3 investment. |
| **C. Router ALONGSIDE orchestrator** | Router classifies and adds `intent`/`slots` to `AgentContext`; orchestrator still runs the full DAG; each agent can early-exit if the intent isn't theirs. | Zero orchestrator change. | Still runs every agent (just with early-exit) — doesn't actually solve the problem the audit flagged. |

**Recommendation: A (router gates the orchestrator).** Extend `Orchestrator.run()` with an optional `agents_subset: list[str] | None = None` kwarg. When set, the orchestrator filters `DAG_SPEC` to the subset plus all transitive ancestors, preserving execution levels and critical-path semantics for the subgraph. When `None`, behavior is unchanged (backwards compatible).

This gives us:
- `main.py` can call `router.dispatch(user_input)` → get `agents_subset` → pass to `Orchestrator.run()`.
- Multi-agent intents work naturally (mapping returns a list).
- The DAG stays the contract for execution ordering.

### 3.4 Confidence threshold & fallback

What happens when the classifier isn't confident (e.g., out-of-scope message, ambiguous intent)?

| Option | Behavior |
|---|---|
| **A. Fall back to full DAG** | If `confidence < 0.5`, run the full DAG like pre-Phase-4. Safe but defeats the pruning. |
| **B. Fall back to default agent** | Route to a designated "general/fallback" agent (e.g., first level-0 agent, or user-configured). |
| **C. Return structured "no match"** | Router returns `IntentMatch(intent=None, confidence=0.2)`. Caller (main.py) decides — default action is to return a polite error message to user. |
| **D. Threshold-tiered** | ≥0.7 → dispatch to mapped agents. 0.4–0.7 → dispatch + log for review. <0.4 → return "no match" upstream. |

**Recommendation: D (threshold-tiered), with B as the "no match" behavior by default.** So the flow is: high-confidence → route to mapped agents; low-confidence → route to the first level-0 agent (which acts as the "generalist" entrypoint) and log a warning. The user can edit `main.py` to change fallback strategy per project.

Threshold values chosen conservatively (easy for users to tune): `HIGH_CONFIDENCE = 0.7`, `LOW_CONFIDENCE = 0.4` as module-level constants in `intent_router.py`.

### 3.5 Multi-turn behavior

For conversation-style agent systems, is intent re-classified every turn, or sticky after the first?

| Option | Behavior |
|---|---|
| **A. Re-classify every turn** | Pure stateless router. Every message → new intent lookup. |
| **B. Sticky** | First turn classifies; subsequent turns stay on the same intent until explicit reset. |
| **C. Router-agnostic (caller owns state)** | Router is stateless; `main.py` / conversation manager decides when to re-classify. |

**Recommendation: C (router-agnostic).** `intent_router.py` exposes `classify(message) -> IntentMatch` and `dispatch(intent_match) -> list[agent_name]` as stateless pure functions. State management lives outside the router — most exported projects today are single-turn invocations anyway, and multi-turn state is a downstream concern.

Future: when we add a conversation manager (not in Phase 4 scope), it consumes the stateless router and handles stickiness itself.

### 3.6 Slot extraction

`intents[i].slots` is a list of slot names. What do we do with slot values at runtime?

| Option | Behavior |
|---|---|
| **A. Extract in router, pass via AgentContext.slots** | LLM classifier returns both intent and `{slot_name: value}`. Attached to ctx so agents consume via `ctx.slots["sprint_id"]`. |
| **B. Don't extract; leave to each agent** | Router only classifies. Each agent does its own entity/slot extraction. |
| **C. Extract with Phase 2A typed attributes** | If a slot name matches an entity attribute (e.g. `sprint_id` → `Sprint.id`), coerce the value to the right type using the Pydantic model. |

**Recommendation: A with opportunistic C.** Since the LLM classification call already sees the message, asking for slots in the same JSON response is cheap. We store them as untyped strings in `ctx.slots`. Downstream agents can cast to typed Pydantic models using the existing `domain/entities.py` module. Future sub-phase 4B could do automatic coercion if slot name matches an entity attribute.

### 3.7 Codegen: embed vs import

How does `intent_router.py` get the intent list?

| Option | How |
|---|---|
| **A. Embed intents as a Python literal** | Generate `INTENTS = [{...}, ...]` inline in the file, like `orchestrator.py`'s `DAG_SPEC`. |
| **B. Separate data module** | Emit `routing/intents.py` with the data, import into `intent_router.py`. |
| **C. Load from JSON at runtime** | Ship `routing/intents.json`, load on import. |

**Recommendation: A (embed as literal).** Matches `orchestrator.py`'s `DAG_SPEC` pattern. Single-file router is easier to review/edit. Consistent with Phase 3's ethos.

---

## 4. Output structure (proposed)

```
routing/
  __init__.py
  intent_router.py    # classify() + dispatch() + IntentMatch + IntentNotFoundError
```

### 4.1 `intent_router.py` public surface

```python
# Data (embedded literals, like DAG_SPEC in orchestrator.py)
INTENTS: list[dict]                        # from analysis_results.intents
INTENT_TO_AGENTS: dict[str, list[str]]     # cached mapping from LLM codegen pass

# Constants
HIGH_CONFIDENCE = 0.7
LOW_CONFIDENCE = 0.4
DEFAULT_FALLBACK_AGENT: str | None          # first level-0 agent (or None)

# Types
@dataclass
class IntentMatch:
    intent: str | None
    confidence: float
    category: str | None
    slots: dict[str, str]

# Core API (stateless, pure)
async def classify(message: str, llm_client) -> IntentMatch: ...
def dispatch(match: IntentMatch) -> list[str]: ...      # returns agent names or [fallback]

# Convenience
async def route(message: str, llm_client) -> tuple[IntentMatch, list[str]]: ...
```

### 4.2 Updated `main.py` (backwards-compatible)

```python
from routing.intent_router import route

async def main():
    AGENTS = _build_agents()
    ORCHESTRATOR = Orchestrator(agents=AGENTS)

    user_input = {"query": "Can we reschedule this week's planning?"}
    match, agents_to_run = await route(user_input["query"], _client)
    print(f"Intent: {match.intent} ({match.confidence:.2f}) → agents: {agents_to_run}")

    result = await ORCHESTRATOR.run(
        user_input={**user_input, "intent": match.intent, "slots": match.slots},
        agents_subset=agents_to_run or None,
    )
```

### 4.3 Orchestrator change (additive)

`Orchestrator.run(user_input, agents_subset=None)`:
- When `agents_subset` is `None` → current behavior (full DAG).
- When set → compute the transitive-ancestor closure of `agents_subset`, filter `DAG_SPEC.nodes` to that set, execute normally.
- `AgentContext` gains `.intent: str | None` and `.slots: dict` (both optional).

Backwards-compatible: existing exports (Phase 3-only) keep working without touching `Orchestrator`.

---

## 5. Files touched

| File | Change |
|---|---|
| `backend/services/intent_router_codegen.py` | **NEW.** Generates `routing/intent_router.py` source from `analysis_results.intents` + mapping. |
| `backend/services/orchestrator_codegen.py` | Extend generated `Orchestrator.run()` signature with `agents_subset`. Add ancestor-closure computation. |
| `backend/routers/export.py` | Call `intent_router_codegen.generate_router_module()`, write `routing/intent_router.py` into zip. Update `_main_code()` to call `route()`. Emit `routing/__init__.py`. |
| `backend/models.py` + alembic migration | **Optional** — add `analysis_results.intent_routing` JSONB column to cache intent→agent mapping. |
| `backend/routers/build_system.py` | **NEW endpoint** — `POST /api/v1/lenses/{id}/intent-routing/infer` that runs the LLM mapping pass and caches on `analysis_results.intent_routing`. Triggered on-demand or first `/export`. |
| `frontend/magnify.html` | Add a small 🎯 Map Intents→Agents button (temporary location per Phase 2/3.5 pattern). Show the mapping table in an Intent Studio tab (or temporary panel). |

---

## 6. Work plan (sub-phases)

Following Phase 2/3 cadence with sanity-check pauses:

- **4A — Intent→Agent inference endpoint** (~0.5 d). New endpoint + Studio button. LLM pass to build `intent_routing` JSONB. **Pause here**: user reviews the mapping for their lens before proceeding.
- **4B — Router codegen + orchestrator subset support** (~1 d). `intent_router_codegen.py`; extend `Orchestrator` with `agents_subset`; wire into `/export`; update `_main_code()`. **Pause here**: user downloads the zip, runs it with 2–3 sample queries, confirms routing behavior.
- **4C — Multi-agent dispatch + fallback polish** (~0.5 d). Ensure multi-agent intents work (`dispatch()` returns list). Verify threshold-tiered fallback. Add LRU cache by message hash.
- **4D — (optional) Frontend review UI** (~0.5 d). Read-only table in Intent Studio showing the mapping. Skip if Phase 4A's Studio button already has it.

Total: **~2–3 days active work.** Close to the 3–4 day audit estimate; tighter because of Phase 2/3 groundwork (domain catalog, orchestrator extensibility already in place).

---

## 7. Open questions for the user

1. **Mapping storage**: OK with a new `analysis_results.intent_routing` JSONB column + alembic migration? Alternative: store on each intent as a `handlingAgents` array (no migration, mutates existing `intents` column on write-back).
2. **Fallback behavior**: OK with "route to first level-0 agent when low confidence"? Or do you want a configurable `fallback_agent` field on the intent-router module?
3. **Slot types**: for Phase 4, leave slots as raw strings in `ctx.slots`, and defer automatic coercion to typed entity attributes (Phase 4E or later)?
4. **Cache invalidation**: when the user edits intents or agents in Studio, should `analysis_results.intent_routing` be auto-invalidated, or stay until a Force-Regen button re-runs the mapping pass?
5. **Existing exports**: Phase 3 exports don't import `routing/`. New exports do. Do we need a force-regen flag for lenses with cached Phase 3 zip state, or does the existing ♻️ Force Regen cover it?

---

## 8. Recommended next step

Wait for sign-off on §3 decisions and §7 open questions. Then ship **4A first** (inference endpoint + mapping review) as a self-contained chunk — it's the only part that touches the DB and LLM, so shipping it alone keeps the risk contained before we start codegen in 4B.
