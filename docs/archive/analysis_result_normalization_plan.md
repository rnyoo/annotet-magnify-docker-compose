# AnalysisResult Normalization Plan

**Status:** Proposed
**Author:** generated for Shreyas
**Date:** 2026-06-08
**Branch target:** `feature/backend_APIs` (or a dedicated `feature/analysis-normalization`)

> **Scope note (revised):** This plan is **backend-only**. We are deliberately
> reshaping the data + execution layer; we are **not** preserving byte-identical
> codegen output and **not** keeping the frontend's current expectations intact.
> Frontend migration to the new APIs is a separate, later effort. As a result
> there is **no characterization-test / "oracle" phase and no dict-reassembly
> compatibility layer** — both only existed to protect a no-regression contract
> we are no longer holding. The normalized tables become the genuine source of
> truth, and consumers read them directly.

---

## 1. Problem

Today every analysis output for a lens lives as a single JSONB blob column on the
`analysis_results` table (one row per lens). There are 14 such columns
([`backend/models/lens.py:121-147`](../backend/models/lens.py)):

```
entities, intents, classification_classes, annotation_labels, ontology,
training_data, skills, agents, agent_dag, org_alignment, quality_scorecard,
intent_routing, entity_class_map, data_sources, data_source_config
```

Consequences:
- No row-level CRUD — editing one intent means rewriting the whole `intents` blob.
- No referential integrity, no per-item querying, no indexing.
- `skills` / `agents` are **duplicated**: the same data is also projected into the
  relational `Skill` / `Agent` tables by build-system.

## 2. Goals

1. **Tier B** — Normalize the 6 flat list-shaped passes into real tables with
   primitive columns + full CRUD APIs:
   `entities` (+ `relationships`), `intents`, `classification_classes`,
   `annotation_labels`, `training_data`, `data_sources`.
2. **Tier A** — Eliminate the redundant `skills` / `agents` JSONB columns by
   having analysis write directly to the `Tool` / `Skill` / `Agent` tables, with
   build-system enriching those rows in place (spec + code) rather than
   extracting from JSONB.
3. **Normalized tables are the source of truth.** Codegen and APIs read the new
   tables (via a shared read-helper module, §4.1), not the old JSONB. No
   compatibility shim that reconstructs the legacy dict shape.

## 3. Non-goals (explicitly out of scope)

- **Tier C** — full primitive splitting of nested passes
  (`ontology` axioms/classes, `quality_scorecard` dimensions, `org_alignment`
  roadmap, entity `typedAttributes`, training-example `entities`). These stay
  JSONB.
- **`agent_dag`, `intent_routing`, `entity_class_map`, `org_alignment`,
  `quality_scorecard`, `ontology`, `data_source_config`** stay as JSONB columns
  on `analysis_results`.
- **Byte-identical codegen output.** We are changing the execution layer; the
  generated zip is allowed to change. No characterization oracle.
- **Frontend.** The frontend's current contract is not a constraint. The backend
  must be fully functional on its own; the UI is migrated to the new APIs later.

## 4. Key architectural findings (why this is non-trivial)

### 4.1 Shared read-helper module (replaces the old reassembly layer)
Every `*_codegen.py` and `AnalysisResultResponse` currently consumes the *nested
dict* shape (e.g. `result.entities -> {"entities": [...], "relationships": [...]}`).

Instead of reconstructing that dict, we add **one data-access module**,
`backend/services/analysis/reads.py`, with one function per access pattern:

```
get_entities(result, db)               -> list[AnalysisEntity]
get_relationships(result, db)          -> list[AnalysisEntityRelationship]
get_intents(result, db)                -> list[AnalysisIntent]
get_classification_classes(result, db) -> list[AnalysisClassificationClass]
get_annotation_labels(result, db)      -> list[AnalysisAnnotationLabel]
get_training_examples(result, db)      -> list[AnalysisTrainingExample]
get_data_sources(result, db)           -> list[AnalysisDataSource]
```

