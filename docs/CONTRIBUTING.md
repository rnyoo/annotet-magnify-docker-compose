# Contributing to Magnify

Start here when you are new to the codebase. Code layout is in
[backend/README.md](../backend/README.md); the exported runtime is described in
[backend/services/a2a/README.md](../backend/services/a2a/README.md). How a lens flows end to end, and how to
add an agent, tool or MCP source: [docs/a2a/](a2a/README.md).

---

## 1. The mental model

**Magnify** is a Studio app. An SME describes a domain, uploads documents and connects data sources; Magnify
runs a 12-pass LLM analysis, then builds and exports a runnable agentic system.

- **Build time** (this repo): a FastAPI backend with queue workers. The React frontend lives in its own
  repository, `annotet-magnify-ui`.
- **Runtime** (the export): every lens exports as an **A2A + Spice** image — an orchestrator, fixed default
  agents (data retrieval, utility, document, dashboard), one agent per connected MCP source and one per domain
  agent the analysis designed, plus the Spice data engine and a FastAPI chat bridge. Magnify is the factory,
  not the runtime.

**Beam** hosts the exported images (pulled from Harbor). It is a separate product.

---

## 2. Run it

```bash
cp env-examples/backend.env .env       # fill in every blank "secret" value
docker compose up -d --build           # db, app, analysis + build workers, frontend
docker compose ps
```

| Service | URL |
|---|---|
| API (`app`) | http://localhost:8008 (OpenAPI at `/docs`) |
| Frontend | http://localhost:5174 |
| Postgres | localhost:5436 |

The `app` container runs `alembic upgrade head` on start. Keycloak, Harbor and Redis come from the shared
`annotet` stack (the compose network and the `kc-themes` volume are external). Magnify uses the one `redis`
that Beam and Magnify share (`REDIS_HOST=redis`), not a Redis of its own.

**Anthropic key**: per user in the UI (Setup, encrypted at rest), or a global fallback in `.env`
(`ANTHROPIC_API_KEY`). `GET /api/v1/api-keys/global-check` reports whether the global key is loaded.

**Smoke test**: create a demo lens from the home screen and wait for it to complete.

**Logs**: `docker compose logs -f app` (or `analysis-worker`, `build-worker`).

---

## 3. Where code goes

- Endpoint in `backend/routers/`, its logic in `backend/services/`; request/response models in
  `backend/schemas/`; tables in `backend/models/` plus an Alembic migration.
- Prompts in `backend/prompts/<area>/`: the text in `.md` files, the builder that fills its `__NAME__`
  values in the `.py` beside it. Lens agent prompts: `backend/services/a2a/runtime_src/src/a2a_mcp/prompts/`.
- Model-call settings (tier, max_tokens, timeout, retries) in `backend/core/llm_profiles.py`.
- Defaults in `backend/core/defaults.py`; required settings in `backend/core/config.py` and
  `env-examples/backend.env`.
- What the exported lens contains: `backend/services/a2a/` (shipped code is real files in `runtime_src/`).

Frozen — do not edit: `services/a2a/agents/data_retrieval_agent.py`, `services/a2a/spice_*.py`, and the
frontend from this repo.

---

## 4. Things to know before your first change

### 4.1 Long jobs run on queue workers
Analysis, Generate System (build) and publish are queued on Redis and run by their workers. The API returns
202 and the frontend polls `/analysis/status`, `/build-system/status` or `/publish/status`. Each worker marks
its own interrupted jobs `failed` when it restarts. Demo lenses run inside the API process; the API marks them
failed on start if they were left `analyzing` for over 15 minutes.

Before rebuilding containers, check nothing is running:

```bash
docker compose exec -T db psql -U magnify -d magnify -c \
  "SELECT id, name, status, build_status, publish_status FROM lenses
   WHERE status='analyzing' OR build_status='building' OR publish_status='publishing';"
```

