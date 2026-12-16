# Lens agent runtime: redesign plan

Status: phases 0, 1, 2a and 3–6 done; 2b is deferred and a live Beam check remains (see §10). Date: 2026-10-20.

Scope:
- the exported lens runtime (`backend/services/a2a/runtime_src`);
- how Magnify generates it (`backend/services/a2a`, `backend/services/new_analysis/build.py`, `rules.py`);
- the Beam chat path (`beam/apps/lens-studio`, `beam/apps/frontend`).

Goal: one intelligent, reusable agent system that:
- delegates only when it helps;
- asks the user in typed forms when it must;
- carries rules and memory through one plugin layer;
- is built from tables, not per-agent code.

---

## 1. Where we are

### 1.1 What happens on a turn today

```
Beam ChatView → Kong → lens-studio proxy_chat → lens bridge /chat/mcp → orchestrator (A2A 0.3)
   orchestrator: planner LLM → JSON plan → code expand() → parallel A2A steps → synthesis LLM (always)
   sub-agents: ADK 1.x agents via LiteLlm; connectors via the gateway; Data Retrieval via Spice
```

### 1.2 Problems found

**Over-delegation.** It is built into the prompts and code, not a model quirk.
- `orchestrator_planner.md` (since deleted) said:
  - "Answer directly … only for a greeting or thanks … **When in doubt, plan steps**"
  - "If a specialized agent may not hold a record, **still plan it**"
  - producers "render what the other steps found", which pushes a Data Retrieval step in front of every file or chart.
- The lens context gives the planner "JOB FLOWS": ready-made multi-agent chains such as `step (Agent) → step (Agent)`. The planner copies them.
- `plan.expand()` treats a domain step with no `skills` as using every skill, and adds a Data Retrieval fetch for every record set it reads.
- Cards are padded:
  - domain cards have one skill per tool and one per connector;
  - the Data Retrieval card says "prefer it for any question about the user's own data";
  - the Document card says "another agent retrieves the material first".
- A synthesis LLM call always runs, even when one agent already wrote the answer.

**The alpha merge is dead code by default.** Every orchestrator change from alpha (5fde208) landed in `_delegate_stream`. That is the legacy mode, and lenses run in plan mode (`config.py:270`). So none of these run:
- "export this as PDF" (`export_text`)
- the Document Agent retry
- the file nudge
- `_FILE_FAILED`

16 of the 25 module-level helpers in `orchestrator_agent.py` are unused in plan mode. Most are regex and word-list heuristics: `_facts`, `_asks_for_file`, `_mostly_from_earlier`, `_FILE_NUDGE`, the magic numbers 6, 0.6 and `step<4`.

**Hardcoding and duplication.**
- Four separate A2A client implementations: the legacy `_query_agent`, `A2ATransport`, the bridge, and `peer.py`.
- The same ADK agent boilerplate repeated in Utility, Document, Dashboard and Domain.
- Default agent names and roles defined in six places.
- The Data Retrieval Agent is 7,150 lines of Python strings in `agents/data_retrieval_agent.py`, outside `runtime_src`, with its own model, date and event helpers.
- `with_memory` called separately in five agents.
- Response-preference "coercion" rewrites answers with regexes.
- "RULES" means five different things.

**The design doesn't reach the runtime.**
- The designed flows arrive only as one line of prose per job; their dependencies, conditions and tools are dropped.
- Intents, labels, org, triggers, `trust` and approval steps are not used at runtime.
- `build.FOLLOW` ("ask the owning agent") contradicts the template's `HOW_RECORDS_ARRIVE` ("never ask another agent").

**No human-in-the-loop (HITL).**
- `input-required` is used only between machines: a domain agent asking for missing records.
- The bridge ignores `status.state`.
- Beam has no frame, card or reply path.
- Sign-in is a markdown link the model may or may not pass on, and the synthesis prompt says "never write a URL".
- Write confirmations are prose plus a new user turn.
- A paused orchestrator cannot resume: its plan lives in generator locals, the task store is in memory, and ADK sessions are deleted after each turn.

**Old stack.**

| Package | We use | Latest |
|---|---|---|
| a2a-sdk | 0.3 | 1.2.3 (A2A spec 1.0.1) |
| google-adk | 1.x | 2.12.0 |
| mcp | 1.x | 2.3.0 (spec 2026-07-28) |
| litellm | <1.106 | 1.106 |

The litellm pin exists only because ADK 1.x requires `mcp<2`. ADK 2.x removes that constraint.

- No thinking or effort settings for the orchestrator.
- Sub-agents don't stream.
- The final A2A artifact is empty: the answer travels only in status messages.

**Bugs to fix on the way:**

| # | Bug | Where |
|---|---|---|
| 1 | `memory._sentence_spans` drops text around "3.5" and "U.S.", and the coercer then deletes content | `common/memory.py:135` |
| 2 | `tool_names()` returns `""` for `GatewayToolset`, so prior connector calls are filtered out of memory | `common/base_agent.py:54` |
| 3 | `_data_of` maps every retrieved source to the newest set, so two-set recipes read one set twice | `tools/analysis_tool.py:192` |
| 4 | The "no file" message is said twice (files note plus the always-on `_MISSING_FILE_NOTE`) | `orchestrator_agent.py` |
| 5 | `_mostly_from_earlier` overrides an explicit `new_content` | legacy path |

---

## 2. What the research says

Sources are in §9.

