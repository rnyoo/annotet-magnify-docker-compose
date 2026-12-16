# How A2A plugs the agents together: from playbook to final answer

This doc follows one chat message through a running lens: which file hands what to which, over which connection and
in what format. [lens_build.md](lens_build.md) explains how these files are generated, and [files.md](files.md) is the
map of where they live.

Paths are relative to `src/a2a_mcp/` in the image, which is `backend/services/a2a/runtime_src/src/a2a_mcp/` in this
repo. `app/` and `agent_cards/` sit at the image root. The examples use the oracle2 lens, whose image runs a2a-sdk 1.2.3
and google-adk 2.13.0.

Related: [lens_build.md](lens_build.md) · [files.md](files.md) · [agents.md](agents.md) · [mcp.md](mcp.md)

---

## The short version

- Every agent is its own process and its own A2A server. One container holds them all, with the chat bridge and the
  Spice engine.
- The only link between agents is an A2A task, and only the Orchestrator starts them. Agents never call each other.
- The agent card is the plug: it tells the Orchestrator who an agent is, what it can do and which records it needs.
- A playbook is guidance for the Orchestrator's model. No code runs it. The model reads it and writes a plan; code
  checks, completes and runs that plan.
- Each plan step is one A2A task to one agent.

```
Beam ── POST /chat/mcp (SSE) ──> bridge :8000 ── A2A ──> Orchestrator :10101
                                                              │  one A2A task per plan step
        ┌──────────────────┬───────────────┬──────────────────┼───────────────────┐
  Data Retrieval        Utility         Document          Dashboard         Domain agents
     :10102             :10103           :10104            :10105            :10106 and up
        │ MCP over HTTP                    │ MCP over stdio    │ MCP over HTTP     │ HTTP, for connector tools
   spiced :8090                       office engine        Superset        gateway :10100 → MCP servers
```

---

## 1. The words used here

| Word | What it is in a lens |
|---|---|
| Agent card | `agent_cards/<safe>_agent.json`: name, URL, skills and contract |
| Contract | A2A extension on the card: the agent's role, the records each skill reads, its connected systems |
| Task | One request to one agent. Each plan step is one task, with its own task id. |
| `contextId` | The conversation id, the same on every hop of a turn |
| Message | What goes to an agent: a text part, an optional data part, metadata |
| Status update | Progress from an agent while it works, with a `kind` in its metadata |
| Artifact | The agent's answer, with citations in its metadata |
| `input-required` | The task's state when it pauses |
| Turn | One user message and everything done for it |
| ADK session | One agent's scratchpad for one turn. It is not conversation memory. |
| Tool confirmation | ADK's way to pause a tool until the user answers |

---

## 2. What is plugged in before the first message

### 2.1 Processes and ports

| Process | Port | Role | Started from |
|---|---|---|---|
| Connector gateway | 10100 | Reaches connectors; only when an agent uses one, so oracle2 has none | `python -m a2a_mcp.gateway` |
| Orchestrator Agent | 10101 | lead | `agents/__main__.py` and its card |
| Data Retrieval Agent | 10102 | data | Same |
| Utility Agent | 10103 | service | Same |
| Document Agent | 10104 | producer | Same |
| Dashboard Agent | 10105 | producer | Same |
| Order Hotspot Analyst Agent | 10106 | domain; further domain agents take the next ports | Same |
| FastAPI bridge | 8000 | Beam's entry point | `uvicorn app.main:app` |
| Spice engine | 8090 | Data | `spiced`, from `startup.sh` |

`run.sh` does this in order:

1. Sets each port variable, such as `DATA_RETRIEVAL_PORT`.
2. `set_agent_url` writes each URL variable, such as `DATA_RETRIEVAL_AGENT_URL=http://127.0.0.1:10102/`, into `.env`
   and exports it.
3. Starts the gateway, when the lens has one.
4. Starts every agent in the background, with its own log in `logs/`.
5. Waits for each agent's `/.well-known/agent-card.json`, the gateway's `/ready`, and Spice's `/v1/ready`.
6. Starts the bridge, so no chat arrives before everything can answer it.

### 2.2 The agent card

A card has no URL of its own. It holds `${env:ORDER_HOTSPOT_ANALYST_AGENT_URL}`, and the value comes from `run.sh`, so a
card always matches the port the agent bound.

| Card field | Read by | Used for |
|---|---|---|
| `name` | `get_agent`, `plan_schema` | Which class starts; the list of agents a plan may name |
| `description` | `contracts.describe` | The roster in the Orchestrator's prompt |
| `supportedInterfaces[].url` | `cards.resolve_env`, `a2a_client.agent_card` | Where to dial |
| `capabilities.extensions[].params.role` | `contracts.agent_info` | How a plan uses the agent |
| `...params.skills[].reads` | `plan.expand` | Which records to fetch before the agent runs |
| `...params.systems` | `plan_schema`, `plan.fallbacks` | The connected systems a plan can name |
| `skills[]` | `describe`, `check`, `_delivered_skills` | What the agent can be asked for, and the `deliver` list |

