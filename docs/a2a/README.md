# A2A lens runtime: developer docs

Every Magnify lens exports as one Docker image. Inside it:

- a set of **A2A agents**, each its own process with its own port, led by the Orchestrator;
- a **connector gateway**, when the lens's agents use connected systems (Jira, Gmail, GitHub, …);
- the **Spice** data engine (`spiced`);
- a **FastAPI chat bridge** that Beam calls.

These docs explain what each piece is, how to add a new one, and how a lens goes from an SME's first click to an
answer streamed back to a user.

| Doc | Read it when you want to… |
|---|---|
| [agents.md](agents.md) | understand the agent kinds (the Orchestrator, default, domain), how the Orchestrator delegates and pauses for the user, add or change a default agent, or get a domain agent into a lens |
| [tools.md](tools.md) | add a built-in tool to the Utility Agent, understand domain-agent tools and the tool library, or the Document Agent's office tools |
| [mcp.md](mcp.md) | connect a new kind of MCP server (a new data-source type, or a per-user sign-in one like Gmail or Jira), or understand the connector gateway and every MCP connection in the lens |
| [mcp_providers_setup.md](mcp_providers_setup.md) | step-by-step OAuth app and Keycloak identity-provider setup for each hosted MCP source (Gmail, Google Drive, Jira, Slack) |
| [hosted_mcp_sso.md](hosted_mcp_sso.md) | add an MCP source users sign in to (Gmail, Google Drive, Slack: provider-hosted; Jira: shipped in the lens): one `mcp_providers.yml` entry plus a Keycloak identity provider |
| [overall_flow.md](overall_flow.md) | follow the whole lifecycle end to end, from lens creation to a streamed chat answer |
| [files.md](files.md) | find the file that does each stage, from the analysis through Generate System to the running lens |
| [agent_runtime_plan.md](../agent_runtime_plan.md) | see why the runtime is built this way, the routing eval results, and what is still to do |

Start with **overall_flow.md** if you are new.

## Stack

The image runs a2a-sdk 1.2 (A2A 1.0 cards and protocol), google-adk 2.12, mcp 2.3 and litellm ≥ 1.106
(`spice_runtime_templates.render_pyproject`).

## Words used throughout

| Term | Meaning |
|---|---|
| **Lens** | One SME project in Magnify: documents, answers, data sources, analysis, built components. One lens is one exported image. |
| **A2A** | Google's Agent-to-Agent protocol (`a2a-sdk`). Each agent is an HTTP server that publishes an *agent card* and accepts streaming messages. |
| **Agent card** | `agent_cards/<safe>_agent.json`: name, description, interface URL, skills and the Magnify contract extension. **The Orchestrator sees each agent only through its card**, as one `ask_<agent>` tool. |
| **Orchestrator** (the lead) | The entry point for every chat. It answers itself when it can and otherwise asks other agents, each with a brief. The only agent that delegates. |
| **Brief** | What the Orchestrator sends an agent: `objective`, `output`, `context`, `scope`, `attach` (earlier results or answers, handed over word for word) and `reply_directly`. |
| **Default agents** | The five agents every lens runs: Orchestrator, Data Retrieval, Utility, Document, Dashboard (`services/a2a/registry.py`). |
| **Domain agent** | An agent the analysis designed for this lens, with its own prompt, tools and connectors. It asks no other agent. |
| **Connector** | A connected MCP system (Jira, Gmail, GitHub, ServiceNow, …). Its tools are served by the lens's connector gateway to the domain agents bound to it. There is no agent per connector. |
| **Playbook** | `prompts/playbooks/<job>.md`: one designed job's steps, agents and rules. The Orchestrator reads one when a request is that job. |
| **Rules** | `prompts/rules/RULES.md`: the domain context, settings, policies and clarifications, added to every agent's model calls. |
| **Input request** | A question, an approval or a sign-in the turn pauses for: ADK's tool confirmation, whose payload is the card. The paused turn waits in memory; Beam answers it on the same A2A task (`resume_state` is its id). |
| **`safe` name** | The filename-safe stem of an agent (`data_retrieval`, `order_exceptions`). It names the card, the module and `<SAFE>_PORT`. |
| **`runtime_src/`** | `backend/services/a2a/runtime_src/`: the real source files that ship in the image, laid out as they are in the image. |
| **`__TOKEN__`** | A placeholder in a `runtime_src/` file. The export fills it (`core/templates.fill`) and refuses a missing or unused one. |
| **Frozen** | `services/a2a/spice_*.py` and `services/a2a/agents/data_retrieval_agent.py`. Do not edit them; route changes through their owner. |

## Where the code is

```
backend/services/a2a/
  config.py            every generator default: ports, timeouts, caps, model, URLs
  naming.py            name → file / module / class / env-var rules
  registry.py          the default agents (order, sources, ports) — agents.yaml holds their card text
  agents.yaml          card + roster text for each default agent
  render.py            render(path, values): read a runtime_src file and fill its __TOKEN__s
  roster.py            the default-agent roster shown in the UI (a2a_roster)
  templates/
    package.py         render_a2a_runtime_package(): assembles every runtime file
    launch.py          agent_launch_plan(), agent_contract(), render_agent_card(), render_run_sh()
    runtime.py         render_* for the shared runtime files (common/, orchestration/, app/, prompts)
  agents/              one renderer per default agent + domain_agents.py
  mcp/                 sources.py (types, identity), servers.py (server_spec, mcp_config.json),
                       gateway.py (connector specs, gateway files), lens_servers.py (Jira, Confluence, Microsoft 365)
  tools/registry.py    BUILTIN_TOOLS, and which tool-library files ship
  office/              the Office Documents engine (vendored), fonts, bundle.py
  lens_export.py       build_lens_zip() and the publish gate: the entry point for export and publish
  export_common.py     manifest (magnify_lens.yaml), required env, data-source config merge
  spice_*.py           FROZEN: zip builder, Dockerfile/startup.sh/spicepod templates, Spice stamping
  runtime_src/         THE CODE THAT SHIPS
    app/                         FastAPI bridge (/chat/mcp)
    readiness_gate.sh            waits for the agents, the gateway and Spice before the bridge starts
    per_agent/domain_agent.py    rendered once per domain agent
    per_tool/library_tool.py     rendered once per mapped domain tool
    src/a2a_mcp/agents/          __main__ (server and loader), orchestrator, utility, document, dashboard
    src/a2a_mcp/common/          lens_agent, plugins, base_agent, agent_runner, agent_executor, a2a_client,
                                 llm, cards, prompts, rules, memory, document_delivery,
                                 domain_agent and gateway (with domain agents)
    src/a2a_mcp/orchestration/   the Orchestrator's core: contracts, turn, turn_state, interaction, a2a_transport
    src/a2a_mcp/gateway/         the connector gateway: __main__, policy, upstream
    src/a2a_mcp/mcp/             office_mcp_server, broker, jira_server, confluence_server, atlassian, microsoft365_server
    src/a2a_mcp/tools/           built-in tools, analysis_tool, _common, library/ (the tool library)
    src/a2a_mcp/prompts/         lead, utility_agent, document_agent, dashboard_agent, <type>_connector

backend/services/new_analysis/   the analysis; build.py (agents, tools, bindings), playbooks.py, rules.py
scripts/                         routing_eval.py, routing_eval_cases.yml, export_lens.py
```
