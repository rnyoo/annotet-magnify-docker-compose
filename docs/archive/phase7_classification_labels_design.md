# Phase 7 — Classification + Labels as Routing/Validation (design)

_Author: design pass, 2026-04-25. Scope: turn the analysis's Classification pass into a runtime classifier (`routing/classifier.py`) parallel to the Phase 4 intent router, and surface Annotation Labels as a runtime data module (`domain/annotation_labels.py`) plus an injected SYSTEM_PROMPT block. Audit severity HIGH (rows 8 + 9 of §3 in `streamlining_audit.md`)._

---

## 1. Goal

Two related-but-distinct analysis passes are stranded in JSONB today:

- **Classification** (`analysis_results.classification_classes`) — 10–15 text classes with per-class `confidenceThreshold`. Per `frontend/magnify.html:2622`: "intents capture what users WANT TO DO, classes capture what a message IS ABOUT." Orthogonal to intents by design.
- **Annotation Labels** (`analysis_results.annotation_labels`) — 12–20 typed labels (`NER` / `Classification` / `Sentiment` / `Custom`) with annotation guidelines.

Phase 7 closes both gaps:

- `routing/classifier.py` — runtime classifier mirroring Phase 4's intent router shape. Classifies messages into the analysis's class taxonomy with per-class confidence thresholds.
- `domain/annotation_labels.py` — passive data module + helpers (`labels_of_type("NER")`, `label_for(name)`).
- A "## Annotation Labels" block injected into agent SYSTEM_PROMPTs so agents doing entity extraction know the label vocabulary.
- `AgentContext` gains `message_class: str | None` + `class_confidence: float` (symmetric to `intent` / `slots` from Phase 4).

---

## 2. What we have to work with (real data)

### 2.1 Classification class shape

```json
{
  "name": "FeatureRequest",
  "category": "Product Management",
  "parent": "",
  "description": "User or stakeholder requests for new product features or enhancements",
  "examples": [
    "We need a dark mode toggle in the mobile app",
    "Can you add SSO integration for enterprise customers?",
    "Our users are asking for bulk export functionality"
  ],
  "priority": "High",
  "confidenceThreshold": 0.88
}
```

Notes:
- **Per-class threshold**: each class carries its own `confidenceThreshold` — use these directly rather than a global tier system. Different from Phase 4 where we hardcoded HIGH/LOW.
- **Hierarchy**: `parent` field exists (mostly empty in practice).
- **Examples**: 3–5 utterances per class — usable as few-shot in the classifier prompt.
- **Priority**: business label (`Critical|High|Medium|Low`) — not used for routing logic; keep as metadata.

### 2.2 Annotation label shape

```json
{
  "name": "PRODUCT_NAME",
  "type": "NER",
  "color": "#FF6B6B",
  "examples": ["MyApp Mobile", "Enterprise Dashboard Pro", "CloudSync Platform"],
  "description": "Software product or application names being managed",
  "annotationGuidelines": "Tag any software product, application, or platform names. Include version numbers if mentioned with the product name."
}
```

Notes:
- **`type` is the load-bearing field** — splits labels into four buckets with different runtime use:
  - `NER` → entity extraction taxonomy (most common)
  - `Classification` → text classification (overlaps conceptually with classes from §2.1)
  - `Sentiment` → sentiment polarity
  - `Custom` → catch-all
- **`name` convention**: UPPER_SNAKE_CASE (e.g. `PRODUCT_NAME`, `FEATURE_TYPE`).
- **`color`**: hex for offline annotation UIs (Label Studio, etc.) — pure metadata at runtime.
- Optional `parentLabel` exists in the schema but is rarely populated.

### 2.3 What we do NOT have