The role decides how a plan treats an agent. A card with no contract counts as `service`.

| Role | Agents | In a plan |
|---|---|---|
| `data` | Data Retrieval | Source of every fact in uploads; also fetches records for domain agents |
| `domain` | Designed by the analysis | Must name its skills; its records are fetched first and handed to it |
| `producer` | Document, Dashboard | Runs after every other step, and is handed everything found |
| `service` | Utility, or any card with no contract | Answers from its own system |

### 2.3 One agent process

`agents/__main__.py` is the same for every agent:

1. Reads the card from `--agent-card`, and resolves its URL.
2. `get_agent` picks the class: the Orchestrator and Data Retrieval by name; any other agent from
   `a2a_mcp.agents.<safe>_agent`, with the class named after it.
3. Wraps the agent in `GenericAgentExecutor`, and that in `StopOnDisconnectRequestHandler`, with `store.TASKS` as the
   task store.
4. Serves two routes: `/.well-known/agent-card.json`, and JSON-RPC at `/` (`SendStreamingMessage`, `CancelTask`).
5. On start, `store.prepare()` creates the state tables in Postgres (`CHAT_DB_URL`, schema `lens_runtime`). Without a
   database, state stays in the process.

### 2.4 The agent classes

| Class | File | What it adds |
|---|---|---|
| `BaseAgent` | `common/base_agent.py` | The `stream()` contract, and the event shapes |
| `LensAgent` | `common/lens_agent.py` | An ADK agent from a name, a prompt and tools; `session()` and `events()` |
| `DomainAgent` | `common/domain_agent.py` | Handed records, analysis tools, connector tools, reporting missing records |
| `OrchestratorAgent` | `agents/orchestrator_agent.py` | `run_plan`, `read_playbook`, and its own `stream()` |
| `DataRetrievalAgent` | `agents/data_retrieval_agent.py` | Spice tools, and fetch mode |
| `UtilityAgent` | `agents/utility_agent.py` | Dates, currency, metals, policy rates, web search |
| `DocumentAgent` | `agents/document_agent.py` | Office tools over MCP, and file delivery |
| `DashboardAgent` | `agents/dashboard_agent.py` | Superset chart tools, opened with Beam's grant |

Every request to every agent goes the same way down:

```
GenericAgentExecutor.execute → agent.stream → LensAgent.events → AgentRunner.run_stream → ADK Runner → model and tools
```

Events come back up the same way. `to_a2a_event` shapes each one, and the executor turns it into an A2A event.

### 2.5 What each model call carries

Three ADK plugins in `common/plugins.py` add text to every call, so no agent assembles it.

| Text | Source | Added by | Left out when |
|---|---|---|---|
| `RULES.md` | `prompts/rules/`, read on every call | `RulesPlugin` | The request is a fetch |
| Memory and answer preferences | The request | `MemoryPlugin` | The request is a fetch |
| Date, with this week, last week and last month worked out | `llm.calendar()` | `ClockPlugin` | Never |

Each agent's own instruction is built differently:

| Agent | Instruction |
|---|---|
| Orchestrator | `lead.md` without its `<answer>` block, then `## Agents` (`describe`), `## Lens context`, `## Playbooks`, and `## Uploaded to this assistant` |
| Domain agent | `HOW_RECORDS_ARRIVE`, `prompts/<safe>_agent.md`, `analysis_tool.RULES`, and the connector guides |
| Data Retrieval | Its prompt without the `<fetch>` block, or only that block on a fetch, then `=== ENGINE DATASETS ===` |
| Dashboard | Its prompt, filled in with Beam's grant |
| Utility, Document | `prompts/<safe>_agent.md` |

The `## Uploaded to this assistant` list is read from the engine by `uploads()`, at most every 30 seconds per assistant.

---

## 3. Playbooks

A playbook is a file, `prompts/playbooks/<job>.md`, one per job the analysis designed.

```markdown
---
name: analyze_order_hotspots
description: person asks to analyze order management data or identify hotspots (e.g. "...")
---
# Analyze Order Management Hotspots
Goal: ...

## Steps
1. Read BIP file ... — Data Retrieval Agent reads (bip file, order line)
2. Validate that BIP file contains all required columns ... — Order Hotspot Analyst Agent works out ...; after step 1

## Rules
- scheduled_stuck_age_days: 1
```

It reaches the model like this:

1. `common/prompts.playbooks()` loads every file when the Orchestrator starts, as `{name: (description, text)}`.
2. `OrchestratorAgent.instruction()` lists only each name and description under `## Playbooks`.
3. When a request matches a job, `lead.md` tells the model to read that playbook first and to plan by it, only as far
   as the request needs.
4. The model calls `read_playbook(name)`. The trace shows "Reading playbook: <name>", and the model gets the full text.
5. The model writes a `run_plan` call.

