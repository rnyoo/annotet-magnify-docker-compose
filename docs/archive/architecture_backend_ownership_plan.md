# Magnify — Backend Ownership Architecture & Migration Plan

**Document version:** 1.0
**Status:** Authoritative baseline — supersedes all prior architecture docs
**Audience:** All engineers working on Magnify

---

## Section 1 — Current Architecture

### How the system currently works

Magnify is a single-page application served from `frontend/magnify.html`. The FastAPI backend provides auth, persistence, a Claude proxy, and a handful of analysis-adjacent endpoints. The actual AI work — every prompt, every model call, every result — is driven by the browser.

### Request flow (current)

```
User fills form → React state (local) → callClaude() in browser
    → POST /api/claude (proxy)
        → Anthropic API
        → raw LLM text returned to browser
    → xJ() JSON parse in browser
    → fallback data generated in browser if parse fails
    → apiFetch PATCH /api/v1/lenses/{id}/results (persist raw blobs)
    → UI reads from local React state, not from backend
```

The backend's `/api/v1/lenses/{id}/results` endpoint is a dumb blob store. It accepts whatever the frontend computed and stores it unchanged. The backend never verifies, validates, or re-computes anything.

### Analysis flow (current)

`genAnalysis()` in `magnify.html` (line ~4552) is the authoritative analysis engine:

1. Builds context string from local state (`ctxSummary()` + clarification rounds)
2. Runs 11 sequential LLM passes, each calling `callClaude()` directly
3. Extracts vocabulary (entity names, intent names) from prior pass results to seed the next pass
4. On each pass completion, PATCHes a single result field to the backend
5. Assembles the final `results` object entirely in React state
6. Computes `finalConf` (confidence) from `scParsed.overallScore` — in the browser
7. PATCHes the assembled results to backend
8. Calls `/build-system` to extract Tool/Skill/Agent rows

`regenerateOnePass()` follows the same pattern for individual pass re-runs: builds the prompt locally, calls Claude, parses the result, updates local state, patches the backend.

`genChecklist()` builds and sends its own prompt in the browser.

`scoreRound()` computes `localConf()` in the browser, combining it with a partial server confidence score via `Math.max()`.

`genNextRound()` generates clarification questions via a frontend prompt, computes the new confidence score locally, then persists the round.

### Prompt flow (current)

Prompts live in two places simultaneously:

- **`frontend/magnify.html`** — all 12 pass prompts embedded in JS functions (`runEntitiesPass`, `runIntentsPass`, etc.) plus the clarification question prompt, checklist prompt, and scorecard prompt
- **`backend/services/demo_lens_factory.py`** — `PASS_PROMPTS` dict that is a near-duplicate of the frontend versions (with known drift in Skills and Agents prompts)

There is no single source of truth for prompt content.

### LLM invocation flow (current)

```
Browser → callClaude(system, user, key)
    → POST /api/claude
        → httpx → Anthropic API
        → raw response JSON returned to browser
    → browser parses content[].text
```

The `/api/claude` endpoint is a pure transparent proxy. It adds no business logic and applies no validation. The model name `claude-sonnet-4-20250514` is hardcoded as `const MODEL` at line 1 of the frontend script.

### Data ownership flow (current)

| Metric                     | Authoritative source                                                                                                 |
| -------------------------- | -------------------------------------------------------------------------------------------------------------------- |
| Confidence score           | `localConf()` in browser (clarification heuristic) OR `scParsed.overallScore` from scorecard LLM call in browser |
| Entity/intent/agent counts | Frontend parsing of LLM responses                                                                                    |
| Fallback entities          | `buildFallback()` in browser (synthetic placeholder data)                                                          |
| Fallback scorecard         | 400-line inline fallback object in `genAnalysis()`                                                                 |
| Fallback org alignment     | 200-line inline fallback object in `genAnalysis()`                                                                 |
| Runtime readiness score    | `GET /runtime-readiness` (backend) — only metric currently backend-owned                                          |
| Pass results               | PATCHed from frontend blobs; backend stores without validation                                                       |
| Build system extraction    | Backend-owned (correctly)                                                                                            |

### Why this architecture is problematic

1. **No React portability.** Any React replacement must re-implement all 12 prompts, all fallback logic, the confidence algorithm, and the JSON parsing — or the migration cannot happen.
2. **No multi-client support.** A mobile app, CLI, or API client cannot run the analysis because the analysis engine only exists in a browser.
3. **No single source of truth.** The demo lens factory in the backend has drifted from the frontend prompts. Two code paths produce different results from the same input.
4. **Fake data in production.** `buildFallback()` generates synthetic entities, agents, and scorecards that get persisted to the database as real analysis results.
5. **No observability.** When an analysis fails, there is no server-side trace of which pass failed, what prompt was sent, or what the raw LLM response was.
6. **Model coupling.** The frontend hardcodes `claude-sonnet-4-20250514`. Switching providers requires a frontend deployment.
7. **Confidence drift.** The same lens shows different confidence scores depending on whether the user is in the clarification phase or post-analysis.

---

## Section 2 — Target Architecture

### Expected flow