These return **ORM rows / typed objects**, NOT the legacy dict. One module knows
the table layout; every codegen function and API just calls it. Repointing each
generator means changing how it *fetches* (and reading `row.name` instead of
`d["name"]`) — but the table is the real source of truth, with no legacy shape
left behind.

### 4.2 `skills`/`agents` JSONB are a *lifecycle stage*, not accidental dupes
- `AnalysisResult.skills`/`.agents` = raw LLM proposal (written per-pass by the
  orchestrator).
- `Skill`/`Agent` tables = materialized, user-editable, code-bearing rows,
  projected from the JSONB by build-system Phase 1
  ([`_extract_entities`](../backend/routers/build_system.py)).

### 4.3 Extraction is NOT a 1:1 copy — Tier A must relocate this logic
`_extract_entities` ([`backend/routers/build_system.py:440-700+`](../backend/routers/build_system.py))
does real derivation that cannot be skipped, only moved:
- **Tools are derived**, not stored — there is no tools list in `AnalysisResult`.
  Tool rows are fanned out from the `tools: [...]` name-arrays nested in skills
  and agents, with a `source_agent` origin map.
- **Banned-generic filtering** drops `ErrorHandler`, `DataValidator`, etc.
- **Slug-collision merging** folds `ComplianceChecker` + `Compliance Checker`
  into one row.
- **Single-use skill inlining** — skills referenced by `< 2` agents are NOT
  materialized as rows; their tools are folded into the one agent. So
  `set(Skill rows) != set(skills JSONB)`.
- **"Frozen after first build"** — re-running analysis must not clobber
  user-edited rows; today the freeze is the implicit `if name in existing: continue`.

**Implication:** Tier A = move this derivation into a shared persistence service
called by the orchestrator on pass-write (and a verify/no-op in build-system),
NOT a naive "write rows during analysis."

### 4.4 Known gap accepted for this round
`entity_class_map` and `intent_routing` reference entities/intents **by name
string**, not FK. After normalization they remain JSONB-by-name. Renaming an
entity via the new CRUD will NOT cascade into the ontology map. Acceptable for
Tier B; documented here as a known limitation.

### 4.5 `data_sources` vs `data_source_config` are SEPARATE columns
`data_sources` (normalized in Tier B) is the catalog of sources from the
analysis pass. `data_source_config` (NOT normalized — stays JSONB) holds the
per-source connection details, with encrypted secret wrappers. When repointing
`AnalysisResultResponse` (Phase 2), the serializer must **merge** the normalized
`data_sources` rows with the still-JSONB `data_source_config`, AND preserve the
existing secret-masking (`_mask_secret_wrappers` over `data_source_config`).
Don't conflate the two just because they share a name prefix.

---

## 5. New schema (Tier B)

7 new tables. Each FKs to `analysis_results.id` (`ON DELETE CASCADE`), carries
`lens_id` for convenience, and a `position INTEGER` for stable ordering.
Arrays-of-scalars and sub-objects stay JSONB (Tier C would split them further).

| Table | Primitive columns | JSONB (kept nested) |
|---|---|---|
| `analysis_entities` | name, type, description | typed_attributes |
| `analysis_entity_relationships` | from_entity, to_entity, relation, cardinality, description | — |
| `analysis_intents` | name, category, description | utterances, slots |
| `analysis_classification_classes` | name, category, parent, description, priority, confidence_threshold | examples |
| `analysis_annotation_labels` | name, type, description, color, parent_label | examples, guidelines |
| `analysis_training_examples` | text, intent, label, confidence, notes | entities |
| `analysis_data_sources` | name, type, description|

(Table-name prefix `analysis_` avoids collision with the existing `tools` /
`agents` / `skills` tables and the data-infra tables.)

---

## 6. Phased plan — Tier B

### Phase 1 — Models + migration with backfill (2-3 days) — **start here**
- Add the 7 SQLAlchemy models (`backend/models/analysis_*.py`), relationships,
  cascade.
- Alembic migration: **create tables + data-migrate** existing JSONB → child rows
  in the same revision (`op.execute` a Python backfill that parses each
  `analysis_results` row).
