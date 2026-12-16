# Agents in the A2A lens

This doc covers:

- every kind of agent a lens runs, and how to choose between them;
- what one agent is made of, and the one agent class most of them share;
- how the Orchestrator answers a question, and how a turn pauses for the user and resumes;
- step-by-step: adding or changing a default agent, and getting a domain agent into a lens.

Paths are relative to `backend/services/a2a/` unless they start with `backend/`. `RS/` is short for
`backend/services/a2a/runtime_src/`.

Related: [tools.md](tools.md) · [mcp.md](mcp.md) · [overall_flow.md](overall_flow.md) ·
[the runtime redesign plan](../agent_runtime_plan.md)

---

## 1. The three kinds of agent

| Kind | Who creates it | How many | Code | Example |
|---|---|---|---|---|
| **Orchestrator** (the lead) | Fixed | 1 | `RS/src/a2a_mcp/agents/orchestrator_agent.py`, prompt `prompts/lead.md` | the entry point for every chat |
| **Default agents** | Fixed, listed in `registry.DEFAULT_AGENTS` | 4 | `RS/src/a2a_mcp/agents/<safe>_agent.py` | Data Retrieval, Utility, Document, Dashboard |
| **Domain agents** | The analysis designs them; the SME edits them in Studio | 0..n | template `RS/per_agent/domain_agent.py`, a `DomainAgent` | "Order Exceptions Agent" |

There is no agent per MCP source. A connected system (Jira, Gmail, GitHub, …) is a connector in the lens's
connector gateway, and its tools appear on the domain agents bound to it ([mcp.md](mcp.md)). A lens with
connectors but no domain agents gets one "Assistant Agent" bound to all of them.

### When to use which

- **Add a default agent** only for a capability that *every* lens needs, that does not depend on lens data, and that
  needs its own model, prompt or long-lived connection. Examples are a new output channel, or a new
  engine-backed capability. This is a code change in this repo, and every lens exported afterwards gets the
  agent.
- **Add a built-in tool** (see [tools.md](tools.md)) when the capability is a single, stateless function call
  (lookups, conversions, a public API). That is far cheaper than a new agent: the Utility Agent already has it.
- **Add an MCP source type** (see [mcp.md](mcp.md)) when the capability is an external system with an MCP
  server. It becomes a connector; the domain agents bound to it get its tools.
- **Domain agents need no code.** They come from the analysis and Studio. You only change code here if you are
  changing *how* every domain agent behaves (§4.7).

---

## 2. Anatomy of one agent

Every agent in the image, whatever its kind, consists of the same five things.

| Piece | File in the image | Produced by |
|---|---|---|
| **Agent card**: name, description, interface URL, skills, contract | `agent_cards/<safe>_agent.json` | `templates/launch.render_agent_card()` |
| **Module**: a class that extends `LensAgent` (or `BaseAgent`) | `src/a2a_mcp/agents/<safe>_agent.py` | a renderer in `agents/` |
| **Prompt** | `src/a2a_mcp/prompts/<name>.md` | `templates/runtime.render_prompts()` (default agents), `agents/domain_agents.render_domain_package()` (domain agents) |
| **Launch entry**: a port and a URL env var | a line in `run.sh` | `templates/launch.agent_launch_plan()` and `agents/domain_agents.domain_launch_entries()` |
| **Roster row** (Magnify UI only) | the `Agent` table | `roster.a2a_roster()` and `spice_lens_service.stamp_a2a_runtime()` (frozen) |

### 2.1 Names: one string drives everything

`naming.py` turns an agent's display name into every other name:

| From the display name `"Order Exceptions Agent"` | Function | Result |
|---|---|---|
| safe stem (card file, module file) | `agent_safe_name` | `order_exceptions` |
| class name (letters, digits, underscores) | `agent_class_name` | `OrderExceptionsAgent` |
| URL env var | `agent_url_env` | `ORDER_EXCEPTIONS_AGENT_URL` |
| port env var | `<SAFE>_PORT` | `ORDER_EXCEPTIONS_PORT` |

A domain agent's name is first normalised by `domain_agent_display` (words only, title case, ending in " Agent"),
so its class name is always a valid identifier.

At runtime, `RS/src/a2a_mcp/agents/__main__.py:get_agent()` reverses this mapping:

- The Orchestrator and Data Retrieval are imported explicitly.
- Every other agent is found by convention. Its module is `a2a_mcp.agents.<card name, lowercased, non-alphanumerics → _>`
  and its class is the card name's letters, digits and underscores.

So the card name, the module filename and the class name **must agree**. Always build them with the `naming.py`
helpers and never type them by hand.

### 2.2 Ports and URLs

`agent_launch_plan()` assigns ports in start order from `config.A2A_BASE_PORT` (10101):

