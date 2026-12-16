# Phase 11 — Chat Validation Harness (design)

_Author: design pass, 2026-04-26. Scope: a chat UI in Magnify Studio that exercises a deployed exported zip end-to-end, with per-turn diagnostics (intent, class, agents dispatched, tools called, retrieved chunks). First demo-grade integration touchpoint between Magnify and the user's main app — the HTTP contract shaped here informs the eventual drop-into-microservice integration._

---

## 1. Goal

Today the exported zip runs only as a CLI: `python main.py "user query"` prints intent + class + agent outputs to stdout. There's no way for a Magnify user to:

1. Verify the generated lens behaves correctly without leaving Studio
2. Iterate on prompt/tool/agent edits and immediately re-test
3. See *which agents actually ran*, *which tools they called*, *what chunks came back* — the per-turn explainability that proves the lens is working

Phase 11 ships:

- A generated **`server.py`** in the zip — FastAPI app exposing `/chat` over HTTP. The same orchestrator + routing + tools the CLI uses, just wrapped with HTTP.
- A new **💬 Chat** tab in Studio with conversation log + per-turn diagnostics panel.
- A per-lens **chat endpoint URL** stored in lens config — Studio sends user messages to that URL; the response includes the diagnostic payload to render.

Out of scope: streaming/SSE responses, multi-turn context windows, user-attributed sessions, rate limiting. Those land in Phase 12+ when integration with the main app moves from "demoable" to "shipped".

---

## 2. What we have to work with

- **The CLI entrypoint** — `main.py:handle(user_message, full_dag)` already does the full route + dispatch + orchestrator run + result assembly. It returns an `OrchestratorResult` with `outputs`, `errors`, `total_ms`.
- **`AgentContext`** — already carries `intent`, `slots`, `message_class`, `class_confidence` symmetric to the routers' output. Agents see all four signals.
- **Tool infrastructure** — `tool_registry.py` exposes `get(tool_name)` returning `{execute, metadata}`. The orchestrator does *not* currently capture tool-call traces inside an agent's `run()` — agents call tools directly without a hook.
- **Routing modules** — `routing/intent_router.py` exposes `route()` returning `(IntentMatch, agents_to_run)`. `routing/classifier.py` exposes `classify()` → `ClassMatch`.

What's missing for an explainability-rich chat:

- **No tool-call introspection.** When `vector_search` runs inside `ProjectAnalyzer.run()`, the call is invisible to `main.py`. The Studio UI can't show "ProjectAnalyzer called vector_search with k=5; got back 3 chunks".
- **No HTTP wrapper.** Just a CLI today.
- **No way to specify the zip's URL** in Studio.

---

## 3. Non-obvious decisions

Eight decisions; each has a recommendation.

### 3.1 What does the chat talk to?