- **Keep the JSONB columns in place** for now (the backfill source; dropped in
  Phase 5 once nothing reads them).
- Additive and runtime-safe: no read or write path changes yet.

### Phase 2 — Read-helper module + repoint consumers (3-4 days)
- New module `backend/services/analysis/reads.py` with the `get_<pass>(result, db)`
  functions from §4.1, returning ORM rows ordered by `position`.
- Repoint every consumer that reads the 6 normalized JSONB columns to call the
  helpers instead:
  - the ~15 `*_codegen.py` generators,
  - `_build_zip` / `export.py`,
  - `AnalysisResultResponse` serialization,
  - the orchestrator's single-pass-rerun context rehydration
    ([`orchestrator.py:289-293`](../backend/services/analysis/orchestrator.py)).
- After this phase, nothing reads `result.entities/intents/...` JSONB on the read
  path.

### Phase 3 — Rewrite the write path (3-4 days) — *highest risk*
- Add `persist_<pass>(result, data, db)` helpers (delete-children-then-insert;
  a pass rerun replaces the whole set).
- Dispatch in the orchestrator's `_write_pass`
  ([`orchestrator.py:160-168`](../backend/services/analysis/orchestrator.py))
  based on whether the pass is normalized.
- **Note on commit cadence:** the orchestrator already commits per-pass, and
  `_get_or_create_result` creates+commits the `AnalysisResult` parent row before
  any pass runs ([`orchestrator.py:63-69`](../backend/services/analysis/orchestrator.py)).
  So the parent row always exists when `persist_<pass>` runs, and child writes
  should commit within the same per-pass commit the orchestrator already does —
  preserving the "durable partial progress" property (pass 3's rows survive even
  if pass 7 fails).
- Map `PATCH /results` and the manual-edit path in `routers/analysis.py` to the
  same replace-children helpers.
- Verify by running: full analysis, single-pass rerun, manual edit — and
  confirming rows land correctly and a re-run replaces (not duplicates) the set.

### Phase 4 — CRUD APIs (3-4 days)
- New router(s):
  `/api/v1/lenses/{lens_id}/analysis/{entities|intents|classes|labels|training|data-sources}`
  with list / get / create / patch / delete per resource.
- Per-resource Pydantic schemas.
- The bulk `PATCH /results` endpoint may stay during transition or be retired —
  decide once the granular endpoints exist (no frontend constraint forcing it to
  stay).
- Ownership/auth checks mirror existing routers.

### Phase 5 — Cleanup migration (½ day)
- Separate Alembic revision that **drops** the 6 now-unused JSONB columns
  (entities, intents, classification_classes, annotation_labels, training_data,
  data_sources). Separate revision = trivially revertable.

**Tier B subtotal: ~2 weeks.**

---

## 7. Phased plan — Tier A (eliminate `skills`/`agents` JSONB)

Independent of Tier B; can run after. Relocates extraction derivation.

### A1 — Extract a shared persistence service (2-3 days)
- Move the derivation logic out of `_extract_entities` into
  `backend/services/analysis/materialize.py`:
  tool fan-out + `source_agent` origin map, banned-generic filter,
  slug-collision merge, single-use skill inlining, "skip if exists" freeze.
- build-system Phase 1 calls this service instead of inlining the logic
  (behavior-preserving refactor verified by exercising a build end-to-end).

### A2 — Call materialize from the orchestrator (2 days)
- After the `skills` and `agents` passes complete, the orchestrator calls
  `materialize.sync_components(result, db)` so `Tool`/`Skill`/`Agent` rows exist
  immediately post-analysis (not just post-build).
- Preserve the freeze guard: re-running analysis must not clobber edited rows.
  Decide policy for rows whose proposal vanished on re-roll (recommend: keep,
  flag as orphaned).

### A3 — Repoint readers + drop columns (2 days)
- build-system Phase 1 becomes a verify/no-op (rows already exist).
- Anything reading `result.skills`/`result.agents` JSONB repoints to the
  `Skill`/`Agent` tables.