```
User action
  → Frontend (captures input, shows loading/error state)
    → POST /api/v1/lenses/{id}/analysis/run
      → AnalysisOrchestrator
        → PassRegistry (ordered pass definitions + dependencies)
          → PromptRegistry (renders prompts per pass)
            → LLMClient (provider/model resolved by tier)
              → LLM response
            → SchemaValidator (validates response shape)
            → ResultAssembler (extracts vocab, wires dependencies)
        → PersistenceLayer (writes each pass result atomically)
        → ConfidenceService (computes score from completed passes)
      → AnalysisRunResponse DTO
    → Frontend polls GET /api/v1/lenses/{id}/analysis/status
    → Frontend renders what the backend returned. Nothing else.
```

The frontend never knows: prompt content, model names, provider names, analysis pass order, vocabulary forwarding rules, JSON schema shapes, parsing rules, confidence formula, or fallback logic.

### Responsibilities

**Frontend — thin presentation layer**

- Render UI components from server-supplied data
- Capture form input and user actions
- Call backend APIs with user-supplied parameters only
- Display loading states, error messages, success responses
- Store only ephemeral UI state (active tab, modal open, selected item)

**API Layer (`backend/routers/`)**

- Authenticate and authorize every request
- Validate request bodies via Pydantic schemas
- Delegate all business logic to the service layer
- Map service responses to typed response DTOs
- Return structured error responses — never raw exceptions

**Service Layer (`backend/services/`)**

- Implement all business logic
- Orchestrate cross-service operations
- Own no HTTP/request knowledge
- Testable in isolation without a running server

**AI Orchestration Layer (`backend/services/analysis/`)**

- `AnalysisOrchestrator` — sequences passes, manages vocabulary forwarding, handles retries and partial failure
- `PassRegistry` — the ordered, declarative list of analysis passes with dependencies
- Writes each completed pass result atomically before proceeding to the next
- Emits structured progress events (for polling endpoint)

**Prompt Registry (`backend/services/prompts/`)**

- One file per pass: `entities.py`, `intents.py`, `skills.py`, etc.
- Each file exposes `build(context: AnalysisContext) -> PromptPair`
- `PromptPair = (system: str, user: str)`
- No prompt text lives anywhere else in the codebase

**Validation Layer (`backend/services/validation/`)**

- Pydantic schema for every pass output shape
- `validate_pass_result(pass_name, raw_json) -> ValidatedResult`
- Returns `PartialResult` when the LLM output is structurally incomplete — not a fatal error
- Never generates synthetic data

**Persistence Layer**

- `AnalysisResultRepository` wraps the ORM
- Atomic write per pass (no all-or-nothing transaction for the full analysis)
- Read methods return typed DTOs, not raw ORM rows

---

## Section 3 — Backend Ownership Rules

These are permanent architectural policy. Any code review that finds a violation should block the PR.

**Rule 1 — Frontend never calls external APIs**
No `fetch()` in the frontend may target any URL outside the Magnify backend. HuggingFace, Anthropic, OpenAI, and all third-party APIs must be called by the backend and proxied through typed endpoints.

**Rule 2 — Frontend never selects AI models**
No model name or model identifier appears in frontend code. The frontend passes a `tier` hint at most (`"fast"` / `"standard"`). The backend resolves the actual model via `LLMClient.get_client(tier)`.

**Rule 3 — Frontend never contains prompts**
No system prompt, user prompt, few-shot example, instruction block, or chain-of-thought template appears in frontend code. Every prompt is owned by `backend/services/prompts/`.

**Rule 4 — Frontend never performs analysis calculations**
No analysis pass runs in the browser. No vocabulary extraction, no dependency forwarding, no JSON schema enforcement happens client-side.

**Rule 5 — Frontend never generates fallback business data**
`buildFallback()` must be deleted. The backend returns a structured error or partial result. The frontend renders the error state. No synthetic entities, agents, scorecards, or org-alignment content is generated in the browser.

**Rule 6 — Backend owns all authoritative state**
Every piece of data the frontend displays must have been written by the backend first. Frontend state is a cache of the last backend response. On reload, the frontend re-fetches; it does not reconstruct.

**Rule 7 — Every displayed metric originates from the backend**
Confidence, readiness score, entity counts, agent counts, scorecard scores, and all summary text are computed by the backend and returned in API responses. The frontend formats and renders; it does not calculate.

**Rule 8 — Confidence has one definition**
`localConf()` must be deleted. `ConfidenceService` in the backend is the only confidence computation. The clarification-phase heuristic and the post-analysis scorecard value are unified into a single progressive score computed server-side.

**Rule 9 — Pass prompts have one location**
`PASS_PROMPTS` in `demo_lens_factory.py` and all prompt strings in `magnify.html` are consolidated into `backend/services/prompts/`. The demo lens factory and the live analysis path use the same prompt builder functions.

**Rule 10 — Analysis sequencing lives in the backend**
The order of passes, which passes depend on which others, and the vocabulary forwarding rules are encoded in `PassRegistry`. No frontend code knows or cares how many passes exist or what order they run.

**Rule 11 — JSON schemas are backend-owned**
Every expected LLM response schema is defined in `backend/services/validation/`. The frontend never enforces a schema on LLM output.