| Option | How | Pros | Cons |
|---|---|---|---|
| **A. Generated `server.py` in zip** | Codegen adds `server.py` (FastAPI) alongside `main.py`. User runs `uvicorn server:app --port 8001`. Studio chat POSTs to that URL. | Clean separation; same code path as CLI; easy to drop into main app later. | One more file in zip; user must run server. |
| **B. Magnify backend imports lens modules directly** | Magnify dynamically imports the lens's generated modules from disk. Same Python process. | No separate deployment. | Breaks the "drop into microservice" model; Python-version coupling; messy. |
| **C. Lens publishes to Redis pubsub** (matches user's main app pattern) | Generate a Redis subscriber; Studio publishes via Redis. | Matches prod architecture. | Heavyweight for local dev; needs Redis running; harder for first-touch users. |

**Recommendation: A.** Generated `server.py` is the right shape — it parallels `main.py` (CLI) as a sibling entrypoint, both built on the same `Orchestrator`. The HTTP contract we define becomes the eventual integration interface for the user's main app. Most "agentic project" templates ship the same dual-entrypoint pattern.

### 3.2 The `/chat` HTTP contract

Sync request/response (no SSE for MVP). Open API for v1; auth header in v2.

```http
POST /chat
Content-Type: application/json

{
  "message": "Show me overdue tasks for the mobile project",
  "session_id": "optional-string-for-multi-turn-later",
  "full_dag": false           // optional, defaults false; mirrors --full CLI flag
}
```

```http
200 OK
Content-Type: application/json

{
  "session_id": "echoed-or-generated",
  "intent": {
    "name": "SearchProjectTasks",
    "confidence": 0.92,
    "category": "Project Management",
    "slots": {"projectId": "mobile", "status": "overdue"},
    "rationale": "..."
  },
  "class": {
    "name": "TaskQuery",
    "confidence": 0.88,
    "category": "Project Management",
    "rationale": "..."
  },
  "agents_dispatched": ["ProjectAnalyzer", "ReportGenerator"],
  "agent_outputs": {
    "ProjectAnalyzer": { /* whatever the agent's AgentOutput model returns */ },
    "ReportGenerator": { /* ... */ }
  },
  "tool_calls": [
    {"agent": "ProjectAnalyzer", "tool": "hybrid_retrieve",
     "args": {"query": "overdue tasks mobile project", "k": 5},
     "result_summary": "5 chunks (4 from sha256=abc123, 1 from def456)",
     "duration_ms": 412}
  ],
  "retrieved_chunks": [   // flat list across all tool calls for easy UI rendering
    {"text": "...", "sha256": "...", "source_file_name": "...", "score": 0.91,
     "related_entities": [{"name": "MobileApp", "type": "Project"}]}
  ],
  "errors": [],
  "total_ms": 1834
}
```

### 3.3 How do we capture tool-call traces?

The current orchestrator runs `agent.run(ctx)` and gets back an `AgentOutput`. Tool calls inside `run()` are invisible.

| Option | How | Pros | Cons |
|---|---|---|---|
| **A. Tracing tool-registry wrapper** | Wrap `tool_registry.get()` to return a tracing proxy that logs every `execute` call to a `ctx.trace` list. Existing agent code unchanged. | Zero agent-code changes; works immediately. | Trace lives on `ctx`, requires agents to use `tool_registry.get(name)` consistently (they do, per codegen). |
| **B. Codegen instrumentation** | Modify agent codegen to emit explicit trace calls around each tool invocation. | Explicit; more accurate timing per call. | Touches every regenerated agent; risk of drift. |
| **C. No trace** | Show agent outputs only; don't surface individual tool calls. | Simplest. | Loses the explainability that's the whole point. |

**Recommendation: A.** Add a `TracingToolRegistry` wrapper class to `orchestrator.py` (one new class, ~20 lines). When `Orchestrator.run` is invoked with `trace=True`, wrap the registry passed to each agent. The agent's `run()` calls `self.tool_registry.get("vector_search")["execute"](...)` exactly like before — but the proxy logs each call to `ctx.trace`. After the run, `Orchestrator` returns the trace alongside outputs.

Same trick works for `skill_registry`. Only intercept on **explicit-trace runs** so production CLI is zero overhead.

### 3.4 Where does retrieved_chunks come from?

The chat UI wants to show "what got retrieved" prominently — that's the value-prop of the lens. But chunks are returned by individual tool calls (`vector_search`, `hybrid_retrieve`, `document_lookup`).

| Option | How |
|---|---|
| **A. Auto-collect from trace** | After tool-call tracing (3.3), filter the trace for tools whose return is a `list[Chunk]` or `dict` containing `"chunks"`. Aggregate. |
| **B. Agent annotates** | Agents explicitly attach retrieved chunks to their `AgentOutput`. |
| **C. None** | Just expose `agent_outputs`; user reads them. |

**Recommendation: A.** Detect `Chunk` instances in tool results (via `isinstance` check on the imported `domain.chunks.Chunk`) and aggregate into `retrieved_chunks`. No agent-side change. If a tool returns `{"chunks": [...]}` the wrapper unpacks. Falls through silently if the result isn't chunk-shaped.

### 3.5 Where does the chat URL live?

| Option | How |
|---|---|
| **A. Per-lens setting (DB column)** | New `Lens.chat_endpoint_url` column. Studio Settings has a field. |
| **B. Local-only setting (browser localStorage)** | Stored client-side. |
| **C. In the new Data Sources tab** | Mixed in with infra config. |

**Recommendation: A.** `chat_endpoint_url` is per-lens config that survives reloads and is shared if multiple users open the same lens. Mirrors the data-infra pattern. New column, alembic migration, schema field.

### 3.6 Where does the Chat tab live in the sidebar?

| Option | Section | Order |
|---|---|---|
| **A. New section "Validate"** | Top-level "Validate" with just the Chat tab. | Below Build, above Domain Knowledge. |
| **B. Inside Build section** | Alongside Tool Studio / Agent Studio. | Last item. |
| **C. Top of Overview** | Right after "Problem & Clarifications". | First. |

**Recommendation: A.** New section "Validate" with a single tab now; future Phase 12+ can add evaluation/regression-test tabs there. Sidebar reads naturally: Overview → Build → Validate → Domain Knowledge → Assessment.

### 3.7 Conversation history — persist or ephemeral?

| Option | How |
|---|---|
| **A. Ephemeral (in-memory only)** | Conversation is per-Studio-session. Closing the tab loses it. |
| **B. Persisted per-lens** | New `chat_sessions` table. Saved on every turn. |
| **C. Per-user, multi-session** | Like B but user-scoped, supports multiple parallel sessions. |

**Recommendation: A for v1.** Ephemeral keeps the schema clean and the demo simple. Add B later when users start asking "where's my last test session?" Easy migration path — chat state is already keyed by `lens_id` in memory, so persisting is mechanical.

### 3.8 What about errors?

The orchestrator already classifies errors into `CriticalPathFailure` (abort) vs non-critical. The chat UI should show both clearly.

**Recommendation:** include `errors: [{agent, message, critical}]` in the response. UI renders critical errors as a red banner, non-critical as inline warnings on the affected agent's output card.

---

## 4. Output structure

### 4.1 Generated zip after Phase 11

```
README.md  AUDIT.md  ROLLOUT.md  requirements.txt  .env.example
main.py            (CLI — unchanged)
server.py          NEW — FastAPI /chat + /health
orchestrator.py    extended with trace=True path (TracingToolRegistry wrapper)
tool_registry.py   skill_registry.py
tools/*  skills/*  agents/*
routing/intent_router.py  routing/classifier.py
domain/* (entities, relationships, ontology, training_examples, annotation_labels, chunks)
data_sources/* (config, milvus_client, neo4j_client, embed_helpers, ...)
tests/__init__.py  tests/fixtures.py
```

### 4.2 `server.py` — public surface

```python
# Auto-generated. FastAPI wrapper around main.handle() exposing /chat.
from fastapi import FastAPI
from pydantic import BaseModel
import main  # from the zip's main.py

app = FastAPI(title="<lens_name>", version="1.0")

class ChatRequest(BaseModel):
    message: str
    session_id: str | None = None
    full_dag: bool = False

@app.on_event("startup")
async def _build():
    main.LLM_CLIENT, main.AGENTS = main._build_agents()
    main.ORCHESTRATOR = main.Orchestrator(agents=main.AGENTS)

@app.post("/chat")
async def chat(req: ChatRequest):
    result, traced = await main.handle_traced(req.message, full_dag=req.full_dag)
    return _format_response(req.session_id, result, traced)

@app.get("/health")
async def health():
    return {"status": "ok", "lens": "<lens_name>", "agents": list(main.AGENTS or {})}
```

### 4.3 Studio Chat tab layout

```
┌──────────────────────────────────────────────────────────────────────┐
│ 💬 Chat — connected to http://localhost:8001/chat  [● healthy] [⚙️]  │
├──────────────────────────┬───────────────────────────────────────────┤
│ Conversation             │ Last turn diagnostics                      │
│                          │                                            │
│ 👤 Show me overdue ...   │ Intent:    SearchProjectTasks  92%         │
│                          │ Slots:     {projectId: "mobile",           │
│ 🤖 Found 3 overdue tasks │             status: "overdue"}             │
│   in the mobile project  │ Class:     TaskQuery  88%                  │
│   ...                    │ Agents:    ProjectAnalyzer, ReportGenerator│
│                          │                                            │
│ 👤 Which is highest ...  │ Tool calls:                                │
│ 🤖 ...                   │   ProjectAnalyzer → hybrid_retrieve  412ms │
│                          │     "5 chunks (4 from abc123, 1 from def…)"│
│                          │                                            │
│                          │ Retrieved chunks (5):                      │
│                          │   📄 contract_a.pdf  score 0.91            │
│                          │      "The mobile app project deadline …"   │
│                          │      Entities: ProjectName, DueDate        │
│                          │   📄 ...                                   │
│                          │                                            │
│                          │ ▼ Raw response  (collapsed JSON)           │
├──────────────────────────┴───────────────────────────────────────────┤
│ [Type your message...]                                  [↵ Send]     │
└──────────────────────────────────────────────────────────────────────┘
```

---

## 5. Files touched

| File | Change |
|---|---|
| `backend/services/server_codegen.py` | **NEW.** Generates `server.py` (FastAPI wrapper) + `handle_traced()` helper. |
| `backend/services/orchestrator_codegen.py` | Add `TracingToolRegistry` + `trace` kwarg on `Orchestrator.run`. Backwards compatible. |
| `backend/routers/export.py` | Wire `server_codegen`; write `server.py` into zip. Update `requirements.txt` (already has fastapi via pydantic? — verify; add `uvicorn[standard]>=0.30`). |
| `backend/models.py` + alembic migration | Add `Lens.chat_endpoint_url` (nullable string, ~512 chars). |
| `backend/schemas.py` | Add `chat_endpoint_url` to `LensResponse` + `LensUpdate`. |
| `backend/routers/lenses.py` | Existing PATCH already accepts arbitrary fields — no router change needed if column is in the schema. |
| `frontend/magnify.html` | NEW: `ResChatHarness` component (top-level). Wire as sidebar tab "💬 Chat" in a new "Validate" section. State: messages array (ephemeral), chat URL config, per-turn diagnostics. |

### 5.1 Why not generate `server.py` per-agent?

A single `/chat` endpoint that routes through the existing intent router → agents subgraph is the minimal-surface approach. Future polish: expose `/agents/{name}/run` for direct invocation (debug/eval), and `/route` for routing-only inspection. Out of scope for v1.

### 5.2 Why no streaming / SSE in v1?

Streaming requires server-side push + EventSource on the frontend + careful backpressure. For demoable, sync POST with the full result (and a loading spinner) works. Most lens turns are sub-2s after the first warm-up call. Streaming becomes valuable when conversations get long or agent runs take 10+ seconds — premature here.

---

## 6. Sub-phases

- **11A — `server.py` + tracing in orchestrator** (~1 d). Codegen the server. Add `TracingToolRegistry` to orchestrator codegen. Verify zip exports cleanly + `uvicorn server:app` boots and `/health` responds.
- **11B — Lens.chat_endpoint_url column + Studio config** (~0.25 d). Migration + schema + Settings UI for the URL.
- **11C — Studio Chat tab** (~1.5 d). New "Validate" sidebar section, `ResChatHarness` component (conversation pane + diagnostics pane + send box + connection-status indicator). Plumb through proxy if CORS becomes an issue.
- **11D — Polish** (~0.25 d). Loading states, error rendering (critical vs non-critical), per-turn collapsible raw-JSON view, "Clear conversation" button.

**Total: ~3 days** for the demoable harness.

---

## 7. Open questions

1. **CORS** — when the user runs `uvicorn server:app` on `localhost:8001` and Magnify Studio runs on `localhost:8000`, the browser CORS-blocks the cross-origin POST. Two ways to handle:
   - (a) Add `CORSMiddleware` to the generated `server.py` allowing all origins (open by default — fine for local dev, dial down later).
   - (b) Magnify backend proxies: Studio → `POST /api/v1/lenses/{id}/chat-proxy` → Magnify backend → user's chat URL.
   - Recommendation: **(a) for v1 + (b) as a fallback** when the user's deployment is on a different host. Document both.

2. **Auth on the deployed `server.py`** — open by default, or require an `Authorization` header with a per-lens shared secret? Recommendation: open by default, add an optional `MAGNIFY_CHAT_TOKEN` env var in v2.

3. **Tool-call result serialization** — some tools return rich Python objects (e.g. `Chunk` dataclass instances). The trace needs JSON-serializable summaries. Recommendation: use `dataclasses.asdict` on dataclass results, `repr()` truncated for unknown types.

4. **Orchestrator trace key** — should the trace live on `AgentContext` or on a separate `Trace` object passed to `Orchestrator.run`? Recommendation: on `AgentContext` as `ctx._trace` (private — agents don't read it; the wrapped registry writes to it).

5. **Multi-turn conversation context** — for v1, each `/chat` turn is independent (no history sent). Some lenses will benefit from history. Recommendation: defer; the request shape already has `session_id` so we can add `conversation_history: list[Message]` later without breaking compat.

---

## 8. Recommended next step

Wait for sign-off on §3 decisions and §7 questions. Then ship in order: **11A (server.py + tracing) → 11B (URL field) → 11C (Studio tab) → 11D (polish)**. The HTTP contract solidified in 11A is the most consequential decision — once the user's main app integrates against it, changing it later is expensive.