Nothing links a playbook's steps to plan steps. The 12 steps of oracle2's job do not run by themselves: the model
decides which agents and skills to use, and step numbers do not appear in the plan. A step that changes data or
notifies people runs only when the user asked for it.

---

## 4. One turn, step by step

### 4.1 Beam to the bridge

Beam sends `POST /chat/mcp` to `app/routers/chat.py`, with `prompt`, `assistant_id`, `conversation_id`, `user_id`,
`turn_id`, `memory` and, when answering a pause, `resume`.

- The sign-in token comes from the `Authorization` header; the body's `auth_token` is the fallback.
- `X-Assistant-Id`, `X-User-Id` and `X-Turn-Id` headers work for direct callers.
- A missing `conversation_id` gets a new uuid.

### 4.2 The bridge to the Orchestrator

1. Reads `agent_cards/orchestrator_agent.json`, and points it at `ORCHESTRATOR_AGENT_URL`.
2. Builds the message with `a2a_client.user_message`: the prompt as text, `contextId` as the conversation id, and
   `assistant_id`, `user_id`, `turn_id` and `memory` as metadata.
3. Opens the stream with `a2a_client.stream`, accepting `text/plain`. The token travels as the request's
   `Authorization` header, never in the message, so no stored task holds it.

### 4.3 The server side of any A2A call

`GenericAgentExecutor.execute` in `common/agent_executor.py` is the same for all agents. It reads:

| From the request | Becomes |
|---|---|
| Text parts | `query` |
| Metadata `assistant_id`, `user_id`, `turn_id`, `step_id`, `memory` | `stream()` arguments |
| Metadata `export_text`, `records_for` | Keyword arguments, only when present |
| `Authorization` header | `auth_token` |
| `acceptedOutputModes` holding `application/json` | `accepts_data` |
| Data parts | `inputs` |
| Function responses, on a task that already exists | `answers` |

Everything per-request is an argument, never a field on the agent, because one agent instance serves every assistant
and user at once.

Then it maps what `stream()` yields:

| `stream()` yields | The executor sends |
|---|---|
| `kind: "answer"` | An artifact chunk |
| `is_task_complete` | The last artifact chunk, with `sources` and `agents` in its metadata and a data part when the caller accepts JSON; then `completed` |
| `require_user_input` | `input-required`, with the text, any data, and the confirmation calls |
| Anything else | A `working` status, with `kind`, `tool`, `arguments`, `output`, `found`, `id`, `label` and `parent` in its metadata |
| An exception | An artifact saying the agent could not complete the request; then `failed` |

### 4.4 The Orchestrator starts the turn

`OrchestratorAgent.stream`:

1. On its first request, `plan_tools()` loads every other agent's card into `self.agents`, and builds `run_plan` and
   `read_playbook`.
2. Creates `TurnState(question, earlier_answers(memory))`.
3. Creates `A2ATransport`, holding the cards, the identity, the **reduced** memory and the token.
4. Sets `TURN`, a context variable holding the state, the transport and a queue's `put`.
5. Starts the ADK run in a background task. Everything from the model and every step goes through that one queue, and
   the loop in `stream()` yields it upward.

`turn_id` falls back to the Orchestrator's task id, so every agent has one. In that loop, the Orchestrator's own tool
calls stay hidden, and its plain text becomes a line in the trace.

### 4.5 The model decides

`lead.md` tells the model when it may answer itself: greetings, what the assistant does, anything about the
conversation so far, and settled general knowledge. Anything else runs a plan. If it answers itself, the turn ends here
with no A2A call.

### 4.6 `run_plan`

`RunPlan` in `agents/orchestrator_agent.py` is an ADK tool. Its parameters come from `plan.plan_schema(agents)`, so the
agent names, `deliver` skills and `systems` are lists read from the cards.

| Field | Required | Meaning |
|---|---|---|
| `steps[].id` | Yes | 1, 2, ... |
| `steps[].agent` | Yes | The agent's exact name |
| `steps[].ask` | Yes | The task in one or two sentences |
| `steps[].skills` | Domain steps | The skill ids this step uses |
| `steps[].scope` | No | What a domain step's records are limited to |
| `steps[].depends_on` | No | Steps whose answers this one needs |
| `steps[].attach` | No | Earlier answers, as `turn:<n>` |
| `reply_directly` | No | The one step's answer is the whole reply |
| `deliver` | When the lens has producers | File or chart skills the user asked to receive |
| `systems` | When the lens has connected systems | Systems the request is about |

`executor.prepare` turns the call into the plan that runs:

| Order | Function | What it does |
|---|---|---|
| 1 | `parse` | Reads the arguments, and repairs lists sent as JSON text |
| 2 | `fallbacks` | Adds a step for a named system the plan left out. When a plan works in a connected system, the Data Retrieval step runs only if those steps find nothing (`fallback_for`), and code adds that step when the plan has none. |
| 3 | `deliveries` | Adds the producer step for a `deliver` skill the plan left out, as `d1`, with the user's message as its ask |
| 4 | `check` | Finds unknown agents or skills, a domain step with no skills, bad `attach`, unknown dependencies, cycles and repeated asks |
| 5 | `expand` | Adds the record fetches, and makes producers wait for everything else |
| 6 | Limits | At most 8 steps, and at most 4 Data Retrieval steps |

