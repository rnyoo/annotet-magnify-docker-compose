# Phase 3 — Agent DAG as Runtime Orchestrator (design)

_Author: design pass, 2026-04-23. Scope: turn the analysis-pass Agent DAG from a visualization into a runtime contract. Decided earlier: stdlib custom executor, LangGraph as optional future target._

---

## 1. Goal

The audit flagged two CRITICAL gaps. This is the second one (the first — shared types — is Phase 2, done).

Today the exported `main.py` hard-codes the first agent as the entrypoint and calls it directly. The Agent DAG (`executionLevel`, `isCriticalPath`, `from`/`to`/`dataFlow` on edges) is rich analysis output that is stored, visualized, and then ignored at runtime.

Phase 3 emits `orchestrator.py` in the zip — a topological scheduler that reads the DAG spec, invokes agents in dependency order (parallel within an execution level), threads upstream outputs into downstream inputs, and respects the critical-path flag for error handling.

---

## 2. What we have to work with (real DAG payload from this lens)

**Node shape** (`analysis_results.agent_dag.nodes[]`):
```json
{
  "id": "IntegrationManager",
  "label": "Integration Manager",
  "role": "External System Connector",
  "llm": "Small/Fast LLM (classification)",
  "executionLevel": 0,
  "isCriticalPath": true,
  "description": "Manages connections to external systems..."
}
```

**Edge shape** (`analysis_results.agent_dag.edges[]`):
```json
{
  "from": "IntegrationManager",
  "to": "ProjectAnalyzer",
  "type": "data",        // or "control"
  "label": "External Data",
  "dataFlow": "external system data, time tracking, file imports"
}
```

**Also on the payload** (seen in prior exploration): `executionLevels: [{level, agents}]`, `criticalPath: [agent_name, ...]`, `notes: str`.

**Observations**:
- `executionLevel` is per-node integer — gives us parallelism directly.
- `isCriticalPath` is a per-node flag — informs failure policy.
- Edge `type` is `data` or `control` — useful for deciding whether the payload must arrive (data) or whether the signal can be skipped (control).
- `dataFlow` is free-form English — not a typed schema. This is the main tension: we know agent A feeds B, but we don't know *which field of B's input* gets A's output.

---

## 3. Non-obvious decisions

### 3.1 Input wiring — how do upstream outputs reach downstream agents?

The hardest decision. `dataFlow` is English; each agent's `AgentInput` model is Pydantic-typed. There's no machine-readable mapping today.

| Option | How | Pros | Cons |
|---|---|---|---|
| A. **Blob-pass** | Orchestrator passes `AgentContext(user_input, upstream_outputs: dict[str, Any])` to every agent's `run()` | Zero codegen, agents pick what they need | Every agent has to know the upstream structure — leaky |
| B. Per-edge transformer (LLM) | During export, an LLM call produces a `wire(upstream_outputs) -> agent_input` function per edge | Clean typed contracts | Adds LLM calls at export time; brittle; caches |
| C. Per-edge transformer (heuristic) | Match upstream output field names to downstream input field names via snake_case | Fast, deterministic | Misses anything not name-matched |
| D. **Hybrid** | Start with blob-pass. Generated agents get a helper `from orchestrator import upstream; value = upstream("ProjectAnalyzer").kpi_data`. Codegen prompt teaches agents to use it. | Minimal orchestrator complexity; agents stay readable | Requires updating the agent-codegen prompt |

**Recommendation: D (hybrid — blob + helper).** Orchestrator-side stays simple (pass `AgentContext` uniformly). Agent code reads from `ctx.upstream("<agent_name>")` for specific values it needs. Agents that don't need upstream data ignore it. When Phase 2.5 lands and agents import shared `domain/entities.py` types, the helper pattern upgrades naturally to `ctx.upstream_as("ProjectAnalyzer", ProjectMetrics)` with typed results.

### 3.2 State model

