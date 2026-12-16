# Phase 2 — Entities as a Shared Pydantic Module (design)

_Author: design pass, 2026-04-23. Scope: design the entity → runtime-code bridge before implementing._

---

## 1. Goal

Replace the current pattern — every tool/skill/agent file invents its own Pydantic models — with a single shared `domain/entities.py` module (plus `domain/relationships.py`) that downstream code imports. Makes the exported project internally consistent, auditable, and unblocks Phases 3–7.

---

## 2. What we have to work with (real data from this lens)

**Entity payload shape** (`analysis_results.entities.entities[]`):

```json
{
  "name": "ProductRoadmap",
  "type": "Core",
  "attributes": ["roadmapId", "productId", "quarterlyGoals", "marketSegments", ...],
  "description": "Strategic product roadmap containing planned features..."
}
```

**Relationship payload shape** (`analysis_results.entities.relationships[]`):

```json
{
  "from": "Product",
  "to": "ProductRoadmap",
  "relation": "defines",
  "cardinality": "1:1",
  "description": "Each product defines a strategic roadmap..."
}
```

**Observations**:
- Entity names are already mostly PascalCase (good — nearly valid Python identifiers).
- `type` is one of: `Core | Transactional | Reference | Event | Actor | Configuration`.
- **Attributes have no type information** — just strings. This is the single biggest design constraint.
- Cardinality is a closed set: `1:1 | 1:N | N:1 | N:M`.

---

## 3. Non-obvious decisions

### 3.1 Attribute typing (the hard one)

Without types, we can't emit a useful Pydantic model — only a dumb `field: str` for everything.

| Option | How | Pros | Cons |
|---|---|---|---|
| A. Everything `str` | No inference | Trivial to implement | Useless — no validation, no IDE help |
| B. Naming heuristics | `*Id/*_id → UUID`, `*Date/*At → datetime`, `*Count/*Number → int`, `*Rate → float`, else `str` | Zero LLM cost, deterministic | ~60% accurate. Brittle for domain-specific suffixes |
| C. **LLM type-enrichment sub-pass** | Batched Claude calls (like tool enrichment) that return `{name, python_type, nullable, description}` per attribute | High accuracy (~95%), domain-aware | 1 extra analysis step; user-triggered |

**Recommendation: C**. Reuse the chunked-batch pattern already built for tool enrichment (`ENRICH_BATCH_SIZE = 8`). Cache the typed attributes back onto `analysis_results.entities.entities[i].typedAttributes` so the LLM call is one-time per analysis run. If the user wants to ship faster, we can offer B as a fallback inside the same sub-phase.

### 3.2 Relationship representation

| Option | Shape |
|---|---|
| A. Pydantic field on each entity class with forward references | `roadmap.sprints: list[Sprint]` — runtime-usable |
| B. Separate graph module | `RELATIONSHIPS: list[Relationship]` — good for documentation, DAG queries |
| C. **Both** | Pydantic for runtime; graph module for meta-queries |

**Recommendation: C**. The graph module is ~20 lines once A is done; adds a lot of surface (validation, docs, "what depends on X") for almost no cost.

Cardinality mapping:
- `1:1` from A to B → `A.b: Optional[B]`, `B.a: Optional[A]` (back-ref optional; forward direction named from `relation`)
- `1:N` from A to B → `A.bs: list[B]`, `B.a: Optional[A]`
- `N:1` → mirror of 1:N
- `N:M` → both sides get `list`

### 3.3 Placement in the exported zip

| Option | Layout |
|---|---|
| A. `domain/entities.py` (single file) | All entities in one module |
| B. `domain/entities/<name>.py` (per entity) | One file each |
| **C. `domain/__init__.py` + `domain/entities.py` + `domain/relationships.py`** | Single entity file + single relationship file inside a `domain/` package |

**Recommendation: C**. One-file-per-entity adds clutter for 15–30 entity lenses. `domain/` as a package signals "this is the shared type layer" and leaves room for `domain/ontology.py` in Phase 6, `domain/intents.py` in Phase 4, etc.

### 3.4 Migration strategy

Critical question: **Phase 2 is purely additive.** It adds `domain/*.py` files to the zip without touching existing tool/skill/agent generated code. No existing zip becomes invalid.

The migration pain arrives in **Phase 2.5**: making tools/skills/agents *import* from `domain/entities` instead of inventing their own Pydantic models. That's where existing `generated_code` becomes stale.

**Recommendation**: ship Phase 2 as additive now. Defer the "rewire tools/skills/agents to import from domain" to **Phase 2.5**, decided when we get there. At that point:
- Option A: version the export format (`v1` = standalone, `v2` = imports from domain). User opts in per-lens.
- Option B: mark existing `generated_code` stale, require regen.

My lean when we hit that: **A**, because every existing user's fork is unaffected.

### 3.5 Generation trigger

Who generates the entity module, and when?

| Option | Where |
|---|---|
| A. Dedicated endpoint `/entities/generate-types` | User-triggered |
| B. Inside `/build-system` as a new flag `generate_entities: bool` | Opt-in alongside enrich/specs/code |
| **C. Auto in `/build-system` when entities exist and types not yet generated** | Always current; cheap after first run |

**Recommendation: C**. Type-enrichment is a one-time LLM call per analysis; subsequent builds reuse the cached result. Codegen itself is pure Python (no LLM). Make it automatic and idempotent.

---

## 4. What the emitted `domain/entities.py` looks like