If anything fails, `run_plan` returns the problems and the model corrects its plan. A turn runs one plan: a second call
in the same response is refused.

**How `expand` adds records.** For each domain step, it reads what the named skills declare on the card, and adds a
step that fetches them:

- At most two record requests per step: the first record set of every skill, then the second of those that compare two.
- The ask comes from `records_ask`: `Records: <data_request>.`, then `Limited to: <scope>.` and `Columns: ...`. It never
  holds the user's question, because a fetch that read it would work out the answer itself.
- The step id is `<step>.data1`, and `for_step` points at the domain step.
- Two steps with the same request share one fetch.

### 4.7 Running the steps

`executor.run` loops: it starts every step whose dependencies are done, waits for the first to finish, and repeats.
Independent steps run at the same time. A step that waits on a paused step stays waiting.

`_blocked` decides whether a step should run at all. A blocked step is recorded as `skipped` and is never sent.

| Step | Skipped when |
|---|---|
| Fallback step | A system step answered and found something |
| Producer | Nothing it was to be made from produced anything |
| Domain | Its fetch failed, or returned no rows |
| Any other | A step it needed did not answer |

`_run_step` builds the request:

| Part | Content |
|---|---|
| Text | The ask; `Skills: <ids>` on a domain step; then `state.material(...)` |
| Material | The answers of the steps it waits for, and attached earlier answers. A domain step's own fetch text is left out, since its rows travel as data. |
| Records | `state.records_for(step)`: its own fetches when it has any, otherwise every step it waits on |
| `records_for` | The domain step this fetch is for |
| `export_text` | Attached earlier answers, for a producer |

A producer's material starts with "MATERIAL GATHERED FOR THIS REQUEST", and anyone else's with "RESULTS FOUND FOR THIS
REQUEST". Material is cut at 30,000 characters.

### 4.8 One step as one A2A task

`orchestration/a2a_transport.py` is the only file in the orchestration code that speaks A2A.

`_message` builds a message with these parts:

- text: the request;
- data: `{"type": "magnify/records", "schemaVersion": "1", "results": [...]}`, when there are records;
- metadata: `assistant_id`, `user_id`, `turn_id`, reduced `memory`, `step_id`, and `records_for` or `export_text`.

It sends the message with `acceptedOutputModes: ["application/json", "text/plain"]`, then reads the stream:

| Event | What the transport does |
|---|---|
| `Task` | Keeps the task id |
| `TaskStatusUpdateEvent` | `_status`: keeps the state, turns tool calls and narration into trace frames, keeps `found`, needs and confirmation calls |
| `TaskArtifactUpdateEvent` | `_artifact`: keeps the text, record sets and sources |
| `Message` | Keeps the text |

The final state becomes the `StepResult`'s status:

| Task ended | `StepResult.status` | What happens next |
|---|---|---|
| `completed` | `ok` | Its answer feeds later steps and the final answer |
| `input-required` with confirmation calls | `needs_user` | The turn pauses (section 8) |
| `input-required` without them | `needs_input` | Records are missing; it is reported and never fetched again |
| `failed`, `rejected`, `canceled`, `auth-required` | `failed` | "AGENT UNAVAILABLE" in the report |
| The agent could not be reached | `failed` | Same, so one agent failing never fails the turn |

Text over 60,000 characters is cut.

### 4.9 Inside each agent

**ADK runner.** `common/agent_runner.py` gives each turn its own session, `<contextId>:<taskId>`, and deletes it when
the turn ends, unless it waits for the user. Models run with SSE streaming, so the LLM gateway's read timeout only
bounds the gap between chunks. Partial events are dropped, and complete ones become `tool_call`, `tool_result`,
`thought` and `final_result`. `context_plugins()` is applied here.

**Data Retrieval Agent, asked a question.** It has the Spice MCP tools, sends `x-assistant-id` on each call, and can run
up to 30 rounds of tool calls. Its citations and, for a caller accepting JSON, the latest table rows are added when it
finishes (`_finish_turn`).

**Data Retrieval Agent, fetching (`records_for` set).**

1. `LensAgent.session` puts `records_for` into `RECORDS_STATE`.
2. The rules and memory plugins skip themselves, because the raw rows must not be filtered.
3. `_instruction` gives only the `<fetch>` block.
4. `SpiceToolset.get_tools` offers only `return_rows`, the document list and `table_schema`.
5. `return_rows` runs one SELECT with no LIMIT, up to 2,000 rows, keeps the rows in `RESULT_STATE`, and ends the turn
   with "Returned N row(s)."

**Domain agent.**

1. `session()` puts the handed records in session state as `PEER_DATA`, so the model never copies rows into a call.
2. The model sees its ask and `Skills:`, and calls its tools with their parameters only.
3. `bounded` runs each tool in a worker thread, with a time limit (180 seconds for a recipe), and keeps the result
   under 20,000 characters.