**Rule 12 — Error handling is structured**
When a pass fails or returns malformed output, the backend returns a typed error or partial result. No pass silently degrades to synthetic fallback data.

**Rule 13 — The `/api/claude` proxy is deprecated**
Once analysis migrates to the backend, the transparent Claude proxy becomes unnecessary. It must be replaced with typed endpoints that expose only the operations Magnify needs.

---

## Section 4 — API Inventory

### Current frontend operations → target endpoints

| Frontend function              | Current behaviour                              | Target endpoint                                           | Target service                  |
| ------------------------------ | ---------------------------------------------- | --------------------------------------------------------- | ------------------------------- |
|                                |                                                |                                                           |                                 |
|                                |                                                |                                                           |                                 |
| `genAnalysis()`              | 11 sequential Claude calls in browser          | `POST /api/v1/lenses/{id}/analysis/run`                 | `AnalysisOrchestrator`        |
| `regenerateOnePass(passKey)` | Single Claude call in browser                  | `POST /api/v1/lenses/{id}/analysis/passes/{name}/rerun` | `PassExecutionService`        |
| `scoreRound()`               | Calls Claude +`localConf()` in browser       | `POST /api/v1/lenses/{id}/analysis/score-round`         | `ClarificationScoringService` |
| `genNextRound()`             | Builds prompt + calls Claude in browser        | `POST /api/v1/lenses/{id}/rounds/generate`              | `ClarificationService`        |
| `genChecklist()`             | Builds prompt + calls Claude in browser        | `POST /api/v1/lenses/{id}/analysis/checklist`           | `ChecklistService`            |
| `buildFallback()`            | Generates synthetic data in browser            | **Deleted — no replacement**                       | N/A                             |
| `localConf()`                | Computes confidence heuristic in browser       | Field on round + lens responses                           | `ConfidenceService`           |
| `fetchHFDataset()`           | Calls HuggingFace API from browser             | `POST /api/v1/lenses/{id}/datasets/hf-import`           | `HuggingFaceDatasetService`   |
| `callClaude()`               | Posts to `/api/claude` transparent proxy     | Consumed internally by backend services                   | Removed from frontend           |
| `persistPass(patch)`         | Frontend PATCHes individual pass blobs         | Written by backend as each pass completes                 | `AnalysisResultRepository`    |
| Confidence display             | Read from local React state `s.confidence`   | `confidence` field on `GET /api/v1/lenses/{id}`       | `ConfidenceService`           |
| Entity/intent/agent counts     | Parsed from local results state                | `AnalysisResultSummary` fields in response              | `ResultAssembler`             |
| Summary banner text            | `buildSystemSummary()` in browser            | `summary` field on `BuildSystemResponse`              | `BuildSystemService`          |
| Runtime readiness              | `GET /runtime-readiness` (already backend)   | No change                                                 | `RuntimeReadinessService`     |
| Outcomes preview               | `POST /outcomes-preview` (already backend)   | No change                                                 | —                              |
| Problem scrutiny               | `POST /scrutinize-problem` (already backend) | No change                                                 | —                              |
| Build system                   | `POST /build-system` (already backend)       | No change                                                 | `BuildSystemService`          |
| Export                         | `GET /export` (already backend)              | No change                                                 | `ExportService`               |
| Studio chat                    | `POST /studio-chat` (already backend)        | No change                                                 | `StudioChatService`           |

### New endpoints required

| Endpoint                                             | Method | Purpose                                                                   |
| ---------------------------------------------------- | ------ | ------------------------------------------------------------------------- |
| `/api/v1/lenses/{id}/analysis/run`                 | POST   | Trigger full analysis (async background task, returns job id immediately) |
| `/api/v1/lenses/{id}/analysis/status`              | GET    | Poll analysis job — returns per-pass progress and current status         |
| `/api/v1/lenses/{id}/analysis/passes/{name}/rerun` | POST   | Re-run a single named pass                                                |
| `/api/v1/lenses/{id}/analysis/checklist`           | POST   | Generate data preparation checklist                                       |
| `/api/v1/lenses/{id}/analysis/score-round`         | POST   | Score a clarification round, return updated confidence                    |
| `/api/v1/lenses/{id}/rounds/generate`              | POST   | Generate next clarification round questions                               |
| `/api/v1/lenses/{id}/datasets/hf-import`           | POST   | Import a HuggingFace dataset server-side                                  |

---

## Section 5 — Analysis Engine Consolidation

### Target folder structure

```
backend/
  services/
    analysis/
      __init__.py
      orchestrator.py        # AnalysisOrchestrator — sequences passes
      pass_registry.py       # PassRegistry — ordered pass definitions + dependencies
      result_assembler.py    # ResultAssembler — assembles AnalysisResult from pass outputs
      confidence.py          # ConfidenceService — single confidence computation
      context.py             # AnalysisContext — typed input bag for a run
      pass_result.py         # PassResult, PartialPassResult, PassError dataclasses
    prompts/
      __init__.py
      base.py                # PromptPair, build_context_block()
      entities.py
      intents.py
      ontology.py
      training_data.py
      data_sources.py
      skills.py
      agents.py
      agent_dag.py
      classification_classes.py
      annotation_labels.py
      org_alignment.py
      quality_scorecard.py
      clarification.py       # build(ctx, round_number) -> PromptPair
      checklist.py
    validation/
      __init__.py
      schemas.py             # Pydantic models for every pass output shape
      validator.py           # validate_pass_result(pass_name, raw) -> ValidatedResult
```

