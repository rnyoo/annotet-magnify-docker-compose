# Magnify Architecture — Tool / Skill / Agent Hierarchy

> Use this doc to answer: *"Are skills sub-agents? Can agents call tools directly? When should I make a skill vs. inline the tool?"*

## The hierarchy at runtime

```
            ┌─────────────┐
            │    Agent    │  full autonomous LLM loop
            └──────┬──────┘     · TOOL_NAMES  ──┐
                   │            · SKILL_NAMES ──┤  all visible to its LLM
                   │            · AGENT_NAMES ──┘
                   ▼
        ┌──────────┼──────────┐
        ▼          ▼          ▼
    [ Tool ]   [ Skill ]   [ Peer Agent ]
       │          │             │
       │          ▼             ▼
       │      mini-loop      full loop
       │          │             │
       │          ▼             ▼
       │      [ tools ]     [ tools/skills/peer agents ]
       ▼
    deterministic call
    (DB, API, calc)
```

## Direct answers

### Can agents invoke tools directly?

**Yes, absolutely.** Look at `agents/_base.py` in any exported zip — the `Agent` base class registers `TOOL_NAMES`, `SKILL_NAMES`, and `AGENT_NAMES` together as the callables it exposes to its LLM. When the LLM picks any name, `_execute_callable` dispatches straight to that callable. No skill in between.

```python
# agents/_base.py (excerpt)
class Agent:
    TOOL_NAMES: list[str] = []
    SKILL_NAMES: list[str] = []
    AGENT_NAMES: list[str] = []

    async def _execute_callable(self, name, args):
        if name in self.TOOL_NAMES:   return await self.tool_registry.get(name)["execute"](**args)
        elif name in self.SKILL_NAMES: return await self.skill_registry.get(name)["execute"](**args)
        elif name in self.AGENT_NAMES: return await self.agent_registry.get(name)["execute"](**args)
```

### Are Skills sub-agents?

**Yes — operationally.** A skill is a *bounded* LLM loop: it has its own prompt template, its own restricted tool subset (`BOUND_TOOL_NAMES`), and runs `run_skill_loop` (the same tool-use loop machinery as agents, just shorter — `max_iterations=5`).

But unlike agents, skills aren't `Agent` subclasses; they're plain modules with `async def execute(**kwargs)`. From the parent agent's LLM perspective, calling a skill **looks identical to** calling a tool — same JSON Schema, same return shape.

```python
# A generated skill module looks like this:
BOUND_TOOL_NAMES = ["PdfTextExtractor", "OntologyLookup", "PolicyRuleEngine"]
PROMPT_TEMPLATE = "Summarize the {document_type} focusing on {aspects}: {content}"

async def execute(**kwargs) -> dict:
    inputs = SkillInput(**kwargs)
    rendered = PROMPT_TEMPLATE.format(**inputs.model_dump())
    return await run_skill_loop(  # ← bounded LLM loop with the tool subset
        tool_registry=tool_registry,
        system_prompt=rendered,
        user_message=inputs.user_query,
        bound_tool_names=BOUND_TOOL_NAMES,
        max_iterations=5,
    )
```

### What's the difference?

|                       | Tool                                      | Skill                                                    | Agent                                       |
| --------------------- | ----------------------------------------- | -------------------------------------------------------- | ------------------------------------------- |
| Has its own LLM call? | No                                        | **Yes** (one bounded loop)                               | **Yes** (full loop)                         |
| Calls other things?   | No                                        | Calls its `BOUND_TOOL_NAMES`                             | Calls tools, skills, peer agents            |
| Deterministic?        | Yes                                       | No (LLM in the loop)                                     | No                                          |
| Cost                  | 0 LLM hops                                | 1 LLM hop + N tool calls                                 | M LLM hops + many tool calls                |
| Magnify status field  | `status="code_generated"` if `generated_code` set | same                                                     | same                                        |
| Runtime base class    | none — module with `execute(**kwargs)`    | none — module with `execute(**kwargs)` + `run_skill_loop` | subclasses `Agent` from `agents/_base.py` |
| When to use           | DB query, API call, calculation, single-purpose function | A reusable multi-step capability shared across agents    | An autonomous role with judgment            |

## Why have Skills at all if agents can call tools directly?

Three reasons:

1. **Encapsulation.** Instead of putting 5 tool calls + 200 lines of guidance into the agent's system prompt, hide them behind one named capability with its own focused prompt template. The parent agent's LLM sees one item, not five.
2. **Reuse across agents.** Same skill exposed to multiple agents. (Magnify's analysis pass drops single-use skills automatically — see `streamlining_audit.md` Gap 6 — exactly because if only one agent uses it, you should just inline the tools directly.)
3. **Cost / latency control.** A skill's `max_iterations=5` caps how deep its sub-loop goes; the parent agent doesn't have to budget for it.

## When to use which

| Situation                                                                | Use      |
| ------------------------------------------------------------------------ | -------- |
| Single deterministic operation (one DB query, one API call, one calc)    | **Tool** |
| Multi-step capability that 2+ agents share (parse PDF → extract → score) | **Skill** |
| Multi-step capability used by exactly 1 agent                            | **Tool(s) directly** — let the agent orchestrate (don't make a single-use skill; the build system inlines them anyway) |
| Autonomous role with judgment (decide what to do, escalate, retry)       | **Agent** |

## TL;DR

> Agents own a flat menu of `TOOL_NAMES + SKILL_NAMES + AGENT_NAMES`. Their LLM picks any of them by name. Tools are deterministic functions (one call). Skills are mini-agents (their own LLM loop + a tool subset). Agents are full autonomous loops. Skills exist so we can hide reusable multi-step capabilities behind a single name without bloating the agent's system prompt.

## Build-time vs runtime

This hierarchy is the **runtime** shape — what the exported zip looks like. At **build time** (Magnify Studio), the same three nouns map to:

- **Tool rows** in the `tools` table (with `spec` + `generated_code` columns).
- **Skill rows** in the `skills` table.
- **Agent rows** in the `agents` table (with `system_prompt` + `generated_code`).

The `/build-system` endpoint extracts these from the analysis output, batch-generates specs (one LLM call per chunk), then per-entity codegen. The exported zip just bundles each row's `generated_code` plus the static `agents/_base.py` runtime.

See:
- `agentic_runtime_design.md` for the v2 runtime contract.
- `lens_creation_overview.md` for the full Lens-creation pipeline.
- `phase3_orchestrator_design.md` for the DAG that wires agents together.
