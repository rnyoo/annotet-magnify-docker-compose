# Where everything lives: the files, in flow order

This doc maps every stage of a lens to the Python files that do it, from the analysis to a streamed answer.
[overall_flow.md](overall_flow.md) tells the same story in prose; read this one when you need to find the code.

Paths are relative to `backend/`. `RS/` stands for `backend/services/a2a/runtime_src/`, the source of the runtime a lens
image runs. Inside the image the same files sit under `src/a2a_mcp/`. Everything marked **frozen** must not be edited.

Related: [overall_flow.md](overall_flow.md) · [agents.md](agents.md) · [tools.md](tools.md) · [mcp.md](mcp.md)

---

## Part A: Magnify builds the lens

### 1. Analysis: what agents, tools and connectors the lens has

| File | What it does |
|---|---|
| `services/new_analysis/stages.py` | The stages in order, and what each reads. **Clarification:** Understanding, Needs, Sources, Open points, Clarifications. **Analyse:** Entities & Ontology, Classes, Annotation labels, Intents, Agents & DAG, Tools, Org alignment. |
| `services/new_analysis/runner.py` | Runs a phase's stages. A stage whose inputs are unchanged keeps its output; one whose inputs changed updates it with what changed. |
| `services/new_analysis/needs.py`, `connect.py` | Each record and channel the jobs need, and the connector, data source or upload that serves it (the bindings). |
| `services/new_analysis/workflow.py` | Agents & DAG: the domain agents, the jobs each owns, each connector's tools it may use, and a flow per job; adds the default agents. |
| `services/new_analysis/tools.py` | Checks each designed tool: a recipe on a library tool that implements a workflow step. |
| `services/new_analysis/refine.py` | The refine report: what changed since the design was built and what it does to the system. |

### 2. Generate System: rows, then the project

| File | What it does |
|---|---|
| `routers/build_system.py` | Starts Generate System on the build worker; the frontend polls its status. |
| `services/new_analysis/build.py` | Turns the analysis into Agent, Tool and connector-binding rows. Rows edited in Studio are kept. |
| `services/connectors/bindings.py` | Per agent: which connectors and which of their tools (by read or write effect); write policy `confirm`; `personal` (each user signs in) or `service` (shared credentials) connection. Also the connectors users sign in to, for the manifest. |
| `services/build/tool_module.py` | Renders each tool's module from `RS/per_tool/library_tool.py`: the library tool it is, its rules as typed settings, the fields it reads. No model writes it. |
| `services/a2a/spice_project_builder.py` | `build_spice_zip`: assembles the whole lens project. |
| `services/a2a/templates/package.py` | Every file of the runtime package: the Orchestrator, the default agents, the domain agents and their cards. |
| `services/a2a/agents/domain_agents.py` | One module, prompt and card per domain agent, from `RS/per_agent/domain_agent.py`, and its tools. |
| `services/a2a/templates/launch.py` | Each agent's port and URL variable, its agent card (with the skill contract), and `run.sh`. |
| `services/a2a/templates/runtime.py` | The files every agent shares (base agent, executor, runner, memory) and the FastAPI chat bridge. |
| `services/a2a/mcp/gateway.py` | `gateway.json`: the connectors the lens reaches, and which tools each agent may call. |
| `services/a2a/mcp/lens_servers.py` | The MCP servers shipped in the lens (Jira, Confluence, Microsoft 365), filled with their settings. |
| `services/a2a/mcp/servers.py` | `mcp_config.json`: how each credential connector's server (Salesforce, ServiceNow) is launched. |
| `services/a2a/registry.py`, `roster.py`, `config.py` | The default agents in order, how the image's agents are wired, and the runtime's defaults. |
| `services/a2a/agents/orchestrator_agent.py`, `utility_agent.py`, `document_agent.py`, `dashboard_agent.py` | Render each default agent's code and prompt. |
| `services/a2a/agents/data_retrieval_agent.py` | Renders the Data Retrieval Agent. **Frozen.** |
| `services/a2a/spice_runtime_templates.py`, `spice_rdbms_catalogs.py` | `Dockerfile`, `startup.sh`, and the Spice configuration for the lens's databases. |
| `services/a2a/export_common.py` | `magnify_lens.yaml`, the manifest Beam reads: entities, required env, the connectors users sign in to. |