### 4.2 Per-tier LLM config
`backend/core/llm.py` resolves provider and model per tier (`small` / `mid` / `large`) from
`LLM_PROVIDER[_TIER]`, `LLM_MODEL[_TIER]`, `LLM_BASE_URL[_TIER]`. Default: Anthropic with the user's key.
OpenAI-compatible local models work through the openai adapter (`LLM_PROVIDER_LARGE=openai`,
`LLM_BASE_URL_LARGE=http://host.docker.internal:11434/v1`).

### 4.3 Export always ships the A2A + Spice runtime
`GET /export` and publish both go through `services/a2a/lens_export.py`. A lens analysed before the runtime was
stamped at the end of analysis is stamped on export.

### 4.4 Changing generated runtime code
Edit the file under `backend/services/a2a/runtime_src/`; values Magnify fills in are `__TOKEN__`s. Run
`python -m pytest backend/tests -q`, then build one lens and chat with it: the runtime only really runs inside
an exported image.

---

## 5. Common workflows

### 5.1 Add an endpoint
1. Route handler in the right router, with request/response models from `schemas/`.
2. Logic in a service function; the router only validates, calls it and returns.
3. New router file: register it in `backend/main.py`.
4. Check it in `/docs` (or `curl -s localhost:8008/openapi.json | jq '.paths | keys'`).

### 5.2 Tighten a prompt
Edit the `.md` file: `backend/prompts/analysis/<pass>.system.md` for an analysis pass, `backend/prompts/build/`
for Generate System, `critique/`, `evals/`. A `__NAME__` in the text is a value its builder (the `.py` beside
it) supplies; renaming one means changing both. For a lens agent, edit
`backend/services/a2a/runtime_src/src/a2a_mcp/prompts/<agent>.md`. Re-run a demo lens to compare output.

### 5.3 Change a model call's budget or timeout
Edit its profile in `backend/core/llm_profiles.py`; the call site does not change.

### 5.4 Add a DB column
1. Add the column on the model in `backend/models/`.
2. `alembic -c backend/alembic.ini revision --autogenerate -m "<what changed>"`, review the file.
3. Restart `app` (migrations run on start). `tests/test_alembic_single_head.py` fails if two heads exist.

### 5.5 Debug a failed build
1. `lens.build_result.warnings` (DB) lists each failed item by name, e.g. `codegen[tool/InvoiceParser]: ...`.
2. `docker compose logs -f build-worker | grep -E "codegen|spec"`.
3. Re-run Generate System: per-item retries often rescue transient failures.

---

## 6. Tests and lint

```bash
python -m pytest backend/tests -q      # repo root or backend/; needs no .env
uvx ruff check backend                 # config in backend/pyproject.toml
```

The PowerPoint engine tests run where `python-pptx` is installed (the engine has its own venv in the image)
and are skipped elsewhere.

---

## 7. If it broke

| Symptom | First thing to check |
|---|---|
| Build hangs (no progress for >5 min) | `docker compose logs -f build-worker \| tail -100`; is the LLM provider up? |
| "could not parse JSON" | Per-item retry usually rescues it; otherwise check the provider for an outage or rate limit. |
| Job stuck in `analyzing` / `building` / `publishing` | Restart that worker: it fails its interrupted jobs on start. Or `UPDATE lenses SET build_status='failed' WHERE id='<uuid>';` |
| Migrations fail on start | `docker compose logs app \| grep alembic`; two heads means two migrations share a parent. |
| Anthropic key not picked up | `GET /api/v1/api-keys/global-check`; set `ANTHROPIC_API_KEY` in `.env` and restart. |
| App will not start: settings validation error | A required key is missing from `.env`; compare with `env-examples/backend.env`. |
| Exported lens fails at runtime | Logs inside the lens container (`logs/<agent>.log`); runtime code is `backend/services/a2a/runtime_src/`. |

When you hit a new failure mode, add a row here.