| Principle | Source | What it means for us |
|---|---|---|
| Start simple; add agents only when the subtasks can't be predicted | Anthropic, *Building effective agents* | Coded paths where the flow is known; a lead agent only for open requests |
| Scale effort to the query: simple → 0–1 agent, comparison → 2–4, complex → more. "Avoid deploying subagents for trivial tasks you can complete yourself" | Anthropic, *multi-agent research system*; cookbook `research_lead_agent.md` | Effort rules in the lead prompt, **plus hard caps in code** |
| "Delegate only for large tasks that are genuinely independent and parallelizable … do not delegate work you can finish yourself in a handful of tool calls" | Opus 5 / 5.5 prompting guides | Use this sentence, nearly verbatim |
| Multi-agent costs 3–10x the tokens. Split by **context**, not by role. Sequential role chains lose 39–70% | Claude blog (Jan 2026); Google/MIT scaling study | Don't chain agents for a job that fits in one context |
| A sub-agent sees only its brief: "include any file paths, error messages, or decisions the subagent needs directly in that prompt" | Agent SDK subagents docs | A fixed **delegation brief** schema |
| Pass sub-agent answers through **verbatim**; don't paraphrase them in a synthesis step (+~50% in the LangChain benchmark) | LangChain multi-agent benchmark | Skip synthesis when one agent answered |
| Tool and agent descriptions are "by far the most important factor"; namespacing; human-engineer test; 3–5 tools always loaded, the rest via search | *Writing tools for agents*; tool search docs | Cards become tool descriptions; long tail via search |
| Parallel tool calls: all results in one message; "only batch tool calls that are independent" | Parallel tool use docs | The lead calls independent agents in one response |
| Adaptive thinking, plus an `effort` setting per role (lead medium/high, workers low) | Thinking and effort docs | Model table: role → model and effort |
| Ask only "when different readings of the request would lead to materially different work", and before irreversible or externally visible actions | Opus 5 guide; best practices | One `ask_user` tool, used only by the lead |
| Structured questions: 1–4 questions, 2–4 options each, an "Other" field; sub-agents can't ask the user | Agent SDK `AskUserQuestion` | Sub-agents return needs; the lead asks |
| Approval tiers by tool metadata (`always_allow` / `always_ask` / `auto`); a denial goes back to the model with a reason | Managed Agents permission policies | Gateway `write_policy` becomes these tiers |
| Pauses must be resumable from stored state, not from a blocked process | Managed Agents (event log); MCP 2026-07-28 MRTR (signed `requestState`) | Signed resume state, stored by Beam |
| A2A 1.0: `TASK_STATE_INPUT_REQUIRED` / `AUTH_REQUIRED` are interrupted states; credentials go out-of-band; a sub-agent's pause chains up to the parent | A2A spec 1.0.1 §3.4.3, §7.6 | Chain sub-agent pauses up to the lead, then to Beam |
| Typed forms: the MCP elicitation schema (flat primitives; `date`, `date-time`, `enum`, multi-enum, boolean, number, `default`); URL mode for secrets and OAuth | MCP spec 2026-07-28 | Our one schema dialect for every form |
| Rules re-injected every request; memory as small files; layered files (org → project → local) | Claude Code memory docs | A rules plugin plus a memory plugin, scoped files |
| Skills: name and description always in context; the body loads on demand | Agent Skills | Job flows ship as **playbooks** loaded on demand |
| Evals: 20–50 real cases with **balanced** sets (should delegate / shouldn't; near-misses); pass^k; routing precision/recall | *Demystifying evals*; skill-creator | Over-delegation eval before and after |

---

## 3. Target design

### 3.1 One agent spec, one agent class

Every agent is a row: the defaults in `agents.yaml`, and domain agents from the DB. All of these are generated from that row:
- the card;
- the launch entry;
- the plan role;
- the runtime object.

```yaml
Document Agent:
  role: producer                # lead | data | domain | producer | service
  prompt: document_agent        # prompts/<name>.md
  toolsets: [office_engine]     # keys of TOOLSETS (a table in runtime_src/common/toolsets.py)
  effort: low                   # role default overridable
  description: |                # what, when, when not — becomes the tool description the lead sees
    Writes Word, Excel, PowerPoint, PDF, email and XML files from content it is given …
  skills: [...]                 # A2A card skills: few, distinct, with examples
```

`LensAgent(spec)` is one ADK 2.x `LlmAgent` built from the row:
- model from the model table;
- tools from `TOOLSETS`;
- plugins from §3.5.

Removed or replaced:
- The per-agent `__init__` / `init_agent` / `stream` boilerplate and the six name lists go away.
- `package.py` loops over the specs.
- `__main__.get_agent` looks the spec up.
- `contracts._ROLE_BY_NAME` and `config.DEFAULT_AGENT_ROLES` are deleted.

**Data Retrieval Agent.** Move it out of the 7,150-line string file into real files under `runtime_src` (module, `data_retrieval.md` prompt, context module), using the shared `llm`, plugins and event helpers. This is the largest single task, and it is its own step (Phase 2b) because the file is marked "frozen" today. See the open question in §8.

### 3.2 The orchestrator becomes a lead agent

This replaces both plan mode (JSON planner, `expand()`, mandatory synthesis) and the legacy loop.

The lead is a `LensAgent` with role `lead`, running a normal tool-use loop with adaptive thinking.

**Tools** (all generated from tables, none hand-written per agent):

| Tool | From | What it does |
|---|---|---|
| `ask_<agent>(brief)` | one per card, built in a loop | Sends a brief to that agent over A2A and returns its result. The tool description is the card's `description`. |
| `read_playbook(job)` | `playbooks/*.md` | Loads one job's flow, rules and approvals (§3.4) |
| `ask_user(questions)` | §3.3 | Pauses the turn for typed input |
| `earlier_answer(turn)` | memory envelope | Exact text of an earlier answer, used to attach to a brief instead of retyping it |

**Delegation brief.** A strict JSON schema, so code can attach data the model shouldn't retype:

```json
{"objective": "...", "output": "what to return and in which shape",
 "context": "facts, decisions, user answers the agent needs",
 "scope": "what not to do",
 "attach": ["result:<id>", "turn:<n>"]}
```

- `attach: result:<id>` passes another agent's records (DataParts) or answer, taken from `TurnState`. This is how a domain agent gets Data Retrieval's rows today.
- `attach: turn:<n>` passes an earlier answer word for word. This one generic field replaces all of alpha's export heuristics (`_facts`, `_asks_for_file`, `_mostly_from_earlier`, `content_from`, `export_text`). The model says what to attach, and code copies it.

**Lead prompt.** `prompts/lead.md`, short and at the "right altitude", in XML sections:
1. **Role**, and that the lens context and rules follow.
2. **Answer yourself first.** Greetings, meaning, scope, anything already in the conversation, reformatting an earlier answer, general knowledge. Use the conversation before any agent.
3. **Effort scale.**
   - A fact from the user's data: one agent.
   - Data plus analysis: data agent, then one domain agent.
   - A comparison across independent sources: 2–3 agents in parallel.
   - Never more than the cap.
   - The Opus 5 sentence on delegation, verbatim.
4. **Briefs.** Every call carries objective, output, context and scope. Attach rather than retype.
5. **Parallel calls.** Call independent agents in one response; never batch calls that depend on each other.
6. **Asking.** Call `ask_user` only when different readings would lead to materially different work, or before an action listed as `always_ask`.
7. **Files and charts.** A producer gets its content through `attach`; it never fetches.
8. **Output.**
   - One agent answered: return its answer as is (forwarded, no synthesis call).
   - Several agents answered: write the answer from their results.

**Hard caps in code.** Kept in `config.py` tokens, which are already table-driven:
- `MAX_AGENT_CALLS_PER_TURN` (default 6);
- `MAX_LEAD_ROUNDS` (default 4);
- `RunConfig.max_llm_calls`;
- a per-call timeout.

A capped call returns a clear tool error that the lead can reason about, not an exception.

**What goes away:**
- `orchestration/planner.py`, `plan.py` (`parse`, `check`, `expand`, `fallback`);
- `orchestrator_planner.md`, `orchestrator.md`, `orchestrator_synthesis.md` (folded into `lead.md`);
- `_delegate_stream`, `_query_agent`, and the 16 dead helpers;
- `peer.py`;
- the `agent_call` / `LEGACY` branches.

**What stays:**
- `TurnState` (results, records, sources);
- `A2ATransport`, which becomes the only A2A client and the body of every `ask_<agent>` tool.

**Sub-agent contract.** Every sub-agent ends its task in one of four ways:

| Ending | A2A state | Payload |
|---|---|---|
| done | `COMPLETED` | artifact (text, streamed with `append`/`lastChunk`) + records DataPart + `sources` |
| needs records | `INPUT_REQUIRED` | `magnify/needs` (exists today); the lead resolves it itself |
| needs the user | `INPUT_REQUIRED` | `magnify/input-request` (§3.3); the lead chains it up |
| needs sign-in | `AUTH_REQUIRED` | `magnify/input-request` with `kind: auth` |

Sub-agents never ask the user directly. Their prompt says to return what they need instead.

### 3.3 Human-in-the-loop

> **Superseded (2026-10-21):** pauses now use ADK's tool confirmation and continue the same A2A task; there is no `magnify/input-request` shape or sealed `resume_state`. See [a2a/agents.md §2.6](a2a/agents.md#26-pausing-for-the-user-and-resuming).

**One request shape, for every pause.** It is an A2A profile extension `https://annotet.ai/magnify/a2a/ext/input-request/v1`, declared on the cards with `required: false`.

```json
{"type": "magnify/input-request", "v": 1,
 "id": "ir_…", "kind": "form | confirm | auth",
 "agent": "Timesheet Agent", "title": "…", "message": "…",
 "schema": {"type": "object", "properties": {…}, "required": […]},
 "action": {"tool": "jira_create_issue", "arguments": {…}},
 "url": "https://…/auth?…",
 "expires_at": "2026-10-19T12:00:00Z"}
```

| `kind` | When | Payload the user returns |
|---|---|---|
| `form` | `ask_user` (questions, dates, choices, values); MCP elicitation form mode passed through | `{status: resolved | cancelled, payload: {field: value}}` |
| `confirm` | a tool whose policy is `always_ask`, or `auto` judged risky | `{status, payload: {approved: bool, arguments?: {…edited}}}` |
| `auth` | the connector is not linked; MCP URL-mode elicitation | `{status}` only. The credential never travels in-band; the call is retried after sign-in |

**`schema` is the MCP 2026-07-28 elicitation subset**, so MCP servers, sub-agents and the UI share one dialect. Each type maps to one widget:

| Schema | Widget |
|---|---|
| `string` | text input (`maxLength` > 200 → textarea) |
| `string`, `format: date` / `date-time` | date / date-time picker |
| `enum` or `oneOf[{const, title}]` | chips (≤6) or select |
| `array` of enum (`items.anyOf`) | multi-select chips |
| `boolean` | toggle |
| `number` / `integer` with `minimum` / `maximum` | number input |
| `default` | prefilled value |

- A date range is two date fields.
- Choosing rows from a table is a multi-enum whose titles are the rows. The rows themselves show as a table in the message.
- `ask_user` caps a request at 4 questions and 8 options per question, and always allows an "Other" text answer, following AskUserQuestion.

**Policies.** `trust` and approval steps from the design become the gateway's per-tool policy:
- `always_allow`: reads;
- `always_ask`: writes and anything externally visible;
- `auto`.

This follows Managed Agents. MCP toolsets default to `always_ask`, and the gateway's `needs_confirmation` prose is replaced by a `confirm` request. A denial returns to the model as the tool result with the user's reason, so it can change course.

**Chaining** (A2A §7.6):
1. A sub-agent's `INPUT_REQUIRED` / `AUTH_REQUIRED` reaches the lead's `ask_<agent>` tool.
2. The lead pauses its own task with the same request, adding `agent`.
3. The bridge forwards it to Beam.
4. When several calls pause in one round, they go out as one list (MCP `inputRequests` style).

**Resume without keeping a process alive.** This is the MCP MRTR model.
- On pause, the lead returns `resume_state`: the pending call ids, the briefs, the `TurnState` results and the lead's messages so far. It is HMAC-signed with `LENS_RESUME_KEY`, which lens-studio generates when it deploys the lens.
- Beam stores it with the turn and sends it back with the answer.
- The lens then rebuilds the turn from it and calls the paused sub-agent again with the answer. For an ADK sub-agent this is a `FunctionResponse` for `adk_request_input` / `adk_request_confirmation` / `adk_request_credential`.

This works across lens restarts and replicas, needs no new database in the lens, and treats the blob as untrusted input (signature, TTL, bound to user and conversation).

**Sub-agent side** uses ADK 2.x built-ins, not custom code:
- `require_confirmation` (callable from the policy table) on `GatewayTool` and MCP toolsets;
- `tool_context.request_credential` when not linked, replacing the fake `<prefix>_sign_in` tool and the prose link;
- `McpToolset(elicitation_callback=…)` to pass MCP form and URL elicitation through.

ADK 2.12's A2A converter already maps these calls to `INPUT_REQUIRED` / `AUTH_REQUIRED`.

### 3.4 Design artifacts become runtime inputs

`new_analysis/build.py` writes these, instead of prose:

| Design output | Runtime form | Used by |
|---|---|---|
| job flows (steps, `after`, `when`, `uses`, `records`) | `playbooks/<job>.md`: front-matter `name`, `description` (the trigger and intents, in the user's words), `agents`; body = steps, rules, approvals | the lead's `read_playbook` (progressive disclosure; only the names and descriptions sit in the lead prompt) |
| intents | words in each playbook's `description` | the lead choosing a playbook |
| org approvals, `trust`, write policies | gateway policy table (§3.3) | `confirm` requests |
| answered clarifications and domain context | `rules/RULES.md` plus scoped `rules/<agent>.md` (`agents:` front-matter) | the rules plugin |
| agent prompts | `prompts/<agent>.md` without other agents' steps | each domain agent |

Other changes:
- Remove the "JOB FLOWS" text and the second copy of the domain context from the lens context.
- Remove the `FOLLOW` contradiction.
- Make Studio's `codegen` render agents through the same path as export.
- SKILL.md: either ship it as playbooks or remove the export gate that requires it.

### 3.5 Context plugins: rules, memory, date, guides

All cross-cutting prompt context moves into ADK plugins, registered once on the `App`. Agents stop concatenating strings.

| Plugin | Adds | Replaces |
|---|---|---|
| `RulesPlugin` (exists) | `rules/*.md` scoped by the `agents:` header | the orchestrator's separate `with_rules`; the same order everywhere |
| `MemoryPlugin` | the lead gets the full envelope; sub-agents get preferences and their own prior tool calls (correct names) | five `with_memory(...)` call sites, `reduce_for_subagent` wiring |
| `ClockPlugin` | current date and time per request | `with_current_datetime`, Data Retrieval's stale date |
| `GuidesPlugin` | connector guides and analysis-tool rules for the toolsets the agent actually has | `gateway.RULES`, `analysis_tool.RULES`, `HOW_RECORDS_ARRIVE` strings |
| `PolicyPlugin` | `before_tool_callback` applying §3.3 policies; audit log | gateway prose confirmation |

**Where each layer lives:**
- Memory stays owned by Beam: the per-user envelope, preferences and episodic recall.
- Rules stay owned by the lens build.

**Response preferences** (bullets, length, sections): one instruction in the prompt.
- Remove the regex coercer (bug #1) and the extra rewrite LLM call, in line with "fix prompts, not retries".
- Keep the validator only as an eval grader.

### 3.6 Models

One table in `config.py`: role → `{model, effort}`.

| Role | Effort |
|---|---|
| Lead | `medium`, adaptive thinking |
| Data | `low` |
| Domain | `low` / `medium` |
| Producer | `low` |

- Claude runs through ADK's native `AnthropicLlm` (thinking signatures, effort).
- Gemini runs natively.
- Everything else goes through `LiteLlm` (litellm ≥1.89, hash-pinned; never 1.82.7 or 1.82.8).
- All of it is wrapped in `FallbackModel`.
- The lead's structured brief uses strict tools; we never force `tool_choice` (400 on Opus 5.5 and Sonnet 5.5).

### 3.7 Beam (lens-studio and frontend)

**Bridge** (`runtime_src/app/routers/chat.py`):
- Use the a2a-sdk 1.x client, reading `status.state`.
- Stream the answer from artifact chunks.
- New SSE frame for a pause:
  ```json
  {"type": "input_required", "requests": [<input-request>…], "resume_state": "…"}
  ```
- `MCPChatRequest` gains `resume: {resume_state, answers: [{id, status, payload}]}`.

**lens-studio:**
- `schemas/chat.py`: `ChatRequest.resume` (the schema is `extra=forbid`).
- `services/chat.py`:
  - forward `resume` upstream;
  - on an `input_required` frame, store `{requests, resume_state}` in `conversations.orchestrator_state`, which exists and is unused, so no migration;
  - mark the turn as awaiting input;
  - skip insight, suggestions and memory jobs for that turn.
- `get_conversation`: return the pending request on reload.
- `chat_schedule_runner`: a paused scheduled turn becomes a failed run with a notification.

**Frontend** (`beam/apps/frontend`). Additions only; nothing is restructured.
- `useChatStream.js`: an `onInputRequired` callback for the new frame. Also handle `tool_call` frames, which are dropped today.
- `api/chat.js`: send `resume` in the existing POST.
- `ChatView.jsx`:
  - render `<InputRequestCard>` in the assistant bubble beside `AnswerInsight` (both send handlers);
  - restore it from the persisted turn;
  - add an `a` renderer so links open in a new tab.
- New `features/chat/InputRequestCard.jsx`: one generic renderer driven by the §3.3 widget table, built from the existing `components/ui` (field, select, checkbox, input, button, popover, table). Behaviour per kind:
  - `confirm`: shows the action and its arguments, with Approve, Edit and Deny.
  - `auth`: "Sign in to X" opens a popup and resumes on close.
  - Submit sends `resume`.
- New dependencies:
  - `react-day-picker` (the shadcn `calendar`);
  - `react-hook-form` as a direct dependency (`@hookform/resolvers` is already declared).

### 3.8 Platform upgrade

| Package | From | To | Code that changes |
|---|---|---|---|
| a2a-sdk | 0.3 | 1.2.x | `agent_executor.py` (`requires_input` / `requires_auth`, no `final`), `__main__.py` (routes instead of `A2AStarletteApplication`), the bridge and transport clients (`create_client`), `Part(text=…)` / `Part(data=…)`. During the move, serve both versions with `enable_v0_3_compat=True` |
| google-adk | 1.x | 2.12 | Python 3.11 image; `App(plugins=…)` instead of Runner plugins; resumability on |
| mcp | 1.x | 2.x | gateway and lens servers (`FastMCP` → `MCPServer`) |
| litellm | <1.106 | unpinned (≥1.89), hash-pinned | drop the pin and its memory note |

Also:
- Drop the unused langchain, langgraph and nest-asyncio dependencies.
- Card `defaultInputModes` becomes real media types.

Known ADK issues to test around:
- #7480: signed thinking history with `AnthropicLlm`;
- #7602: a paused `single_turn` sub-agent takes over later turns;
- #7603: `RemoteA2aAgent` replaying turns.

We call sub-agents through our own transport, not `RemoteA2aAgent`, so #7603 doesn't apply.

---

## 4. Evals: proof that it improved

Built before the rewrite, so the baseline is measured. It goes in `backend/services/evals` (exists).
- **Cases:** 60–100 from real lens chats (timesheet v4, sridhar, eng lenses). Each case is labelled with:
  - the minimal agent set (possibly empty);
  - whether a question to the user is needed;
  - whether a file or chart is expected.
- About half are near-misses: they share words with an agent but don't need it. Split 60/40 into train and held-out.
- **Graders:** code first, over the A2A trace: agents called, `ask_user` called, attach used, file delivered. One LLM judge per answer dimension (correct, complete, grounded), with an "Unknown" option.
- **Metrics:**
  - routing precision and recall per agent;
  - over-delegation rate;
  - solo-answer rate on "no agent" cases;
  - question precision and recall;
  - pass^3;
  - tokens, LLM calls and latency per turn.
- **Environment:** run against recorded or mocked MCP and Spice, never live writes. k=3 runs. Treat differences under ~3 points as noise.

**Targets** (set from the baseline):
- over-delegation down by more than 70%;
- answer quality not worse;
- LLM calls per simple turn ≤2.

**How to run.** The cases are in `scripts/routing_eval_cases.yml`, keyed by lens id: `need` is the agents the question needs, `ok` the agents that may also be called, `ask` means the lens should ask the user first, and `turns` is earlier conversation.

```bash
backend/.venv/bin/python -m scripts.export_lens <lens_id> /tmp/lens         # DATABASE_URL pointing at the db (localhost:5436)
cd /tmp/lens && UV_PROJECT_ENVIRONMENT=/tmp/lensenv uv sync --python 3.12    # the lens's own dependencies
PYTHONPATH=/tmp/lens/src /tmp/lensenv/bin/python <repo>/scripts/routing_eval.py /tmp/lens <lens_id> \
  --model anthropic/claude-sonnet-4-5-20250929 --out result.json             # or openai/Qwen3-32B with LLM_BASE_URL
```

**Baseline (2026-10-19).** 60 questions over the timesheet v4, orders (sridhar) and IT service desk lenses; current plan-mode orchestrator; first planning round only.

| Measure | Sonnet 4.5 | Qwen3-32B |
|---|---|---|
| Correct (needed agents called, nothing else) | 0.75 | 0.65 |
| Over-delegation rate (any unneeded agent) | 0.20 | 0.28 |
| Under-delegation rate (a needed agent missing) | 0.03 | 0.07 |
| Agent precision / recall | 0.79 / 0.93 | 0.71 / 0.90 |
| Answered without an agent, when none was needed | 0.89 | 0.83 |
| Asked the user, when it should have | 0 | 0 |
| Plan steps per turn | 1.27 | 1.43 |
| Orchestrator model calls per turn (planner + synthesis) | 1.78 | 1.80 |

The most common extra agent is Data Retrieval in front of a chart or a follow-up on the previous answer, then the Utility Agent added to data questions. "Run the hotspot analysis" on the orders lens produced 17–38-step plans that hit the limits and fell back to one Data Retrieval step.

---

## 5. Phases

Each phase leaves the lens working and is tested before the next one starts.

| Phase | What | Main files | Done when |
|---|---|---|---|
| **0. Baseline and bug fixes** | Eval set and harness; measure today. Fix bugs 1–5. | `services/evals`, `common/memory.py`, `base_agent.py`, `analysis_tool.py` | Baseline numbers recorded; bugs have tests |
| **1. Platform upgrade** | a2a-sdk 1.2 (0.3 compat on), ADK 2.12, mcp 2.x, litellm unpinned; model table; one A2A client module | `spice_runtime_templates.py`, `agent_executor.py`, `__main__.py`, `a2a_transport.py`, `app/routers/chat.py`, `config.py` | An exported lens chats as before on the new stack |
| **2a. Spec and `LensAgent`** | One spec table, one agent class, toolsets table, plugins (rules, memory, clock, guides) | `agents.yaml`, `registry.py`, `package.py`, `common/*`, `agents/*`, `per_agent/domain_agent.py` | Agent modules shrink to spec rows; no `with_memory` call sites |
| **2b. Data Retrieval into `runtime_src`** | Real module, prompt `.md`, shared helpers | `agents/data_retrieval_agent.py` → `runtime_src` | Same eval scores; the string file is deleted |
| **3. Lead agent** | `lead.md`, per-agent tools, brief schema, `attach`, caps, forward-verbatim; delete plan mode and legacy | `orchestrator_agent.py`, `orchestration/*`, prompts | Over-delegation target met on held-out evals |
| **4. HITL in the runtime** | `ask_user`, the input-request extension, policies, `confirm` / `auth` via ADK, chaining, signed `resume_state`, bridge frame | `orchestrator`, `gateway/*`, `common/gateway.py`, `mcp/broker.py`, `app/*` | A paused turn resumes after a lens restart |
| **5. Beam** | `ChatRequest.resume`, persistence in `orchestrator_state`, `input_required` frame, `InputRequestCard`, sign-in popup, scheduled runs | `lens-studio/app/...`, `frontend/src/features/chat/*`, `ChatView.jsx` | Date, choice, confirm and sign-in all work end to end |
| **6. Design → runtime** | Playbooks, scoped rules, policy table, Studio codegen parity, SKILL.md decision; rewrite `docs/a2a/*` | `new_analysis/build.py`, `rules.py`, `spice_project_builder.py`, `services/build/codegen.py` | A redesigned lens follows its playbooks; docs match the code |

Phase order:
- 0 → 1 → 2a → 3 is the critical path for over-delegation.
- 4 → 5 delivers HITL.
- 2b and 6 can run alongside 4 and 5.

Tests that match exact source strings (`test_orchestration.py`, `test_domain_agents.py`, `test_a2a_agent_memory.py`) are rewritten as behaviour tests in the phase that touches them.

---

## 6. Reusable structure (what "adding something" costs afterwards)

| To add | You add | Nothing else changes |
|---|---|---|
| a default agent | one `agents.yaml` row + `prompts/<name>.md` | — |
| a domain agent | DB rows (design) | — |
| a connector | one `mcp_providers.yml` entry | — |
| a toolset kind | one `TOOLSETS` entry | — |
| a form widget | one row in the widget table (`InputRequestCard`) | — |
| a rule | a line in RULES.md, or a scoped `rules/<agent>.md` | — |
| a job | a playbook (generated) | — |
| a model or provider | one row in the model table | — |

---

## 7. Not doing now

- **A2UI** (declarative UI over A2A). v0.9.1 is stable, v1.0 is a release candidate (GA targeted Q4 2026), and its Python packages change every few weeks. Our MCP-elicitation schema maps onto A2UI's `DateTimeInput`, `ChoicePicker`, `TextField` and `CheckBox`, so moving later is a renderer swap.
- **AG-UI or CopilotKit** in Beam. We borrow AG-UI's interrupt/resume shape on our existing SSE stream instead of replacing the stream.
- **MCP Apps** (third-party iframes).
- **Push notifications and `SubscribeToTask`.** Pauses end the stream, and the reply is a new request.
- **Programmatic tool calling and Anthropic server-side compaction.** Both are Claude-only and need LiteLLM pass-through to be confirmed first.

---

## 8. Decisions taken

The user said "proceed" without choosing, so the recommended option was taken for each:

1. **The lead runs on ADK 2.x,** as a `LensAgent` with the same plugins as every other agent.
2. **Resume state** will be a signed `resume_state` stored by Beam (Phase 4).
3. **Data Retrieval Agent:** left in its frozen file for now (Phase 2b, later). It runs on the new stack unchanged. Phase 2b is deferred: the agent stays untouched until it is reworked with its owner.
4. **Models:** lenses run on `anthropic` (Claude) or `annotet` (an OpenAI-compatible LiteLLM endpoint serving Qwen3-32B). `LLM_MODEL_<ROLE>` overrides `LLM_MODEL` per role; `LLM_MODEL_LEAD` sets the Orchestrator's model.
5. **SKILL.md:** job playbooks will ship as the skills (Phase 6).

---

## 9. Sources

**Anthropic**
- [Building effective agents](https://www.anthropic.com/engineering/building-effective-agents) (Dec 2024)
- [Multi-agent research system](https://www.anthropic.com/engineering/multi-agent-research-system) (Jun 2025)
- [Context engineering](https://www.anthropic.com/engineering/effective-context-engineering-for-ai-agents) (Sep 2025)
- [Writing tools for agents](https://www.anthropic.com/engineering/writing-tools-for-agents) (Sep 2025)
- [Advanced tool use](https://www.anthropic.com/engineering/advanced-tool-use) (Nov 2025)
- [Demystifying evals](https://www.anthropic.com/engineering/demystifying-evals-for-ai-agents) (Jan 2026)
- [When to use multi-agent systems](https://claude.com/blog/building-multi-agent-systems-when-and-how-to-use-them) (Jan 2026)
- [Managed agents](https://www.anthropic.com/engineering/managed-agents) (Apr 2026)
- [How we contain Claude](https://www.anthropic.com/engineering/how-we-contain-claude) (May 2026)

**Claude docs**
- [Parallel tool use](https://platform.claude.com/docs/en/agents-and-tools/tool-use/parallel-tool-use)
- [Tool search](https://platform.claude.com/docs/en/agents-and-tools/tool-use/tool-search-tool)
- [Thinking](https://platform.claude.com/docs/en/build-with-claude/thinking)
- [Effort](https://platform.claude.com/docs/en/build-with-claude/effort)
- [Prompting Opus 5](https://platform.claude.com/docs/en/build-with-claude/prompt-engineering/prompting-claude-opus-5)
- [Prompting best practices](https://platform.claude.com/docs/en/build-with-claude/prompt-engineering/claude-prompting-best-practices)
- [Permission policies](https://platform.claude.com/docs/en/managed-agents/permission-policies)
- [Multiagent orchestration](https://platform.claude.com/docs/en/managed-agents/multiagent-orchestration)
- [Memory stores](https://platform.claude.com/docs/en/managed-agents/memory)

**Claude Code and Agent SDK**
- [Subagents](https://code.claude.com/docs/en/agent-sdk/subagents)
- [User input](https://code.claude.com/docs/en/agent-sdk/user-input)
- [Hooks](https://code.claude.com/docs/en/agent-sdk/hooks)
- [Permissions](https://code.claude.com/docs/en/agent-sdk/permissions)
- [Memory](https://code.claude.com/docs/en/memory)
- [Skills](https://code.claude.com/docs/en/skills)
- [Workflows](https://code.claude.com/docs/en/workflows)

**Claude cookbooks:** [research lead / subagent prompts](https://github.com/anthropics/claude-cookbooks/tree/main/patterns/agents/prompts) (`patterns/agents`).

**Protocols**
- [A2A 1.0.1 specification](https://a2a-protocol.org/latest/specification/)
- [What's new in A2A v1](https://a2a-protocol.org/latest/whats-new-v1/)
- [a2a-python v1 migration](https://github.com/a2aproject/a2a-python/tree/main/docs/migrations/v1_0)
- [MCP 2026-07-28 elicitation](https://modelcontextprotocol.io/specification/2026-07-28/client/elicitation)
- [MCP MRTR](https://modelcontextprotocol.io/specification/2026-07-28/basic/patterns/mrtr)
- [A2UI](https://a2ui.org/specification/v0.9.1-a2ui/)
- [AG-UI interrupts](https://docs.ag-ui.com/concepts/interrupts)

**Google ADK 2.x**
- [ADK 2.0](https://adk.dev/2.0/)
- [Tool confirmation](https://adk.dev/tools-custom/confirmation/)
- [Human input](https://adk.dev/graphs/human-input/)
- [Collaboration](https://adk.dev/workflows/collaboration/)
- [Resume](https://adk.dev/runtime/resume/)
- [LiteLLM models](https://adk.dev/agents/models/litellm/)

**Other**
- [Cognition: Don't build multi-agents](https://cognition.com/blog/dont-build-multi-agents)
- [LangChain multi-agent benchmark](https://www.langchain.com/blog/benchmarking-multi-agent-architectures)
- [Google/MIT scaling agent systems](https://research.google/blog/towards-a-science-of-scaling-agent-systems-when-and-why-agent-systems-work/)
- [MAST failure taxonomy](https://arxiv.org/abs/2503.13657)

---

## 10. Progress

### Done

**Phase 0: baseline and bug fixes**
- The routing eval (`scripts/routing_eval.py`, `scripts/export_lens.py`, `scripts/routing_eval_cases.yml`) and the baseline in §4.
- Bug 1 fixed: the sentence splitter dropped text around "3.5" and "U.S.". It has a regression test.
- Bug 3 fixed: two-set recipes read the same record set twice.
- Bug 2 is fixed by the memory plugin, which filters prior tool calls by the tools the model actually sees.
- Bugs 4 and 5 went with the deleted legacy code.

**Phase 1: platform upgrade**
- Versions: a2a-sdk 1.2.3, google-adk 2.12.0, mcp 2.3.0, litellm ≥1.106. The `litellm<1.106` pin is gone.
- One A2A client (`common/a2a_client.py`) used by the bridge and the transport. Protobuf numbers come back as ints.
- A2A 1.0 cards (`supportedInterfaces`) and the route-based server.
- Cancel is supported, and a caller disconnect cancels the task through the public `on_cancel_task`.
- The legacy delegation loop, `peer.py` and `orchestrator.md` are deleted.
- The gateway and lens MCP servers are on mcp 2.x (`streamable_http_client`, `MCPServer`).
- Unused langchain, langgraph and nest-asyncio dependencies are removed.

**Phase 2a: one agent class and context plugins**
- `common/lens_agent.py`: `LensAgent`; `common/domain_agent.py` (shipped with the domain agents): `DomainAgent`.
- `common/plugins.py`: rules, memory (with the user's answer format) and clock.
- Utility, Document and domain agents run on `LensAgent`. Dashboard uses the plugins.
- A domain agent module is now a three-line subclass.

**Phase 3: lead agent**
- `prompts/lead.md` with canonical examples.
- One `ask_<agent>` tool per card with a strict brief: objective, output, context, scope, `attach`, `reply_directly`.
- Parallel calls; a per-turn agent-call cap and a model-call cap; a capped turn ends gracefully with what was found.
- The planner, plan, executor and their two prompts are deleted, and so are the "JOB FLOWS" in the lens context.
- Cards now state connected systems (contract `systems`).
- The Data Retrieval card is scoped to uploaded data, and the Document card says content is handed to it.
- Recipe tools now report missing records, so a domain agent pauses and the lead fetches them.

**Phase 4: human-in-the-loop in the runtime**
- `orchestration/interaction.py` (pure):
  - one request shape, `magnify/input-request`, of kind form, confirm or auth;
  - `ask_user` questions turned into the MCP elicitation schema (text, number, date, date_time, yes_no, choice, multi_choice);
  - answer checks;
  - the paused turn sealed: HMAC-signed with `LENS_RESUME_KEY`, compressed, bound to the conversation and user, expiring after `RESUME_TTL_S`;
  - approvals from answers;
  - the note a resumed turn reads.
- **The lead.**
  - It has an `ask_user` tool, and the prompt says never to ask in plain text.
  - A sub-agent's pause is passed up with the brief that produced it, and the lead pauses its own task with every pending request.
  - On resume it rebuilds the turn from the sealed state: earlier results keep their ids for `attach`.
  - Approved actions go back to the agent that asked, as `approved_actions`.
- **The gateway.**
  - Not linked → a structured `sign_in` ({service, url}).
  - A write under the `confirm` policy → a structured `needs_confirmation` with the exact action.
  - The model no longer sets `confirmed` itself: the connector tool marks a call as approved when the user approved that tool.
  - An approval runs exactly once, with the user's edited arguments.
- **Domain agents** pause with A2A `INPUT_REQUIRED` for an approval, or `AUTH_REQUIRED` when every request is a sign-in.
- **The bridge** accepts `resume: {resume_state, answers}` and emits one frame: `{"type": "input_required", "requests", "resume_state", "message"}`.
- **Verified live:**
  - ask_user form → resume with answers → Utility Agent answered;
  - a tampered or foreign `resume_state` is refused;
  - a Jira request to an unlinked user pauses as auth through the Admin Agent and the lead.

  The approval path is verified against a stubbed gateway: pause, one approved call with edited arguments, then a new pause.

**Phase 5: Beam** (`beam/apps/lens-studio`, `beam/apps/frontend`, branch `alpha`, not committed)
- **lens-studio**
  - `ChatRequest.resume` is forwarded to the lens.
  - An `input_required` frame is passed through, and the turn is saved with the question as its response.
  - The pending request is kept in `conversations.orchestrator_state` (an existing, unused column, so no migration) and cleared by the thread's next completed turn.
  - The end frame carries `input_required`; a paused turn gets no insight or suggestions.
  - The history read returns `input_required` on its turn.
  - A scheduled run that pauses fails with the question as its reason.
  - Each lens container gets its own `LENS_RESUME_KEY` at install.
- **frontend**
  - `features/chat/InputRequestCard.jsx` is one card driven by a widget table:
    - text, number, date and date-time use the existing `Input`;
    - yes/no is a checkbox;
    - choice and multi-choice are chips;
    - an approval shows the exact action with Approve / Deny;
    - a sign-in opens the link in a popup, then "I've signed in, continue".
  - `ChatView` shows it under the answer, restores it from history, and sends the answers as `resume` through the normal send path. The user's message is a short summary of the answers.
  - `api/chat.js` and `useChatStream` pass `resume` through.
  - No new dependencies.
- **Verified:**
  - lint is clean and the frontend builds;
  - lens-studio modules compile;
  - the new schema field and the scheduled-run check behave.
- **Not yet verified in a running Beam stack:** the local Beam services were not running. The lens side of the same flow was verified through the bridge (Phase 4).

**Phase 6: design to runtime**
- **Playbooks.** `backend/services/new_analysis/playbooks.py` writes one `prompts/playbooks/<job>.md` per designed job, built by code from the jobs, workflow flows, intents and settings:
  - front-matter: name, and a description made of the trigger plus example requests;
  - goal, actor, outputs;
  - numbered steps, each with its agent, what it does, its dependencies, its condition and the records it uses;
  - the job's rules, with their settled values.

  The lead lists the playbook names and descriptions and opens one with `read_playbook`. Its prompt says to follow a playbook only as far as the request needs.
- **RULES.md.** Settings sharing one value are one line ("grace_period, period_cadence, submission_cutoff, rolling_entry_window: …"). The design's cross-job policies are a new Policies section.
- **One copy of the domain context.** It is no longer in the lens context; it reaches every agent, the lead too, through RULES.md.
- **Domain agent prompts** (`new_analysis/build.py`) list only the agent's own steps. The closing rule says the Orchestrator does the other steps and hands it their results, which ends the contradiction with the runtime.
- **Studio parity.** `services/build/codegen._generate_agent_code` renders an agent through the export path (same agents, launch entries and connector specs). Studio's code is byte-identical to the shipped module. This also fixes a Phase 1 regression where Studio passed peers into the gateway argument.
- **The publish gate** no longer checks SKILL.md (skills are not shipped). The unused `peers` and `skills` are gone from the export's agent dicts.
- **The lead's own tool calls** (`ask_user`, `read_playbook`, `ask_*`) are kept out of Beam's stored tool calls.
- **`ask_user` guidance:** never ask the user to confirm what they said, and never ask for data an agent can fetch.
- **Docs:** `docs/a2a/*` and `backend/services/a2a/README.md` are rewritten to the current code.
- **A lens with no domain agents imports cleanly.** `DomainAgent` moved to `common/domain_agent.py`, which ships with the domain agents beside `common/gateway.py`. The analysis operations ship only with the tool library. A test checks every `a2a_mcp` import such a lens makes resolves to a shipped file.

**Phase 2b: deferred.** The Data Retrieval Agent stays exactly as its owner wrote it, in its string file, until it is reworked with them (the user's call, 2026-10-20). A trial move into `runtime_src`, and a switch to the shared helpers, were both reverted.

### Results (routing eval, 60 questions, 3 lenses)

| Measure | Sonnet 4.5 baseline | Sonnet 4.5 lead | Qwen3-32B baseline | Qwen3-32B lead |
|---|---|---|---|---|
| Correct | 0.75 | 0.93 | 0.65 | 0.70 |
| Correct, excluding "should ask" cases | — | 1.00 | — | 0.75 |
| Over-delegation rate | 0.20 | 0.03 | 0.28 | 0.12 |
| Under-delegation rate | 0.03 | 0.00 | 0.07 | 0.18 |
| Agent precision / recall | 0.79 / 0.93 | 0.92 / 1.00 | 0.71 / 0.90 | 0.82 / 0.70 |
| Orchestrator model calls per turn | 1.78 | 1.33 | 1.80 | 2.33 |

- **Sonnet 4.5** meets the target: over-delegation fell 83% (the target was 70%), with no needed agent missed.
- **With playbooks and the final prompt (Phase 6):**

  | Model | Correct | Over-delegation | Under-delegation | Question precision / recall | Model calls per turn |
  |---|---|---|---|---|---|
  | Sonnet 4.5 | 0.93 | 0 | 0.02 | 0.67 / 0.5 | 1.47 |
  | Qwen3-32B | 0.63 | 0.10 | 0.25 | 0.33 / 0.25 | 2.2 |

  - Sonnet's remaining misses are a defensible clarifying question ("which Atlas project", since this lens's rules describe two) and plain-text questions instead of `ask_user`. Across runs Sonnet scores 0.93–0.98 (k=1 per case).
  - Qwen3-32B is not a good lead, so set `LLM_MODEL_LEAD` for annotet lenses.
- **With `ask_user` (Phase 4), Sonnet 4.5 gets 59/60 right:**
  - over- and under-delegation are both 0;
  - question precision is 1.0 and recall 0.8. The one miss is "show me something", answered with a menu of what it can show.
- **"Should ask" cases** are not scored until `ask_user` exists (Phase 4). Today the lead asks in plain text.
- **Qwen3-32B** follows the delegation instructions less well, so `LLM_MODEL_LEAD` lets an annotet lens use a stronger model for the Orchestrator only.

The eval answers every agent call with a stand-in, so it measures routing, not answers.

**Live smoke test** (bridge → lead → Utility and Admin agents on the new stack):
- A greeting is answered directly.
- A currency question asks only the Utility Agent, whose answer goes straight to the user.
- A follow-up is answered from memory with no agent.
- A domain question pauses for records, the lead fetches them, and it reports honestly when the Data Retrieval Agent is down.

### Still to do
- **Phase 2b (deferred):** the Data Retrieval Agent is someone else's code; leave it as it is until it is reworked with its owner.
- **Phase 5, live:** try a paused turn in a running Beam (form, approval, sign-in popup, reload with a pending question).

- **MCP elicitation from remote connectors.** The MCP 2026-07-28 `input_required` results from a connector's own server are not yet passed through the gateway as forms.

Found on the way:
- **Streaming the lead's final answer.** The lead's answer currently arrives whole. A forwarded answer arrives whole too, which matches today, since sub-agents don't stream.
- **Recipe configs are bound by a model at runtime.** The impact-preview recipe grouped by status, and the agent misread each group. This is not fixed: a recipe's columns are only known when its records arrive, so checking the config at build time needs the dataset schemas at export.
- **The eval** runs each case once (k=1). Run k=3 before comparing small differences.
- **`LLM_MODEL_<ROLE>`** has an effect only for the lead; no other agent sets a role.
- **Missing records start a new task.** A domain agent that paused for records is asked again in a fresh A2A task, not resumed in its own.
- **Studio edits** to a designed agent are overwritten by the next rebuild.
- **An unlinked connector** lists only its `<prefix>_sign_in` tool, so the agent can't see what the connector would offer until the user signs in.
- **Unused:** `DATA_PROVIDER_SOURCES` and `readme_summary`.

