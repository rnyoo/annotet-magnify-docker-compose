# Phase 3.5 — Agent Signature + Domain Imports (bundled regen)

_Author: design pass. Scope: close Phase 3 by updating agent code to the new orchestrator contract, AND land Phase 2.5 (tools/skills/agents importing from `domain/entities`) in the same regen cycle._

---

## 1. Why bundle 3C + 2.5

Both are "prompt updates that invalidate existing `generated_code`." Doing them together means users regenerate once, not twice. Shared mechanics: revised spec-gen + code-gen prompts, a force-regen flow, and a transition window where the compatibility shim keeps old zips working.

---

## 2. What changes concretely

### Agent signature (was 3C)

**Before** (current codegen prompt at `backend/routers/build_system.py:_generate_agent_code`):
```python
async def run(self, input: AgentInput) -> AgentOutput:
    ...
```

**After**:
```python
from orchestrator import AgentContext

async def run(self, ctx: AgentContext) -> AgentOutput:
    agent_input = AgentInput.model_validate(ctx.user_input)  # or pull from ctx.upstream_for(...)
    ...
```

The `AgentInput`/`AgentOutput` Pydantic models stay. The only change is the `run` entry point now takes `ctx` and the agent is responsible for assembling its typed input from the context.

### Domain imports (was Phase 2.5)

Tool/Skill/Agent spec generation and code generation get access to a **domain catalog** — the list of entity classes available from `domain.entities`. Prompts instruct:

> If an IO field matches a domain entity type, import it from `domain.entities` and use it directly. Otherwise, define a local Pydantic model as before.

Example emitted tool code:
```python
from domain.entities import PatientRecord  # was: class PatientRecord(BaseModel): ...

class ToolInput(BaseModel):
    patient: PatientRecord  # typed reference, not re-invented
    include_history: bool = False
```

Tools/skills/agents that don't match any entity keep local-model generation as before — the catalog is a *hint*, not a constraint.

---

## 3. Key decisions

### 3.1 How to inject the domain catalog into prompts

| Option | How |
|---|---|
| A. Compact name list — `"Available domain entities: PatientRecord, Claim, Appointment, ..."` | Minimal tokens; LLM guesses fields |
| **B. Name + one-line description** — `PatientRecord: Core patient demographic + history record` | LLM has enough context to match correctly |
| C. Full typed-attribute table per entity | Best accuracy; expensive on tokens |

**Recommendation: B**. The entity description from the analysis is usually 1 sentence — cheap to include, high signal. If accuracy problems show up, we escalate to C selectively.

### 3.2 Escape hatch for non-entity types

When a tool's IO doesn't map to any catalog entity (common for tools like `RateLimiter`, `CacheWarmer`, `HealthCheck`), the prompt must explicitly permit local Pydantic models. Fallback rule: "If no catalog entity is a good match within ~70% field overlap, define a local model inline."

**Recommendation**: explicitly encode this rule in the prompt. Left implicit, LLMs will over-map and produce bad types.

### 3.3 Regen trigger

Existing `generated_code` is idempotent-skipped by `/build-system` today (`if tool.generated_code: return None` in the per-entity code gen). To migrate:

| Option | How |
|---|---|
| A. `force_regen: bool` flag on `BuildSystemRequest` — when true, clear `spec` + `generated_code` before running | Explicit; preserves idempotency default |
| B. Delete-then-regen via existing CRUD | User-driven; tedious for 30+ tools |
| C. Silent auto-regen when entity catalog version changes | Magic; hard to reason about |

**Recommendation: A**. Pair with a frontend button **♻️ Force Regenerate All** that confirms then calls `/build-system` with `{generate_specs:true, generate_code:true, force_regen:true}`. Keeps the default idempotent, makes migration explicit.

### 3.4 Compatibility shim in orchestrator — keep or remove?

Phase 3 added a `try agent.run(ctx); except TypeError: fallback to agent.run(ctx.user_input)` shim. After Phase 3.5 ships and everyone regenerates, the shim is dead code.

