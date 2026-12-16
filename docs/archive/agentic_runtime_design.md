# Agentic Runtime — design (Group A)

**Status**: design draft, awaiting review
**Date**: 2026-05-04
**Scope**: replace deterministic Python-method agents with real Claude tool-use loops; standardize input/output across agents; make tool/skill calling uniform via the registry; agents-as-tools for delegation.

## Why
Demo feedback (issues #1–4, #7): exported agents are deterministic methods that hardcode tool/skill calls; each agent has bespoke `AgentInput`/`AgentOutput` Pydantic shapes so outputs don't flow between agents; tools have unique input schemas the agent doesn't know about; agent code calls `tool_module.method(...)` directly instead of going through `tool_registry.get("name")["execute"](...)`. The runtime is a hardcoded workflow, not an agentic system.

## Contract — uniform across every agent

```python
# agents/_base.py (static, shipped with every export)
class AgentInput(BaseModel):
    user_query: str
    context: dict[str, Any] = {}             # ad-hoc auxiliary context
    prior_outputs: list[AgentOutput] = []    # outputs from upstream agents this turn
    session_id: str | None = None

class AgentOutput(BaseModel):
    agent_name: str
    response: str                            # final user-facing text
    tool_calls: list[dict[str, Any]] = []    # {name, input, output, duration_ms}
    metadata: dict[str, Any] = {}            # confidence, citations, intent, …
    success: bool = True
    error: str | None = None
```

Every agent accepts `AgentInput` and returns `AgentOutput`. Output of one agent feeds `prior_outputs` of the next. Orchestrator no longer needs per-edge schema mapping.

## Agent base class — Claude tool-use loop

```python
class Agent:
    NAME: str
    SYSTEM_PROMPT: str
    TOOL_NAMES: list[str] = []
    SKILL_NAMES: list[str] = []
    AGENT_NAMES: list[str] = []          # peers it can delegate to
    MAX_ITERATIONS: int = 10

    def __init__(self, llm_client, tool_registry, skill_registry, agent_registry=None):
        self.llm = llm_client
        self.tools = tool_registry
        self.skills = skill_registry
        self.agents = agent_registry

    async def run(self, input: AgentInput) -> AgentOutput:
        messages = [{"role": "user", "content": self._format_user(input)}]
        tool_defs = self._build_tool_defs()           # from registries → Anthropic tool format
        log: list[dict] = []
        for i in range(self.MAX_ITERATIONS):
            resp = await self.llm.messages.create(
                model=MODEL, system=self._build_system(input),
                messages=messages, tools=tool_defs, max_tokens=4096,
            )
            messages.append({"role": "assistant", "content": resp.content})
            if resp.stop_reason == "end_turn":
                return AgentOutput(agent_name=self.NAME, response=_text(resp), tool_calls=log,
                                   metadata={"iterations": i + 1})
            if resp.stop_reason == "tool_use":
                results = await self._execute_tool_uses(resp.content, log)
                messages.append({"role": "user", "content": results})
                continue
            break
        return AgentOutput(agent_name=self.NAME, response="(max iterations)", tool_calls=log,
                           success=False, error=f"exceeded {self.MAX_ITERATIONS} iterations")
```

The base class does the loop. Generated agent files only define `NAME`, `SYSTEM_PROMPT`, and the tool/skill/agent name lists. Codegen prompts get **massively simpler** because there's no per-agent Python logic to invent.

## Tool registry contract (already correct)

```python
tool_registry.get("vector_search")
# → {"execute": async_callable, "metadata": {"name", "description", "input_schema"}}
```

Tool code generates `async def execute(**kwargs)` + `TOOL_METADATA` dict. The agent base class reads `metadata` to build Claude's `tools` param; calls `entry["execute"](**block.input)` with the model's tool-use args. Issue #7 ✅ — this is the canonical way.

## Skills as scoped sub-agents

Skill = "single-shot Claude call with a prompt template and a bound tool subset, exposed through the same `execute(**kwargs)` shape as a tool". From the parent agent's view, a skill is just another tool with a more abstract description.

```python
async def execute(*, contract_text: str) -> dict:
    bound_tools = [tool_registry.get(n) for n in BOUND_TOOL_NAMES]
    rendered_prompt = PROMPT_TEMPLATE.format(contract_text=contract_text)
    # one mini-loop with these tools, returns {"response", "tool_calls"}
    return await _run_skill_loop(rendered_prompt, bound_tools)
```

Skills give the LLM higher-level "verbs" to call (e.g. `AnalyzeContractRisk` instead of orchestrating 4 raw tools by hand). They're optional — an agent with no skills works fine.

## Agents-as-tools (delegation)

`agent_registry.get("PeerAgent")` returns a wrapper:

```python
{
    "execute": lambda **kw: instance.run(AgentInput(user_query=kw["user_query"], …)),
    "metadata": {"name": "PeerAgent", "description": "...", "input_schema": AgentInput.json_schema}
}
```

If `AGENT_NAMES` is set on Agent A, A's tool defs include those agents. A's LLM can then choose to delegate. This replaces the DAG-driven invocation chain — delegation happens *because the model decides it*, not because the orchestrator forces it.

## Intent router — single dispatch (replaces ancestor closure)

Current: `classify(intent) → match agents → orchestrator runs all DAG ancestors → all run sequentially`. Issue #6 — irrelevant agents fire.

New: `classify(intent) → match ONE primary agent → invoke that agent only`. That agent's LLM decides delegation via `AGENT_NAMES`. The DAG becomes a hint embedded in each agent's system prompt ("you typically work after X and before Y"), not an enforced execution chain.

```python
# routing/intent_router.py
async def route(user_query: str, agents: dict[str, Agent]) -> AgentOutput:
    match = await classify(user_query)
    target = agents.get(INTENT_TO_AGENT.get(match.intent, DEFAULT_FALLBACK_AGENT))
    return await target.run(AgentInput(user_query=user_query, context={"intent": match}))
```

## Orchestrator semantics — two modes

- **Routed mode** (new default for `/chat`): single dispatch via intent router; agent's LLM does the rest.
- **DAG mode** (legacy `--full` flag, kept for batch pipelines): execute level-by-level, pipe `prior_outputs` forward. With uniform AgentInput/Output now, this just works — no per-edge mapping needed.

DAG validation runs in `build_system`: detect cycles (issue #5), warn on unreachable nodes, ensure level 0 has no incoming edges.

## Codegen template changes

| File | Old | New |
|---|---|---|
| `_generate_agent_code` | full `class XAgent` + bespoke `run()` calling specific tools | `class XAgent(Agent)` with `NAME`, `SYSTEM_PROMPT`, `TOOL_NAMES`, `SKILL_NAMES`, `AGENT_NAMES` only |
| `_generate_tool_code` | `async def execute(spec_typed_args)` | `async def execute(**kwargs)` validated against `TOOL_METADATA["input_schema"]` |
| `_generate_skill_code` | similar to tool with prompt | `async def execute(**kwargs)` runs scoped sub-loop |
| `agents/_base.py` | (none) | static template shipped with every export |
| `routing/intent_router.py` codegen | dispatches to ancestor closure | single-agent dispatch |
| `orchestrator.py` codegen | level-parallel always | routed by default; `--full` for legacy DAG |

## Migration

- Existing lenses regenerate via **⚡ Generate System** with `force_regen_specs=true, force_regen_code=true` (the `♻️ Force Regen` button already exists). Old generated code is dropped, new templates rebuild.
- No DB schema changes.
- `agents/_base.py` ships as a static asset of the export; same for every lens.
- Old exported zips don't break, they just stay on the v1 runtime.

## Open questions

1. **Skill implementation** — single-shot Claude call vs. tiny tool-use loop. I lean single-shot (1 LLM call, deterministic, faster); skills with multi-step needs become agents instead.
2. **Per-iteration cost** — agent loops can do up to N=10 LLM calls per turn. Should we expose `MAX_ITERATIONS` per agent in metadata so users can tune?
3. **Tool-result size** — large tool outputs (e.g. 100 vector chunks) bloat context. Truncate to top-K + summary, or full?
4. **Agent registry vs. just passing dict around** — currently `main.py` builds `AGENTS = {...}`. Adding `agent_registry.py` for symmetry with tool/skill registries is cleaner. Lean toward symmetric registry.

## Phasing within Group A

1. Write `agents/_base.py` static template + the `_run_skill_loop` helper
2. Rewrite the three codegen prompts (tool / skill / agent) to emit the new shape
3. Update `intent_router_codegen` for single dispatch
4. Update `main.py` codegen to instantiate the registries + agents with LLM client
5. Update `orchestrator_codegen` to handle DAG mode with uniform AgentInput/Output
6. Test on FinOps lens via Force Regen → export → run zip → smoke /chat
7. (Group B) DAG cycle validation in build_system