- **No runtime usage anywhere.** `backend/routers/build_system.py` and `backend/routers/export.py` never read `classification_classes` or `annotation_labels`. Same shape as Ontology was pre-Phase-6.
- **No entity↔label linkage.** Labels named `PRODUCT_NAME` are not formally bound to entity `Product`. Vocab-drift candidate (per `project_vocab_drift_pattern.md`) — see §3.5.
- **GLiNER export already exists** (frontend `buildGlinerExport`, `frontend/magnify.html:290–301`) but it's an offline-training artifact (JSONL spans), not runtime code. Phase 7 doesn't touch it.

---

## 3. Non-obvious decisions

Eight decisions; each has a recommendation.

### 3.1 Should the classifier be a runtime LLM call?

| Option | How | Pros | Cons |
|---|---|---|---|
| **A. Runtime LLM classifier** | Mirror intent_router_codegen exactly: `classify(message, llm_client) -> ClassMatch` with per-class threshold check. | Same proven pattern; classifies dynamic content. | +1 LLM call per turn (parallel with intent classify). |
| **B. Pure data module** | Emit `CLASSES` literal + helpers, agents reason from SYSTEM_PROMPT context. | Zero runtime cost. | No structured signal — agents can't reliably "know" the class. |
| **C. Embedding match** | Pre-compute embeddings for examples; runtime cosine-match. | Fast, cheap. | Adds embedding dep; no per-class threshold semantics. |

**Recommendation: A.** Symmetric to Phase 4 intent router. Classes carry per-class thresholds — they're explicitly designed for runtime confidence routing. Reuses the established pattern.

### 3.2 Topology — when does the classifier run vs intent router?

| Option | Flow |
|---|---|
| **A. Parallel via asyncio.gather** | Both run concurrently in `route()`; results combined into a single dispatch decision. |
| **B. Sequential — intent first** | Intent → if confident, dispatch; else use class as fallback signal. |
| **C. Sequential — class first** | Class first; class informs which intent set to consider. |
| **D. Standalone (--classify flag)** | Class only runs when explicitly requested. |

**Recommendation: A (parallel).** Independent calls; on a network they're effectively free in the worst case (max(t1,t2) instead of t1+t2). Result feeds into `AgentContext` so agents can branch on class without affecting intent dispatch. Cost: 2x LLM calls per turn — acceptable for the value of orthogonal signals.

### 3.3 Per-class confidence thresholds

Each class has its own `confidenceThreshold` (real data: 0.88 for FeatureRequest). Use these directly.

**Recommendation:**
- Embed each class's threshold as part of the literal.
- `dispatch()` style API for classifier: returns `class_name | None` based on per-class threshold.
- Module-level `DEFAULT_CONFIDENCE_THRESHOLD = 0.7` for classes missing a threshold.

### 3.4 Class output: where does it land?

| Option | How |
|---|---|
| **A. AgentContext fields** | `ctx.message_class: str | None` + `ctx.class_confidence: float`, mirrors `intent` / `slots`. |
| **B. Separate ClassMatch dataclass on ctx** | `ctx.class_match: ClassMatch | None`. |
| **C. Both: dataclass + flat fields** | Convenience plus structure. |

**Recommendation: A.** Symmetric to Phase 4 (`intent`, `slots` are flat). Agents already know that pattern. Adding more dataclasses balloons AgentContext shape without proportional benefit.

### 3.5 Annotation Labels — separate or together?

| Option | How |
|---|---|
| **A. Single module with both** | `routing/classifier.py` carries CLASSES; `domain/annotation_labels.py` carries LABELS. |
| **B. Type-split** | `routing/classifier.py` (CLASSES) + `routing/text_classifier_labels.py` (Classification labels) + `domain/ner_taxonomy.py` (NER labels) + `domain/sentiment_labels.py`. |
| **C. Classifier only; labels passive** | Emit classifier; emit labels as a single passive module + inject into SYSTEM_PROMPTs. |

**Recommendation: C.** Don't conflate. Classification classes have their own purpose (runtime topic routing); labels are mostly for offline annotation taxonomy + agent guidance. Single `domain/annotation_labels.py` with `LABELS_BY_TYPE: dict[str, list[Label]]` keyed by `NER`/`Classification`/`Sentiment`/`Custom`. Helpers: `labels_of_type(t)`, `label_for(name)`, `ner_labels()` (convenience).