### 3. What the project contains

| Path in the image | What it is |
|---|---|
| `startup.sh`, `run.sh` | Start-up: the env, the Spice engine, then every agent and the gateway. |
| `agent_cards/<safe>_agent.json` | One card per agent: name, URL, skills, and the contract (role; per skill, the records it reads). |
| `src/a2a_mcp/agents/<safe>_agent.py` | One module per agent, default and domain. |
| `src/a2a_mcp/prompts/<safe>_agent.md`, `prompts/playbooks/`, `prompts/rules/` | Agent prompts, one playbook per job, and the rules from the clarification answers. |
| `src/a2a_mcp/tools/<module>.py` | The domain agents' tools, beside the built-in ones and the library. |
| `src/a2a_mcp/gateway/gateway.json` | What the connector gateway reaches, and which tools each agent may call. |
| `mcp_config.json` | How the credential connectors' servers (Salesforce, ServiceNow) start, with their settings. |
| `spicepod.template.yaml` | The Spice engine's configuration, completed at start-up. |
| `magnify_lens.yaml` | The manifest. |

### 4. Publish

`services/publish/harbor.py` builds the image from the project and pushes a new version to Harbor. Beam's lens-studio
installs it: it pulls the image, writes `/app/.env` and starts one container per lens.

---

## Part B: inside the running lens

### 5. Start-up: how each process is plugged in

| File | What it does |
|---|---|
| `startup.sh` | Loads `/app/.env`, renders `spicepod.yaml`, starts `run.sh`, then the Spice engine (`spiced`). |
| `run.sh` | Gives every agent its port and URL variable, starts each as its own A2A server, the default agents first and the domain agents after them, then the connector gateway; waits until all are ready. |
| `RS/src/a2a_mcp/agents/__main__.py` | Starts one agent from its card. `get_agent` picks the class: the Orchestrator and the Data Retrieval Agent by name; every other agent from `a2a_mcp.agents.<safe>_agent` and the class named after it. The card's URL is resolved from the port `run.sh` gave it. |
| `RS/app/main.py` | The FastAPI chat bridge Beam calls. |

### 6. A chat message comes in

| File | What it does |
|---|---|
| `RS/app/routers/chat.py` | `/chat/mcp`: streams the turn back to Beam and sends the message, or the answer to an approval card, to the Orchestrator over A2A. |
| `RS/src/a2a_mcp/common/a2a_client.py` | The runtime's one A2A client. |
| `RS/src/a2a_mcp/common/cards.py` | Reads the agent cards and the URLs they carry. |

### 7. The Orchestrator plans and runs

| File | What it does |
|---|---|
| `RS/src/a2a_mcp/agents/orchestrator_agent.py` | The lead agent: answers from the conversation and lens context, or calls `run_plan`; writes the answer from the steps' results; pauses the turn for approvals. |
| `RS/src/a2a_mcp/orchestration/contracts.py` | Each agent's role and skills, read from its card: which records each skill needs. |
| `RS/src/a2a_mcp/orchestration/plan.py` | `parse`, `check` and `expand`: checks the plan, adds a Data Retrieval step for the records each chosen skill reads, puts the Document and Dashboard steps last. |
| `RS/src/a2a_mcp/orchestration/executor.py` | Runs the steps, each as soon as what it waits for is done; fetches records a domain agent finds missing; resumes paused steps with the user's answers. |
| `RS/src/a2a_mcp/orchestration/a2a_transport.py` | One step as one A2A task to one agent. |
| `RS/src/a2a_mcp/orchestration/turn_state.py` | The turn: every step planned and what each returned. |
| `RS/src/a2a_mcp/orchestration/interaction.py` | What the lens asks the user mid-turn, and how an answer is checked. |

### 8. Every agent runs the same way

| File | What it does |
|---|---|
| `RS/src/a2a_mcp/common/agent_executor.py` | A2A task in, the agent's stream out; marks the task paused for an approval or for missing records. |
| `RS/src/a2a_mcp/common/agent_runner.py` | Runs the ADK agent as a resumable app, keeping its session while an approval is pending. |
| `RS/src/a2a_mcp/common/base_agent.py`, `lens_agent.py` | The base agent and its events; the agent class built from a name, a prompt and tools. |
| `RS/src/a2a_mcp/common/domain_agent.py` | What a domain agent adds: the records handed to it, the analysis operations and the connector gateway. |
| `RS/src/a2a_mcp/common/llm.py`, `plugins.py`, `rules.py`, `memory.py`, `prompts.py` | The model, and what every model call carries: the lens's rules, the conversation memory, the date; prompts and playbooks. |