| Option | Shape |
|---|---|
| A. Free-form dict `{agent_name: Any}` | Simplest, no schema |
| B. `OrchestratorState(user_input, upstream: dict[str, BaseModel])` | Typed container, still flexible inside |
| C. LangGraph-style TypedDict with merge reducers | Overkill for acyclic single-turn flows |

**Recommendation: B**. Pydantic `AgentContext` with `user_input: Any`, `upstream: dict[str, Any]`, plus methods `upstream(name)` and `upstream_as(name, T)`. Room to tighten types per-agent later without breaking the API.

### 3.3 Execution strategy

| Option | How |
|---|---|
| A. Sequential topological order | Single async loop, one agent at a time |
| **B. Level-parallel** | Within `executionLevel = N`, `asyncio.gather(agent.run(ctx) for each agent at level N)`; then proceed to level N+1 |
| C. Full dependency-parallel | Schedule any agent as soon as its upstream deps complete (not just level-boundary) |

**Recommendation: B**. The analysis already computes `executionLevel` for each node — parallelizing within a level costs us nothing and honors the analysis's intent. C is ~2x more code for marginal gain on acyclic DAGs under 10 nodes.

### 3.4 Error handling

| Policy | Critical-path node fails | Non-critical node fails |
|---|---|---|
| A. Fail-fast everywhere | Abort run | Abort run |
| **B. Critical-path-aware** | Abort run, raise with context | Log warning, mark `upstream[name] = None`, continue |
| C. Best-effort everywhere | Log, continue | Log, continue |

**Recommendation: B**. The DAG gives us `isCriticalPath: true` — use it. Critical-path failures abort with a clear error. Non-critical failures degrade gracefully so downstream agents can still produce partial output. Per-agent retry policies can be added later via an `agent_meta.retry` field (deferred).

### 3.5 Invocation API surface

```python
from orchestrator import Orchestrator, AgentContext

orch = Orchestrator(agents=AGENTS, dag=DAG_SPEC)
result = await orch.run(user_input={"query": "..."})
# result is OrchestratorResult(outputs: dict[str, Any], errors: list[AgentFailure], total_ms: int)
```

**Recommendation**: one `run()` method returning a complete `OrchestratorResult`. Streaming / callback variants can be added without breaking this shape. Don't build what we don't need yet.

### 3.6 DAG spec — embed or load?

| Option | Tradeoff |
|---|---|
| A. **Embed as a Python literal in orchestrator.py** | Zero runtime dep, discoverable in the file, easy to diff |
| B. Load from a sibling `dag.json` | Orchestrator code stays generic, spec swappable |
| C. Rebuild from agent metadata at runtime | Most "decoupled" but most work |

**Recommendation: A**. Embedding as a literal keeps the zip single-purpose and inspectable. If a user wants to hot-swap the DAG, they edit the file. B adds a file for no win in this architecture.

### 3.7 Placement in the zip

`orchestrator.py` sits at the zip root alongside `main.py`, `tool_registry.py`, `skill_registry.py`. Matches the existing pattern. No `orchestrator/` package unless/until we split.

### 3.8 main.py changes

**Before:**
```python
AGENTS = _build_agents()
first = AGENTS[first_agent]
result = await first.run({"query": "hello"})
```

**After:**
```python
AGENTS = _build_agents()
orch = Orchestrator(agents=AGENTS, dag=DAG_SPEC)
result = await orch.run(user_input={"query": "hello"})
print(f"Agents run: {list(result.outputs)}")
print(f"Errors: {len(result.errors)}")
```

### 3.9 Migration impact on existing generated agent code

Existing agents have `async def run(self, input: AgentInput) -> AgentOutput`. The orchestrator calls `await agent.run(ctx)` — that's a signature change from `(input: AgentInput)` to `(ctx: AgentContext)`.