### 3.6 Entity ↔ Label realignment helper?

The same vocab-drift pattern (4A, 5.0, 6.0) applies. Labels are supposed to derive from entities + ontology, but there's zero enforcement.

| Option | How |
|---|---|
| **A. Ship 7.0 helper** | `🔗 Map Labels→Entities` button + endpoint, cached as `entity_label_map`. |
| **B. Skip — fuzzy match at codegen** | Case-fold match `PRODUCT_NAME` ↔ entity `Product`. |
| **C. Skip entirely** | Labels travel as-is. Drift surfaces as warnings only. |

**Recommendation: C.** Labels are primarily an offline annotation artifact (Label Studio, GLiNER training). Runtime use is "show agents what labels exist for entity extraction" — drift is annoying but not load-bearing. Don't add infra unless we hit a real binding bug. Future work: revisit alongside Phase 6.0 entity_class_map to share a single bridge column if patterns emerge.

### 3.7 Inject Annotation Labels into agent SYSTEM_PROMPTs?

| Option | How |
|---|---|
| **A. Yes — for agents that do entity extraction** | Inject `## Annotation Labels` block listing NER labels + guidelines. |
| **B. Yes — for all agents (uniform like ontology)** | Same block on every agent. |
| **C. No — keep labels as data only** | Agents access via `domain.annotation_labels.labels_of_type("NER")` if they want. |

**Recommendation: B.** Match the Phase 6 ontology pattern: same block on every agent. Token cost is small (~500 chars for typical 12-label NER set). Agents that don't do extraction ignore it; agents that do benefit. Per-agent filtering is a future polish if signals warrant.

### 3.8 Empty / partial data

Same pattern as Phase 5/6: always emit modules; empty literals + warnings; classifier returns "no_classes_defined" when CLASSES is empty.

---

## 4. Output structure

```
routing/
  __init__.py             # already emitted
  intent_router.py        # Phase 4
  classifier.py           # NEW — message-topic classifier (parallel to intent router)
domain/
  __init__.py             # already emitted
  entities.py             # Phase 2
  relationships.py        # Phase 2
  training_examples.py    # Phase 5
  ontology.py             # Phase 6
  annotation_labels.py    # NEW — passive data module for label taxonomies
agents/
  *_agent.py              # SYSTEM_PROMPT now ends with Few-Shot + Domain Ontology + Annotation Labels
```

### 4.1 `routing/classifier.py` public surface

```python
DEFAULT_CONFIDENCE_THRESHOLD: float = 0.7
CLASSES: list[dict]                         # full embedded literal
CLASS_BY_NAME: dict[str, dict]              # convenience lookup

@dataclass
class ClassMatch:
    name: str | None
    confidence: float
    category: str | None = None
    rationale: str = ""

async def classify(message: str, llm_client) -> ClassMatch: ...
def confidence_threshold_for(name: str) -> float: ...   # per-class fallback to default
def classes_in_category(category: str) -> list[dict]: ...
```

### 4.2 `domain/annotation_labels.py` public surface

```python
@dataclass(frozen=True)
class Label:
    name: str
    type: str            # NER | Classification | Sentiment | Custom
    description: str
    examples: tuple[str, ...]
    annotation_guidelines: str
    parent_label: str = ""
    color: str = ""

LABELS: list[Label]
LABELS_BY_TYPE: dict[str, list[Label]]

def label_for(name: str) -> Label | None: ...
def labels_of_type(label_type: str) -> list[Label]: ...
def ner_labels() -> list[Label]: ...     # convenience: labels_of_type("NER")
```

### 4.3 Updated `main.py`