4. `run_recipe` reads `PEER_DATA`, binds the recipe's logic to the columns that arrived, and runs the library operation.
5. If records are missing, the tool records them in `MISSING_RECORDS`, and `stream()` ends the task as `input-required`
   with a `magnify/needs` data part.

It also has `profile_data`, `search_tools`, `describe_tool` and `run_tool`, and connector tools when the lens binds any.

**Connector tools.** `GatewayToolset` lists `/agents/<agent>/tools` from the gateway, and `GatewayTool` posts each call
to `/agents/<agent>/call`, as the signed-in user. `gateway/policy.py` decides:

| Tool | Decision |
|---|---|
| Read | Runs |
| `write_policy` is `workflow_only` | Refused |
| Already approved by the user | Runs |
| Destructive | Asks every time |
| Write, with `write_policy` `allow`, or allowed for this chat | Runs |
| Any other write | Asks |

**Document Agent.** It opens the office engine over MCP on stdio when first needed. `_DeliveringTool` wraps every tool,
so a file is uploaded to the object store inside the tool call, and a failed upload is a failed tool. With `export_text`,
the code copies the text into the file itself, so the model cannot shorten it. If a tool was tried and no file was made,
the answer says so.

**Dashboard Agent.** `_open_charts` fetches Beam's grant for this assistant and user before the model runs, and the
Superset MCP session uses that token. Adding to the dashboard is offered only to a user with the manage identity. Charts
appear below the answer.

**Utility Agent.** A plain `LensAgent` with built-in tools.

### 4.10 The answer

When the plan is done, `RunPlan.outcome` ends the turn. It sets ADK's `skip_summarization`, so `run_plan`'s result is
the turn's final response and the model is not called again.

- **Passed on as it is:** the plan has one own step, that step answered, its agent is `data` or `service`, and the model
  set `reply_directly`.
- **Written:** in every other case, `answer()` makes one model call with no tools. Its prompt is `WRITER` (the
  `<answer>` block of `lead.md` with the lens context), then the question and `state.report(...)`, then `ANSWER_RULE`.
  It carries the rules, the memory without the transcript, and the date. The text streams out a line or 200 characters
  at a time, as `kind: "answer"`.

`state.report` labels each step, and the writer's prompt says what each label means:

| Step's outcome | In the report |
|---|---|
| `ok` | Its answer. A fetch for a domain step that answered is cut to 4,000 characters. |
| Declined | "DECLINED BY THE USER" |
| `skipped` | "NOT RUN", with the reason |
| `needs_input` | "COULD NOT ANSWER", with the missing records |
| `failed` | "AGENT UNAVAILABLE", with a note not to report the data as absent |

### 4.11 Finishing

Back in `OrchestratorAgent.stream`:

1. If the turn is paused, it yields the questions and stops.
2. If the Document Agent ran, `delivered_files` checks the object store. If nothing was delivered, a note is added.
3. `state.sources()` merges citations, keeping the best score per passage or table.
4. It yields the final event with `sources` and `agents`.

The executor sends the last artifact and `completed`. The handler then deletes the finished task from the store.

### 4.12 The bridge to Beam

The bridge turns the Orchestrator's stream into SSE frames:

| A2A event | SSE frame |
|---|---|
| Artifact with sources | `{"type":"sources","sources":[...]}` |
| Artifact text | `{"type":"content","delta":...}`, through `_LinkFilter` |
| Status with `kind` `block_start`, `block_end` or `thought` | The same `type`, with `id`, `label`, `parent`, and `data` for a thought; the tenant's table prefix is removed |
| Status with `kind` `tool_call` | `{"type":"tool_call","name":...,"arguments":...}`, which Beam stores so a later turn can run it again |
| Other status text | `content`, with `"progress": true` when it has a `kind` |
| Paused, with cards | Its message as `content`; the cards go on the end frame |
| An exception | `content` holding the error |
| The end | `{"type":"end","content":"","agent_name":"...","input_required":...}` |

- `: keepalive` goes out after 15 seconds of silence, so Beam's read timeout does not cut a long turn.
- `_LinkFilter` removes links that models invent to files, and keeps their labels. Real files reach the user through the
  object store.

---

## 5. How records travel

Rows never pass through a model. This is their whole path:

```
return_rows                         the Data Retrieval Agent's tool
  → RESULT_STATE                    {"data": {"columns", "rows", "truncated"}}
  → LensAgent.events                merged into the final event
  → GenericAgentExecutor            a data part, because the Orchestrator accepts JSON
  → A2ATransport._artifact          StepResult.records
  → TurnState.records_for           the rows for the waiting step
  → A2ATransport._message           a magnify/records data part
  → GenericAgentExecutor            inputs
  → DomainAgent.session             PEER_DATA in the ADK session
  → run_recipe                      the tool's rows
```

