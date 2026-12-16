# A2A package: per-request tenant forwarding for Spice lenses

Status: IMPLEMENTED 2026-08-07 in `backend/services/a2a_export_templates.py`
(uncommitted — please review). This document now describes what the code does
and why; the "Optional" section at the end remains future work.

Implementation summary:
- `MCPChatRequest` accepts `assistant_id` (body, as Beam sends it; a bare
  `X-Assistant-Id` request header also works). The bridge attaches it to the
  A2A message as `metadata: {"assistant_id": ...}`.
- `GenericAgentExecutor` reads the metadata and passes it as an explicit
  argument: `agent.stream(query, context_id, task_id, assistant_id=...)` —
  never stored on the shared agent instance. All agent `stream()`
  implementations (base, orchestrator, MCP-source, data-retrieval) accept the
  uniform 4-argument signature.
- The orchestrator re-attaches the same metadata on every outbound
  `_query_agent` A2A call.
- The Data Retrieval Agent holds ONE AGENT ENTRY PER ASSISTANT (LRU-capped at
  32, evicted entries' MCP sessions closed): ADK fixes `MCPToolset` headers at
  construction, so the `x-assistant-id` header is baked into a per-assistant
  toolset. This also makes the boot-time `_engine_context()` schema prefetch
  tenant-scoped — each assistant's prompt lists its own datasets.
- `_bare_tool_name()` strips both `/` and `__` namespacing, closing the
  `auto__search` filter leak; the sql description patch and SQL logging use
  the same bare form.

## Background

The infra renderers in `backend/services/spice_runtime_templates.py` now ship
the request-scoped tenancy contract of the `annotet-spiced` engine (image
`562b154`): the spicepod carries `runtime.tenancy {mode, header: x-assistant-id}`
and `startup.sh` switches between two modes via `SPICE_TENANCY_MODE`:

- `static` (default) — one container per assistant; scopes are literal values
  derived from `ASSISTANT_ID` at boot. Behavior identical to before.
- `trusted_header` — one container per LENS, unbounded assistants. The scopes
  are `{tenant}` / `asst_{tenant:fold}` templates the engine resolves **per
  request** from the `x-assistant-id` header, fail-closed: a request without
  the header is refused, never run unscoped.

Beam's lens-studio (`feature/a2a`) already deploys Spice lenses with
`SPICE_TENANCY_MODE=trusted_header` and already sends the assistant identity
on every chat call: `POST /chat/mcp {"prompt": ..., "assistant_id": ...}`.

## The gap (must-have)

The generated a2a runtime drops `assistant_id` on the floor:

1. The FastAPI bridge (`app/routers/chat.py` from
   `render_a2a_runtime_package`) accepts only `prompt`.
2. Nothing carries the identity across the A2A hop
   bridge → Orchestrator Agent → Data Retrieval Agent.
3. The Data Retrieval Agent's `MCPToolset`
   (`StreamableHTTPServerParams(url=SPICE_MCP_URL, headers={X-API-Key})`)
   sends no `x-assistant-id` header.

Under `trusted_header` this means **every engine query returns a structured
refusal** — the lens is safe but unusable. Forwarding is the one change that
makes a trusted_header lens work at all.

## Required behavior

- `/chat/mcp` accepts an optional `assistant_id` (Beam already sends it).
- The identity travels with the request through the orchestrator to the Data
  Retrieval Agent — e.g. in A2A message metadata; it must be per-request
  state, never process-global (one agent process serves all assistants of the
  lens concurrently).
- Every MCP POST to the engine carries `x-assistant-id: <assistant_id>`.
  The engine re-scopes **per delivered MCP message** (it reads the header of
  the HTTP request that delivers each `call_tool`/`list_tools`), so
  session-level or toolset-construction-level headers are NOT sufficient
  unless a toolset instance is never shared across assistants.

## Design constraint in ADK

`MCPToolset` headers are fixed at construction. Two workable shapes:

1. **Contextvar-fed header injection** — a custom httpx client/auth hook that
   reads the current request's assistant id from a `contextvars.ContextVar`
   set by the A2A executor before invoking the agent. One shared agent,
   correct per-message headers. Must be careful that the contextvar survives
   ADK's internal task boundaries (verify — this was the failure mode the
   engine's own MCP session-worker had).
2. **Per-assistant toolset/agent instances** — key the agent cache by
   assistant id and build the `MCPToolset` with the header baked in. Simpler
   to reason about; costs one MCP session per active assistant and the
   existing `_session_alive()` rebuild logic must become per-key.

Either is acceptable to the engine; (2) is easier to prove correct.

Boot-time note: `_engine_context()` prefetches `list_datasets`/`table_schema`
into the system prompt at agent build. Under `trusted_header` that unheadered
call gets a refusal/partial view — it must either send a representative header
per assistant, degrade gracefully, or move to per-request context (the graph
ontology is tenant-scoped anyway, so per-request is more correct).

## Second fix while in there (small)

`_prepare_tools` filters withheld tools (`search`, `sample_distinct_columns`)
by slash-suffix only. The engine namespaces MCP tools with a **double
underscore** (`auto__sql`, `auto__search`), so `auto__search` currently leaks
past the withhold list. Compare on the bare name after both `/` and `__`
splits (see `bare_tool_name()` in the tested bench's `app/services/mcp.py`,
`~/Desktop/Project_Management_spice_mac`).

## Optional (separable): tested agent-behavior port

The bench's single-agent runtime carries live-tuned behaviors that apply to
the Data Retrieval Agent too: SQL row caps enforced in code (not prompt),
2-search/20-call budgets, duplicate-call short-circuit (already present),
whole-path quote repair for Qwen (`FROM "ice.asst_x.t"` → unquoted parts),
per-turn graph ontology from `graph_schema()`/`graph_edges()` instead of
static metadata, and a wrong-premise guard. See the bench's
`AGENT_BEHAVIOR.md` (note: partially stale vs the final 2026-08-06 tuning; the
code in `app/services/{agent,mcp}.py` is the ground truth).

## How to verify

Tenants on the live IDP stores for probing: a real assistant id must return
data; a foreign id must return zero rows / invisible namespaces; no header
must be refused on every path (sql, vector_search, hybrid_search,
graph_query, list_datasets/information_schema). A ready probe battery exists
(`tenancy_battery.py` / `agent_quality_battery.py` from the engine-side
verification work).
