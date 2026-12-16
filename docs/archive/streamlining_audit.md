# Magnify Streamlining Audit & Phased Plan

_Author: collaborative audit session, 2026-04-23. Scope: trace each of the 11 analysis passes into the exported runnable zip and identify where data is produced but never consumed at runtime._

---

## 1. Executive summary

Magnify is an 11-pass analysis pipeline that emits a runnable Agentic AI project. Today, **roughly 7 of the 11 analysis passes never make it into the exported runtime** — they shape the LLM prompts during spec generation, then disappear. The exported zip is a standalone agent shell with per-file Pydantic models, baked-in system prompts, a dynamic name-based registry, and **no runtime orchestration** of the Agent DAG. That's the "glue" feeling: each pass produces rich structured data, but the final code re-invents it or ignores it.

**Unifying principle for the fix:** _analysis artifacts should become runtime code in the exported zip, not just prompt context during generation._ Entities as shared Pydantic models. Intents as a router. Ontology as a shared context module. DAG as a runtime executor.

---

## 2. The 11 passes (confirmed inventory)

All passes run **client-side in the browser** (`frontend/magnify.html` → `genAnalysis()` ≈ line 2464). Each PATCHes its own JSONB column on `AnalysisResult` (`backend/routers/analysis.py:58`, model at `backend/models.py:162–179`).

| # | Pass | DB column | Produces |
|---|------|-----------|----------|
| 1 | Entities | `entities` | entities [{name, type, attributes, ...}] + relationships with cardinality |
| 2 | Intents | `intents` | 10–15 intents with example utterances + slots |
| 3 | Ontology | `ontology` | 8–12 OWL-style classes with properties + domain axioms |
| 4 | Training Data | `training_data` | 15 NLU examples with entity offsets + confidence |
| 5 | Skills catalog | `skills` | 5–10 reusable skills composing tools, with prompt_template + I/O |
| 6 | Agent Orchestration | `agents` | 4–6 agents referencing skills + tools + orchestration pattern |
| 7 | Agent DAG | `agent_dag` | nodes/edges/executionLevels/criticalPath |
| 8 | Classification | `classification_classes` | 10–15 text-classification classes with confidence thresholds |
| 9 | Annotation Labels | `annotation_labels` | 12–20 NER/classification labels with guidelines |
| 10 | Org Alignment | `org_alignment` | exec summary + 7 change areas + 4-phase roadmap |
| 11 | Quality Scorecard | `quality_scorecard` | 10 scored dimensions summing to 100 |

---

## 3. Gap matrix: production vs runtime consumption

| # | Pass | Flows into spec gen? | Flows into exported runtime? | Gap severity | Notes |
|---|------|---|---|---|---|
| 1 | Entities | prompt hint only | ❌ never materialized | **HIGH** | Every tool/skill/agent file invents its own Pydantic models. `patient_id` on a Tool and on an Agent are two independently-reinvented fields. |
| 2 | Intents | ❌ | ❌ | **CRITICAL** | No `intent_router.py`. User queries go straight to the first agent (`main.py` hard-coded). |
| 3 | Ontology | prompt hint only | ❌ | **HIGH** | No shared domain vocabulary module. No validation against ontology classes. |
| 4 | Training Data | ❌ | ❌ | **HIGH** | Training examples are never injected as few-shot into agent system prompts. |
| 5 | Skills | ✅ | ✅ partial | LOW | Skill module exists; `prompt_template` baked as string literal. Reasonably wired. |
| 6 | Agent Orchestration | ✅ | ✅ partial | LOW | Agents, skills, tools linked via junction tables; agent code imports them. |
| 7 | Agent DAG | prompt hint only | ❌ not enforced | **CRITICAL** | DAG `input_from`/`output_to` stored on Agent rows but no runtime executor reads them. The DAG is a picture, not a contract. |
| 8 | Classification | ❌ | ❌ | **HIGH** | Classes exist in DB only. No classifier in the zip. |
| 9 | Labels | ❌ | ❌ | MED | Labels are consumer of Classification. |
| 10 | Org Alignment | ❌ | ❌ | LOW | README omits rollout plan. |
| 11 | Quality Scorecard | ❌ | ❌ | LOW | No feedback loop — low scores don't trigger regeneration. |

**Scorecard:** 4 passes wired (5, 6 partial + our recent Tool enrichment). 7 passes stranded in JSONB.

**Key structural finding:** `backend/routers/export.py` (the zip builder) does not emit a shared-types module. Evidence: look for a `domain_types.py`, `entities.py`, `ontology.py`, `router.py`, or `orchestrator.py` file in the output — none exist. Every tool, skill, and agent file declares its own Pydantic `Input`/`Output` models.