### Key class designs

```python
# analysis/context.py
@dataclass
class AnalysisContext:
    lens: Lens
    clarification_rounds: list[ClarificationRound]
    documents: list[LensDocument]
    hf_datasets: list[LensHFDataset]
    # Populated incrementally as passes complete:
    entity_names: list[str] = field(default_factory=list)
    entity_types: list[str] = field(default_factory=list)
    intent_names: list[str] = field(default_factory=list)
    data_source_catalog: list[str] = field(default_factory=list)
    skill_catalog: list[str] = field(default_factory=list)


# analysis/pass_registry.py
@dataclass
class PassDefinition:
    name: str                 # e.g. "entities"
    display_label: str        # e.g. "Entities & Relations"
    order: int
    depends_on: list[str]     # pass names that must complete first
    prompt_builder: Callable[[AnalysisContext], PromptPair]
    result_field: str         # AnalysisResult column to write
    max_tokens: int = 4000
    tier: ModelTier = "mid"
    optional: bool = False

PASS_REGISTRY: list[PassDefinition] = [
    PassDefinition(name="entities",               order=1,  depends_on=[],                                    ...),
    PassDefinition(name="intents",                order=2,  depends_on=[],                                    ...),
    PassDefinition(name="ontology",               order=3,  depends_on=["entities"],                          ...),
    PassDefinition(name="training_data",          order=4,  depends_on=["intents", "entities"],               ...),
    PassDefinition(name="data_sources",           order=5,  depends_on=["entities", "intents"],               ...),
    PassDefinition(name="skills",                 order=6,  depends_on=["data_sources"],                      ...),
    PassDefinition(name="agents",                 order=7,  depends_on=["skills", "data_sources"],            ...),
    PassDefinition(name="agent_dag",              order=8,  depends_on=["agents"],                            ...),
    PassDefinition(name="classification_classes", order=9,  depends_on=[],                                    ...),
    PassDefinition(name="annotation_labels",      order=10, depends_on=["entities"],                          ...),
    PassDefinition(name="org_alignment",          order=11, depends_on=[],                                    ...),
    PassDefinition(name="quality_scorecard",      order=12, depends_on=["entities","intents","agents",
                                                                         "classification_classes",
                                                                         "annotation_labels","ontology",
                                                                         "training_data"],                     ...),
]


# analysis/orchestrator.py
class AnalysisOrchestrator:
    async def run(
        self,
        lens_id: UUID,
        api_key: str,
        db: Session,
        on_progress: Callable[[str, int, int], None] | None = None,
    ) -> AnalysisResult:
        ctx = self._build_context(lens_id, db)
        result = self._get_or_create_result(lens_id, db)

        for pass_def in PASS_REGISTRY.ordered():
            if not self._deps_met(pass_def, result):
                continue
            try:
                raw = await self._execute_pass(pass_def, ctx, api_key)
                validated = self.validator.validate(pass_def.name, raw)
                self._update_context(ctx, pass_def.name, validated)
                self.repo.write_pass(result, pass_def.result_field, validated.data)
                if on_progress:
                    on_progress(pass_def.display_label, pass_def.order, len(PASS_REGISTRY))
            except PassError as e:
                self.repo.write_pass_error(result, pass_def.name, str(e))
                if not pass_def.optional:
                    raise AnalysisError(f"Pass '{pass_def.name}' failed: {e}") from e

        result.confidence = ConfidenceService.compute_post_analysis(result)
        self.repo.save(result, db)
        return result
```

### Eliminating the duplicate in demo_lens_factory.py

`demo_lens_factory.py` currently has its own `PASS_PROMPTS` dict and `run_all_passes()` function that duplicates the frontend logic. After this consolidation:

- `PASS_PROMPTS` is deleted
- `run_all_passes()` is replaced with a call to `AnalysisOrchestrator.run()`
- `demo_lens_factory.py` becomes a thin domain-template registry only (the `DEMO_DOMAINS` dict stays)
- The demo lens route calls the orchestrator with `domain` context injected into `AnalysisContext`

One code path. One source of truth for every prompt.

---

## Section 6 — React Migration Readiness

### Design principle

The React frontend must be implementable by an engineer who has never seen `magnify.html`. Every screen's data comes from an API response. No AI logic, no prompt knowledge, no JSON schema enforcement exists in any React component or hook.

### Page → API mapping

