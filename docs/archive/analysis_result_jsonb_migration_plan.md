# Analysis Result JSONB Column Migration Plan

This document captures the work needed to eliminate the `skills` and `agents`
JSONB columns from the `analysis_results` table now that `Tool`, `Skill`, and
`Agent` DB rows are seeded immediately after analysis completes.

`agent_dag` is intentionally excluded — it represents a graph structure with no
natural row-per-entity normalisation, so it stays as JSONB permanently.

---

## Background

The `analysis_results` table has three JSONB columns that were the original
source of truth for component data produced by the LLM analysis passes:

| Column | Shape | Still needed? |
|---|---|---|
| `skills` | `{skills: [{name, description, category, tools: [...], ...}]}` | See §1 |
| `agents` | `{agents: [...], orchestration: {pattern, description, flow}}` | See §2 |
| `agent_dag` | `{nodes, edges, executionLevels, criticalPath, notes}` | Keep permanently |

Since analysis now seeds `Tool`, `Skill`, `Agent`, `SkillTool`, `AgentTool`,
`AgentSkill` rows with `status="draft"`, the component-list data in `skills`
and `agents` is redundant. The blocker is that several build-system and export
paths still read fields that have no DB equivalent yet.

---

## What still reads `result.skills`

### 1. `_build_tool_usage_index` in `build_system.py`

Reads `result.skills` and `result.agents` to build a `{tool_name: {skills: [],
agents: []}}` map used to annotate tool spec prompts with "this tool is used by
skill X and agent Y".

**Target state:** Replace with a direct join query against `SkillTool` and
`AgentTool`. Both tables already carry the tool_id→skill/agent relationship, so
the index can be rebuilt from DB rows without touching JSONB.

---

## What still reads `result.agents`

### 2. `orchestration_hint` — `result.agents["orchestration"]`

The `agents` pass returns `{agents: [...], orchestration: {pattern, description,
flow}}`. The `orchestration` sub-object is passed to the orchestrator codegen
as a hint for the generated `orchestrator.py` file (determines the execution
pattern: Hierarchical, Sequential, Event-Driven, etc.).

**Target state:** Extract `orchestration` during `extract_components` and store
it on the `Lens` model (or a dedicated `LensOrchestration` table) with columns:
- `orchestration_pattern: String`
- `orchestration_description: Text`
- `orchestration_flow: JSONB`  (list of flow step strings)

Codegen then reads from `lens.orchestration_pattern` instead of JSONB.

### 3. `_summarize_agents_for_routing`

Reads raw analysis agent data (role, skills list, description) to build the
routing table used by intent-routing codegen. Falls back to the DB agent row
but prefers the raw analysis data for skills that may have been inlined.

**Target state:** The `Agent` model already has `role`, `description`,
`agent_skills` (relationship). After `extract_components` runs, these are
populated from the same source. Remove the JSONB fallback and read exclusively
from DB rows.

### 4. `_validate_agent_dag` / DAG generation

Cross-references `result.agents` agent names against DAG nodes. This is a
one-way consistency check.

**Target state:** Use `db.query(Agent).filter(Agent.lens_id == lens_id)` to get
the authoritative agent name list instead of the JSONB blob.

### 5. `export.py` → `orchestrator_codegen._normalize_edges`

Passes `result.agents` as `agents_payload` to `_normalize_edges`, which reads
`agent.get("outputTo")` to build the DAG edge list for the exported
orchestrator.

**Target state:** Read `Agent.output_to` from the DB row directly. Every
`Agent` row already stores `output_to: JSONB` (list of agent name strings),
populated by `extract_components`. `_normalize_edges` can accept a list of
`Agent` ORM objects instead of a raw payload dict.

### 6. `analysis.py` runtime-readiness check

Uses `result.agents` as a presence signal to decide whether to show the
runtime-readiness widget.

**Target state:** Replace with `db.query(Agent).filter(...).count() > 0`.

---

## Migration steps (when ready)

1. **Add orchestration fields to `Lens`** (or a `LensOrchestration` table).
   Populate them in `extract_components.py` from the `orchestration` sub-object
   in `result.agents`. Update orchestrator codegen to read from `Lens`.

2. **Rewrite `_build_tool_usage_index`** to query `SkillTool` and `AgentTool`
   join tables instead of scanning JSONB.

3. **Rewrite `_summarize_agents_for_routing`** to read from `Agent` DB rows +
   their `agent_skills` relationship. Drop the `agents_payload` parameter.

4. **Rewrite `_normalize_edges` in `orchestrator_codegen.py`** to accept a
   `list[Agent]` and read `agent.output_to` instead of the raw dict.

5. **Rewrite `_validate_agent_dag`** to take `agent_names` from the DB query
   result rather than from `result.agents`.

6. **Rewrite the `analysis.py` presence check** to use a DB count query.

7. **Write and run an Alembic migration** that drops `analysis_results.skills`
   and `analysis_results.agents` columns. Confirm no remaining code references
   `result.skills` or `result.agents` before running in production.

8. **Remove `skills` and `agents` from `_JSONB_PASSTHROUGH`** in
   `services/analysis/reads.py` and from `AnalysisResultResponse` schema.

9. **Remove the `skills` and `agents` write paths** from the orchestrator
   (`_write_pass`) and from `routers/lenses.py` (the bulk-import path).

---

## What to keep

- `result.agent_dag` — graph structure, no natural row form, keep as JSONB.
- `result.ontology`, `result.org_alignment`, `result.quality_scorecard`,
  `result.intent_routing`, `result.entity_class_map`, `result.data_source_config`
  — these are either object-shaped outputs or cross-cutting metadata with no
  obvious table normalisation. Keep as JSONB unless a specific feature requires
  row-level access.