---

## 4. Proposed principle

> Every analysis pass should emit a runtime artifact — a concrete Python module in the exported zip that downstream modules import and enforce.

Concretely:
- Entities → `domain/entities.py` (Pydantic models + relationships)
- Intents → `routing/intent_router.py` (runtime classifier + dispatch table)
- Ontology → `domain/ontology.py` (shared context object + validators)
- Training data → injected as few-shot blocks in agent `SYSTEM_PROMPT` **and** emitted as `tests/fixtures.py`
- Agent DAG → `orchestrator.py` (graph executor that enforces input_from/output_to)
- Classification + Labels → `routing/classifier.py`
- Org Alignment → structured into README sections + `ROLLOUT.md`
- Quality Scorecard → surfaced in Results UI as a regeneration trigger, optionally exported as `AUDIT.md`

---

## 5. Phased plan

Ordered by impact × dependency. **Phase 2 (Entities)** is the foundation — it unblocks 3, 4, 6, 7.

| Phase | Deliverable | Depends on | Effort | Why this order |
|---|---|---|---|---|
| 0 | ✅ **Tool enrichment (done)** | — | — | Immediate UX pain fix |
| 1 | Studio cross-linking (Used-by / Uses sidebars) | — | ~1 day | UX-only, independent, already agreed |
| 2 | **Entities as shared Pydantic module** — generator emits `domain/entities.py` imported by tools/skills/agents | Phase 1 ready | ~3–5 days | Highest leverage: unblocks 3–7 below |
| 3 | **Agent DAG as runtime orchestrator** — emit `orchestrator.py` (topological executor); agents expose typed run(input) | 2 | ~4–6 days | Turns the DAG from art to contract |
| 4 | **Intents as runtime router** — emit `routing/intent_router.py`; `main.py` dispatches via the router | 2 | ~3–4 days | Replaces the hard-coded first-agent entrypoint |
| 5 | **Training data as few-shot + fixtures** — inject examples into agent system prompts; write `tests/fixtures.py` | 2 | ~1–2 days | Small, high quality-of-generation payoff |
| 6 | **Ontology as shared context** — emit `domain/ontology.py`; agents load on init, validators enforce class membership | 2 | ~2–3 days | Gives the system a shared vocabulary |
| 7 | **Classification + Labels as routing/validation modules** | 2, 6 | ~3–4 days | Natural extension once ontology exists |
| 8 | **Scorecard feedback loop** — Results UI surfaces low-score dimensions with "regenerate this pass" buttons; exports `AUDIT.md` | — | ~2–3 days | Closes the loop on analysis quality |
| 9 | **Org Alignment → README / ROLLOUT.md** | — | ~0.5–1 day | Docs-only; near-trivial once the section template exists |

**Total estimate:** ~4–6 developer-weeks for the full streamlining. First 3 phases (0 done, 1 + 2) land the most visible improvements in ~1 week.

---

## 6. Dependency graph

```
Phase 0 (Tool enrichment) ─ done
Phase 1 (Cross-linking) ─ independent

Phase 2 (Entities)
  ├── Phase 3 (DAG orchestrator)
  ├── Phase 4 (Intent router)
  ├── Phase 5 (Few-shot)
  ├── Phase 6 (Ontology)
  │     └── Phase 7 (Classification + Labels)
  └── Phase 8 (Scorecard loop)

Phase 9 (Org alignment docs) ─ independent
```

---

## 7. Open decisions for the user

1. **DAG executor framework**: roll our own topological executor, or emit LangGraph code? LangGraph gives maintained tooling but adds a dep. Rolling our own keeps the zip stdlib-ish (matches current style).
2. **Multi-LLM router** (already on your TODO): Phases 2–6 should all go through whatever provider-routing helper exists. Recommendation: do **not** build multi-LLM before Phase 2 — it'd fork the work.
3. **Migration strategy**: when we change the exported zip shape, existing lenses with generated code need a regen. Do we invalidate their `generated_code` on first zip-shape change, or version the export format?
4. **Phase 1 vs Phase 2 order**: Phase 1 is a UX win (shipped in a day). Phase 2 is a structural win (week). Recommend shipping 1 first for momentum, starting 2 in parallel.

---

## 8. Recommended next action

Close out **Phase 1 (Studio cross-linking)**, then open **Phase 2 (Entities as shared Pydantic module)** as a design doc before coding — the entity-type-system design has a lot of branches (naming, import paths, relationship cardinality enforcement, optional vs required fields) that deserve a dedicated thought pass.