| Screen                  | Primary APIs                                                                                                                               |
| ----------------------- | ------------------------------------------------------------------------------------------------------------------------------------------ |
| Problem setup wizard    | `POST /api/v1/lenses/`, `PATCH /api/v1/lenses/{id}`                                                                                    |
| Problem scrutiny        | `POST /api/v1/lenses/{id}/scrutinize-problem`                                                                                            |
| Outcomes preview        | `POST /api/v1/lenses/{id}/outcomes-preview`                                                                                              |
| Clarification rounds    | `POST /api/v1/lenses/{id}/rounds/generate`, `PATCH /api/v1/lenses/{id}/rounds/{id}`, `POST /api/v1/lenses/{id}/analysis/score-round` |
| Analysis run + progress | `POST /api/v1/lenses/{id}/analysis/run`, polling `GET /api/v1/lenses/{id}/analysis/status`                                             |
| All results tabs        | `GET /api/v1/lenses/{id}/results`                                                                                                        |
| Pass re-generation      | `POST /api/v1/lenses/{id}/analysis/passes/{name}/rerun`                                                                                  |
| Tool Studio             | `GET/POST/PATCH /api/v1/lenses/{id}/tools/`                                                                                              |
| Skill Studio            | `GET/POST/PATCH /api/v1/lenses/{id}/skills/`                                                                                             |
| Agent Studio            | `GET/POST/PATCH /api/v1/lenses/{id}/agents/`                                                                                             |
| Agent DAG               | `GET /api/v1/lenses/{id}/results` (`agent_dag` field)                                                                                  |
| Build system            | `POST /api/v1/lenses/{id}/build-system`, `GET .../build-system/status`                                                                 |
| Export / download       | `GET /api/v1/lenses/{id}/export`                                                                                                         |
| Data Sources config     | `GET/PATCH /api/v1/lenses/{id}/analysis/data-sources-config`                                                                             |
| Quality Scorecard       | `GET /api/v1/lenses/{id}/results` (`quality_scorecard` field)                                                                          |
| Checklist               | `POST /api/v1/lenses/{id}/analysis/checklist`                                                                                            |
| Chat harness            | `POST /api/v1/lenses/{id}/studio-chat`                                                                                                   |

### React hooks pattern (no AI logic)

```typescript
// hooks/useAnalysis.ts
function useAnalysis(lensId: string) {
  const startAnalysis = async () => {
    await api.post(`/lenses/${lensId}/analysis/run`);
    // poll until complete — no knowledge of what runs inside
  };
  const rerunPass = (passName: string) =>
    api.post(`/lenses/${lensId}/analysis/passes/${passName}/rerun`);
  return { startAnalysis, rerunPass };
  // No prompts. No model names. No JSON schema knowledge.
}

// hooks/useLens.ts — data fetching only
function useLens(lensId: string) {
  const lens    = useQuery(['lens', lensId],    () => api.get(`/lenses/${lensId}`));
  const results = useQuery(['results', lensId], () => api.get(`/lenses/${lensId}/results`));
  return { lens, results };
}
```

### State management

- Server state (lens data, results, tool/skill/agent lists): React Query or SWR
- UI state (active tab, modal open, selected item): local component state
- No business logic state: analysis orchestration lives entirely in the backend
- No computed state derived from LLM responses: all values come from API responses

### API client layer

```typescript
// api/analysisApi.ts
export const analysisApi = {
  run:       (lensId: string)                   => post(`/lenses/${lensId}/analysis/run`),
  status:    (lensId: string)                   => get(`/lenses/${lensId}/analysis/status`),
  rerunPass: (lensId: string, name: string)     => post(`/lenses/${lensId}/analysis/passes/${name}/rerun`),
  results:   (lensId: string)                   => get(`/lenses/${lensId}/results`),
  checklist: (lensId: string)                   => post(`/lenses/${lensId}/analysis/checklist`),
  scoreRound:(lensId: string, roundId: string)  => post(`/lenses/${lensId}/analysis/score-round`),
  // No callClaude(). No model selection. No prompt construction.
};
```

A React migration can proceed by replacing `magnify.html` with a React app that imports only this API client. The backend requires zero changes for the migration to complete.

---

## Section 7 — Single Source of Truth Strategy

| Metric                  | Current source                                         | Target source                                            | Migration strategy                                                         |
| ----------------------- | ------------------------------------------------------ | -------------------------------------------------------- | -------------------------------------------------------------------------- |
| Confidence score        | `localConf()` browser heuristic + scorecard override | `ConfidenceService` — single progressive server score | Delete `localConf()`, add `confidence` to all lens and round responses |
| Entity count            | `(eParsed.entities                                     |                                                          | []).length` in browser                                                     |
| Relationship count      | Parsed from local state                                | `AnalysisResultSummary.relationship_count`             | Add to `AnalysisResultResponse`                                          |
| Intent count            | Parsed from local state                                | `AnalysisResultSummary.intent_count`                   | Add to `AnalysisResultResponse`                                          |
| Agent count             | From DB via `/runtime-readiness` (partial)           | `AnalysisResultSummary.agent_count`                    | Already partially in `/demo-summary`; unify                              |
| Scorecard overall score | `scParsed.overallScore` parsed in browser            | `quality_scorecard.overallScore` from backend result   | Lens `confidence` set server-side when analysis completes                |
| Build system summary    | `buildSystemSummary()` in browser                    | `BuildSystemResponse.summary: str`                     | Add field to `BuildSystemResponse`                                       |
| Pass result fallback    | Inline fallback objects in `genAnalysis()`           | `PartialPassResult` — what the LLM actually returned  | Delete all fallback objects                                                |
| Classification fallback | `buildFallback(eI).classesDetail`                    | `PassStatus(status="failed")` error state              | Delete fallback, surface pass error                                        |
| Labels fallback         | `buildFallback(eI).labelsDetail`                     | `PassStatus(status="failed")` error state              | Delete fallback, surface pass error                                        |
| Org alignment fallback  | 200-line inline fallback in `genAnalysis()`          | `PassStatus(status="failed")` error state              | Delete fallback, surface pass error                                        |
| Scorecard fallback      | 400-line inline fallback in `genAnalysis()`          | `PassStatus(status="failed")` error state              | Delete fallback, surface pass error                                        |