| Order | Agent | Default port |
|---|---|---|
| 0 | Orchestrator | 10101 |
| 1 | Data Retrieval | 10102 |
| 2 | Utility | 10103 |
| 3 | Document | 10104 |
| 4 | Dashboard | 10105 |
| 5.. | domain agents | 10106, … |
| — | connector gateway (only when a domain agent is bound to a connector) | `GATEWAY_PORT`, 10100 |

`run.sh` exports `<SAFE>_PORT` (it can be overridden from the environment) and rewrites `<NAME>_AGENT_URL=http://127.0.0.1:<port>/`
into `.env`.

The card is an A2A 1.0 card. Its one interface is
`supportedInterfaces: [{"url": "${env:<URL_ENV>}", "protocolBinding": "JSONRPC", "protocolVersion": "1.0"}]`.
`__main__.py` resolves the URL when the agent starts, and the caller resolves it through `common/cards.resolve_env`.
A card therefore can never advertise a port that `run.sh` did not bind, because both come from the same plan.

### 2.3 The server and the module contract

`RS/src/a2a_mcp/agents/__main__.py` serves one agent with a2a-sdk 1.2:

- a Starlette app from `create_agent_card_routes(card)` and `create_jsonrpc_routes(handler, rpc_url="/")`;
- the handler is `StopOnDisconnectRequestHandler`, a `DefaultRequestHandler` with an `InMemoryTaskStore` and
  `GenericAgentExecutor(agent)`;
- **cancel is supported.** When a caller hangs up, the handler cancels the task through `on_cancel_task`, so a
  stopped turn stops every hop below it;
- on shutdown it calls `agent.close()` when the agent has one.

Every agent class implements:

```python
async def stream(self, query, context_id, task_id,
                 assistant_id=None, memory=None, user_id=None, **kwargs):
    # kwargs: turn_id, auth_token, accepts_data, inputs, step_id, and when sent: export_text, answers
    yield {...}   # zero or more progress events, then exactly one final or pause event
```

- `GenericAgentExecutor` (`common/agent_executor.py`) calls it once per A2A request. It reads identity, memory,
  `turn_id` and `step_id` from the message metadata, and passes the message's data parts as `inputs`.
- **Never store request data on `self`.** One agent instance serves every user and every assistant of the
  lens. `memory`, `user_id` and the token are arguments, never state.