| Option | Timing |
|---|---|
| A. Remove now, in Phase 3.5 itself | Cleanest; breaks anyone who hasn't regenerated |
| **B. Keep for one more release, remove in Phase 4** | Safe transition window |
| C. Keep forever as defensive code | Technical debt builds |

**Recommendation: B**. Pair with a deprecation notice in the codegen docstring and a log warning when the shim is hit.

### 3.5 Catalog scope — which entities are offered?

The analysis may have 12+ entities but only some are relevant to a given tool. Three variants:

| Option | Prompt receives |
|---|---|
| A. All entities every time | Simplest |
| B. Entities filtered by the tool's `source_agent` + skill linkage — only those actually reachable | Most relevant, smallest context |
| C. LLM picks from the full list without our filtering | Trust the LLM |

**Recommendation: A**. We're talking about 12–30 entities × ~1 line each ≈ 30 lines of prompt. Not worth the complexity of per-entity filtering. C is fine too but A is deterministic.

---

## 4. Implementation order

1. **3.5A — Agent signature codegen** (~0.5 d)
   - Update `_generate_agent_code` prompt in `backend/routers/build_system.py`
   - Update `_batch_generate_agent_specs` system prompt to describe the new contract (specs inform code gen)
   - Smoke-test: regen one agent, confirm `run(self, ctx)` shape

2. **3.5B — Domain catalog builder** (~0.25 d)
   - New helper `_build_domain_catalog(result: AnalysisResult) -> str` that produces the name + description block
   - Used by all spec + code gen functions

3. **3.5C — Spec-gen prompts** (~0.5 d)
   - Update `_batch_generate_tool_specs`, `_batch_generate_skill_specs`, `_batch_generate_agent_specs` to include the catalog and the "use when matching ≥70% fields" rule

4. **3.5D — Code-gen prompts** (~0.5 d)
   - Update `_generate_tool_code`, `_generate_skill_code`, `_generate_agent_code` to emit `from domain.entities import X` when types match

5. **3.5E — Force regen flag + UI** (~0.25 d)
   - Add `force_regen: bool = False` to `BuildSystemRequest`
   - Pre-run: if true, clear `spec` + `generated_code` + `status='draft'` for all entities in the lens
   - Frontend: **♻️ Force Regenerate All** button (placed next to ⚡ Generate System with an inline confirmation)

6. **3.5F — Integration test + docs** (~0.5 d)
   - Regen the test lens, download zip, run `python main.py`, verify the orchestrator actually executes against the new agent signatures
   - Update README snippet to show a tool importing from `domain.entities`

**Total: ~2.5 developer-days.** (Matches combined audit estimate.)

---

## 5. Migration & rollback

- Existing exported zips (downloaded before Phase 3.5) keep running via the orchestrator's compatibility shim.
- Users regenerate on-demand via the Force Regenerate button.
- If a regen produces worse output (e.g., LLM over-uses domain imports), `force_regen:false` default preserves prior work — the button is the only opt-in trigger.
- Rollback: revert the prompt edits; regenerated code stays in the DB until the user clicks Force Regenerate again.

---

## 6. Open questions for your call

1. **Catalog injection format** — confirm **B (name + description)**?
2. **Escape hatch wording** — my lean is "If no catalog entity matches within ~70% field overlap, define a local Pydantic model" explicitly in the prompt. Strong enough? Too strict?
3. **Regen trigger** — confirm **A (force_regen flag + explicit button)**?
4. **Shim removal timing** — confirm **B (keep through Phase 4, remove after)**?
5. **Should the Force Regenerate button scope to just *code* (keep specs) or full *spec + code*?** Code-only is faster and less destructive if the user has manually tweaked specs; full is cleaner for migrating to the new prompt semantics. My lean: full, but let the user pick via a dropdown.

---

## 7. Recommended next step

Answer the 5 questions (or say "use your judgment" again), then I implement in order 3.5A → 3.5B → 3.5C → 3.5D → 3.5E → 3.5F. Natural checkpoint after 3.5A so you can eyeball the new agent signature before it propagates.