**Two paths:**
- **A. Orchestrator adapts** — calls `agent.run(ctx.user_input)` (legacy) OR `agent.run(ctx)` (new) based on agent-code introspection. Ugly but zero-migration.
- **B. Agents must change signature** — codegen prompt updated to emit `async def run(self, ctx: AgentContext)`. Existing `generated_code` invalidates; user must regen.

**Recommendation: B, with a compatibility shim for the transition.** The orchestrator tries `agent.run(ctx)` first, falls back to `agent.run(ctx.user_input)` if it raises a specific TypeError. Warns on fallback. Remove the shim after Phase 3.5. Existing user zips keep working.

---

## 4. What the emitted `orchestrator.py` looks like (sketch)

```python
"""Auto-generated DAG orchestrator. Edit with care — regenerates on ⚡ Generate Agentic System."""
from __future__ import annotations
import asyncio
import logging
import time
from collections import defaultdict
from dataclasses import dataclass, field
from typing import Any, TypeVar

log = logging.getLogger(__name__)
T = TypeVar("T")


DAG_SPEC = {
    "nodes": [
        {"id": "IntegrationManager", "executionLevel": 0, "isCriticalPath": True},
        {"id": "UserExperienceAgent", "executionLevel": 0, "isCriticalPath": True},
        {"id": "ProjectAnalyzer", "executionLevel": 1, "isCriticalPath": True},
        # ...
    ],
    "edges": [
        {"from": "IntegrationManager", "to": "ProjectAnalyzer", "type": "data"},
        # ...
    ],
}


@dataclass
class AgentContext:
    user_input: Any
    upstream: dict[str, Any] = field(default_factory=dict)

    def upstream_for(self, name: str) -> Any:
        return self.upstream.get(name)

    def upstream_as(self, name: str, model: type[T]) -> T | None:
        raw = self.upstream.get(name)
        if raw is None:
            return None
        if isinstance(raw, model):
            return raw
        return model.model_validate(raw)  # pydantic v2


@dataclass
class AgentFailure:
    agent: str
    error: str
    critical: bool


@dataclass
class OrchestratorResult:
    outputs: dict[str, Any]
    errors: list[AgentFailure]
    total_ms: int


class Orchestrator:
    def __init__(self, agents: dict[str, Any], dag: dict = DAG_SPEC):
        self.agents = agents
        self.nodes = {n["id"]: n for n in dag["nodes"]}
        self.levels: dict[int, list[str]] = defaultdict(list)
        for n in dag["nodes"]:
            self.levels[n["executionLevel"]].append(n["id"])
        self.upstream_of: dict[str, list[str]] = defaultdict(list)
        for e in dag["edges"]:
            self.upstream_of[e["to"]].append(e["from"])

    async def run(self, user_input: Any) -> OrchestratorResult:
        started = time.time()
        outputs: dict[str, Any] = {}
        errors: list[AgentFailure] = []

        for level in sorted(self.levels):
            coros = []
            names = self.levels[level]
            for name in names:
                if name not in self.agents:
                    errors.append(AgentFailure(name, "agent not in registry", self.nodes[name].get("isCriticalPath", False)))
                    continue
                ctx = AgentContext(
                    user_input=user_input,
                    upstream={u: outputs.get(u) for u in self.upstream_of[name]},
                )
                coros.append(self._invoke(name, ctx))
            results = await asyncio.gather(*coros, return_exceptions=True)
            for name, res in zip([n for n in names if n in self.agents], results):
                critical = self.nodes[name].get("isCriticalPath", False)
                if isinstance(res, Exception):
                    errors.append(AgentFailure(name, str(res), critical))
                    log.warning("Agent %s failed (critical=%s): %s", name, critical, res)
                    if critical:
                        total_ms = int((time.time() - started) * 1000)
                        raise RuntimeError(f"Critical-path agent '{name}' failed: {res}") from res
                else:
                    outputs[name] = res

        return OrchestratorResult(outputs=outputs, errors=errors, total_ms=int((time.time() - started) * 1000))

    async def _invoke(self, name: str, ctx: AgentContext) -> Any:
        agent = self.agents[name]
        # Compatibility shim: prefer new ctx signature, fall back to legacy input.
        try:
            return await agent.run(ctx)
        except TypeError as e:
            if "AgentContext" in str(e) or "positional" in str(e):
                log.warning("Agent %s using legacy run(input) signature; regenerate for Phase 3 compliance", name)
                return await agent.run(ctx.user_input)
            raise
```

