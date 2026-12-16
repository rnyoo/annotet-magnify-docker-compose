# How a lens is built: from analysis to a running container

This doc explains how Magnify generates a lens: what each job does, how the files are put together, and how the
result starts. [files.md](files.md) tells you where code lives; this one tells you how the pieces are produced.

Paths are relative to `backend/`. `RS/` stands for `backend/services/a2a/runtime_src/`. The examples come from the
oracle2 lens and its domain agent, the Order Hotspot Analyst Agent.

Related: [files.md](files.md) · [overall_flow.md](overall_flow.md) · [agents.md](agents.md) · [tools.md](tools.md)

---

## The short version

- Models write JSON, and only during analysis. No model writes a lens's code.
- Every publish generates all the files again. Nothing is patched into an existing file.
- The files are one Python dict, `{path: text}`. Each step adds entries; the dict becomes a zip, then a Docker image.

```
Analysis            Generate System       Publish                   Install
stage outputs   →   Agent, Tool rows  →   files dict → zip →        image + .env →
saved in the DB     saved in the DB       Docker image → Harbor     startup.sh → run.sh
```

To see one lens followed through every phase, go to the [worked example](#worked-example-oracle2-from-problem-statement-to-running-lens).

---

## 1. The jobs

`docker-compose.yml` runs three containers from one backend image: `app`, `analysis-worker` and `build-worker`.

| Action | Route | Redis queue | Worker runs |
|---|---|---|---|
| Analysis | `routers/new_analysis.py` | `ANALYSIS_GENERATION_QUEUE` | `process_lens` → `runner.run` |
| Generate System | `routers/build_system.py` | `BUILD_GENERATION_QUEUE` | `process_build` → `build.build` |
| Publish | `routers/export.py` | `PUBLISH_GENERATION_QUEUE` | `process_publish` |

A route only pushes a small JSON job:

```python
await redis.rpush(settings.ANALYSIS_GENERATION_QUEUE, json.dumps(
    {"lens_id": str(lens.id), "mode": QUEUE_MODE, "phase": phase, "starts": starts}))
```

A worker in `workers/worker.py` moves the job from the generation list to the processing list with `brpoplpush`, and
removes it when done, so a job is not lost if a worker dies. `workers/build_worker.py` runs the build and publish
consumers together.

---

## 2. Analysis: stages write JSON

`services/new_analysis/stages.py` has one table, `STAGES`:

```python
Stage("intents", "Intents", ("jobs", "domain", "clarified"), "intents"),
#      name      label       reads (earlier outputs)          main output field
```

A stage is either a prompt, `prompts/new_analysis/<name>.system.md`, or a Python function (`code=`). A prompt stage can
also have a `finish` function that works on the model's output, as `workflow`, `tools` and `scorecard` do.

| Phase | Stages | Then |
|---|---|---|
| Discover | `jobs` (prompt); `needs`, `connect` (functions); `refine` (function, only when refining) | Waits for sources |
| Clarify | `points`, `clarify` (functions) | Waits for the user's answers |
| Design | `domain`, `classes`, `labels`, `intents`, `workflow`, `tools`, `org`, `scorecard` (prompts) | Calls `build.build(final=False)` |

- **Order:** it comes from `reads`, not from a fixed list. When `domain` finishes, `classes`, `labels` and `intents` are
  all ready, so `services/new_analysis/runner.py` runs them together with `asyncio.gather`.
- **Saving:** each result is an `AnalysisStage` row with `status`, `output` and `inputs`.
- **Re-running:** a prompt stage whose inputs have not changed is kept. If it does run again, it gets its previous
  output to reconcile, and the user's edits are kept.

### Where each stage ends up

| Stage | Reaches the lens as |
|---|---|
| `jobs` | Playbooks, and the policies in `RULES.md` |
| `points`, `clarify` | The Clarified section of `RULES.md` |
| `connect` | The Settings section of `RULES.md`, and the playbooks |
| `domain` | `magnify/entities.json` and `README.md` |
| `intents` | `magnify/intents.json`, `README.md`, and the playbooks' examples |
| `workflow` | `Agent` rows, then each domain agent's files; also the playbooks |
| `tools` | `Tool` rows, then each tool's module |
| `classes`, `labels`, `org`, `scorecard` | Result tabs in Magnify only; no file in the lens |

---

## 3. Generate System: JSON becomes rows

`services/new_analysis/build.py` turns the design into `Agent`, `Tool` and `AgentConnector` rows. Rows edited in Studio
are kept.

| Call | When | Result |
|---|---|---|
| `build(db, lens, final=False)` | End of the Design phase | Rows marked `spec_ready`, with no tool code |
| `build(db, lens, final=True)` | Generate System | Rows marked `code_generated`, and `lens.build_status = "complete"` |

Generate System does not build the project. It stores each tool's and agent's code on its row, which the publish gate
checks. The project itself is built at Publish or Export.

A tool's spec, here `ComputeStuckScheduledLines` (shortened):

```json
{"op": "classify",
 "source": {"retrieved": "order lines from BIP file excluding invalid records"},
 "logic": "Flag each order line as stuck in scheduled status if line status is NOT_STARTED and ...",
 "params": {"scheduled_stuck_age_days": {"default": 1}}}
```

`services/build/tool_mapping.py` maps a tool onto a library tool, here `classify`. An agent's prompt is built by
`build._prompt` from its role, jobs and steps.

---

## 4. Publish: building the files

### The gates

`lens_export.require_analysis` and `require_publishable` return 409 unless the analysis exists, Generate System has
finished, and every domain agent has its prompt, skills and tools. The route checks them, and the worker checks again
in case a build started in between. `GET /export` builds the same zip and returns it as a download.

### The dict

`services/a2a/spice_project_builder.py`, `build_spice_zip` (shortened):

```python
files = {
    "README.md": render_readme(lens, entities_payload, intents_payload),
    "pyproject.toml": render_pyproject(bool(rdbms_files)),
    ".env.example": render_env_example(bool(rdbms_files)),
    "Dockerfile": render_dockerfile(manifest_yaml, mcp_sources),
    ".dockerignore": render_dockerignore(),
    "startup.sh": render_startup_sh(),
    "spicepod.template.yaml": render_spicepod_yaml(),
    ...
}
files.update(render_metadata_json(entities_payload, intents_payload))
files.update(get_mcp_config_files(read.data_sources(db, lens), lens, db))
files.update(render_a2a_runtime_package(lens_context=lens_context, domain_agents=domain_runtime_agents(lens, db),
                                        connectors=connector_specs(mcp_sources), rules=rule_files,
                                        playbooks=playbook_files, lens_page=lens_slug(lens.name)))
files.update(rdbms_files)
```

The office engine and the fonts are raw bytes, so they stay out of `files`. Everything is written with
`zipfile.writestr`.

`render_a2a_runtime_package` in `services/a2a/templates/package.py` lists every runtime file: `run.sh`, the gateway, the
agent cards, the shared modules, prompts, rules and playbooks, the agents, orchestration, tools, the FastAPI bridge,
and finally the domain package. Ports and URL variables come from one plan, `agent_launch_plan()`, so a card always
matches `run.sh`.

### From template to file

`services/a2a/render.py` reads a file from `RS/`, and `fill()` in `core/templates.py` replaces each `__TOKEN__` in one
pass. A token with no value, or a value with no token, raises `KeyError`, so a mismatch fails the publish instead of
shipping a broken lens. Most files have few tokens or none, so they ship nearly as written.

The template, `RS/per_agent/domain_agent.py`:

```python
class __CLASS__(DomainAgent):
    def __init__(self):
        super().__init__(__NAME__, "__PROMPT_NAME__", [__TOOL_LIST__], description=__DESCRIPTION__,
                         gateway_agent=__GATEWAY_AGENT__, guides=__CONNECTOR_GUIDES__)
```

The result in the oracle2 image:

```python
class OrderHotspotAnalystAgent(DomainAgent):
    def __init__(self):
        super().__init__('Order Hotspot Analyst Agent', "order_hotspot_analyst_agent",
                         [bounded(IdentifyInvalidOrderLines), bounded(ValidateBipFileColumns), ...],
                         description='Validates BIP file structure, ...', gateway_agent=None, guides=[])
```

Values for the fixed files usually come from `services/a2a/config.py`. For example,
`services/a2a/agents/dashboard_agent.py` passes `{"BEAM_TIMEOUT_S": config.DASHBOARD_BEAM_TIMEOUT_S, ...}`.

### One domain agent becomes four kinds of file

`render_domain_package` in `services/a2a/agents/domain_agents.py` produces:

| File | Made from | Purpose |
|---|---|---|
| `src/a2a_mcp/agents/order_hotspot_analyst_agent.py` | The template above | The agent class |
| `src/a2a_mcp/prompts/order_hotspot_analyst_agent.md` | The `Agent` row's prompt | Its instruction |
| `agent_cards/order_hotspot_analyst_agent.json` | Agent, tools, connectors | How the Orchestrator knows it |
| `src/a2a_mcp/tools/compute_stuck_scheduled_lines_tool.py`, 8 in all | The tool's spec | Its tools |

The spec from section 3 ships as data in the tool's module:

```python
RECIPE = {
    'op': 'classify',
    'source': {'retrieved': 'order lines from BIP file excluding invalid records'},
    'logic': 'Flag each order line as stuck in scheduled status if ...',
}

async def ComputeStuckScheduledLines(scheduled_stuck_age_days: int = 1, reference_date: str = "",
                                     tool_context: ToolContext = None):
    return await run_recipe(RECIPE, {'scheduled_stuck_age_days': scheduled_stuck_age_days},
                            tool_context, reference_date)
```

`tool_mapping.module` decides what a tool ships as:

| Tool | Module |
|---|---|
| Recipe | `tool_module.render_recipe`, from `RECIPE_MODULE` |
| Library tool with typed settings | `tool_module.render`, from `RS/per_tool/library_tool.py` |
| Anything else, such as a data-source tool | The code stored on its row |

The same spec reaches the card, which tells the Orchestrator what records to fetch first:

```json
{"id": "ComputeStuckScheduledLines",
 "reads": [{"fields": {}, "data_request": "order lines from BIP file excluding invalid records"}]}
```

### Where each file comes from

| Path in the image | Source |
|---|---|
| `Dockerfile`, `startup.sh`, `spicepod.template.yaml` | `services/a2a/spice_runtime_templates.py` |
| `run.sh`, default agent cards | `services/a2a/templates/launch.py` |
| `magnify_lens.yaml` | `services/a2a/export_common.py`; it is also stored as an image label |
| `magnify/entities.json`, `magnify/intents.json` | `render_metadata_json` |
| `src/a2a_mcp/common/`, `orchestration/`, default agents and prompts | `RS/`, through `services/a2a/templates/runtime.py` |
| `src/a2a_mcp/tools/` built-ins and `library/` | `services/a2a/tools/registry.py`: only the library files this lens uses |
| `src/a2a_mcp/prompts/rules/RULES.md` | `services/new_analysis/rules.py` |
| `src/a2a_mcp/prompts/playbooks/<job>.md` | `services/new_analysis/playbooks.py`, one per job |
| Domain agent, prompt, card, tools | `services/a2a/agents/domain_agents.py` |
| `src/a2a_mcp/gateway/` | `services/a2a/mcp/gateway.py`, only when an agent uses a connector; oracle2 has none |
| `mcp_config.json` | `services/a2a/mcp/servers.py` |
| `app/` | `RS/app/`, the FastAPI bridge |

---

## 5. Image and Harbor

`_build_and_push_image` in `services/publish/harbor.py`:

1. Logs in to Harbor.
2. Extracts the zip to a temp folder, which is deleted afterwards.
3. Builds the image from the generated `Dockerfile`: `python:3.12-slim-trixie`, the pinned `spiced` binary from
   `annotet-spiced`, the npm MCP servers this lens's sources need, `uv sync`, then `COPY . .`.
4. Tags the same image as the version and as `latest`.
5. Pushes both tags.

`_next_version` reads the highest version in Harbor and bumps it by `patch`, `minor` or `major`. The first publish is
`1.0.0`. The worker then saves `published_version` and `publish_result`.

---

## 6. Install and start

Beam's lens-studio pulls the image, writes `/app/.env` and starts one container per lens.

**`startup.sh`**

1. Loads `/app/.env` into the process environment.
2. Creates `SPICE_API_KEY` if none was given.
3. Sets the tenancy mode: `static` (one assistant) or `trusted_header` (one container, many assistants).
4. Renders `spicepod.yaml` from the template, and refuses to start if a tenant scope is missing.
5. Starts `run.sh` in the background, then starts `spiced`.

**`run.sh`**

1. Writes each agent's URL variable into `.env`.
2. Starts one process per agent:

   ```sh
   PYTHONPATH=src uv run --env-file .env src/a2a_mcp/agents/__main__.py --agent-card agent_cards/orchestrator_agent.json ...
   ```

3. Waits for every agent's card, the connector gateway when `GATEWAY_URL` is set, and Spice's `/v1/ready`.
4. Starts `uvicorn app.main:app` on port 8000.

**`RS/src/a2a_mcp/agents/__main__.py`** picks the class from the card. The Orchestrator and the Data Retrieval Agent are matched by name;
any other agent is imported as `a2a_mcp.agents.<safe>_agent`, with the class named after the agent.

### Values are filled in at three different times

| When | By | Example |
|---|---|---|
| Publish | `fill()` | `__CLASS__` → `OrderHotspotAnalystAgent` |
| Container start | `startup.sh` | `__MILVUS_COLLECTION__` in `spicepod.template.yaml` |
| Agent start | Env lookup | `${env:ORDER_HOTSPOT_ANALYST_AGENT_URL}` in the card |

---

## Worked example: oracle2 from problem statement to running lens

This follows one real lens through every phase. The values come from the published image `oracle2:2.0.0`. `classes`,
`labels`, `org` and `scorecard` leave nothing in the image, so their output is not shown. `refine` only runs when a
lens is refined, so it is left out.

### What the user enters

| Field | Value |
|---|---|
| Name | oracle2 |
| Industry | Technology |
| Description | Analyze Order Management Data from BIP files and run provide guidance on hotspots and areas of focus |
| Problem statement | Study the BIP files generated from Oracle Fusion and provide the the analysis on Credit hold Draft orders in error Negative value lines Open drafts Dashboard error Orchestration past due Orders on hold Not started lines Shipped not closed Stuck in scheduled Not pick released Not released (credit hold) Drop ship aging Shipped not invoiced |
| Domain context | Business Rules: the five hotspot definitions. Technical Constraints: how to count Sysdate, and to look across all files. |

The statement names 14 items, but the rules define only five. One rule, as typed:

```
1) Order line stuck in scheduled status.
LINE_STATUS_CODE = ’NOT_STARTED'
DROP_SHIP_YES_NO_FLAG ( N )
SHIPPABLE_FLAG ( Y)
ORDER_CREATION_DATE  =   less than   Sysdate - 1 ( Sysdate to the included to compute this)
Remove Duplicates From ORDER_NUMBER Column
```

### Discover

`jobs` reads the text and writes one job:

```
Analyze Order Management Hotspots
Goal: Identify and report on critical order management issues including stuck orders, holds, aging items, and
      billing delays to guide operational focus
Asked by: operations analyst
Produces: Analysis of order management hotspots with counts and details for stuck orders, holds, aging items, and
          billing delays; Guidance on priority areas requiring operational attention
```

`needs` lists the records the job requires: the BIP file and its order lines. `connect` finds what serves each one,
here the uploaded documents. No connector is bound, so the lens ships without a gateway. `connect` also holds the
setting values:

```
scheduled_stuck_age_days: 1    pick_release_age_days: 2    credit_hold_age_days: 2
shipped_unbilled_age_days: 1   drop_ship_aging_days: 30
```

The phase then waits for sources.

### Clarify

`points` finds what the text leaves open, and `clarify` turns those points into questions. The answers shape the
design, because the design stages read `clarified`:

| Open point | Answer | What it changed |
|---|---|---|
| "Negative value lines" has no rule | Skip it; analyze only the five hotspots with rules | The design covers five hotspots, not 14 items |
| The `SHIPPABLE_FLAG` column is missing from a file | Halt, show the missing columns, ask for a complete file | Step 2 and `ValidateBipFileColumns` |
| A line is both drop ship and shippable | It is a data error; exclude it and list it under Invalid Records | Step 4, `IdentifyInvalidOrderLines`, entity `invalid record` |
| An order created today at 9 AM is 0 days old at 3 PM | Skip it; only orders 24+ hours old qualify | Step 3: age in complete 24-hour periods |
| Every count is zero | Report "No hotspots detected" with the counts | Step 11 |

These answers also go word for word into the Clarified section of `RULES.md`, which every agent follows.

### Design

| Stage | Output for oracle2 |
|---|---|
| `domain` | 15 entities and 22 relationships. `order line` has 7 attributes, such as `line_status_code` and `applied_hold`, and it "becomes" a `stuck scheduled line`. |
| `intents` | One intent, `analyze_order_hotspots`, with 5 example sentences and 6 slots, such as `bip_file` and `stuck_scheduled_threshold` |
| `workflow` | One domain agent, the Order Hotspot Analyst Agent, and the job's 12 steps, each given to an agent |
| `tools` | 8 tools, each a recipe on a library tool |

The 12 steps, with the tool each one uses:

| Step | Work | Agent | Tool (operation) |
|---|---|---|---|
| 1 | Read the BIP file | Data Retrieval Agent | Reads the uploads |
| 2 | Check the required columns | Analyst | `ValidateBipFileColumns` (`data_quality`) |
| 3 | Work out each line's age | Utility Agent | Its built-in tools |
| 4 | Find invalid lines | Analyst | `IdentifyInvalidOrderLines` (`classify`) |
| 5 | Stuck in scheduled | Analyst | `ComputeStuckScheduledLines` (`classify`) |
| 6 | Not pick released | Analyst | `ComputeUnpickedOrders` (`classify`) |
| 7 | Credit hold | Analyst | `ComputeCreditHoldOrders` (`classify`) |
| 8 | Drop ship aging | Analyst | `ComputeAgingDropShipOrders` (`classify`) |
| 9 | Shipped not invoiced | Analyst | `ComputeShippedUnbilledOrders` (`classify`) |
| 10 | Total the counts | Analyst | `AggregateHotspotCounts` (`summarize`) |
| 11 | Write the guidance | Analyst | None; the agent's own reasoning |
| 12 | Save the results, after the user approves | Analyst | The lens store |

The phase ends with `build(final=False)`, which creates the rows as `spec_ready`.

### Generate System

`build(final=True)` updates the Analyst's `Agent` row and its 8 `Tool` rows, and marks them `code_generated`. Each tool's
spec carries its setting as a parameter, so `scheduled_stuck_age_days` becomes a parameter with the default 1.

### Publish

The gates pass, and `build_spice_zip` fills the dict. These are the parts that belong to oracle2:

```
agent_cards/order_hotspot_analyst_agent.json          beside the 5 default cards
magnify/entities.json, magnify/intents.json           15 entities, 1 intent
src/a2a_mcp/agents/order_hotspot_analyst_agent.py     beside the 5 default agents
src/a2a_mcp/prompts/order_hotspot_analyst_agent.md    its role and the 10 steps it owns
src/a2a_mcp/prompts/rules/RULES.md                    domain context, settings, clarified answers
src/a2a_mcp/prompts/playbooks/analyze_order_hotspots.md
src/a2a_mcp/tools/*_tool.py                           the 8 generated tools, beside the built-ins and library
```

There is no `src/a2a_mcp/gateway/`, because no agent uses a connector. Everything else is the same in every lens.
Harbor receives the image as `localhost:81/magnify-lenses/oracle2:2.0.0` and as `latest`.

Rule 1 from the start of this example ends up in all of these:

```
Domain context: "Order line stuck in scheduled status"
  → job step 5:   Compute lines stuck in scheduled status (LINE_STATUS_CODE = NOT_STARTED, ...)
  → Tool spec:    op classify, param scheduled_stuck_age_days
  → tool module:  tools/compute_stuck_scheduled_lines_tool.py, RECIPE with the logic
  → agent module: bounded(ComputeStuckScheduledLines) in the Analyst's tool list
  → agent card:   skill ComputeStuckScheduledLines, reads "order lines from BIP file excluding invalid records"
  → agent prompt: step 5 of the Analyst's job
  → playbook:     step 5 of analyze_order_hotspots
  → RULES.md:     rule 1, word for word, and the setting scheduled_stuck_age_days: 1
```

### Install and start

Beam pulls the image, writes `/app/.env` and starts the container. `startup.sh` fills in the spicepod, for example
`__MILVUS_COLLECTION__` → `pixer_lite` and `__TENANCY_MODE__` → `trusted_header`. `run.sh` starts the six agents, waits
for them and Spice, then starts the chat bridge on port 8000.

### Asking it a question

A user uploads a BIP file and asks "Run order hotspot analysis on the latest BIP extract".

1. The Orchestrator matches the request to the `analyze_order_hotspots` playbook and calls `run_plan`.
2. `plan.expand` reads each chosen skill's card and adds a Data Retrieval step for the records it needs.
3. The Analyst runs its tools on those rows. `run_recipe` applies each `RECIPE`, with the setting from the tool's
   parameter.
4. The Orchestrator writes the answer from the results.

---

## Making a change

| To change | Edit | Then |
|---|---|---|
| Runtime code | The file in `RS/` | Rebuild the backend images, republish every lens |
| A generated file | Its generator, from the table in section 4 | Rebuild the backend images, republish every lens |
| A new file in every lens | `render_a2a_runtime_package` | Rebuild the backend images, republish every lens |
| One tool on one lens | Its spec | Republish that lens |

A running lens keeps its files until the new image is installed.