### Confidence score unification

The current system has two confidence values that compete:

1. `localConf()` — a clarification-phase browser heuristic (range ~18–95) based on how many questions were answered
2. `scParsed.overallScore` — the quality scorecard LLM score (range 0–100) applied as a post-analysis override via `Math.max()`

The target `ConfidenceService` replaces both with a single progressive value:

```python
class ConfidenceService:
    @staticmethod
    def compute_clarification(rounds: list[ClarificationRound]) -> int:
        """Server-side replacement for localConf(). Returns 0-100.
        Identical formula — now testable and version-controlled."""
        answered = total = free_bonus = 0
        for r in rounds:
            for q in (r.questions or []):
                total += 1
                if (r.answers or {}).get(q.get("id")) or (r.extras or {}).get(q.get("id"), "").strip():
                    answered += 1
            if len((r.free_text or "").strip()) > 20:
                free_bonus += 6
        base = round((answered / total) * 55) if total > 0 else 8
        computed = max(18, base + min(len(rounds) * 10, 30) + free_bonus)
        return min(95, computed)

    @staticmethod
    def compute_post_analysis(result: AnalysisResult) -> int:
        """Uses quality_scorecard.overallScore when available."""
        if result.quality_scorecard:
            try:
                return int(result.quality_scorecard.get("overallScore", 0))
            except (TypeError, ValueError):
                pass
        if result.lens and result.lens.clarification_rounds:
            return ConfidenceService.compute_clarification(result.lens.clarification_rounds)
        return 0
```

Every endpoint that returns lens data or round data includes the current `confidence` value from this service. The frontend reads it; it never computes it.

---

## Section 8 — Error Handling Architecture

### Principle

No synthetic fallback data. When the LLM returns malformed output, the backend records what it received and returns a structured partial-success response. The frontend renders the error state. No fake entities, fake agents, or fake scorecards are substituted at any layer.

### Response schemas

```python
# Shared status type for each pass
class PassStatus(BaseModel):
    name: str
    status: Literal["complete", "partial", "failed", "skipped"]
    error: str | None = None          # message when status=failed
    completeness: float | None = None # 0.0-1.0 for partial results

# Analysis run response — shape is the same, status field varies
class AnalysisRunResponse(BaseModel):
    lens_id: UUID
    status: Literal["complete", "partial", "failed"]
    confidence: int                        # 0-100, server-computed
    pass_results: dict[str, PassStatus]    # keyed by pass name
    failed_passes: list[str] = []          # empty on complete
    error: AnalysisError | None = None     # set on status=failed
    elapsed_ms: int

class AnalysisError(BaseModel):
    type: str      # "llm_error" | "parse_error" | "validation_error" | "timeout"
    message: str
    pass_name: str | None = None

# Analysis job status (polling endpoint)
class AnalysisStatusResponse(BaseModel):
    lens_id: UUID
    status: Literal["running", "complete", "partial", "failed"]
    current_pass: str | None = None   # pass currently executing
    passes_done: int
    passes_total: int
    pass_results: dict[str, PassStatus]
```

### Frontend rendering contract

When `status == "partial"`:

- Show a warning banner listing which passes are incomplete
- Render data from passes that succeeded
- Offer "Re-run failed passes" — calls `POST /analysis/passes/{name}/rerun` per failed pass

When `status == "failed"`:

- Show a full error state with the `error.message`
- Offer "Retry analysis" — calls `POST /analysis/run`
- Do not render any results — do not substitute synthetic data

The frontend decision tree is exactly two branches: render the data, or render the error. There is no third branch that substitutes generated content.

---

## Section 9 — Migration Plan

### Phase 1 — Backend API ownership

**Objective:** Move all external API calls and computed metrics from frontend to backend. Analysis still runs client-side during this phase.

**Files affected:**

- `backend/services/analysis/confidence.py` — NEW: `ConfidenceService`
- `backend/routers/rounds.py` — add `confidence` field to all responses; compute via `ConfidenceService`
- `backend/routers/lenses.py` — confirm confidence on `LensSummary` is server-computed
- `backend/routers/analysis.py` — add `POST /{id}/analysis/score-round`
- `frontend/magnify.html` — remove `localConf()`, remove direct `fetchHFDataset()` browser calls, read confidence from API responses

**Dependencies:** None — can run in parallel with existing analysis flow

**Risks:**

- Confidence value changes slightly as the formula moves to the server; validate against existing test lenses before cutting over
- HuggingFace import becomes a server-side network call; the backend container needs outbound internet access (already required for Anthropic)

**Acceptance criteria:**

