# The complete flow: from a new lens to a streamed answer

This doc follows one lens through every stage:

- **In Magnify:** setup → data sources → analysis → Generate System → Studio → export → publish.
- **Beam install.**
- **Inside the running image:** startup → one chat request through every agent → memory, files, charts and
  citations.

Paths are relative to `backend/` unless they start with `services/a2a/…`, which is short for `backend/services/a2a/…`.
`RS/` stands for `backend/services/a2a/runtime_src/`. Everything marked **frozen** must not be edited.

Related: [files.md](files.md) · [agents.md](agents.md) · [tools.md](tools.md) · [mcp.md](mcp.md)

---

## 1. The big picture

```
┌───────────────────────────── MAGNIFY (this repo) ─────────────────────────────┐
│ Frontend ─► FastAPI app (routers/) ─► services/ ─► Postgres                    │
│                     │ rpush                                                    │
│                     ▼                                                          │
│   Redis queues: analysis │ build │ publish                                    │
│                     │ brpoplpush (workers/worker.py consume())                 │
│                     ▼                                                          │
│   analysis-worker: staged analysis (new_analysis) → build.build → stamp        │
│   build-worker:    Generate System (build.build) + publish (zip → image)       │
└──────────────────────────────────────┬────────────────────────────────────────┘
                                       │ docker push (Harbor)  <lens>:<version>, :latest
                                       ▼
┌──────────────────────────── BEAM (separate product) ──────────────────────────┐
│ reads the image label org.magnify.lens.manifest → install dialog (required_env)│
│ runs the container, injects env, calls POST /chat/mcp per user turn            │
└──────────────────────────────────────┬────────────────────────────────────────┘
                                       ▼
┌──────────────────────────── THE LENS IMAGE ───────────────────────────────────┐
│ startup.sh → spiced (:8090 HTTP/MCP, :50051 Flight)                            │
│            → run.sh → [gateway :10100] → A2A agents (:10101…) → readiness gate │
│            → bridge (:8000)                                                    │
│                                                                                │
│ Beam ─► bridge /chat/mcp ─A2A─► Orchestrator (lead; one ask_<agent> per card)  │
│                                 │                                              │
│                                 ├─A2A─► Data Retrieval ─MCP─► spiced           │
│                                 ├─A2A─► Utility (built-in tools)               │
│                                 ├─A2A─► Document ─stdio MCP─► office engine    │
│                                 ├─A2A─► Dashboard ─MCP─► Superset              │
│                                 └─A2A─► Domain agents ─HTTP─► connector gateway│
│                                                  ─MCP─► Jira, Gmail, GitHub, … │
│                                                                                │
│   the lead's reply, one agent's answer as it is, or a pause for the user       │
│                                 → SSE back to Beam                             │
└────────────────────────────────────────────────────────────────────────────────┘
```

Magnify is the **factory**: it designs, builds and packages the lens. Everything below §7 happens inside the
image, with no call back to Magnify.

---

## 2. Stage 1: create and describe the lens

| Step | Endpoint | Code | What happens |
|---|---|---|---|
| Create | `POST /api/v1/lenses/` | `routers/lenses.py` | Needs an `ApiKey` row for the user (otherwise 400). A duplicate name for the same user returns 409. Status is `draft`. |
| Describe | `PATCH /api/v1/lenses/{id}` | `routers/lenses.py` | Industry, sub-industries, description, custom fields, problem statements and `domain_contexts`. `domain_contexts` replaces all `DomainContext` rows. Status becomes `clarifying` once there is an industry or a problem. |
| Real schemas | `GET`/`PUT /{id}/data-schemas` | `routers/lenses.py` | OpenAPI, SQL, JSON or text, at most 50 KB each. Injected into the tool codegen prompts later. |
| Upload documents | `POST /{id}/documents/` | `routers/documents.py` | Size limit is `MAX_UPLOAD_SIZE_MB`. Text is extracted (`extracted_text`, `pdf_pages`) into a `LensDocument` row. |
| HuggingFace dataset | `POST /{id}/datasets/hf-import` | `services/datasets/hf_import.py` | Up to 500 rows from `HF_DATASETS_SERVER_URL`. The first 50 are stored as JSON lines on a `LensHFDataset`. |
| Clarification round | `POST /{id}/rounds/` | `services/analysis/rounds.py`, `prompts/analysis/clarification.*` | Calls the LLM (profile `CLARIFICATION_ROUND`) for questions. Idempotent while the latest round is unanswered. |
| Answer the round | `PATCH /{id}/rounds/{rid}` | `routers/rounds.py` | Every question must be answered (otherwise 422). Recomputes `lens.confidence`, which can only go up. |
| Outcomes preview | `POST /{id}/outcomes-preview` | `services/analysis/outcomes_preview.py` | Up to 6 example dialogues plus suggested refinements. Nothing is persisted. |
| Problem scrutiny | `POST /{id}/scrutinize-problem` | `services/analysis/scrutiny.py` | Per-dimension scores (0–100), blocking gaps and suggested questions. Nothing is persisted. |

---

## 3. Stage 2: connect data sources

Declare data sources **before** running the analysis. Once the lens is `analyzing`, `partial` or `complete`,
`POST` returns 400.

1. **Declare.** `POST /api/v1/lenses/{id}/analysis/data-sources`
   (`routers/analysis_data_sources.py`):
   - The type must be in `source_types.all_types()`.
   - Secret fields are Fernet-wrapped as `{"_enc": ...}`.