- What the executor does with each event:

  | The agent yields | The task |
  |---|---|
  | `{"is_task_complete": True, "content": ...}` | an artifact `<agent>-result`, then `COMPLETED`. `"sources"` go in the artifact metadata; `"data"` is added as a data part when the caller accepts `application/json` |
  | `{"require_user_input": True, "content": ..., "data" or "calls": ...}` | `INPUT_REQUIRED`. The status message carries the text and the missing records (`magnify/needs` data part) or the `adk_request_confirmation` calls the turn waits on (A2A parts, ADK's converter) |
  | anything else | a `WORKING` status. `"kind": "tool_call"`, `"tool"` and `"arguments"` go in the message metadata, so Beam can record and replay the call |
  | an exception | an artifact `"<agent> could not complete this request: …"`, then `FAILED` |

- Build events with `text_event(content, done=...)`, or convert ADK runner chunks with `to_a2a_event(chunk)`
  (`common/base_agent.py`).

### 2.4 `LensAgent` and the context plugins

`common/lens_agent.py` holds the agent class the Orchestrator, Utility, Document and every domain agent use
(a domain agent through `DomainAgent`, §4.3).
`LensAgent(name, prompt, tools, description)`:

- builds one ADK `Agent` on its first request: the instruction is `self.instruction()` (by default
  `load_prompt(prompt)`), the model is `LiteLlm(model=model_name(self.role))`, and `unknown_tool` answers a call to
  a tool the agent does not have;
- puts the request in the ADK session state: the memory envelope under `magnify:memory`, and the identity
  (`assistant_id`, `auth_token`, `turn_id`) under `magnify:request` (`tools/_common.REQUEST_STATE`). Tools read them
  from `tool_context.state`;
- runs through `AgentRunner(plugins=context_plugins())`: a fresh session `<context_id>:<task_id>` per turn, deleted
  afterwards, streaming in SSE mode, and `RunConfig.max_llm_calls` when the runner sets one.

Rules, memory and the date reach every model call through ADK plugins (`common/plugins.py`), so no agent
assembles that text itself:

| Plugin | Appends to the system instruction |
|---|---|
| `RulesPlugin` | the `prompts/rules/*.md` files that apply to this agent (`common/rules.rules_for`: a file with an `agents: [..]` header applies only to those agents) |
| `MemoryPlugin` | the memory block for the request (`memory.render_memory_block`, earlier tool calls filtered to the tools this agent has), then "How this user wants every answer written:" from the user's answer-format preferences |
| `ClockPlugin` | `Current date and time: …` |

Exceptions:

- **Dashboard** extends `BaseAgent` and builds its ADK agent per request (its tools depend on a per-request Superset
  grant), but runs with the same plugins.
- **Data Retrieval** is still the frozen renderer's module. It prepends memory itself (`with_memory`), keeps its own
  date handling, and runs with `RulesPlugin` only.

**Model.** `common/llm.model_name(role)` reads:

- `LLM_MODEL_<ROLE>` when the class sets a `role`. Only the Orchestrator does (`role = "lead"`), so this is
  `LLM_MODEL_LEAD`;
- otherwise `LLM_MODEL` (default `gpt-4o`).

It is prefixed with `LLM_PROVIDER/` (default `openai`) unless it already contains `/`. It is read when the agent
builds its ADK agent on its first request (the Dashboard, on every request), so `.env` drives it with no rebuild of
the image.

### 2.5 How the Orchestrator answers a question

The Orchestrator is a **lead agent**: a `LensAgent` with role `lead`, running one ordinary tool-use loop. It answers
from the conversation and the lens context when it can, and otherwise asks other agents. It is the **only** agent
that delegates. No other agent calls another one.

**Its instruction** is `prompts/lead.md`, then:

- `## Lens context`: `LENS_CONTEXT`, baked in at export from the lens's industry, description and problem
  statements;
- `## Playbooks`: the name and description of each `prompts/playbooks/*.md` (§4.5).

The plugins add the rules, the **full** memory envelope and the date.

**Its tools:**

| Tool | What it does |
|---|---|
| `ask_<agent>(brief)` | One per card in `agent_cards/` except its own. Sends the brief to that agent as one A2A task (`orchestration/a2a_transport.py`) and returns its answer with a result id. The tool description is `contracts.tool_description()` of the card |
| `read_playbook(name)` | Returns one playbook's text. Only present when the lens has playbooks |
| `ask_user(title, message, questions)` | Pauses the turn with a form (§2.6) |

**The brief** (`orchestration/turn.BRIEF_SCHEMA`). The agent sees nothing of the conversation, only this:

| Field | Meaning |
|---|---|
| `objective` (required) | What to do or find, with every reference resolved into explicit names, dates and values |
| `output` | What to return, and in what shape |
| `context` | Facts, decisions and user answers the agent needs |
| `scope` | Limits: the period, the filters, what not to do |
| `attach` | Results this turn (`"r1"`) or earlier answers (`"turn:3"`, from the memory envelope's turns). Handed over word for word: the text under `ATTACHED`, the records as a `magnify/records` data part. For a producer the texts also go as `export_text`, which the Document Agent copies into Word and PDF files exactly |
| `reply_directly` | The agent's answer goes to the user unchanged, with no further model call. Honoured only when it is the turn's only agent |

**Each ask** (`AskAgent.run_async`):

- gets the next result id (`r1`, `r2`, …). After `MAX_AGENT_CALLS` (6) asks in one turn the tool returns an error
  that tells the lead to answer from what it has;
- sends metadata with the request: `assistant_id`, `user_id`, `auth_token`, `turn_id` (Beam's, or the lead's task
  id), the **reduced** memory (`reduce_for_subagent`), and `step_id` = the result id;
- relays the agent's progress and tool calls live, so Beam shows and records them.

Independent asks in one model response run at the same time.

What the lead reads back (`Turn.outcome`):

| Status | Read back |
|---|---|
| `ok` | the answer (cut to `AGENT_RESULT_MAX_CHARS`, 60,000) and a summary of any records |
| `needs_input` | `needs_records`: the records the agent lacks. The lead asks the Data Retrieval Agent for them, then asks the agent again with that result attached |
| `needs_user` | a note that the user is being asked; the turn will pause |
| `failed` | the error. The agent could not answer; the lead must not report what it covers as missing |

**Caps.** `MAX_LEAD_LLM_CALLS` (8) bounds the lead's model calls (`RunConfig.max_llm_calls`). When the loop stops
early, for a cap or an error, the turn still ends with an answer: "I could not finish this request within the steps
one answer may take", plus whatever the agents found.

**The end of the turn:**

1. If anything is waiting for the user, the turn pauses (§2.6).
2. Otherwise the answer is the lead's reply, or the forwarded answer.
3. If the Document Agent was asked and `document_delivery.delivered_files()` lists no file for the turn, a note
   says so.
4. Citations from every result are merged (`Turn.sources`): tables by `source_name`, passages by `chunk_id` or
   `doc_id#page`, the highest score wins.

**The card is the routing contract.** Its description and skills become the `ask_<agent>` tool description. Its
contract extension (`capabilities.extensions`, uri `config.AGENT_CONTRACT_URI`) adds:

| Param | Meaning | Becomes, in the tool description |
|---|---|---|
| `role` | `data`, `domain`, `producer` or `service` (`config.DEFAULT_AGENT_ROLES` for the defaults; a card without the extension gets it from its name) | a producer: "It renders content it is handed and looks nothing up: attach the answer or result to render." |
| `skills` | a domain agent's tools, each with the records it reads (`fields`, `data_request`) | "Before asking it, ask the Data Retrieval Agent for the records the skill reads, then attach that result", with each request |
| `systems` | the connected systems a domain agent works in (`name`, `capabilities`, `skill`) | "It works in the user's own Jira (project tracker, ITSM), as the user", placed first |

### 2.6 Pausing for the user, and resuming

Every pause is ADK's tool confirmation, in a resumable app (`AgentRunner`: `ResumabilityConfig(is_resumable=True)`).
A tool calls `tool_context.request_confirmation(hint, payload)`; ADK emits an `adk_request_confirmation` call and the
turn pauses. The answer is a function response to that call, `{confirmed, payload}`; ADK checks it against the
original call in the session and runs that same call again with `tool_context.tool_confirmation` set, once (an answer
it has already used is dropped). ADK confirms each call once, so each question is its own tool call.

The confirmation's `payload` is the card Beam shows (`orchestration/interaction.py` checks answers against it):

| `kind` | Asked by | The card carries | The answer's `payload` |
|---|---|---|---|
| `confirm` | `GatewayTool`, when the gateway answers `needs_confirmation` (a change under `write_policy: confirm`, a destructive one, or `ingest_document`) | `title`, `message`, `group` (title and message for several), `action`: `{tool, service, effect, arguments, label, preview}`; Edit shows `preview.form` | `{approved, edits?, always?, reason?}`: `always` allows the tool for the rest of the chat (not offered for a destructive action) |
| `auth` | `GatewayTool`, when the gateway answers `sign_in` | `service`, `url` | none |
| `form` | the lead's `ask_user`: 1–4 questions of type `text`, `number`, `date`, `date_time`, `yes_no`, `choice` or `multi_choice` (2–8 options) | `schema`, a flat MCP elicitation schema | `{field: value}`, checked by `answer_problems` |

**Pausing.**

1. A domain agent's tool asks; its turn's ADK session is kept (in memory, for `PAUSE_TTL_S`, 24 h), and its task ends
   `INPUT_REQUIRED` with the pending `adk_request_confirmation` calls as A2A parts (ADK's own converter,
   `convert_genai_part_to_a2a_part`).
2. The lead's `ask_<agent>` call records the task it waits on (`magnify:waits_on:<call id>` in the lead's session
   state) and asks for confirmation itself, so the lead's turn pauses the same way. Its own results stay in its
   session state too (`magnify:turn`).
3. The lead's task ends `INPUT_REQUIRED` with every question it waits on: the agents' calls unchanged (the agent's
   name added to the card) and its own `ask_user` forms. The bridge streams the pause's message as the turn's reply
   and turns each call into a card, by the call's id, under `input_required` on the end frame, whose `resume_state`
   is the lead's task id ([overall_flow.md §8.2](overall_flow.md#82-bridge--sse-frames)). The card lists approvals with the same `group`
   together, approved once with any left out; each is still answered by its own id.

**Resuming.** Beam sends the answers back on a new chat request: `resume: {resume_state, answers: [{id, status:
"resolved" | "cancelled", payload}]}`. The bridge sends them to the lead's same task as function responses
(confirmed unless the user declined or skipped).

1. The lead (`OrchestratorAgent.relay`) sends each agent's answers to its paused task, all agents at once. An agent
   that finishes has its result kept in the lead's session, and the lead's waiting call is confirmed, so ADK runs it
   again and it returns that result to the lead's model; an agent that asks again keeps the lead waiting with its new
   questions, without running the lead's model. The lead's own `ask_user` answers go to its turn directly.
2. In the agent, ADK runs the approved call again: `GatewayTool` sends it to the gateway as approved, with the user's
   edits (the gateway keeps only edits that fit the preview's form). A decline returns "the user declined (their
   reason)" to the agent's model. Only an approval the call asked for approves: after a sign-in the call answers
   "signed in, call again", and the next call asks to approve.
3. One answer per question: a task that is no longer waiting is refused by the A2A server (a finished task), or has
   nothing waiting for that answer (the lead ignores it). A session that expired or was lost in a restart ends the
   turn with "That question has expired"; the bridge says so too when the task itself is gone.

**Stopping.** When the user stops an answer, Beam closes the stream; the bridge cancels the lead's A2A task, and the
lead's transport cancels the task of each agent it was waiting on (`a2a_client.cancel`, sent in the background), so
no agent goes on calling tools for an answer nobody reads.

**Missing records are not a pause for the user.** A domain agent whose tools found records missing ends its task
`INPUT_REQUIRED` with a `magnify/needs` data part (`[{fields}]` or `[{data_request}]`). The lead reads
`needs_records`, asks the Data Retrieval Agent, and asks the agent again, as a new task, with that result attached.

---

## 3. Default agents

| Agent | Source value (`Agent.source`) | Renderer | Runtime module | Prompt | What it does |
|---|---|---|---|---|---|
| Orchestrator | `static_orchestrator` | `agents/orchestrator_agent.py` (fills `LENS_CONTEXT`, caps, timeouts) | `agents/orchestrator_agent.py` + `orchestration/` | `lead.md` | The lead: answers itself or asks agents, pauses for the user, merges citations |
| Data Retrieval | `spice_static` | `agents/data_retrieval_agent.py` (**frozen**) | generated by the frozen renderer | built into the frozen renderer | SQL, search and graph over Spice MCP (StreamableHTTP to `spiced`) |
| Utility | `utility_static` | `agents/utility_agent.py` | `agents/utility_agent.py` (`LensAgent`) | `utility_agent.md` | Built-in tools: calendar, currency, metals, policy rates, web search, document ingestion |
| Document | `document_static` | `agents/document_agent.py` | `agents/document_agent.py` (`LensAgent`) + `common/document_delivery.py` | `document_agent.md` | Office engine over stdio MCP; uploads files to the object store |
| Dashboard | `dashboard_static` | `agents/dashboard_agent.py` | `agents/dashboard_agent.py` | `dashboard_agent.md` | Superset charts over a per-request MCP session that Beam grants |

Every default agent is listed **once**, in `registry.DEFAULT_AGENTS`, which is an ordered tuple of `AgentSpec`.
Everything else derives from that tuple:

- the launch plan, ports and URL variables;
- the cards;
- the roster (`roster.a2a_roster()`), which the analysis's workflow stage lists as the default agents and the DAG
  tab draws;
- the Agent rows that `stamp_a2a_runtime` writes;
- `A2A_AGENT_SOURCES`.

Their human-facing text lives in `agents.yaml`, keyed by `safe`:

```yaml
<safe>:
  prompt: <name>      # prompts/<name>.md, shown as the Agent row's system prompt
  roster_description: shown on the Magnify agents / DAG pages
  readme_summary:     one line about the agent
  card:
    description: what the Orchestrator reads; becomes its ask_<agent> tool description
    skills:
    - id: ...
      name: ...
      description: ...
      tags: [...]
      examples: [...]
```

Each default agent's role in its card contract comes from `config.DEFAULT_AGENT_ROLES`
(`data_retrieval: data`, `utility: service`, `document` and `dashboard: producer`).

### 3.1 Change an existing default agent

| You want to change… | Edit |
|---|---|
| What the Orchestrator thinks the agent can do | `agents.yaml` → `<safe>.card` |
| How the Orchestrator hands it work (records first, content attached) | `config.DEFAULT_AGENT_ROLES` |
| Its instructions | `RS/src/a2a_mcp/prompts/<agent>.md` |
| A timeout, cap or URL default | `config.py` (the renderer passes it in as a `__TOKEN__`) |
| Its behaviour | `RS/src/a2a_mcp/agents/<safe>_agent.py` (real Python; keep the `__TOKEN__`s) |
| Its tools (Utility) | see [tools.md](tools.md) |
| The Data Retrieval agent | it is frozen; ask its owner |

Prompt `.md` files are plain text, loaded at runtime by `common/prompts.load_prompt(name)` and used as they are.
The one exception is `dashboard_agent.md`, which is filled with `.format()` (`{database_id}`, `{schema}`,
`{list_page_size}`, `{dashboard_rules}`), so any other literal brace in it must be doubled (`{{ }}`).

### 3.2 Add a new default agent: step by step

The example adds a **Report Agent** with safe stem `report`.

1. **Write the runtime module** at `RS/src/a2a_mcp/agents/report_agent.py`. Base it on `utility_agent.py`:

   ```python
   # type: ignore
   """Report Agent — <one line>."""
   from a2a_mcp.common.lens_agent import LensAgent
   from a2a_mcp.tools._common import REQUEST_STATE


   async def make_report(period: str, tool_context) -> dict:
       """<what it does, for the model>

       Args:
           period: <what to pass>.
       """
       request = tool_context.state.get(REQUEST_STATE) or {}   # assistant_id, auth_token, turn_id
       ...


   TOOLS = [make_report]


   class ReportAgent(LensAgent):            # = card name without spaces
       def __init__(self):
           super().__init__("Report Agent", "report_agent", TOOLS)
   ```

   - Keep the `# type: ignore` header.
   - Imports are `a2a_mcp.*`, because the image runs with `PYTHONPATH=src`.
   - Rules, memory and the date come from the plugins. Do not add them to the prompt or the query.
   - If the module needs a value from Magnify, write `__MY_VALUE__` in it and pass it from the renderer
     (step 3). `fill()` raises when a token is missing or unused.
   - Any new pip dependency must already be in the image's `pyproject.toml`. That file is rendered by the frozen
     `spice_runtime_templates.render_pyproject`, so ask its owner to add it.

2. **Write the prompt** at `RS/src/a2a_mcp/prompts/report_agent.md`. `render_prompts()` ships every `*.md` file in
   that folder automatically.

3. **Write the renderer** at `agents/report_agent.py`:

   ```python
   """The Report Agent: <one line>."""
   from backend.services.a2a.render import render

   def render_report_agent() -> str:
       """<why this agent exists and what it must never do>"""
       return render("src/a2a_mcp/agents/report_agent.py")   # or render(path, {"MY_VALUE": config.MY_VALUE})
   ```

   Put any new default value in `config.py`, not inline.

4. **Register the agent** in `registry.py`:

   ```python
   REPORT_AGENT_LABEL = "Report Agent"
   REPORT_AGENT_ROLE = "Writes periodic reports from the lens data"
   REPORT_AGENT_SOURCE = "report_static"

   DEFAULT_AGENTS = (
       ...,
       _spec(REPORT_AGENT_LABEL, "report", "Report", REPORT_AGENT_ROLE, REPORT_AGENT_SOURCE),
   )
   ```

   - The Orchestrator **must stay element 0**.
   - Append at the end unless start order matters. Each position after the insertion point shifts every later
     port by one, including every domain agent's.
   - The existing labels are imported from the frozen `spice_runtime_templates.py`. A new agent defines its own
     label here.
   - `source` is written to `Agent.source`. It joins `A2A_AGENT_SOURCES` automatically, so the agent is never taken
     for a domain agent.

5. **Write the agent's text** in `agents.yaml`, under the key `report:`, with `prompt`, `roster_description`,
   `readme_summary` and `card` (description and skills). `registry._spec` reads the key at import time, so a missing
   one fails immediately.
   - Write the card description as a capability ("Writes …, from …, for …"). It is the tool description the lead
     chooses from.
   - Say what it does **not** do, so it is not asked alongside another agent.
   - Give 2–3 concrete `examples`.

6. **Give it a role** in `config.DEFAULT_AGENT_ROLES` (`"report": "producer"` for an agent that renders what it is
   handed). Without an entry it is a `service`.

7. **Ship the module** in `templates/package.py`, beside the other default agents:

   ```python
   from backend.services.a2a.agents.report_agent import render_report_agent
   ...
   files["src/a2a_mcp/agents/report_agent.py"] = render_report_agent()
   ```

   The card, the `run.sh` line and the URL variable are already generated from the registry, and the lead gets an
   `ask_report_agent` tool from the card with no change to its code.

8. **Check the lead's prompt.** If the lead should use the new agent in a particular way, say so in
   `<choosing_agents>` or `<examples>` in `RS/src/a2a_mcp/prompts/lead.md`. Most agents need nothing, because the
   card is enough.

9. **Verify:**

   ```bash
   python -m pytest backend/tests -q
   python - <<'EOF'
   from backend.services.a2a.templates.package import render_a2a_runtime_package
   files = render_a2a_runtime_package("ctx")
   for p in ("src/a2a_mcp/agents/report_agent.py", "agent_cards/report_agent.json",
             "src/a2a_mcp/prompts/report_agent.md"):
       assert p in files, p
   compile(files["src/a2a_mcp/agents/report_agent.py"], "report_agent.py", "exec")
   print(files["run.sh"].count("report_agent.json"), "launch line(s)")
   EOF
   ```

   Then export a lens, build the image, and check `logs/report.log` and `/.well-known/agent-card.json` on its
   port. Finally ask a question that should go to it; `logs/orchestrator.log` shows which agents the lead asked.

### 3.3 Remove or rename a default agent

- **Remove:** delete its `DEFAULT_AGENTS` entry, its `agents.yaml` key, its `DEFAULT_AGENT_ROLES` entry and its
  `package.py` line. `stamp_a2a_runtime` prunes stale A2A rows on the next analysis or export.
- **Rename:** change the label. The safe stem, card, module, class and URL variable all follow from it. Update
  the class name and the name passed to `super().__init__` in the module as well.
- Designs that name the old label (workflow steps, and so the playbooks built from them) keep naming it until the
  analysis is re-run.

---

## 4. Domain agents

### 4.1 Where they come from

1. **The analysis** (`backend/services/new_analysis/`, a staged pipeline):
   - the `workflow` stage designs the agents (`name`, `role`, `description`, `jobs`, `connectors`, `trust`) and each
     job's flow: steps with `agent`, `does`, `uses`, `records`, `after` and `when`;
   - the `tools` stage designs each tool as a recipe: `op`, `source`, `second`, `params`, `asks`, `logic`
     ([tools.md §3](tools.md#3-domain-tools-the-tool-library)).
2. **`new_analysis/build.build()`** runs at the end of the analysis, and again for Generate System. It writes:
   - `Tool` rows (`source="analysis"`), whose spec is the recipe;
   - `Agent` rows. The `system_prompt` is the agent's role, then for each of its jobs the trigger, the goal and
     **only that agent's own steps**, then a closing rule (`FOLLOW`): do your steps only as far as the request needs,
     write only when asked, never ask another agent. The `spec` is `{peers, jobs, trust}`;
   - the agent → tool links and the `AgentConnector` bindings (an allow list of tools, `write_policy` default
     `confirm`).

   Rows with any other `source`, such as an agent created in Studio, are kept as they are.
3. **Generate System** (the build worker runs `build.build(final=True)`):
   - renders each tool's module (`build/tool_mapping.module`);
   - renders each agent's module with `build/codegen._generate_agent_code`, which goes through
     `render_domain_package`, the export's own path, so Studio shows exactly what ships;
   - marks what rendered Ready, then runs `stamp_a2a_runtime`.
4. **Studio** (`backend/routers/agents.py`, `tools.py`) lets the SME:
   - create, rename, delete and re-link agents and tools;
   - regenerate one item's spec or code;
   - change connector bindings (`/api/v1/lenses/{id}/connector-bindings`: `GET`, `POST`, and `PUT /{binding_id}` for
     the tool filter and write policy).

A row counts as a domain agent when its `source` is **not** in `A2A_AGENT_SOURCES`.

### 4.2 What ships

At export, `spice_project_builder.domain_runtime_agents()` produces one dict per domain agent:

```python
{
  "name": ..., "role": ..., "description": ...,
  "system_prompt": row.system_prompt or spec.system_prompt or "",
  "tools": [{"name", "description", "code", "spec"}],   # its own tools; per-source data tools are left out
  "connectors": [...],                                   # its gateway bindings
}
```

`agents/domain_agents.render_domain_package()` then writes:

| File | Content |
|---|---|
| `agent_cards/<safe>_agent.json` | Description; one role skill, one skill per tool and one per bound connector; the contract: role `domain`, the records each tool reads, the connected `systems` |
| `src/a2a_mcp/agents/<safe>_agent.py` | `RS/per_agent/domain_agent.py`: a `DomainAgent` subclass passing its name, prompt name, tools (`bounded(...)`), description, gateway agent and connector guides |
| `src/a2a_mcp/prompts/<safe>_agent.md` | Its system prompt |
| `src/a2a_mcp/tools/<module>.py` | One per tool whose code defines a top-level `async def <ToolName>(...)` |
| `src/a2a_mcp/common/gateway.py` | The gateway client, shipped with any domain agent |

The lens also ships its playbooks and rules (§4.5), and the connector gateway when an agent is bound to a connector
([mcp.md](mcp.md)).

**Not shipped:** skills. SKILL.md files are no longer exported, and the publish gate (`lens_export.require_publishable`)
checks only each domain agent's system prompt and tool code.

Collision rules:

- A domain agent whose safe name equals a default agent's gets a ` Domain` / `_domain` suffix. It never
  replaces the default agent.
- A tool module whose name is taken by a built-in tool or by other code gets `_2`, `_3`, …; the same code under the
  same name shares one file.

### 4.3 How a domain agent runs

`DomainAgent` (`common/domain_agent.py`, shipped only with domain agents, beside `common/gateway.py`) is a
`LensAgent` with:

- **Tools:** its own tools, each wrapped in `bounded` (a worker thread, a time limit, a plain-JSON result cut to
  size); the analysis operations every domain agent has (`tools/analysis_tool.py`: `profile_data`, `search_tools`,
  `describe_tool`, `run_tool`); and, with connectors, a `GatewayToolset` that lists its connector tools from the
  gateway each turn.
- **Instruction:** `HOW_RECORDS_ARRIVE` (the records arrive with the request; never ask another agent), its own
  prompt, the analysis rules, and with connectors the connector rules plus each bound connector's guide
  (`prompts/<type>_connector.md`). The plugins add the rules, the reduced memory and the date.
- **Session:** the record sets handed with the request (`magnify/records` data parts, under `peer_data`), and with
  connectors the user's token and its gateway agent name.

It ends its task in one of three ways:

| Ending | When |
|---|---|
| `COMPLETED` with its answer | the normal case |
| `INPUT_REQUIRED` with `adk_request_confirmation` calls | a connector call needs the user's approval or sign-in (§2.6) |
| `INPUT_REQUIRED` with `magnify/needs` | a tool recorded missing records (`missing_records`: a library tool's fields, or a recipe's `data_request`) |

A domain agent asks no other agent for anything.

### 4.4 Tools

A domain agent's tools are recipes or library tools, never free-form generated code. How they are designed,
rendered and run is in [tools.md §3](tools.md#3-domain-tools-the-tool-library).

### 4.5 Playbooks and rules: the design at runtime

Both are built from the design by code, word for word. No model writes them.

| File in the image | Built by | Content | Read by |
|---|---|---|---|
| `src/a2a_mcp/prompts/playbooks/<job>.md` | `new_analysis/playbooks.files()` | Front-matter `name` (the job id) and `description` (its trigger or goal, plus up to three example phrasings from the intents). Then the title, goal, who asks and what it produces; `## Steps`, one line each: the step, its agent and what it does ("works out", "changes data; the user approves it first", …), its records, `after step n`, `only when …`; `## Rules`: each job rule with its setting value | `common/prompts.playbooks()`. The lead's instruction lists each name and description; `read_playbook` returns the whole text |
| `src/a2a_mcp/prompts/rules/RULES.md` | `new_analysis/rules.files()` | The domain context as the user wrote it; `## Settings`, one line per value (settings that share a value share the line); `## Policies` from the design; `## Clarified`, the clarification answers | `RulesPlugin`, on every model call of every agent |

The domain context reaches every agent, the Orchestrator included, through `RULES.md`. It is not part of the lens
context, and neither are the job flows: the lead reads a job's flow from its playbook when a request is that job.

### 4.6 Getting a domain agent into a lens: checklist

1. Run the analysis. The workflow and tools stages design the agents and tools, and `build.build()` creates the rows.
   - Or create one in Studio: `POST /api/v1/lenses/{id}/agents/`.
2. Link its tools: `POST /agents/{aid}/tools`. This **replaces** all existing links. Bind its connectors with
   `POST /connector-bindings`.
3. Run Generate System, or per item: `POST /agents/{aid}/generate-spec`, `/agents/{aid}/generate-code` and
   `/tools/{tid}/generate-code`.
4. Check:
   - the agent has a `system_prompt`;
   - each tool's module defines a top-level `async def <ToolName>(...)`. The publish gate refuses missing code, and
     an agent that lost every tool the analysis designed for it.
5. Export (`GET /export`) and inspect the zip: `agent_cards/<safe>_agent.json`, `src/a2a_mcp/agents/<safe>_agent.py`,
   `src/a2a_mcp/prompts/<safe>_agent.md`, its tool modules in `src/a2a_mcp/tools/`, `src/a2a_mcp/prompts/playbooks/`
   and `src/a2a_mcp/prompts/rules/`.
6. In the running image, ask a question in the agent's domain. `logs/orchestrator.log` shows what the lead asked,
   and `logs/<safe>.log` the agent's tool calls.

### 4.7 Change how *every* domain agent behaves

- Edit `DomainAgent` in `RS/src/a2a_mcp/common/domain_agent.py`: the instruction layout, what the session holds, how it
  pauses.
- Edit `RS/per_agent/domain_agent.py` for what each module passes in. Values from Magnify are `__TOKEN__`s filled in
  `agents/domain_agents.render_domain_agent`, embedded as Python literals (`repr`), never formatted into code.

---

## 5. Evals

`scripts/routing_eval.py` runs a lens's own Orchestrator over labelled questions and scores which agents it asks.
Every agent call is answered with a stand-in, so it measures routing, not answers.

- `scripts/routing_eval_cases.yml`: the cases, keyed by lens id. `need` is the agents a question needs, `ok` the
  agents that may also be asked, `ask` means the lens should ask the user first, and `turns` is earlier conversation.
- `scripts/export_lens.py <lens_id> <dir>`: unzips a lens's export into a folder to run against.

How to run it, the baseline and the results are in
[agent_runtime_plan.md §4](../agent_runtime_plan.md#4-evals-proof-that-it-improved) and
[§10](../agent_runtime_plan.md#10-progress).

---

## 6. Known gaps (not yet fixed)

- The Data Retrieval Agent is still the frozen string file `agents/data_retrieval_agent.py`. It does not use
  `LensAgent` or the memory and clock plugins.
- The lead's final answer arrives whole, not streamed. A forwarded answer arrives whole too.
- Only the Orchestrator sets a model role, so `LLM_MODEL_LEAD` is the only `LLM_MODEL_<ROLE>` that has an effect.
- A paused turn has been verified through the bridge, but not yet end to end in a running Beam
  ([agent_runtime_plan.md §10](../agent_runtime_plan.md#still-to-do)).
- Recipe configs are bound by a model at runtime ([tools.md §5](tools.md#5-known-gaps-not-yet-fixed)), and MCP
  elicitation from remote connectors is not yet passed through as forms ([mcp.md §6](mcp.md#6-known-gaps-not-yet-fixed)).