- [ ] `localConf()` deleted from frontend
- [ ] `fetchHFDataset()` no longer calls `datasets-server.huggingface.co` from the browser
- [ ] Confidence shown in UI matches the `confidence` field in `GET /api/v1/lenses/{id}`
- [ ] No regression in clarification flow or existing lens loading

---

### Phase 2 — Analysis orchestration migration

**Objective:** Move the 12-pass analysis from `genAnalysis()` in the browser to `AnalysisOrchestrator` in the backend. This is the critical phase.

**Files affected:**

- `backend/services/analysis/orchestrator.py` — NEW
- `backend/services/analysis/pass_registry.py` — NEW
- `backend/services/analysis/context.py` — NEW
- `backend/services/analysis/result_assembler.py` — NEW
- `backend/services/prompts/` — NEW directory, one file per pass
- `backend/services/validation/schemas.py` — NEW
- `backend/services/validation/validator.py` — NEW
- `backend/routers/analysis.py` — replace the `TODO Phase 4` stub in `run_analysis` with orchestrator call; add `status` and `passes/{name}/rerun` endpoints
- `backend/services/demo_lens_factory.py` — delete `PASS_PROMPTS`, replace `run_all_passes()` with `AnalysisOrchestrator.run()`
- `frontend/magnify.html` — replace `genAnalysis()` with `POST /analysis/run` + polling `GET /analysis/status`

**Implementation order within Phase 2:**

1. Create `backend/services/prompts/` — port all prompt strings from both `magnify.html` and `demo_lens_factory.py` into typed `build()` functions. Resolve all drift between the two versions.
2. Create `backend/services/validation/schemas.py` — Pydantic models for each pass output.
3. Create `AnalysisContext`, `PassRegistry`, `PassDefinition`.
4. Create `AnalysisOrchestrator` using the existing `LLMClient`/`call_claude` infrastructure.
5. Wire into `POST /api/v1/lenses/{id}/analysis/run` (async background task, same pattern as demo lens).
6. Add `GET /api/v1/lenses/{id}/analysis/status` polling endpoint.
7. Update `demo_lens_factory.py` to delegate to `AnalysisOrchestrator`.
8. Update frontend to call the new endpoints instead of running `genAnalysis()`.
9. Delete `genAnalysis()`, all `run*Pass()` functions, and all pass-level prompt strings from frontend.

**Dependencies:** Phase 1 complete

**Risks:**

- Highest-risk phase. Pass prompts must be ported exactly — particularly the vocabulary forwarding logic (entity names → Ontology, intent names → Training Data, data source catalog → Skills, skill catalog → Agents).
- **Mitigation:** Before switching the frontend, run both the old and new paths against the same lens inputs and compare outputs field-by-field. Use `demo_lens_factory.py` as the integration test harness since it already exercises the full 12-pass sequence.
- Async execution requires the frontend to implement polling. Use the existing demo-lens polling pattern (`GET /demo-summary`) as the model.
- A server restart mid-analysis must correctly mark the run as failed (the existing startup recovery logic in `main.py` already handles this pattern).

**Acceptance criteria:**

- [ ] `genAnalysis()` deleted from frontend
- [ ] All `run*Pass()` functions deleted from frontend
- [ ] `PASS_PROMPTS` dict in `demo_lens_factory.py` deleted
- [ ] `run_all_passes()` in `demo_lens_factory.py` deleted; replaced by `AnalysisOrchestrator.run()` call
- [ ] `POST /api/v1/lenses/{id}/analysis/run` triggers analysis server-side
- [ ] Pass results written to DB atomically as each pass completes
- [ ] Demo lens factory produces results via the same code path as the live analysis
- [ ] A mid-analysis server restart results in `status=failed`, not a stuck spinner

---

### Phase 3 — Single source of truth

**Objective:** Delete all synthetic fallback data, unify confidence, and ensure every displayed metric originates from a typed API response field.

**Files affected:**

- `frontend/magnify.html` — delete `buildFallback()`, all inline fallback objects in `genAnalysis()`, `buildSystemSummary()`, and all result-parsing logic that reconstructs state from raw LLM text
- `backend/routers/analysis.py` — add `AnalysisResultSummary` count fields to all response types
- `backend/schemas.py` — add `AnalysisResultSummary` with typed count fields
- `backend/routers/build_system.py` — add `summary: str` to `BuildSystemResponse`

**Dependencies:** Phase 2 complete

**Risks:**

- Removing fallback data means users see error states that were previously hidden. The frontend error UI must be complete before this lands.
- `buildSystemSummary()` logic is non-trivial (culled tools, warning counts, force-regen flag). The backend version must cover all the same cases.

**Acceptance criteria:**

- [ ] `buildFallback()` deleted
- [ ] No synthetic scorecard, org alignment, entities, agents, or labels generated in frontend
- [ ] All displayed counts come from typed API response fields
- [ ] `buildSystemSummary()` deleted; `BuildSystemResponse.summary` is its replacement
- [ ] Confidence is consistent across all screens — one server value, no local overrides

---

### Phase 4 — React readiness

**Objective:** Replace `magnify.html` with a proper React application. Backend APIs require zero changes.

**Files affected:**