2. **Test.** `POST /api/v1/data-infra/test-connection` → `data_source_validators.validate_connection`:
   - RDBMS, DataWarehouse and Postgres use the SQL validator. Graph uses Neo4j, VectorStore uses Milvus,
     KeyValue uses Redis, and RestApi and ObjectStore have their own.
   - Stored-credential MCP types use `_validate_mcp`, which launches the **same** `server_spec()` the export uses (see
     [mcp.md §2.4](mcp.md#24-test-connection-backendservicesdata_sourcesdata_source_validatorspy)).
   - On success it writes `discovered_schema` and `discovered_at`, **and saves the submitted credentials**.
3. **Link (sign-in sources: Jira, Gmail, Google Drive, Slack).** No Test connection.
   - `GET /api/v1/auth/link-url/{alias}` links the user's provider account to Keycloak; the popup returns to
     `/jira-callback`.
   - `GET` / `DELETE /api/v1/auth/linked-accounts/{alias}` shows or removes the link. See
     [hosted_mcp_sso.md](hosted_mcp_sso.md).

What each kind of source becomes in the lens:

| Source type | In the lens |
|---|---|
| RDBMS | A Spice catalog (`spice_rdbms_catalogs.py` at boot, with Fernet-encrypted config in the image), queried by the Data Retrieval Agent |
| MCP types | A connector in the lens's connector gateway; its tools reach the domain agents bound to it (see [mcp.md](mcp.md)) |
| Uploaded documents | Not shipped in the image. Beam ingests them into Milvus, Iceberg and Neo4j, which Spice reads |
| Other non-MCP types (Graph, Warehouse, ObjectStore, RestApi, KV) | Generate System creates a per-source Tool row for them. In the A2A image, data access goes through the Data Retrieval Agent (see [tools.md §3.2](tools.md#32-how-they-ship-and-run)) |

---

## 4. Stage 3: analysis (analysis-worker)

### 4.1 Queueing

- `POST /{id}/analysis/run` (`routers/analysis.py`) checks the API key, sets `status="analyzing"`, and runs
  `rpush(ANALYSIS_GENERATION_QUEUE, lens_id)`. Only the id is queued; the key never is.
- `workers/worker.py consume()` moves the job with `brpoplpush` into the processing queue, runs it under a
  semaphore (`ANALYSIS_MAX_CONCURRENCY`), and then removes it with `lrem`. On start, `_reclaim_orphaned`
  marks any job the worker had left behind as `failed`.
- `process_lens` re-resolves the API key and runs `services/analysis/orchestrator.AnalysisOrchestrator().run()`.
- Demo lenses run inside the API process instead.

### 4.2 The 12 passes

Passes are defined in `services/analysis/pass_registry.py`. Each prompt is
`backend/prompts/analysis/<pass>.py` (the builder) plus `<pass>.system.md` (the text). All passes use the `mid`
tier.

| # | Pass | Depends on | Output | Stored as |
|---|---|---|---|---|
| 1 | entities | — | Domain entities (max 8,000 tokens) | table `analysis_entities` |
| 2 | intents | — | User intents | table `analysis_intents` |
| 3 | ontology | entities | Relations | JSONB |
| 4 | training_data | intents, entities | Labelled examples (at least 5) | table |
| 5 | data_sources | entities, intents | Descriptions for the declared sources. With none declared it writes `{"sources": []}` without calling the LLM | table (fills only empty fields; never replaces user rows) |
| 6 | skills (optional) | data_sources | Skills with `instructions`, `uses_peers`, `tools` | JSONB |
| 7 | agents | skills, data_sources | Domain agents. The prompt lists the default and MCP agents as "already running", and the agents' `peers` name them | JSONB |
| 8 | agent_dag | data_sources | **Static, no LLM:** `a2a_agent_dag(a2a_roster(...))` | JSONB (replaced later by the stamp) |
| 9 | classification_classes | — | | table |
| 10 | annotation_labels | entities | | table |
| 11 | org_alignment (optional) | — | | JSONB |
| 12 | quality_scorecard | 1, 2, 3, 4, 7, 9, 10 | | JSONB |

How the passes run:

- `_compute_waves` groups passes by dependency level, and each wave runs concurrently.
- A pass whose required dependency failed is skipped.
- `services/validation/validator.py` checks the required keys and minimum counts. A partial result is kept, and an
  unparseable one is an error.
- Progress is written to `lens.analysis_progress`, which `GET /analysis/status` reports (12 passes in total).
- A single pass can be re-run with `POST /analysis/passes/{name}/rerun`.
- **Critique** is optional (`MAGNIFY_CRITIQUE_ANALYSIS`, off by default). It runs per wave and is advisory.
  `MAGNIFY_CRITIQUE_AUTOREPAIR` controls whether it repairs.

### 4.3 Finalising

1. `lens.confidence = ConfidenceService.compute_post_analysis(result)`. Status is `complete`, or `partial` if a
   required pass failed.
2. `finalize_roster`. Each of the following steps is non-fatal.
   - **`extract_components`** (`services/analysis/extract_components.py`) creates rows, idempotent by name:
     - `Tool` rows from every skill's and agent's `tools`, with `source="analysis_extracted"`. Banned generic
       names are skipped.
     - `Skill` rows for skills referenced by at least one agent, with `spec={"instructions", "uses_peers"}` and
       `SkillTool` links.
     - `Agent` rows with `name`, `role`, `description`, `llm_needed`, `input_from` and `output_to`, plus their
       `AgentSkill` and `AgentTool` links. There is no `system_prompt` yet, and peers stay in `result.agents`.
   - **`stamp_a2a_runtime`** (`services/a2a/spice_lens_service.py`, **frozen**):
     - **Roster.** It writes `result.agents = {mode, agents: [LLM domain agents…, *a2a_roster], orchestration}`.
       The LLM's own orchestration moves to `generated_orchestration`.
     - **DAG.** It rebuilds `result.agent_dag = domain_agent_dag(domain agents, roster)`. That function
       (`services/a2a/roster.py`) draws these edges:

       | Edge | From → to |
       |---|---|
       | `delegates` | orchestrator → every agent |
       | `provides_data` | data providers → domain agents |
       | `hands_off` | domain → domain (from `input_from` / `output_to`) |
       | `calls_peer` | domain → Document / Dashboard |

       Each agent's level is its longest path from the orchestrator, with cycles cut.
     - **Agent rows.** It upserts one row per default agent (`source` ∈ `A2A_AGENT_SOURCES`,
       `status="code_generated"`, no code) and prunes stale ones.
     - **Spice marker.** It sets `result.data_source_config["__spice_lens__"]`, the marker `is_spice_lens()`
       checks.

---

## 5. Stage 4: Generate System and Studio

### 5.1 Generate System (build-worker)

`POST /{id}/build-system/start` (`routers/build_system.py`):

- returns 400 until the analysis has designed the agents;
- is idempotent while a build is running;
- queues `{lens_id, user_id}`.

`process_build` (`workers/worker.py`) runs `services/new_analysis/build.build(db, lens)`, the same code that ends the
analysis, now with `final=True`. No model is called:

| Step | Effect |
|---|---|
| Tools | One `Tool` row per designed tool, its spec the recipe. Its module is rendered from the spec (`build/tool_mapping.module`); it is Ready when it renders |
| Agents | One `Agent` row per designed agent: its `system_prompt` (its role, then only its own steps of each job), its tool links and its connector bindings. Its module is rendered exactly as the export renders it (`build/codegen._generate_agent_code`) |
| Clean-up | Rows the analysis made that the design no longer names are deleted; rows from any other source are kept |
| Stamp | `stamp_a2a_runtime` writes the default agents' rows |

MCP sources get no tool: their tools reach the domain agents bound to them through the connector gateway. Skills are
not generated or shipped.

`lens.build_status` becomes `complete`, and `lens.build_result` holds `{agents, tools, removed, summary}`. Publish
waits for it.

### 5.2 Studio edits

The routers are `routers/agents.py`, `tools.py` and `skills.py`:

- create, edit and delete agents, tools and skills;
- replace their links;
- regenerate one item's spec or code;
- "connect" a tool.

Agent edits also call `services/analysis/dag_sync.rebuild_dag_from_db`. For a Spice lens it restamps
`result.agent_dag`. Creating an agent also creates an intent, a training example and a routing entry.

What a domain agent **ships with**, and what it does not, is described in
[agents.md §4.2](agents.md#42-what-ships).

### 5.3 Readiness

`GET /{id}/runtime-readiness` (`services/analysis/readiness.py`) returns a weighted score:

| Component | Weight |
|---|---|
| Agents with code | 25 |
| Tools with code | 20 |
| Intents routed | 15 |
| Entities mapped | 10 |
| Training examples (30 or more scores full marks) | 10 |
| Data sources configured | 10 |
| Skills with code | 10 |

A score of 80 or more is *Ready*; 50 or more is *Partially Ready*.

---

## 6. Stage 5: export and publish

### 6.1 Building the zip

`GET /api/v1/lenses/{id}/export` (`routers/export.py`) calls `services/a2a/lens_export.build_lens_zip(lens, db)`:

1. It needs an `AnalysisResult`; otherwise 400 "Run Generate Analysis first".
2. It runs `stamp_a2a_runtime` if the lens is not stamped yet.
3. It calls `spice_project_builder.build_spice_zip` (**frozen**). That builds:
   - the manifest, pyproject, `.env.example`, Dockerfile, `startup.sh` and spicepod template (frozen
     `spice_runtime_templates.py`);
   - `mcp_config.json` (and `sf_startup.sh` for Salesforce), from `mcp/servers.get_mcp_config_files`;
   - **`render_a2a_runtime_package(lens_context, domain_runtime_agents(...), connector_specs(mcp_sources), rules,
     playbooks)`** (`services/a2a/templates/package.py`). It writes:
     - `run.sh` and the cards;
     - `common/`, `orchestration/`, the prompts (with `prompts/rules/RULES.md` and `prompts/playbooks/<job>.md`),
       and the five default agent modules;
     - the built-in tools, and, when the lens has domain agents, `common/domain_agent.py`, the analysis
       operations and the whole tool library;
     - the connector gateway, when a domain agent is bound to a connector;
     - the FastAPI bridge;
     - the domain-agent package (`agents/domain_agents.render_domain_package`).
   - the RDBMS catalog configs, encrypted with a per-lens key, plus `.lens_key`;
   - the office engine bytes and fonts (`office/bundle.py`).

`lens_context` is built by `build_lens_context` from the industry, description and problem statements. It is baked
into the Orchestrator as `LENS_CONTEXT`. The domain context is not in it: it reaches every agent through `RULES.md`
(`new_analysis/rules.files`), and each job's flow through its playbook (`new_analysis/playbooks.files`).

### 6.2 Zip layout (= `/app` in the image)

```
README.md  pyproject.toml  .env.example  Dockerfile  .dockerignore  startup.sh  run.sh
magnify_lens.yaml                 manifest (also embedded as the image label)
spicepod.template.yaml            rendered to spicepod.yaml at boot
mcp_config.json  [sf_startup.sh]  stdio MCP servers the gateway launches (secrets in plaintext)
[data_sources/configs/*.json  spice_rdbms_catalogs.py  .lens_key]   RDBMS sources only
magnify/runtime.json              {mode: a2a_orchestrator, entrypoint: /chat/mcp}
magnify/entities.json  magnify/intents.json
agent_cards/<safe>_agent.json     one per agent (default, domain)
app/                              FastAPI bridge: main.py, routers/chat.py, schemas/chat.py
src/a2a_mcp/agents/               __main__.py + orchestrator, data_retrieval, utility, document,
                                  dashboard, <domain>_agent.py…
src/a2a_mcp/common/               base_agent, lens_agent, plugins, agent_runner, agent_executor, a2a_client,
                                  llm, cards, prompts, rules, memory, spice_prompt, spice_context,
                                  document_delivery, [domain_agent, gateway]
src/a2a_mcp/orchestration/        the lead's core: contracts, turn, turn_state, interaction, a2a_transport
src/a2a_mcp/prompts/*.md          lead, utility_agent, document_agent, dashboard_agent, <type>_connector,
                                  <domain>_agent…
src/a2a_mcp/prompts/rules/        RULES.md
src/a2a_mcp/prompts/playbooks/    <job>.md, one per designed job
[src/a2a_mcp/gateway/]            the connector gateway: __main__, policy, upstream, gateway.json
src/a2a_mcp/mcp/                  office_mcp_server.py, document_codegen/** (engine), [broker, lens servers]
src/a2a_mcp/tools/                _common + calendar, currency, metals, policy_rates, web_search,
                                  analysis, <tool>_tool.py… (domain-agent tools)
src/a2a_mcp/tools/library/        the tool library (with domain agents)
tools/fonts/*.ttf                 fonts for the office engine
```

There are no `__init__.py` files in `a2a_mcp/`, `agents/`, `common/` or `mcp/`. They are namespace packages
under `PYTHONPATH=src`.

### 6.3 Publish (build-worker)

1. `POST /{id}/publish/start?bump_type=patch|minor|major` queues `{lens_id, user_id, bump_type}`. It is
   idempotent while a publish is running.
2. `process_publish` runs `build_lens_zip`, then `services/publish/harbor.py`:
   - `_next_version` finds the highest semver tag in Harbor and bumps it, or uses `1.0.0` when there is none;
   - `_build_and_push_image` logs in, extracts the zip, builds `<registry>/<project>/<slug>:<version>`, tags
     `:latest`, and pushes both tags.
3. `lens.publish_result` stores `{image, image_latest, version, pull_command, size_mb, warnings, …}`.
   `GET /publish/status` reports it.

---

## 7. Stage 6: Beam installs and the image starts

### 7.1 Manifest and environment

`magnify_lens.yaml` is written by `export_common._manifest`. It holds:

- the lens metadata;
- entities and relations;
- `components`, which is empty on the Spice path;
- `runtime.required_env`.

Beam turns `required_env` into its install dialog. Each entry has `secret`, `default`, `options`, `depends_on` and
`hidden`.

| Asked of the installer | Hidden, injected by Beam | Only when the lens has… |
|---|---|---|
| `LLM_PROVIDER` (anthropic / openai / annotet), the provider's API key, `LLM_MODEL` | `ASSISTANT_ID`, `SPICE_TENANCY_MODE`, `SPICE_API_KEY`, `ICEBERG_NAMESPACE`, `MILVUS_PARTITION`, `NEO4J_LABEL`, `SEARCH_JOIN_KEY`, `TAVILY_API_KEY`, `CHAT_DB_URL`, `LENS_ID`, `WATERMARK_TEXT`, `BRAND_LOGO_URL` | RDBMS sources: `MAGNIFY_LENS_DECRYPTION_KEY` (its default is the lens key). Sign-in sources (Jira, Gmail, …): `VITE_KEYCLOAK_URL`, `VITE_KEYCLOAK_REALM`, `VITE_MCP_CLIENT_ID`, `BEAM_PUBLIC_URL` |

Beam also passes through infrastructure addresses: `ICEBERG_*`, `MILVUS_HOST` and `DOCUMENT_MANAGER_API_URL`.
According to code comments it also supplies `BEAM_API_URL`, `SUPERSET_MCP_URL` and `OBJECT_STORE_*`; that
mechanism lives in Beam, not in this repo. With `LLM_PROVIDER=annotet`, Beam maps the LiteLLM server to
`LLM_BASE_URL` and `OPENAI_API_KEY`. Beam's lens-studio also sets a `LENS_RESUME_KEY` per container, which the
runtime no longer reads: a paused turn waits in memory (§8.5).

### 7.2 Dockerfile

The Dockerfile is frozen (`spice_runtime_templates.render_dockerfile`). Its steps:

1. `python:3.12-slim`, plus `uv`.
2. The `spiced` binary, from a pinned image.
3. Node 20.
4. `npm install -g` of only the MCP packages the lens's sources launch (GitHub, Salesforce).
5. `uv sync` from `pyproject.toml`.
6. The office-engine venv `/opt/office-mcp`, built from `office/bundle.MCP_PACKAGES`.
7. `COPY . .`.
8. The manifest label.
9. `EXPOSE 8000 8090 50051`.
10. `CMD bash startup.sh`.

### 7.3 `startup.sh` (frozen), in order

1. Export every `KEY=value` from `/app/.env`.
2. If it is not set, load `MAGNIFY_LENS_DECRYPTION_KEY` from `/app/.lens_key`.
3. If `SPICE_API_KEY` is empty, generate a random one.
4. Tenancy mode:
   - `static`, the default, derives the partition, namespace and graph label from `ASSISTANT_ID`;
   - `trusted_header` scopes each request by its `x-assistant-id` header.

   Fail closed if a required scope is missing. Write the scopes back to `/app/.env`, because spiced reloads it.
5. Render `spicepod.yaml` from the template with `sed`.
6. With RDBMS sources, run `spice_rdbms_catalogs.py`. It decrypts the configs and appends catalog blocks to the
   spicepod.
7. Load the Milvus collection, best effort.
8. Run `bash ./run.sh &` in the **background**.
9. Run `spiced --http 0.0.0.0:8090 --flight 0.0.0.0:50051` in the foreground. This is the container's main
   process.

### 7.4 `run.sh` (`services/a2a/templates/launch.render_run_sh`)

1. Activate `.venv`. If `LLM_BASE_URL` is set, export it as `LITELLM_API_BASE`, `OPENAI_API_BASE` and
   `ANTHROPIC_API_BASE`.
2. For each entry in `agent_launch_plan()`, then each domain agent: `<SAFE>_PORT=${<SAFE>_PORT:-<default>}`, and
   rewrite `<NAME>_AGENT_URL=http://127.0.0.1:<port>/` into `.env`.
3. When the lens has a connector gateway: rewrite `GATEWAY_URL` from `GATEWAY_PORT` (10100) and start
   `python -m a2a_mcp.gateway` first, logging to `logs/gateway.log`.
4. Launch each agent:
   `PYTHONPATH=src uv run --env-file .env src/a2a_mcp/agents/__main__.py --agent-card agent_cards/<safe>_agent.json --port $PORT > logs/<safe>.log 2>&1 &`.
5. **Readiness gate** (`RS/readiness_gate.sh`):
   - polls each agent's `/.well-known/agent-card.json` for up to `AGENT_READY_TIMEOUT` (90 s);
   - polls the gateway's `/ready`, when there is one, for as long;
   - polls `SPICE_HTTP_URL/v1/ready` for up to `SPICE_READY_TIMEOUT` (180 s).

   The gate never fails the start.
6. Run `PYTHONPATH=src uv run --env-file .env uvicorn app.main:app --host 0.0.0.0 --port 8000`, the chat bridge, in
   the foreground of `run.sh`. The bridge imports the runtime's A2A client, hence `PYTHONPATH=src`.

### 7.5 Each agent process (`RS/src/a2a_mcp/agents/__main__.py`)

1. Load the A2A 1.0 card, resolving `${env:…}` in its `supportedInterfaces` URL (falling back to its own port).
2. `get_agent(card)`:
   - the Orchestrator and Data Retrieval are imported explicitly;
   - every other agent is imported by convention: module `a2a_mcp.agents.<safe>`, class = the card name's letters,
     digits and underscores.
3. Build a Starlette app from a2a-sdk 1.2's routes: `create_agent_card_routes(card)` and
   `create_jsonrpc_routes(handler, rpc_url="/")`. The handler is `StopOnDisconnectRequestHandler` (a
   `DefaultRequestHandler` with `GenericAgentExecutor(agent)` and an `InMemoryTaskStore`), which cancels the task
   through `on_cancel_task` when the caller disconnects.
4. `uvicorn.run(host=0.0.0.0, port)`. On shutdown, `agent.close()`.

| Process | Port |
|---|---|
| bridge | 8000 |
| spiced HTTP/MCP | 8090 |
| spiced Flight | 50051 |
| Orchestrator | 10101 |
| Data Retrieval | 10102 |
| Utility | 10103 |
| Document | 10104 |
| Dashboard | 10105 |
| domain agents | 10106 onward |
| connector gateway | 10100 (only with connectors) |

---

## 8. Stage 7: one chat request, end to end

### 8.1 Beam → bridge

The request is `POST /chat/mcp` (`RS/app/routers/chat.py`). Its body is `MCPChatRequest`:

```json
{ "prompt": "…", "assistant_id": "…", "conversation_id": "…", "user_id": "…",
  "turn_id": "…", "auth_token": "…", "memory": { … },
  "resume": { "resume_state": "<the lead's task id>", "answers": [ { "id": "<call id>", "status": "resolved", "payload": { … } } ] } }
```

- **Header fallbacks.** `X-Assistant-Id`, `X-User-Id` and `X-Turn-Id` are used when the body lacks them.
  `Authorization: Bearer` is the *primary* token source; the body's `auth_token` is the fallback.
- **Conversation id.** A missing `conversation_id` gets a new uuid.
- **`resume`** is present only when the user is answering a paused turn (§8.5).
- **The A2A call.** The bridge loads the Orchestrator's card, points its interface at `ORCHESTRATOR_AGENT_URL`, and
  streams through the runtime's one A2A client (`common/a2a_client.stream`, a2a-sdk 1.2 `create_client`), with a
  120 s timeout (`BRIDGE_CALL_TIMEOUT_S`) and `acceptedOutputModes: ["text/plain"]`:
  - the message has `role=user`, one text part, and `contextId=conversation_id`;
  - its `metadata` carries `{assistant_id, user_id, turn_id, auth_token, memory}`;
  - with `resume`, it continues the paused task (`taskId` = `resume_state`) and carries each answer as an ADK
    function response to the call it answers (§8.5).
- **Stop.** When Beam closes the stream, each hop's request handler cancels its task (`on_cancel_task`), so the
  Orchestrator and the agents it asked stop too.

### 8.2 Bridge → SSE frames

| A2A event | SSE frame |
|---|---|
| Artifact with `metadata.sources` | `{"type":"sources","sources":[…]}` |
| Artifact text (the answer) | `{"type":"content","delta":…}` (link-filtered) |
| Status `INPUT_REQUIRED` with ADK `adk_request_confirmation` calls | its message as `{"type":"content","delta":…}`; the end frame gets `"input_required":{"requests":[<each call's card, by its id>],"resume_state":"<task id>","message":"…"}` |
| Status, `kind=tool_call` | `{"type":"tool_call","name","arguments"}`, then its text as progress |
| Status text with a `kind` (progress) | `{"type":"content","delta":…,"progress":true}` |
| Status text without `kind` | `{"type":"content","delta":…}` (link-filtered) |
| Exception | `{"type":"content","delta":"Error: …"}`; on a `resume`, "That question could not be continued…" |
| End | `{"type":"end","content":""}`, plus `input_required` when the turn paused (lens-studio keeps the end frame's keys) |

The Orchestrator labels every status it sends with a `kind`, so its status text is all progress; the answer arrives
only in the artifact, whole.

- **Keep-alive.** After `SSE_KEEPALIVE_SECONDS` (15) of silence the bridge sends `: keepalive`.
- **Link filter.** It removes markdown links to `sandbox:`, `/mnt/data` or local `.pdf|docx|xlsx|pptx|eml|xml`
  paths and keeps the label. Real files reach the user through the object store, not through links.

### 8.3 Executor → agent

`GenericAgentExecutor` reads the metadata and calls
`agent.stream(query, context_id, task_id, assistant_id=, memory=, user_id=, turn_id=, auth_token=, accepts_data=, inputs=, step_id=, …)`,
also passing `export_text` when the request carries it, and `answers` (ADK function responses, via ADK's A2A part
converter) when the message continues a task that paused for the user. It then maps the events the agent yields:

| The agent yields | The executor emits |
|---|---|
| a final event | an artifact named `<agent>-result`, sources in `artifact.metadata`, a data part when the caller accepts JSON; then `COMPLETED` |
| `require_user_input` | `INPUT_REQUIRED`; the status message carries the text, the data part (missing records) and the `adk_request_confirmation` calls the turn waits on |
| anything else | a `WORKING` status, carrying `kind`, `tool` and `arguments` |
| an exception | an artifact *"\<agent\> could not complete this request: …"*, then `FAILED` |

Details: [agents.md §2.3](agents.md#23-the-server-and-the-module-contract).

### 8.4 The Orchestrator (`RS/src/a2a_mcp/agents/orchestrator_agent.py`)

The Orchestrator is a lead agent: one ADK tool-use loop that answers itself when it can and otherwise asks other
agents. Full detail is in [agents.md §2.5](agents.md#25-how-the-orchestrator-answers-a-question).

1. **Instruction.** `prompts/lead.md`, the `## Lens context` baked in at export, and the `## Playbooks` list (name
   and description of each job). The context plugins add `RULES.md`, the full memory block with the user's answer
   format, and the current date.
2. **Tools.** One `ask_<agent>` per card in `agent_cards/` (its description built from the card by
   `contracts.tool_description`), `read_playbook` when the lens has playbooks, and `ask_user`.
3. **Asking an agent.** Each call carries a brief (`objective`, `output`, `context`, `scope`, `attach`,
   `reply_directly`) and becomes one A2A task (`orchestration/a2a_transport.py`):
   - the brief as text, with any attached answers under `ATTACHED`;
   - attached records as a `magnify/records` data part;
   - metadata: identity, the **reduced** memory, `turn_id` (the lead's task id when Beam sent none), `step_id` (the
     result id, `r1`, `r2`, …), and `export_text` when it applies;
   - a 480 s timeout, and `acceptedOutputModes` with JSON, so the Data Retrieval Agent returns its rows as a data
     part.

   Independent asks in one model response run at the same time. Each agent's progress and tool calls are relayed
   live.
4. **Reading results.** An answer comes back with its result id. `needs_records` means the agent lacks records:
   the lead asks the Data Retrieval Agent, then asks the agent again with that result attached. A failed agent is
   reported as unable to answer, never as "no data".
5. **Caps.** `MAX_AGENT_CALLS` (6) asks and `MAX_LEAD_LLM_CALLS` (8) model calls per turn. A turn stopped by a cap
   or an error still answers: "I could not finish this request…", plus what was found.
6. **The answer.** With `reply_directly`, the one agent's answer goes to the user unchanged and no further model
   call is made. Otherwise the lead writes the reply from the results.
7. **Files.** If the Document Agent was asked and `document_delivery.delivered_files(assistant_id, conversation,
   turn_id)` lists nothing for the turn, a note is appended: "no file was produced this time".
8. **Citations.** Sources from every result are merged and de-duplicated (tables by `table:<source_name>`, passages
   by `chunk_id` or `doc_id#page`), the highest score wins, sorted by score.

### 8.5 Pausing for the user, and resuming

A turn pauses when the lead calls `ask_user`, or when a domain agent's connector call needs an approval or a
sign-in. Every pause is ADK's tool confirmation; full detail is in
[agents.md §2.6](agents.md#26-pausing-for-the-user-and-resuming).

1. The asking tool calls `request_confirmation(hint, payload)`, with the card as its payload; ADK pauses the turn and
   keeps its session in memory (`PAUSE_TTL_S`, 24 h). A domain agent's task ends `INPUT_REQUIRED` with its
   `adk_request_confirmation` calls; the lead waits on it the same way and ends its own task `INPUT_REQUIRED` with
   every question it waits on.
2. The bridge sends one `input_required` frame: each call as a card, by the call's id (`kind` `confirm`, `auth` or
   `form`, with its `title`, `message` and `action`, `url` or `schema`), and the lead's task id as `resume_state`.
3. **Beam** (separate repo) keeps `{requests, resume_state, message}` with the conversation
   (`conversations.orchestrator_state`, lens-studio `services/chat.py`), saves the turn with the question as its
   response, and returns the pending request with the history. Its chat shows the cards
   (`features/chat/InputRequestCard.jsx`): form fields from the schema; for an approval, the action's preview, Edit
   to change its fields in a typed form, Approve / Deny and an optional reason (approvals with the same `group` as
   one ticked list); for a sign-in, a "Sign in to X" button that opens the link in a popup.
4. **The answer** is a new `POST /chat/mcp` with
   `resume: {resume_state, answers: [{id, status: "resolved" | "cancelled", payload}]}`. `payload` is the form's
   values, `{approved, edits?, reason?}` for an approval, or `{}` for a sign-in.
5. The bridge continues the lead's task with the answers as function responses. The lead sends each agent its
   answers on the agent's paused task; ADK runs each approved call again, once, with the user's edits, and a declined
   one reports the decline to the agent's model. A task that is no longer waiting refuses a second answer.

---

## 9. Conversation memory

`RS/src/a2a_mcp/common/memory.py`, rendered by `MemoryPlugin` (`common/plugins.py`).

- **The envelope** comes from Beam. The bridge passes it through without reading it:

  ```
  v, summary, summary_covers, turns[{role, content, n}], preferences, prior_tool_calls[{tool, arguments}],
  agent_profile[{kind, conclusion}], procedural_memory{answer_format, verbosity}, recalled_turns, episodic_recall
  ```

  Schema version 1. A newer version only logs a warning.
- **`render_memory_block(memory, include_turns=True, tools=None)`** produces `## Conversation context — REFERENCE ONLY`:
  - the summary, the verbatim turns, and the recalled turns;
  - preferences and profile facts;
  - prior tool calls, framed as "RE-RUN them, don't trust old results", kept only for the tools the reading agent
    has (`tools`);
  - the rules.

  A malformed envelope renders as `""`.
- **Who sees what:**
  - the Orchestrator's session holds the full envelope, and `MemoryPlugin` adds the block to its instruction on
    every model call;
  - every other agent receives `reduce_for_subagent(memory)` in the request metadata: `preferences`,
    `prior_tool_calls`, `agent_profile`, `procedural_memory` and `v`. Sub-agents never see the chat turns;
  - the lead's `attach: ["turn:<n>"]` copies an earlier answer word for word from the envelope's `turns`;
  - the frozen Data Retrieval Agent prepends the reduced block to its query itself
    (`with_memory(query, memory, include_turns=False)`).
- **Response preferences.** `MemoryPlugin` appends "How this user wants every answer written:" with
  `response_preference_instructions(memory)` (prose, bullets, table, json, verbosity, max sentences). That instruction
  is the whole mechanism: no step checks or rewrites the answer afterwards.
- **Never store memory on the agent instance.** Instances are shared across users.

---

## 10. The agents at runtime

| Agent | Connects to | Key behaviour | Log |
|---|---|---|---|
| **Orchestrator** | every other agent, over A2A | <ul><li>The lead's tool-use loop: `ask_<agent>`, `read_playbook`, `ask_user` (§8.4).</li><li>Caps on asks and model calls.</li><li>Seals and resumes paused turns (§8.5).</li></ul> | `logs/orchestrator.log` |
| **Data Retrieval** (frozen) | Spice MCP over StreamableHTTP (`SPICE_MCP_URL`, `X-API-Key`, `x-assistant-id`) | <ul><li>One pooled toolset per assistant (LRU, 32).</li><li>The dataset and schema context is fetched into the prompt at build time and re-checked every 30 s, with a keep-alive ping every 120 s.</li><li>Some tools are withheld, and it adds `list_uploaded_documents`.</li><li>SQL repair, row caps and a budget of 30 tool calls per turn.</li><li>An optional answer-review pass.</li><li>Returns `sources`: passages, and tables as `type: data_source`; and its rows as a data part when the caller accepts JSON.</li></ul> | `logs/data_retrieval.log` |
| **Utility** | in-process | A `LensAgent` with ADK wrappers around `calendar`, `currency`, `metals`, `policy_rates` and `web_search` (see [tools.md §2](tools.md#2-built-in-tools)). Adding a file to the knowledge base is a file-store connector's `ingest_document` ([mcp.md §2.7](mcp.md)). | `logs/utility.log` |
| **Document** | office engine, stdio MCP subprocess (`/opt/office-mcp/bin/python`) | <ul><li>A `LensAgent`. Every engine tool is wrapped. A produced file is uploaded to `chat-downloads/<assistant>/<conversation>/<turn>/<file>` in `OBJECT_STORE_GOLD_ZONE_BUCKET_NAME`, and the local file is deleted.</li><li>Re-generating the same file name replaces the earlier copy; different names get `_2…`.</li><li>Attached content (`export_text`) is copied into Word and PDF files exactly.</li><li>When every file tool it tried failed, it answers "No file was made" with the error.</li></ul> | `logs/document.log` |
| **Dashboard** | Beam (`BEAM_API_URL`) and Superset MCP (`SUPERSET_MCP_URL`) | <ul><li>Needs `assistant_id` and the user's token.</li><li>Gets a 10-minute Superset grant from Beam for each request, opens and closes a per-request toolset, and registers each generated chart with Beam (`/turn-charts`) in a callback.</li><li>`add_chart_to_dashboard` is offered only to manage-level users.</li><li>Removes Superset links from the answer.</li></ul> | `logs/dashboard.log` |
| **Domain agents** | records handed with the request; their own tools in-process; their connectors through the gateway | <ul><li>A `DomainAgent`: its tools, the analysis operations, and its connector tools ([agents.md §4.3](agents.md#43-how-a-domain-agent-runs)).</li><li>Asks no other agent.</li><li>Pauses for missing records (`magnify/needs`), or for the user's approval or sign-in (ADK tool confirmation).</li></ul> | `logs/<safe>.log` |
| **Connector gateway** | each connector's MCP server: the provider's hosted server with the user's brokered token (`remote`), Magnify's Jira and Confluence servers in-process (`lens`), or a stdio server from `mcp_config.json` (`stdio`) | <ul><li>Lists and calls each agent's allowed connector tools, as the requesting user.</li><li>Answers `needs_confirmation` for a write under `confirm`, and `sign_in` when the user is not linked ([mcp.md §2.5](mcp.md#25-at-runtime-the-connector-gateway-rssrca2a_mcpgateway)).</li></ul> | `logs/gateway.log`, `logs/gateway_audit.jsonl` |

Every ADK agent runs through `AgentRunner.run_stream`:

- a fresh `InMemorySessionService` session per turn, `<context_id>:<task_id>`, seeded with the request's state and
  deleted afterwards (a domain agent reads the final state first, to see what its tools recorded);
- an ADK `App` with the context plugins (rules, memory, clock; the Data Retrieval Agent has rules only);
- streaming in SSE mode, with `max_llm_calls` for the Orchestrator;
- the events it yields: `final_result`, `tool_call` and `thought`.

The model is `common/llm.model_name(role)`: `LLM_MODEL_LEAD` for the Orchestrator when it is set, otherwise
`LLM_MODEL` (default `gpt-4o`), prefixed with `LLM_PROVIDER/` unless it already contains `/`.

---

## 11. Files, charts and citations: how the user sees them

| Output | Produced by | Delivered via | Shown by Beam from |
|---|---|---|---|
| Answer text | the Orchestrator: its own reply, or one agent's answer forwarded as it is | SSE `content` frames | the stream |
| Citations | Data Retrieval (and any agent returning `sources`) | merged by the Orchestrator, SSE `sources` frame | the stream |
| Tool calls | every ADK agent (`to_a2a_event`) | SSE `tool_call` frames | stored by Beam for replay on later turns (`prior_tool_calls`) |
| Files | Document Agent | object store `chat-downloads/<assistant>/<conversation>/<turn>/` | listing that prefix — never from links in the text |
| Charts | Dashboard Agent | Superset, registered with Beam `/turn-charts` | Beam's chart registry for the turn |
| Questions, approvals, sign-ins | the Orchestrator's `ask_user`; a domain agent's connector call | SSE `input_required` frame | an input card under the answer, kept with the conversation until answered |

---

## 12. Environment variables inside the image

| Group | Variables |
|---|---|
| LLM | `LLM_PROVIDER`, `LLM_MODEL`, `LLM_MODEL_LEAD` (the Orchestrator's model; empty → `LLM_MODEL`), `LLM_BASE_URL`, `OPENAI_API_KEY` / `ANTHROPIC_API_KEY`. Data Retrieval only: `LLM_TEMPERATURE`, `LLM_EXTRA_BODY`, `LLM_ENABLE_THINKING` |
| Spice and tenancy | `ASSISTANT_ID`, `SPICE_API_KEY`, `SPICE_MCP_URL`, `SPICE_HTTP_URL`, `SPICE_TENANCY_MODE`, `ICEBERG_*`, `MILVUS_*`, `NEO4J_*`, `SPICE_NEO4J_SCOPE_LABEL`, `EMBEDDINGS_*`, `RERANKER_*`, `MAGNIFY_LENS_DECRYPTION_KEY`, and Data Retrieval tuning (`MAX_TOOL_ROUNDS`, `SQL_MAX_RESULT_ROWS`, `ANSWER_REVIEW`, …) |
| Beam | `BEAM_API_URL`, `SUPERSET_MCP_URL`, `DASHBOARD_AGENT_TOOLS`, `LENS_ID`, `CHAT_DB_URL` (declared, not yet used) |
| Object store | `OBJECT_STORE_ENDPOINT`, `OBJECT_STORE_ACCESS_KEY`, `OBJECT_STORE_SECRET_KEY`, `OBJECT_STORE_SECURE_FLAG`, `OBJECT_STORE_GOLD_ZONE_BUCKET_NAME` (`MINIO_*` fallbacks) |
| Sign-in sources and Keycloak | `VITE_KEYCLOAK_URL`, `VITE_KEYCLOAK_REALM`, `VITE_MCP_CLIENT_ID`, `BEAM_PUBLIC_URL` |
| Tools | `TAVILY_API_KEY`, `TAVILY_API_BASE_URL`, `TAVILY_SEARCH_DEPTH`, `TAVILY_MAX_RESULTS`, `OPEN_ERAPI_BASE_URL`, `CURRENCY_HTTP_TIMEOUT`, `GOLD_API_BASE_URL`, `METALS_HTTP_TIMEOUT`, `BIS_API_BASE_URL` |
| Office | `OFFICE_MCP_PYTHON`, `OFFICE_MCP_ENTRYPOINT`, `WATERMARK_TEXT`, `BRAND_LOGO_URL`, `UPLOAD_STRATEGY` |
| Wiring | `<SAFE>_PORT`, `<NAME>_AGENT_URL` (rewritten by `run.sh`), `ORCHESTRATOR_AGENT_URL`, `GATEWAY_PORT`, `GATEWAY_URL` |
| Pause and resume | `PAUSE_TTL_S` (generator default, 24 h); a paused turn waits in memory, so it does not survive a restart |
| Timeouts and logging | `SSE_KEEPALIVE_SECONDS`, `AGENT_READY_TIMEOUT`, `SPICE_READY_TIMEOUT`, `LOG_LEVEL` |

The generator-side defaults for all of these live in `services/a2a/config.py`. The values a deployment must
supply are documented in the zip's `.env.example`.

---

## 13. Debugging, stage by stage

| Symptom | Look at |
|---|---|
| Analysis stuck or failed | `docker compose logs -f analysis-worker`; `lens.analysis_progress`; re-run one pass with `/analysis/passes/{name}/rerun` |
| Generate System warnings | `lens.build_result.warnings` (each failed item is listed by name); `docker compose logs -f build-worker` |
| Test connection fails for MCP | Run the `server_spec()` command by hand with the same env; check the type's probe in `_validate_mcp` |
| Export 400 | No analysis result: run the analysis first |
| Publish failed | `lens.publish_result.error`; Harbor credentials in `.env` |
| Container exits at start | `startup.sh` fail-closed checks (missing `MILVUS_PARTITION`, `ICEBERG_*`, …) |
| An agent never answers | `logs/<safe>.log`; `curl localhost:<port>/.well-known/agent-card.json`; the card's URL variable in `.env` |
| The Orchestrator never asks an agent, or asks the wrong one | `logs/orchestrator.log` (each ask and its result); that agent's card text (`agents.yaml`, or the domain card renderer), which becomes its `ask_<agent>` tool description (`contracts.tool_description`); `prompts/lead.md`. The routing eval measures it ([agents.md §5](agents.md#5-evals)) |
| An answer says an agent could not answer | The agent raised an exception, timed out (480 s) or is down. See its log |
| "I could not finish this request within the steps one answer may take" | The turn hit `MAX_AGENT_CALLS` or `MAX_LEAD_LLM_CALLS`, or the lead's loop failed (`logs/orchestrator.log`) |
| "That question has expired" / "That question could not be continued" | The paused turn is older than `PAUSE_TTL_S`, or the lens restarted since it paused |
| Promised file missing | `logs/document.log`; object-store credentials; whether `turn_id` was sent by Beam (without it, files land under the orchestrator's task id) |
| No charts | `BEAM_API_URL` / `SUPERSET_MCP_URL` unset, or no bearer token on the request |
| Jira, Gmail, … shows the "Sign in" card every time | `auth_token` not forwarded by Beam, or the Keycloak broker token exchange is failing (`logs/gateway.log`) |
| A connector tool is missing from a domain agent | Its binding's tool filter or `write_policy: workflow_only`; `GET /agents/<safe>/tools` on the gateway; `logs/gateway.log` |
| Domain tool returns `ModuleNotFoundError` | A library tool imports a package missing from the image's `pyproject.toml` ([tools.md §3.3](tools.md#33-adding-a-library-tool)) |

---

## 14. Known gaps across the flow (not yet fixed)

- `turn_id` falls back to the Orchestrator's task id when Beam sends none. Files then land under a key Beam does
  not list.
- When the lens has one, the RDBMS decryption key is in the manifest default, and so in the image label.
  `spice_rdbms_catalogs.py` logs the decrypted spicepod at INFO.
- MCP credentials sit in plaintext in `mcp_config.json`.
- The lead's final answer arrives whole, not streamed.
- A paused turn is verified through the bridge, but not yet end to end in a running Beam
  ([agent_runtime_plan.md §10](../agent_runtime_plan.md#still-to-do)).
- The tool, MCP and agent-specific gaps are listed at the end of [tools.md](tools.md), [mcp.md](mcp.md) and
  [agents.md](agents.md).