| Data type | Direction | Holds |
|---|---|---|
| `{"columns", "rows", "truncated"}` | Data Retrieval to Orchestrator | One record set |
| `magnify/records` | Orchestrator to an agent | `results`: record sets |
| `magnify/needs` | Domain agent to Orchestrator | `needs`: the record sets it lacks |

---

## 6. The Thinking panel

`orchestration/trace.py` builds the frames, which Beam renders as one panel.

| Function | Frame | Used for |
|---|---|---|
| `opened`, `closed` | `block_start`, `block_end` | An agent's block, or the writer's |
| `said` | `thought` | The plan, narration, a request, a response |
| `block` | All three | A finished line, such as "Reading playbook: ..." |
| `called` | Row text | A tool call: the tool, its skill's description, its input |
| `reply` | Row text | A step's answer, with up to 50 rows |

Blocks hold together through `parent`: the lead block, then one `step:<id>` block per step, with "Query from
Orchestrator Agent" and "Response to Orchestrator Agent" inside it. For the Data Retrieval Agent, each row shows the
`-- purpose` line that starts its SQL, and `tool_output` gives the row count and first 3 rows.

---

## 7. Identity, tokens and memory

| Value | Travels as | Used for |
|---|---|---|
| `assistant_id` | Message metadata, then `x-assistant-id` to Spice | Which tenant's data. The engine refuses a request without it in `trusted_header` mode. |
| `user_id` | Message metadata | The ADK session's user, and connector calls |
| `contextId` | A2A message | The conversation, on every hop |
| `turn_id` | Message metadata | Where a file is delivered, and per-turn budgets |
| `step_id` | Message metadata | Which plan step a request is |
| Sign-in token | `Authorization` header; `temp:` session state | Connector calls and Beam's chart grant. Never stored in a message, a task or a session. |

| Reader | Memory it gets |
|---|---|
| Orchestrator | The whole envelope |
| The writer | The envelope, without the transcript |
| Other agents | `reduce_for_subagent`: preferences, prior tool calls, agent profile, procedural memory; no transcript |
| A fetch | None |

Agents see nothing of the conversation, only what their step asks and hands them. Earlier answers reach them through
`attach` (`turn:<n>`), read from the memory by `earlier_answers`.

---

## 8. Pausing for the user, and resuming

A turn pauses when a connector write needs approval. The pause is ADK tool confirmation at both levels, and the same
A2A task continues afterwards.

**Pausing:**

1. The gateway answers `needs_confirmation`, and `GatewayTool` calls `tool_context.request_confirmation(hint, payload)`.
2. ADK pauses that agent's run. Its session stays in Postgres.
3. `AgentRunner` yields `paused`, and the executor sends `input-required` with the `adk_request_confirmation` calls.
4. The transport records the step as `needs_user`, with its calls.
5. `executor.run` runs on with whatever does not need that step, then returns.
6. `RunPlan.run_async` saves `state.snapshot()`, then pauses the Orchestrator's own run the same way.
7. `OrchestratorAgent.questions` collects each agent's calls, with the agent's name added by `_signed`.
8. The executor sends `input-required`. The bridge turns the calls into cards (`_cards`), and sends them on the end frame
   as `input_required`, with `resume_state` as the Orchestrator's task id.

**Resuming:**

1. Beam sends `/chat/mcp` again, with `resume: {resume_state, answers: [{id, status, payload}]}`.
2. `_answers` makes each answer an ADK function response, and the message continues the same task.
3. The executor finds the existing task, and passes the `answers` on.
4. `OrchestratorAgent.stream` loads the session, and restores the `TurnState`.
5. `relay` sends each answer to the agent that asked, through `executor.resume`, on that agent's paused task.
6. That agent's ADK run calls the tool again, with `tool_confirmation` set. An approved call goes through the gateway
   with the user's edits. A declined one tells the model to report the decline.
7. `executor.run` finishes the rest of the plan.
8. Once nothing waits, `relay` confirms the waiting `run_plan` call. It runs again, sees `tool_confirmation`, and calls
   `outcome`, so the answer is written once from every result.

A paused session and task are kept for 24 hours, and an hourly sweep drops older ones. An answer after that gets "That
question has expired". An answer to something no longer waiting is ignored.

---

## 9. Stopping and failures

**Stop travels hop by hop.** When Beam closes the stream, the bridge cancels the Orchestrator's task. Its plan's running
steps are cancelled, and `A2ATransport` cancels each agent's task, so tools stop too. `StopOnDisconnectRequestHandler`
does the same for any caller that hangs up, which is the opposite of the SDK's default.

| Failure | Result |
|---|---|
| An agent is unreachable or crashes | The step is `failed`, and the turn goes on |
| A record fetch comes back empty | The domain step is `skipped`, with the reason |
| The model calls a tool it does not have | `unknown_tool` answers with the tools it has |
| A model writes a tool call as text | `written_call` runs it, in the Data Retrieval and Dashboard agents |
| The Orchestrator's run hits an error, or its model calls run out | "I could not finish this request", with what was found so far |
| A resume fails | "That question could not be continued" |