- `frontend/` — add `package.json`, Vite/CRA scaffold, React app source
- `backend/main.py` — serve React build output instead of `magnify.html`
- All API response schemas — audit for missing fields; React needs explicit null handling on every optional field

**Dependencies:** Phases 1–3 complete

**Risks:**

- The current frontend uses Babel-in-browser JSX compilation. The React app needs a real build step — Dockerfile and CI changes required.
- CORS headers may need adjustment for local development against the FastAPI dev server.

**Acceptance criteria:**

- [ ] React app renders all current screens with no degradation
- [ ] No prompt text, model names, or analysis logic in any React component or hook
- [ ] React app can be extended or replaced without backend changes
- [ ] `magnify.html` deleted

---

## Section 10 — Final Architecture Validation Checklist

Use this checklist in code reviews. A PR that adds a new feature must satisfy every applicable item. A PR that violates any item should be blocked.

### Prompt ownership

- [ ] No system prompt text exists in any frontend file
- [ ] No user prompt text exists in any frontend file
- [ ] No few-shot examples exist in any frontend file
- [ ] No instruction block or chain-of-thought template exists in any frontend file
- [ ] Every prompt is defined in `backend/services/prompts/`
- [ ] Each prompt file exports a `build(ctx: AnalysisContext) -> PromptPair` function
- [ ] `PASS_PROMPTS` dict in `demo_lens_factory.py` has been deleted
- [ ] The demo lens factory and the live analysis path use the same prompt builder functions

### Model and provider ownership

- [ ] No model name (`claude-sonnet-4-20250514`, `gpt-4o`, etc.) exists in any frontend file
- [ ] No provider name (`anthropic`, `openai`, etc.) exists in any frontend file
- [ ] Frontend passes at most a `tier` string to the backend
- [ ] Model selection is fully delegated to `LLMClient.get_client(tier)`
- [ ] The `/api/claude` transparent proxy endpoint is deprecated and gated behind a feature flag or removed

### Analysis ownership

- [ ] `genAnalysis()` deleted from frontend
- [ ] All `run*Pass()` functions deleted from frontend
- [ ] `regenerateOnePass()` deleted from frontend; replaced by a call to `POST /analysis/passes/{name}/rerun`
- [ ] `genNextRound()` does not call Claude; it calls `POST /rounds/generate`
- [ ] `genChecklist()` does not call Claude; it calls `POST /analysis/checklist`
- [ ] `scoreRound()` does not compute a confidence score; it calls `POST /analysis/score-round`
- [ ] Pass sequencing and vocabulary forwarding are encoded in `PassRegistry`
- [ ] Analysis runs complete on the server, not in the browser

### Fallback data

- [ ] `buildFallback()` deleted
- [ ] No inline fallback object for scorecard exists in any frontend file
- [ ] No inline fallback object for org alignment exists in any frontend file
- [ ] No inline fallback object for entities, intents, or agents exists in any frontend file
- [ ] Backend returns `PartialPassResult` or `PassError` — never synthetic data
- [ ] Frontend renders the error state when a pass fails; it does not substitute data

### Metrics and state

- [ ] `localConf()` deleted from frontend
- [ ] Confidence shown in UI matches the `confidence` field from `GET /api/v1/lenses/{id}`
- [ ] Entity counts come from `AnalysisResultSummary` fields in the API response
- [ ] Intent counts come from `AnalysisResultSummary` fields in the API response
- [ ] Agent/tool/skill counts come from `BuildSystemResponse` or `RuntimeReadinessResponse`
- [ ] `buildSystemSummary()` deleted; summary text comes from `BuildSystemResponse.summary`
- [ ] Scorecard `overallScore` is read from the backend result field; not computed in frontend

### External API calls

- [ ] No `fetch()` in the frontend targets any domain other than the Magnify backend
- [ ] HuggingFace API calls are proxied through `POST /datasets/hf-import`
- [ ] Anthropic API calls are made only by `backend/services/llm.py`
- [ ] No third-party AI or data SDK is imported in any frontend file

### Architecture extensibility

- [ ] A new analysis pass can be added by adding one `PassDefinition` to `PassRegistry` and one file in `backend/services/prompts/` — no frontend change required
- [ ] A new AI provider can be added by adding one adapter in `backend/services/llm.py` — no frontend change required
- [ ] A React component that renders analysis results requires no knowledge of how those results were produced
- [ ] All API endpoints return typed Pydantic response models — no raw `dict` or `Any` return types in routers
- [ ] Every displayed metric has a corresponding named field in a response schema

### Error handling

- [ ] Analysis failures return `AnalysisRunResponse(status="failed", error=...)` — no silent degradation
- [ ] Partial analysis runs return `AnalysisRunResponse(status="partial", failed_passes=[...])` — available data is surfaced
- [ ] Frontend renders an error state when `status == "failed"` — no synthetic data substituted
- [ ] No `try/catch` block in the frontend silently swallows an analysis error and continues with fallback data
- [ ] A mid-analysis server restart results in `status=failed`, not a stuck spinner

---

*End of document. This plan is the authoritative migration baseline. The checklist in Section 10 applies to every PR after Phase 2 is complete. Sections 1–3 should be re-validated at the start of each phase to capture any interim changes to the codebase.*
