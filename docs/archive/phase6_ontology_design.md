# Phase 6 — Ontology as Shared Domain Context (design)

_Author: design pass, 2026-04-25. Scope: emit `domain/ontology.py` so the analysis's Ontology pass becomes runtime code (class hierarchy, properties, axioms, helpers), and inject a "Domain Ontology" snippet into agent SYSTEM_PROMPTs so agents can reason about class membership and domain axioms. Audit severity HIGH (row 3 of §3 in `streamlining_audit.md`)._

---

## 1. Goal

The Ontology analysis pass (`analysis_results.ontology`) produces 8–12 OWL-style classes with parent hierarchy, OWL-style property predicates (`hasFeatureSet`, `hasProductOwner`), and structured axioms covering cardinality, temporal, capacity, authorization, etc. constraints. Today this is **stored, displayed, exported as YAML in the knowledge package, and ignored by every runtime path.**

Phase 6 closes the gap on the same model as Phase 2 (entities) and Phase 4 (router):
- Emit `domain/ontology.py` with the full ontology + helpers.
- Inject a compact "## Domain Ontology" block into agent SYSTEM_PROMPTs at /export so agents see the relevant classes + axioms without rebuilding spec/code.
- Ship a `🧬 Map Entities→Classes` realignment helper (Phase 6.0) following the established 4A / 5.0 pattern, since today there is **zero linkage** between Pydantic entities and ontology classes.

---

## 2. What we have to work with

### 2.1 Class shape (live data — `SoftwareProduct` example)

```json
{
  "class": "SoftwareProduct",
  "parent": "Thing",
  "properties": [
    "hasProductRoadmap", "hasFeatureSet", "hasVersionHistory",
    "hasTargetMarket", "hasProductOwner"
  ],
  "description": "Enterprise software product with strategic roadmap and feature portfolio"
}
```

Notes:
- `properties` are OWL-style predicates (verbs on the class), not just attribute names.
- `parent` is always present (root parent is `"Thing"`).
- Editor default (`frontend/magnify.html:1344`) creates `{class:"NewClass", parent:"Thing", properties:[], description:""}` — same shape.

### 2.2 Axiom shape — heterogeneous

**LLM-produced** (live data):
```json
{
  "type": "cardinality",
  "constraint": "ProductFeature hasProductOwnership exactly 1 SoftwareProduct",
  "description": "Each ProductFeature must belong to exactly one SoftwareProduct"
}
```

Types observed: `cardinality`, `dependency`, `temporal`, `capacity`, `hierarchy`, `authorization`, `quality`, `workflow`.

**User-edited** (`frontend/magnify.html:1347`): plain string, e.g. `"New axiom"` — added when the user clicks ＋ Add Axiom.

**Codegen must normalize both shapes** to a single canonical form.

### 2.3 What we do NOT have

- **No entity ↔ class linkage.** Entities (`{name, type, attributes, ...}`) and ontology classes (`{class, parent, properties, description}`) are independent analysis passes (`backend/models.py:169` vs `:173`). Same vocab-drift pattern as Phases 4A, 5.0.
- **No use in spec/code generation.** `_build_domain_catalog` (`backend/routers/build_system.py:89`) only consumes entities. Ontology is never in any prompt.
- **No export artifact.** `backend/routers/export.py` does not emit anything ontology-related. `entity_codegen.py` references entities only.

---

## 3. Non-obvious decisions

Six decisions. Each has a recommendation; each is open to override.

### 3.1 Module shape

| Option | How |
|---|---|
| **A. Single `domain/ontology.py`** | Embedded `ONTOLOGY: dict` + `OntologyClass` / `Axiom` dataclasses + helpers. Mirrors Phase 4's `routing/intent_router.py` pattern. |
| **B. Split per concern** | `domain/ontology.py` (classes/hierarchy) + `domain/axioms.py` (constraints). |
| **C. Pydantic models per class** | One Pydantic model per ontology class, all importable. Treats classes as types. |

**Recommendation: A.** Consistent with the existing zip layout (`domain/entities.py`, `routing/intent_router.py` — one file per concern, embedded literals). C is tempting but conflates Pydantic entity models (Phase 2 — typed data shape) with ontology classes (conceptual taxonomy). They're not the same thing.

### 3.2 Entity → Class linkage (vocab-drift fix)

Same shape as Phase 4A and Phase 5.0 since the same systemic gap applies (see `project_vocab_drift_pattern.md`).