---

## 10. Limits

| Limit | Value | Set in |
|---|---|---|
| Steps in one plan, after expansion | 8 | `config.MAX_PLAN_STEPS` |
| Data Retrieval steps in one plan | 4 | `config.MAX_DATA_STEPS` |
| Orchestrator model calls per turn | 8 | `config.MAX_LEAD_LLM_CALLS` |
| Data Retrieval tool rounds per question | 30 | `MAX_TOOL_ROUNDS` |
| Rows in one fetch | 2,000 | `PEER_RESULT_MAX_ROWS` |
| One agent's answer | 60,000 characters | `config.AGENT_RESULT_MAX_CHARS` |
| Material in one request | 30,000 characters | `config.DOCUMENT_MATERIAL_MAX_CHARS` |
| One tool's result | 20,000 characters | `TOOL_RESULT_MAX_CHARS` |
| Read timeout, Orchestrator to an agent | 480 s | `config.A2A_CALL_TIMEOUT_S` |
| Read timeout, bridge to Orchestrator | 120 s | `config.BRIDGE_CALL_TIMEOUT_S` |
| Gateway call | 120 s | `config.GATEWAY_TIMEOUT_S` |
| Recipe tool | 180 s | `config.RECIPE_TIMEOUT_S` |
| SSE keep-alive | 15 s | `config.SSE_KEEPALIVE_S` |
| Paused turn kept | 24 h | `config.PAUSE_TTL_S` |

---

## Worked example: one question on oracle2

**The question:** "How many order lines are stuck in scheduled status? Give me a PDF."

No model or data ran for this example. The roster, expanded plan, trace text, requests and report are the real output
of `contracts.py`, `plan.py`, `executor.py` and `turn_state.py`, run on oracle2's cards with a stand-in for the network.
The A2A message shape is real too. The model's choices (reading the playbook, the `run_plan` call), the rows and each
agent's answer are written by hand.

### 1. Beam to the bridge

```json
{"prompt": "How many order lines are stuck in scheduled status? Give me a PDF.",
 "assistant_id": "asst-1", "conversation_id": "conv-1", "user_id": "user-1", "turn_id": "turn-1"}
```

The bridge sends this to the Orchestrator's port, 10101, as a new A2A task, accepting `text/plain`.

### 2. What the Orchestrator's model sees

Its instruction holds `lead.md`, then the roster from the cards:

```
- Order Hotspot Analyst Agent [domain]: Validates BIP file structure, computes order management hotspots ...
    - skill `ComputeStuckScheduledLines`: Computes order lines stuck in scheduled status beyond the acceptable threshold.
    ...
    - reads records: order lines from BIP file excluding invalid records
```

Then the lens context, the playbook's name and description, and the uploads. The request is about a job, so the model
calls `read_playbook("analyze_order_hotspots")`, and the trace shows "Reading playbook: analyze_order_hotspots". The
question needs only step 5 of the 12, so the model plans just that.

### 3. The `run_plan` call

Written by hand. On oracle2, `deliver` is required and `systems` does not exist, because no agent has a connected
system. The user asked for a PDF, so `deliver` holds `create_document`. The model left the Document Agent out of
`steps`, which the code will fix.

```json
{"steps": [{"id": "1", "agent": "Order Hotspot Analyst Agent",
            "ask": "Find the order lines stuck in scheduled status and report how many there are.",
            "skills": ["ComputeStuckScheduledLines"], "scope": "the latest BIP extract"}],
 "deliver": ["create_document"]}
```

### 4. The plan that runs

`executor.prepare` turns one step into three:

| Id | Agent | Waits for | Added by | Ask |
|---|---|---|---|---|
| `1.data1` | Data Retrieval Agent | Nothing | `expand`, from the card's `reads` | Records: order lines from BIP file excluding invalid records. Limited to: the latest BIP extract. |
| `1` | Order Hotspot Analyst Agent | `1.data1` | The model | Find the order lines stuck in scheduled status and report how many there are. |
| `d1` | Document Agent | `1.data1`, `1` | `deliveries`, from `deliver` | How many order lines are stuck in scheduled status? Give me a PDF. |

The trace shows it as:

```
**Plan**
1. Order Hotspot Analyst Agent: Find the order lines stuck in scheduled status and report how many there are.
   - Data Retrieval Agent fetches the records it reads
2. Document Agent (after Order Hotspot Analyst Agent): How many order lines are stuck in scheduled status? Give me a PDF.
```

### 5. Step `1.data1`: the fetch

The Orchestrator sends a new task to port 10102:

```
Records: order lines from BIP file excluding invalid records.
Limited to: the latest BIP extract.
```

Its metadata holds `records_for: "1"` and `step_id: "1.data1"`. The agent runs in fetch mode, with no rules and no
memory, and the model calls `return_rows` once. The answer is the text "Returned 3 row(s).", and an artifact data part
carries the rows:

```json
{"columns": ["ORDER_NUMBER", "LINE_STATUS_CODE", "DROP_SHIP_YES_NO_FLAG", "SHIPPABLE_FLAG"],
 "rows": [{"ORDER_NUMBER": 70010001, "LINE_STATUS_CODE": "NOT_STARTED", "DROP_SHIP_YES_NO_FLAG": "N", "SHIPPABLE_FLAG": "Y"},
          {"ORDER_NUMBER": 70010002, "LINE_STATUS_CODE": "NOT_STARTED", "DROP_SHIP_YES_NO_FLAG": "N", "SHIPPABLE_FLAG": "Y"},
          {"ORDER_NUMBER": 70010003, "LINE_STATUS_CODE": "AWAIT_SHIP", "DROP_SHIP_YES_NO_FLAG": "Y", "SHIPPABLE_FLAG": "N"}],
 "truncated": false}
```

### 6. Step `1`: the Analyst

The fetch is done, so `1` starts as a new task to port 10106, with this message (shortened):

```json
{"message": {
   "messageId": "...", "contextId": "conv-1", "role": "ROLE_USER",
   "parts": [
     {"text": "Find the order lines stuck in scheduled status and report how many there are.\n\nSkills: ComputeStuckScheduledLines"},
     {"data": {"type": "magnify/records", "schemaVersion": "1", "results": [{"columns": [...], "rows": [...], "truncated": false}]}}],
   "metadata": {"assistant_id": "asst-1", "user_id": "user-1", "turn_id": "turn-1", "step_id": "1"}},
 "configuration": {"acceptedOutputModes": ["application/json", "text/plain"]}}
```

1. The executor passes the data part as `inputs`, and `DomainAgent.session` stores the rows as `PEER_DATA`.
2. The model calls `ComputeStuckScheduledLines(scheduled_stuck_age_days=1)`. The rows are not in the call.
3. `bounded` runs the tool, `run_recipe` reads `PEER_DATA`, and `classify` runs on every row.
4. The trace shows **ComputeStuckScheduledLines** — Computes order lines stuck in scheduled status beyond the acceptable
   threshold. · scheduled_stuck_age_days: 1
5. The agent answers: "2 order lines are stuck in scheduled status: orders 70010001 and 70010002."

### 7. Step `d1`: the Document Agent

Step `d1` waited for both others. Its message carries the same 3 rows as a data part, and this text:

```
How many order lines are stuck in scheduled status? Give me a PDF.

---
MATERIAL GATHERED FOR THIS REQUEST. This is the content for the file: use it in full, and do not drop figures, rows or
sections from it. Follow the request above for the format, title and focus.

[Data Retrieval Agent]
Returned 3 row(s).

[Order Hotspot Analyst Agent]
2 order lines are stuck in scheduled status: orders 70010001 and 70010002.
```

The model calls a file tool on the office engine. `_DeliveringTool` uploads the file to the object store under the
assistant, conversation and turn, and the agent answers "The file Stuck_Lines.pdf was made."

### 8. Writing the answer

There are two own steps, so `outcome` writes the answer. The writer's prompt holds the question, `ANSWER_RULE` and this
report:

```
### [1.data1] Data Retrieval Agent
Returned 3 row(s).

### [1] Order Hotspot Analyst Agent
Asked: Find the order lines stuck in scheduled status and report how many there are.
2 order lines are stuck in scheduled status: orders 70010001 and 70010002.

### [d1] Document Agent
Asked: How many order lines are stuck in scheduled status? Give me a PDF.
The file Stuck_Lines.pdf was made.
```

The answer streams as `kind: "answer"`, and each chunk becomes an artifact chunk, then a `content` frame.

### 9. What Beam receives

`delivered_files` finds the PDF, so no note is added. The frames, shortened:

```
data: {"type": "block_start", "id": "lead", "label": "Orchestrator Agent"}
data: {"type": "block_start", "id": "playbook:analyze_order_hotspots", "label": "Reading playbook: analyze_order_hotspots", "parent": "lead"}
data: {"type": "block_end", "id": "playbook:analyze_order_hotspots"}
data: {"type": "thought", "parent": "lead", "data": "**Plan**\n1. Order Hotspot Analyst Agent: ..."}
data: {"type": "block_end", "id": "lead"}
data: {"type": "block_start", "id": "step:1.data1", "label": "Data Retrieval Agent"}
...
data: {"type": "block_end", "id": "step:d1"}
data: {"type": "block_start", "id": "answer", "label": "Orchestrator Agent"}
data: {"type": "thought", "parent": "answer", "data": "Writing the answer from the agents' responses."}
data: {"type": "content", "delta": "2 order lines are stuck in scheduled status ..."}
data: {"type": "block_end", "id": "answer"}
data: {"type": "sources", "sources": [...]}
data: {"type": "end", "content": "", "agent_name": "Orchestrator Agent, Data Retrieval Agent, Order Hotspot Analyst Agent, Document Agent"}
```

The Thinking panel shows the blocks, the chat shows the answer, and the PDF appears below it.