---

## 5. Implementation breakdown

| Sub-phase | Deliverable | LLM? | Effort |
|---|---|---|---|
| **3A** | `backend/services/orchestrator_codegen.py` — pure-template generator that takes the agent_dag payload + agent list and emits `orchestrator.py` source with embedded `DAG_SPEC` literal, `Orchestrator` class, `AgentContext`, `OrchestratorResult`. | No | ~1 d |
| **3B** | Wire into `/export` to add `orchestrator.py` to the zip root; update `main.py` template to use `Orchestrator.run()` instead of calling the first agent directly; update README. | No | ~0.5 d |
| **3C** | Update agent-code generation prompt (`backend/routers/build_system.py:_generate_agent_code` + `build_system.py:_batch_generate_agent_specs`) to produce `async def run(self, ctx: AgentContext)` signatures, importing `AgentContext` from `orchestrator`. Existing `generated_code` becomes stale; needs regen. | Prompt change (no new LLM calls in codegen path) | ~1 d |
| **3D** | Compatibility shim verified — existing zips keep running for one release; deprecation warning surfaced. Integration test: build two sample zips (legacy agent + new-style agent), run both under the new orchestrator, confirm outputs. | No | ~0.5 d |
| **3E** | Frontend polish — Agent DAG tab currently shows the graph visually. Add a small "🕸️ DAG is live" badge once Phase 3 ships; a "Download Project" tooltip explains orchestrator.py. | No | ~0.5 d |
| Testing + iteration | Edge cases: DAG with unknown agents, isolated nodes (no edges), empty execution level, non-critical failures propagating, level-0 agents with no upstream | — | ~1 d |

**Total Phase 3 estimate: 4–5 developer-days.** (Matches the audit's original estimate.)

---

## 6. Edge cases

- **Unknown agent in DAG** — emit `AgentFailure` at runtime; if critical, abort.
- **Isolated node** (no edges) — runs at its executionLevel with empty `upstream`. Fine.
- **Missing `executionLevel`** on a node — default to 0, warn at codegen time.
- **DAG with cycle** — shouldn't happen from a well-formed analysis, but codegen validates and emits a warning. Runtime behavior: topological sort falls through, some agents don't run.
- **Two agents writing to the same downstream input** — `upstream[name]` is keyed by source name, so no collision. Downstream agent chooses which to read.
- **Agent returns None** — treated as successful empty output. Downstream gets `None` from `ctx.upstream_for(name)`.

---

## 7. Open questions for your call

1. **Input wiring strategy** — confirm **D (blob + helper)**, defer typed transformers to Phase 3.5?
2. **Compatibility shim** — keep for one release (Phase 3) then remove in Phase 3.5, or keep forever? My lean: one release, then remove.
3. **DAG embedded vs separate file** — confirm **A (embed as Python literal)**?
4. **Error handling** — confirm **B (critical-path aware)**? Fail-fast feels wrong for user-facing agents where partial results are better than nothing.
5. **Should we also emit a `DagFlow` visualization** in the README (ASCII art of the levels + edges) so the user can see the runtime shape without opening Magnify? Optional, ~0.5d.
6. **Where does the orchestrator handle retries** — not in v1 (per §3.4), confirm?

---

## 8. Recommended next step

Review + answer the 6 open questions. Then I implement in this order: **3A (codegen)** → sanity-check emitted `orchestrator.py` compiles and passes a hand-run → **3B (export wiring + main.py)** → **3C (agent signature change)** → **3D (integration test)** → **3E (badge)**.