| Option | How | Pros | Cons |
|---|---|---|---|
| **A. Realignment helper** | New `🧬 Map Entities→Classes` button + endpoint. Single LLM call: "given these entities and ontology classes, return `{entity_name: class_name}`." Cache on `analysis_results.entity_class_map` (new JSONB column + alembic migration). | Proper fix; reusable; explicit. | Adds column + endpoint + frontend button. |
| **B. Codegen fuzzy match** | At /export, fuzzy-match entity names to class names (case-fold, partial substring, etc.). | Zero infra. | Brittle; false positives common (entity `Sprint` vs class `DevelopmentSprint`). |
| **C. Skip linkage** | Emit ontology data as-is. Agents reason without explicit entity→class binding. | Smallest scope. | Loses leverage — without linkage we can't filter ontology to "classes relevant to this agent's entities" in SYSTEM_PROMPT injection. |

**Recommendation: A.** Already the established realignment pattern. Schedule it as Phase 6.0 (ship it first), then 6A/6B leverage the cached mapping. Total ~3 hours mirroring 5.0.

### 3.3 Axiom normalization

| Option | How |
|---|---|
| **A. Normalize all to `{type, constraint, description}`** | At codegen, wrap user-string axioms as `{type: "general", constraint: <string>, description: <string>}`. Drop empty entries. |
| **B. Keep heterogeneous** | Codegen emits whatever is there. Helpers handle both. |

**Recommendation: A.** Single shape simplifies helpers and SYSTEM_PROMPT formatting. The wrap is one-liner.

### 3.4 What goes into agent SYSTEM_PROMPT?

Three knobs: *which classes*, *which axioms*, *how much*.

| Knob | Options | Recommendation |
|---|---|---|
| **Which classes** | (i) all classes, (ii) classes whose properties match this agent's tools/skills, (iii) classes mapped from this agent's entities (via entity_class_map + agent.input_schema) | **(i) all classes for v1.** Token cost ~600-1000 chars. Filtering by entity overlap requires multi-hop joins agent→entity→class — defer to v2. |
| **Which axioms** | (i) all axioms, (ii) only axioms whose constraint/description name a class in scope, (iii) only axioms of certain types | **(ii) all axioms whose `constraint` or `description` mentions any class name** — natural relevance filter, no manual curation. |
| **Format** | (i) markdown like Phase 5, (ii) JSON, (iii) compact list | **(i) markdown** — same shape as Phase 5 few-shot block (`## Domain Ontology` header, `### Class` subheaders, axioms grouped by type). Consistent visual idiom; LLMs handle markdown well. |

For v1, every agent gets the same ontology block — simple, deterministic, easy to verify. Per-agent filtering is a v2 polish.

### 3.5 Validation surface

| Option | How |
|---|---|
| **A. Read-only data** | Helpers like `class_for(name)`, `parents_of(name)`, `descendants_of(name)`, `axioms_of_type(type)`, `find_class(predicate)`. No runtime validation. |
| **B. Active validators** | `validate_class(name, instance) -> list[str]` that checks expected properties exist on the instance. Requires entity↔class binding (Phase 6.0). |
| **C. Codegen-time validators** | Pydantic models for ontology classes with field constraints inferred from axioms. |

**Recommendation: A.** Pure data + accessors. Active validation is overkill for v1 — most axioms are temporal/cardinality rules whose enforcement requires app-level context. C is too speculative. **A** mirrors how Phase 4's `intent_router.py` exposes data + helpers but doesn't try to be a runtime engine.

### 3.6 Empty / partial ontology

| Option | Behavior |
|---|---|
| **A. Skip emission** | Don't write `domain/ontology.py` if there's no ontology data. |
| **B. Emit empty module + warning** | Always emit, with empty `ONTOLOGY` literal. |

**Recommendation: B.** Same pattern as Phase 5's training_examples module — always emit, always importable, empty when nothing's there. Avoids "ImportError when ontology is missing" foot-guns in agent code.

---

## 4. Output structure

```
domain/
  __init__.py             # already emitted
  entities.py             # Phase 2
  relationships.py        # Phase 2
  training_examples.py    # Phase 5
  ontology.py             # NEW — class hierarchy, properties, axioms, helpers
agents/
  *_agent.py              # SYSTEM_PROMPT now ends with "## Few-Shot Examples" + "## Domain Ontology"
```

### 4.1 `domain/ontology.py` public surface

```python
DOMAIN: str                                  # ontology.domain ("Software Product Management")
ONTOLOGY: dict                                # full normalized payload
CLASSES: list[OntologyClass]
AXIOMS: list[Axiom]

@dataclass(frozen=True)
class OntologyClass:
    name: str
    parent: str
    properties: tuple[str, ...]
    description: str

@dataclass(frozen=True)
class Axiom:
    type: str
    constraint: str
    description: str

# Helpers
def class_for(name: str) -> OntologyClass | None: ...
def parents_of(name: str) -> list[str]: ...     # inclusive transitive
def descendants_of(name: str) -> list[str]: ...
def axioms_of_type(type: str) -> list[Axiom]: ...
def axioms_mentioning(class_name: str) -> list[Axiom]: ...
def class_for_entity(entity_name: str) -> OntologyClass | None: ...   # via entity_class_map
```