```python
from routing.intent_router import route as route_intent
from routing.classifier import classify as classify_message

async def handle(user_message: str, *, full_dag: bool = False):
    if full_dag:
        return await ORCHESTRATOR.run(user_input={"query": user_message})
    intent_match, agents_to_run = await route_intent(user_message, LLM_CLIENT)
    class_match = await classify_message(user_message, LLM_CLIENT)
    return await ORCHESTRATOR.run(
        user_input={"query": user_message},
        agents_subset=agents_to_run or None,
        intent=intent_match.intent,
        slots=intent_match.slots,
        message_class=class_match.name,        # NEW
        class_confidence=class_match.confidence,  # NEW
    )
```

(Future polish: run intent + class in parallel via `asyncio.gather` once stable.)

### 4.4 Updated `Orchestrator.run` signature

```python
async def run(
    self,
    user_input,
    *,
    agents_subset=None,
    intent=None,
    slots=None,
    message_class=None,         # NEW
    class_confidence=0.0,       # NEW
) -> OrchestratorResult: ...
```

`AgentContext` gains `message_class: str | None` and `class_confidence: float` symmetric to intent/slots.

---

## 5. Files touched

| File | Change |
|---|---|
| `backend/services/classifier_codegen.py` | **NEW.** Generates `routing/classifier.py`. Mirrors `intent_router_codegen.py` with per-class threshold logic. |
| `backend/services/label_codegen.py` | **NEW.** Generates `domain/annotation_labels.py` + backend `compute_labels_block()` for SYSTEM_PROMPT injection. |
| `backend/services/orchestrator_codegen.py` | Extend `Orchestrator.run` + `AgentContext` with `message_class` / `class_confidence`. Backwards-compatible. |
| `backend/routers/export.py` | Call both new codegens; emit `routing/classifier.py` + `domain/annotation_labels.py`. Add `_PRIOR_LABELS_RE` and pass to `_inject_blocks` after the ontology block. Update `_main_code()` to call `classify_message()`. |

---

## 6. Work plan (sub-phases)

- **7A — Classifier codegen** (~0.5 d). `classifier_codegen.py` mirroring `intent_router_codegen.py`. Unit-test by exec'ing the generated module. **Pause**: review embedded CLASSES + thresholds.
- **7B — Annotation labels codegen** (~0.5 d). `label_codegen.py` + backend `compute_labels_block()`. **Pause**: review the labels block for one agent to confirm it reads naturally.
- **7C — Orchestrator extension + main.py update** (~0.5 d). Extend `AgentContext` + `Orchestrator.run`. Update generated `_main_code()` template. Compile tests.
- **7D — Export wiring + injection** (~0.5 d). Wire both new codegens into `export.py`. Add labels block to `_inject_blocks` chain (after ontology). End-to-end zip test: download, inspect one agent file for all three blocks (Few-Shot + Domain Ontology + Annotation Labels) in correct order.

**Total: ~2 days.** Below the audit's 3–4 day estimate because Phases 4–6 built most of the scaffolding (regex injection, codegen patterns, AgentContext extension shape).

---

## 7. Open questions

1. **Per-class vs global threshold**: confirm the recommendation — embed each class's `confidenceThreshold` and use it directly, with `DEFAULT_CONFIDENCE_THRESHOLD = 0.7` for missing values?
2. **Topology**: parallel `asyncio.gather` (recommended) or sequential intent-first?
3. **Realignment helper for labels↔entities**: skip for v1 (recommended), or ship 7.0 helper alongside?
4. **Labels SYSTEM_PROMPT injection**: all agents get the same block (recommended, mirrors ontology), or only agents whose role suggests entity extraction?
5. **Classifier on every turn**: always run when CLASSES is non-empty (recommended), or behind a `--classify` flag?

---

## 8. Recommended next step

Wait for sign-off on §3 decisions and §7 questions. Then ship in order: 7A (classifier) → 7B (labels) → 7C (orchestrator+main) → 7D (export wiring). 7A and 7B are independent and could parallelize, but ordering keeps each sub-phase reviewable.