### 9. The agents

| Agent | Files |
|---|---|
| Orchestrator | `RS/src/a2a_mcp/agents/orchestrator_agent.py` |
| Data Retrieval Agent: queries the lens's databases through the Spice engine | rendered by `services/a2a/agents/data_retrieval_agent.py`. **Frozen.** |
| Domain agents: designed for the lens | `RS/per_agent/domain_agent.py`, run as `common/domain_agent.py` |
| Utility Agent: dates, currency, metals, policy rates, web search, document ingestion | `RS/src/a2a_mcp/agents/utility_agent.py` |
| Document Agent: Word, Excel, PowerPoint, PDF, email and XML files | `RS/src/a2a_mcp/agents/document_agent.py`, `RS/src/a2a_mcp/mcp/office_mcp_server.py`, `services/a2a/office/engine/` |
| Dashboard Agent: Superset charts | `RS/src/a2a_mcp/agents/dashboard_agent.py` |

### 10. Tools

| File | What it does |
|---|---|
| `src/a2a_mcp/tools/<module>.py` (generated) | A domain agent's own tools, each a library tool with its rules. |
| `RS/src/a2a_mcp/tools/library/` | The tool library, 20 categories; the analysis picks from its catalogue, `prompts/build/tools.yaml`. |
| `RS/src/a2a_mcp/tools/analysis_tool.py` | Analysis operations on any rows an agent has. |
| `RS/src/a2a_mcp/tools/calendar_tool.py`, `currency_tool.py`, `metals_tool.py`, `policy_rates_tool.py`, `web_search_tool.py` | The Utility Agent's built-in tools. |
| `RS/src/a2a_mcp/tools/_common.py` | Helpers every tool shares. |

### 11. Connectors

| File | What it does |
|---|---|
| `RS/src/a2a_mcp/common/gateway.py` | An agent's connector tools (`<app>_<tool>`), called through the gateway as the user making the request. |
| `RS/src/a2a_mcp/gateway/__main__.py` | The connector gateway: lists and calls each agent's allowed tools. |
| `RS/src/a2a_mcp/gateway/policy.py` | For each call: run it, wait for the user's approval, or refuse it. |
| `RS/src/a2a_mcp/gateway/previews.py` | What the approval card shows of a call. |
| `RS/src/a2a_mcp/gateway/upstream.py` | Reaches each connector's MCP server: hosted (Gmail, Slack), shipped in the lens (Jira, Confluence, Microsoft 365), or stdio (Salesforce, ServiceNow). |
| `RS/src/a2a_mcp/gateway/file_tools.py`, `drive_store.py`, `microsoft_store.py` | Reading files from the connectors that hold them, and adding them to the knowledge base. |
| `RS/src/a2a_mcp/mcp/broker.py` | Per-user sign-in: exchanges the user's Keycloak login for their provider token. |
| `RS/src/a2a_mcp/mcp/jira_server.py`, `confluence_server.py`, `atlassian.py`, `microsoft365_server.py` | The MCP servers shipped in the lens. |

---

## One message through the files

1. `app/routers/chat.py` receives the message and passes it to `agents/orchestrator_agent.py`.
2. The Orchestrator answers directly, or calls `run_plan`; `orchestration/plan.py` checks and completes the plan.
3. `orchestration/executor.py` runs the steps; `orchestration/a2a_transport.py` sends each one to its agent.
4. Each agent runs through `common/agent_executor.py` and `common/agent_runner.py`:
   - the Data Retrieval Agent queries the Spice engine;
   - a domain agent uses its own tools, `tools/analysis_tool.py`, and connector tools through `common/gateway.py`.
5. A connector tool goes through `gateway/__main__.py`, `gateway/policy.py` and `gateway/upstream.py` to its MCP
   server. A write waits for the user's approval; the answer comes back through `chat.py` and
   `executor.resume`.
6. The results return to `agents/orchestrator_agent.py`, which writes the answer; `chat.py` streams it to Beam.