```python
"""Auto-generated domain entities from Magnify analysis.
Re-running Generate Agentic System will regenerate this file."""
from __future__ import annotations
from datetime import datetime
from typing import Optional
from uuid import UUID
from pydantic import BaseModel

CORE, TRANSACTIONAL, REFERENCE, EVENT, ACTOR, CONFIGURATION = (
    "Core", "Transactional", "Reference", "Event", "Actor", "Configuration",
)


class ProductRoadmap(BaseModel):
    """Strategic product roadmap containing planned features, market positioning, and release timelines."""
    __entity_type__ = CORE

    roadmap_id: UUID
    product_id: UUID
    quarterly_goals: list[str]
    market_segments: list[str]
    competitive_analysis: Optional[str] = None
    resource_requirements: Optional[str] = None
    risk_assessment: Optional[str] = None

    # Relationships
    product: Optional["Product"] = None  # 1:1 via "defines"


class Sprint(BaseModel):
    """Time-boxed development iteration with specific goals, capacity planning, and deliverables."""
    __entity_type__ = TRANSACTIONAL

    sprint_id: UUID
    sprint_number: int
    start_date: datetime
    end_date: datetime
    capacity: float
    velocity: float
    burndown_rate: float
    retrospective_notes: Optional[str] = None

    project: Optional["Project"] = None  # N:1 via inverse of "organizedInto"


# ... (every other entity)

# Resolve forward refs
for _cls in (ProductRoadmap, Sprint, ...):
    _cls.model_rebuild()
```

And `domain/relationships.py`:

```python
"""Auto-generated domain relationship graph."""
from typing import Literal, NamedTuple

Cardinality = Literal["1:1", "1:N", "N:1", "N:M"]

class Relationship(NamedTuple):
    source: str
    target: str
    relation: str
    cardinality: Cardinality
    description: str

RELATIONSHIPS: list[Relationship] = [
    Relationship("Product", "ProductRoadmap", "defines", "1:1", "Each product defines..."),
    Relationship("Project", "Sprint", "organizedInto", "1:N", "..."),
    # ...
]


def dependents_of(entity_name: str) -> list[str]:
    """Return entity names that reference the given entity (via any relationship)."""
    return [r.source for r in RELATIONSHIPS if r.target == entity_name]
```

---

## 5. Implementation breakdown

| Sub-phase | Deliverable | LLM calls? | Effort |
|---|---|---|---|
| **2A** | Attribute type-enrichment pass (chunked Claude calls, cached to `entities[i].typedAttributes`). New backend function `_batch_enrich_entity_types` mirroring `_batch_enrich_tool_metadata`. | Yes (chunked, ~1 per 8 entities) | ~1.5 d |
| **2B** | Python codegen in `backend/services/entity_codegen.py` — takes typed entities + relationships, emits `entities.py` + `relationships.py` as strings. Pure template rendering. | No | ~1 d |
| **2C** | Wire codegen into `/build-system` (auto-trigger when entities exist and not yet cached); wire into `/export` to bundle under `domain/`. Update README section. | — | ~0.5 d |
| **2D** | Frontend — surface a **🧬 Generate Entity Types** button + status badge on the Results tab or a new Entities studio tab. | — | ~0.5 d |
| Testing, edge cases, iteration | Name collisions, reserved Python keywords, circular refs, empty attributes, missing relationships | — | ~1–1.5 d |

**Total Phase 2 estimate: 4–5 developer-days.**

---

## 6. Edge cases to handle

- **Reserved Python names**: entity called `"Type"`, `"None"`, `"True"` → suffix or escape.
- **Name collisions after sanitization**: `"user-record"` and `"user_record"` both → `UserRecord`. Suffix with `_2`, warn.
- **Empty attributes**: emit `BaseModel` with no fields (valid Pydantic).
- **Circular relationships**: handled by `from __future__ import annotations` + `model_rebuild()` — standard pattern.
- **Relationships referencing unknown entities**: log warning, skip the field, keep the graph entry.
- **Snake-case vs camelCase attribute names**: analysis emits camelCase (`roadmapId`); Python convention is snake_case (`roadmap_id`). Convert during codegen, record the original → snake map so LLMs in downstream phases can reference either.

---

## 7. Open questions for your call

1. **Attribute typing** — go with **C (LLM enrichment)** or start with **B (heuristics)** for a faster v1?
2. **Entity type markers** — do you want `__entity_type__` as a class variable, or a proper Pydantic `Literal` field, or a separate base class hierarchy (`class CoreEntity(BaseModel)`)? I lean class variable — lightest.
3. **Relationship direction** — when the LLM says `"from": "Product", "to": "ProductRoadmap", "1:1"`, does the field `roadmap: ProductRoadmap` live on `Product`, on `ProductRoadmap`, or both? My lean is **both** (forward named by `relation`, reverse named by entity plural — `product.product_roadmap` and `product_roadmap.product`).
4. **Exposing to AI at analysis time** — should the entity module be available to the LLM during Tool/Skill/Agent spec generation (i.e., pass the types catalog as context), or only at runtime? I lean yes, as context, because this is exactly the "re-invention" the audit flagged.
5. **Name conflict with existing column** — `analysis_results.entities` is JSONB. Cached typed-attributes can live on `analysis_results.entities_typed` (new JSONB column, additive migration), or inline in `entities.entities[i].typedAttributes`. Inline is simpler; new column is cleaner for future reset.

---

## 8. Recommended next step

Review this doc, answer the 5 open questions, and I'll produce a **concrete implementation plan** (file-by-file) before writing code.