- Migration: drop `analysis_results.skills` and `.agents` columns.
- `agent_dag` stays JSONB (no table; read directly by export codegen).

**Tier A subtotal: ~1 week.**

---

## 8. Risk register

| Risk | Mitigation |
|---|---|
| Write-path semantics (rerun = replace set) | Phase 3 dedicated delete-then-insert helpers; verify on rerun/edit |
| Consumer misses a JSONB read site | Phase 2 grep sweep for every `result.<pass>` access before dropping columns (Phase 5) |
| Tier A loses extraction transforms | A1 is a behavior-preserving move; exercise a full build before/after |
| Re-analysis clobbers user edits | Preserve "skip if exists" freeze; orphan policy in A2 |
| Backfill data loss | JSONB columns kept until Phase 5 / A3; separate drop migrations |
| Name-ref maps (`entity_class_map`, `intent_routing`) | Documented known gap (§4.4); no FK cascade this round |

## 9. Sequencing recommendation

1. **Phase 1** (models + migration + backfill) — additive, runtime-safe, the
   reviewable first chunk. Needs no read/write or codegen decision to land.
2. **Phase 2** (read-helper module + repoint consumers) — flips codegen + APIs to
   read the tables.
3. **Phase 3 → 4 → 5** (write path, CRUD APIs, drop dead JSONB columns) — Tier B
   complete.
4. **Tier A** (A1 → A2 → A3) as a follow-on PR.

---

## Appendix A — Current lifecycle & persistence (the "before" state)

Recorded because there is no characterization oracle; this prose is the only
record of what we migrate *from*. Verified on `feature/backend_APIs` 2026-06-08.

**API order to a fully functional lens:**
1. `POST /auth/register` → `POST /auth/login` (JWT)
2. `POST /lenses` — creates `Lens` row, `status="draft"`
3. `PATCH /lenses/{id}` — sets industry/problems; auto-transitions `draft→clarifying`
4. (optional) `POST .../documents`, `POST .../datasets/hf-import` — feed analysis context
5. (optional, iterative) `POST .../rounds` → `PATCH .../rounds/{id}` → `POST .../rounds/{id}/commit` — raises `lens.confidence`
6. `POST .../analysis/run` (202) → poll `GET .../analysis/status` — the 12 passes
7. `POST .../build-system/start` (202) → poll `GET .../build-system/status` — specs + code
8. (optional) `POST .../intent-routing/infer`, `.../entities/align-classes`, `.../training/retag`, `.../studio-chat`
9. `GET .../export` (zip) or `POST .../publish` (Docker image)

Shortcut: `POST /lenses/demo` runs steps 2+6+7 in one background task; poll `/demo-summary`.

**Three persistence patterns (what normalization touches):**
1. **Analysis output** → single `AnalysisResult` row (one per lens, created up
   front by `_get_or_create_result`). Each pass does a **whole-column JSONB
   overwrite** via `setattr(result, field, data); db.commit()`, committed
   pass-by-pass (durable partial progress). *Tier B normalizes 6 of these columns;
   Phase 3 replaces the overwrite with delete-then-insert.*
2. **Materialized components** → `Tool`/`Skill`/`Agent` rows, **projected from
   `AnalysisResult.agents`/`.skills` JSONB by build-system Phase 1, frozen on
   rebuild** (existing names skipped), then enriched in place with `spec` then
   `generated_code` (commits between chunks). *Tier A moves this projection
   earlier, into the analysis path.*
3. **Lifecycle flags on `Lens`** → `status` (draft→clarifying→analyzing→
   complete/partial) and `build_status` (idle→building→complete/failed). Live
   progress is held in an **in-memory dict** (`_ANALYSIS_PROGRESS`), NOT the DB;
   `/analysis/status` falls back to `lens.status` when it's gone. A startup sweep
   in `main.py` flips runs stuck >15 min to `failed`.

**Out of scope but noted:** the in-memory progress dict is not durable across
restarts. Normalization does not address this; it's a separate gap if analysis
progress ever needs to survive a restart.