### 4.2 Agent file shape after Phase 6

```python
SYSTEM_PROMPT = """You are an expert Project Analyzer agent...

[full LLM-generated body]

## Few-Shot Examples (4)        ← Phase 5
...

## Domain Ontology              ← Phase 6 (NEW)
Domain: Software Product Management

### Classes
- **SoftwareProduct** (parent: Thing) — Enterprise software product with strategic roadmap and feature portfolio
  Properties: hasProductRoadmap, hasFeatureSet, hasVersionHistory
- **ProductFeature** (parent: SoftwareCapability) — ...

### Domain Axioms
**cardinality**: Each ProductFeature must belong to exactly one SoftwareProduct
**temporal**: DevelopmentSprint must occur within DevelopmentProject timeline boundaries
"""
```

Section is appended *after* the few-shot block, ordered by codegen phase. Idempotency: regex strips any prior `## Domain Ontology` tail before re-inject (mirrors `_PRIOR_FEWSHOT_RE` pattern).

---

## 5. Files touched

| File | Change |
|---|---|
| `backend/services/ontology_codegen.py` | **NEW.** Generates `domain/ontology.py` source. Backend-callable `compute_ontology_block(...)` returns the markdown for SYSTEM_PROMPT injection. |
| `backend/routers/export.py` | Call `generate_ontology_module(...)`, write `domain/ontology.py`. Extend the agent injection loop with `_inject_ontology(code, block)` (mirrors `_inject_few_shot`). |
| `backend/routers/build_system.py` | New `_align_entities_to_classes(...)` helper + `POST /entities/align-classes` endpoint (Phase 6.0). LLM call returns `{entity_name: class_name | null}`. |
| `backend/models.py` + alembic migration | New `analysis_results.entity_class_map` JSONB column. |
| `backend/schemas.py` | Add `entity_class_map` to `AnalysisResultResponse` + `AnalysisResultUpdate`. |
| `frontend/magnify.html` | New `🧬 Map Entities→Classes` button in Agent Studio (sibling of 🎯 Map Intents and 🔄 Re-tag Training). Modal showing the resulting mapping table. |

---

## 6. Work plan (sub-phases)

- **6.0 — Entity→Class realignment** (~0.5 d). Mirror Phase 5.0. New JSONB column + alembic + endpoint + button + modal. **Pause**: review mapping for the test lens.
- **6A — Ontology codegen module** (~0.5 d). Build `ontology_codegen.py` with `generate_ontology_module()` and `compute_ontology_block()`. Unit-test by exec'ing against the test lens. **Pause**: review the generated `domain/ontology.py` output.
- **6B — Export wiring + SYSTEM_PROMPT injection** (~0.5 d). Wire into `export.py`. Add `_inject_ontology` regex helper. Smoke-test: download zip, grep one agent file for `## Domain Ontology`, confirm it appears AFTER `## Few-Shot Examples`. **Pause**: spot-check the injected block.
- **6C — Polish** (~0.25 d). Idempotency on re-export. Cross-reference fix (`axioms_mentioning` filter quality). Confirm class hierarchy traversal handles missing parents.

**Total: ~1.75 days**, slightly under the audit's 2–3 day estimate. Phases 2/4/5 pre-built most of the codegen scaffolding.

---

## 7. Open questions

1. **6.0 column name**: `entity_class_map` reasonable, or prefer something like `ontology_bindings`?
2. **Per-agent filtering**: confirm v1 ships ALL classes to ALL agents (recommendation), defer per-agent ontology subset to a future polish?
3. **Axiom inclusion in prompts**: include all axioms naming a class in scope (recommendation), or only specific types (`cardinality` and `temporal` are most actionable for agents)?
4. **Frontend modal vs inline**: should the 🧬 mapping result show in a modal (mirrors 🎯 Map Intents) or inline as a small panel? Recommendation: modal (consistency).
5. **Empty/no ontology**: confirm "always emit empty module + warning" (recommendation) over "skip emission entirely"?

---

## 8. Recommended next step

Wait for sign-off on §3 decisions and §7 questions. Then ship **6.0 first** (column + endpoint + button) as a self-contained chunk — it's the only piece touching the DB and the only LLM call. 6A and 6B are pure codegen and follow trivially.
