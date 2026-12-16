# Tools in the A2A lens

This doc covers:

- every kind of tool a lens can call, and how to choose between them;
- the contract a tool module follows;
- step by step, how to add a built-in tool, and how a domain tool is mapped onto the tool library and reaches a domain agent.

Paths are relative to `backend/services/a2a/` unless they start with `backend/`. `RS/` = `backend/services/a2a/runtime_src/`.

Related: [agents.md](agents.md) · [mcp.md](mcp.md) · [overall_flow.md](overall_flow.md)

---

## 1. The kinds of tool

| Kind | Who calls it | Source | Ships to | Use it for |
|---|---|---|---|---|
| **Built-in tools** | Utility Agent (ADK function tools) | `RS/src/a2a_mcp/tools/<name>_tool.py`, registered in `tools/registry.py` | `src/a2a_mcp/tools/` in every lens | Stateless capabilities every lens needs: dates, FX, metals, policy rates, web search |
| **Domain tools** | A domain agent (ADK function tools) | `Tool.spec` in the DB: a recipe from the analysis, or a library tool and its config from Studio | `src/a2a_mcp/tools/<tool>_tool.py`, beside the library in `src/a2a_mcp/tools/library/` | Lens-specific analysis designed by the analysis, computed by the runtime's tool library |
| **Analysis operations** | Every domain agent | `RS/src/a2a_mcp/tools/analysis_tool.py` (`profile_data`, `search_tools`, `describe_tool`, `run_tool`) | `src/a2a_mcp/tools/analysis_tool.py`, with the tool library, when the lens has domain agents | Running any library tool on rows the agent has, when no designed tool fits |
| **Office document tools** | Document Agent (MCP over stdio) | `office/engine/main.py` (vendored FastMCP server) | `src/a2a_mcp/mcp/document_codegen/` | Creating Word, Excel, PowerPoint, PDF, email and XML files |
| **MCP server tools** | Domain agents (connectors, through the connector gateway), Data Retrieval, Dashboard | External MCP servers | — | See [mcp.md](mcp.md) |

### Picking the right one

| You need… | Do this |
|---|---|
| A capability **every** lens needs, with no lens data and no per-lens credentials | **Built-in tool** (§2) |
| Something specific to one lens's domain | Nothing in code. The analysis designs it and the build maps it onto the **tool library** (§3) |
| A computation the library cannot do yet | A new library tool (§3.4) — then every lens can map onto it |
| An external system with an MCP server and per-lens credentials | **MCP source type** ([mcp.md](mcp.md)) |
| A new document format | Add a tool to the office engine (§4). The engine is vendored, so keep changes minimal |

---

## 2. Built-in tools

### 2.1 What exists

`tools/registry.py`:

```python
@dataclass(frozen=True)
class BuiltinTool:
    name: str                              # module = f"{name}_tool", file = f"{name}_tool.py"
    env_vars: tuple[dict, ...] = ()        # {"name", "secret", "default"?, "description"}
    pip_packages: tuple[str, ...] = ()

BUILTIN_TOOLS = (calendar, web_search, currency, metals, policy_rates, analysis)
```

| Tool | Provider | Env vars | Notes |
|---|---|---|---|
| `calendar` | none | — | Current date and date arithmetic |
| `web_search` | Tavily `/search`, `/extract` | `TAVILY_API_KEY` (secret), `TAVILY_SEARCH_DEPTH`, `TAVILY_MAX_RESULTS`, `TAVILY_API_BASE_URL` | Without a key it returns an error result; the agent logs a warning at start |
| `currency` | open.er-api.com (keyless) | `OPEN_ERAPI_BASE_URL`, `CURRENCY_HTTP_TIMEOUT` | Current rates only; a dated request is refused by name |
| `metals` | gold-api.com (keyless) | `GOLD_API_BASE_URL`, `METALS_HTTP_TIMEOUT` | Non-USD prices go through the currency tool, so the lens has only one FX source |
| `policy_rates` | BIS (keyless) | `BIS_API_BASE_URL` | Central-bank policy rates |
| `analysis` | the tool library, in-process | `ANALYSIS_MAX_ROWS` (200,000), `ANALYSIS_CONNECTOR_TIMEOUT_S` (120 s) | Not a Utility tool: the analysis operations and `run_recipe` every domain agent uses (§3) |

Registry helpers:

- `builtin_tool_files(library_tools)` returns `{filename: source}` for every tool plus `_common.py` and the tool
  library files (§3.2). `templates/package.py` writes them to `src/a2a_mcp/tools/`.
- `env_vars` and `pip_packages` document what each tool needs; nothing reads them at export. The A2A image's `pyproject.toml`, `.env.example` and manifest `required_env` are rendered by frozen
  files that list the same needs by hand (see §2.4 step 6).

### 2.2 The module contract

Every built-in tool module follows this shape. Copy `calendar_tool.py`, the smallest one.

```python
"""<What it does, which provider, and what it refuses>."""
from ._common import err, get_json, http_timeout, pick   # RELATIVE import only

async def execute(action: str = "<default>", **kwargs) -> dict:
    """Entry point. Never raises: every failure is returned as data."""
    try:
        ...
        return {"ok": True, ...}
    except Exception as exc:
        return err("INTERNAL_ERROR", str(exc))

TOOL_METADATA = {
    "name": "<name>",
    "description": "...",
    "version": "1.0.0",
    "category": "...",
    "input_schema": {...},    # JSON Schema
    "output_schema": {...},
}

def verify(*args, **kwargs) -> bool:
    return callable(execute)

__all__ = ["execute", "verify", "TOOL_METADATA"]
```

Rules:

- **Never raise.** Return `err(code, message, **extra)`, which gives
  `{"error": message, "error_code": code, "ok": False, ...}`. A raised exception aborts the whole turn instead of
  letting the model report the failure.
- **Relative import of `_common`** (`from ._common import ...`), so the module works wherever the tools package
  sits.
- **No `__UPPER__` tokens** in the file. Tools are copied verbatim, and `fill()` would refuse an unfilled token.
- **Provider URLs and timeouts from env**, with a default: `os.environ.get("X_BASE_URL", "https://...")` and
  `http_timeout("X_HTTP_TIMEOUT")`.
- **HTTP through `_common.get_json`.** It makes 3 attempts, with backoff on timeouts, 5xx and 429, and raises
  `ProviderError`, which you turn into `err(...)`.

Other `_common` helpers:

| Helper | Purpose |
|---|---|
| `pick(kwargs, *names)` | Accept argument-name synonyms |
| `round_money`, `minor_units` | Money formatting |
| `http_timeout(env)` | Timeout from an env var |
| `TTLCache` | Small in-process cache |

### 2.3 How the Utility Agent exposes them

`RS/src/a2a_mcp/agents/utility_agent.py` wraps each tool in an **explicit async function**:

```python
async def currency(
    action: str = "convert",
    amount: Optional[str] = None,       # number, or a JSON array for a whole column
    from_currency: Optional[str] = None,
    to_currency: Optional[str] = None,
) -> dict:
    """Convert money between currencies at the CURRENT rate, or look up a rate. ..."""
    return await _run(currency_tool, "currency", action=action, amount=amount,
                      from_currency=from_currency, to_currency=to_currency)
```

- **ADK builds the function-calling schema from the wrapper's signature and docstring.** `execute(**kwargs)` has no
  schema, so a parameter the wrapper does not name cannot be reached by the model.
- Use `Optional[...]` types only, **never `typing.Any`**. ADK runs `isinstance(default, annotation)`, which crashes the
  agent on `Any`. A parameter that takes several shapes is `Optional[str]` holding JSON text.
- `_run(tool, name, **kw)`:
  - drops `None`s (`_given`) so the tool's own defaults apply;
  - logs the call;
  - awaits `tool.execute(...)`.

  Keep it a plain call, not a decorator: a decorator hides the signature ADK reads.
- `TOOLS = [calendar, currency, metals, policy_rates, web_search]` is passed to the agent:
  `UtilityAgent(LensAgent)` calls `super().__init__("Utility Agent", "utility_agent", TOOLS)`.
- **Request identity for a tool.** `LensAgent` puts `assistant_id`, the user's `auth_token` and `turn_id` in the
  session state under `REQUEST_STATE` (`magnify:request`). A wrapper that acts for the user takes a `tool_context`
  parameter, reads them from `tool_context.state`, and passes them through `_run(..., _context={...})`, which hands
  them to `execute()` but keeps them out of the log line. Adding a file to the knowledge base is not a built-in tool:
  it is a file-store connector's `ingest_document`, approved by the user ([mcp.md §2.7](mcp.md)).
- The Orchestrator reaches the Utility Agent only through its `ask_utility_agent` tool, whose description is the
  **utility card** in `agents.yaml`, so a tool the card does not mention is effectively invisible.

### 2.4 Add a built-in tool: step by step

The example adds `weather`.

1. **Module.** Create `RS/src/a2a_mcp/tools/weather_tool.py` following the contract in §2.2.

2. **Registry.** In `tools/registry.py`, add an entry. The file now ships in every lens export
   (`templates/package.py` → `builtin_tool_files()`).

   ```python
   BuiltinTool("weather", env_vars=(
       {"name": "WEATHER_API_KEY", "secret": True, "description": "Weather provider key."},
   ), pip_packages=("httpx",)),
   ```

3. **ADK wrapper** in `RS/src/a2a_mcp/agents/utility_agent.py`:
   - add `weather_tool` to the `from a2a_mcp.tools import ...` line;
   - write `async def weather(...)`, with an explicit signature and a docstring that has an `Args:` section;
   - make its body `return await _run(weather_tool, "weather", ...)`;
   - append `weather` to `TOOLS`.

4. **Card.** In `agents.yaml`, under `utility:`:
   - add a skill under `card.skills`: `id`, `name`, `description`, `tags`, and 2–3 `examples`;
   - extend `card.description` and `roster_description`.

   Be concrete, so that a question which merely *mentions* weather is not routed here instead of to the agent
   that holds the data.

5. **Prompt.** In `RS/src/a2a_mcp/prompts/utility_agent.md`, describe when to use the tool and how to report its
   errors.

6. **Dependencies and env in the image.** These live in **frozen** files, so ask their owner:
   - a pip package goes into `spice_runtime_templates.render_pyproject` (`httpx` and `aiohttp` are already
     there);
   - env vars go into `spice_runtime_templates.render_env_example` (documentation) and
     `export_common._spice_required_env` (so Beam's install dialog asks for, or injects, the value).

   If the tool reads an optional env var with a safe default, it works without either change.

7. **Verify:**

   ```bash
   python - <<'EOF'
   import asyncio
   from backend.services.a2a.templates.package import render_a2a_runtime_package
   files = render_a2a_runtime_package("ctx")
   assert "src/a2a_mcp/tools/weather_tool.py" in files
   compile(files["src/a2a_mcp/agents/utility_agent.py"], "utility_agent.py", "exec")
   EOF
   ```

   - Unit-test `execute()` directly. Missing arguments and provider failures must return `err(...)` and never raise.
   - In a running image, ask a weather question, then check `logs/utility.log`, which shows the arguments and the
     result.

### 2.5 Change or remove a built-in tool

- **Change behaviour:** edit the tool file.
- **Change what the model can pass:** edit the wrapper's signature and docstring.
- **Remove:** delete the registry entry, the wrapper and its `TOOLS` entry, the `agents.yaml` skill, and the prompt
  mention.

---

## 3. Domain tools: the tool library

A domain agent's tool is never free-form generated code. It runs one of the runtime's **library tools**
(`RS/src/a2a_mcp/tools/library/`, 47 tools in 20 categories — classify, summarize, metrics, trend, forecast, audit,
reconcile, match, window, normalize, extract (37 ready-made text patterns), format, sections, regression, ...),
written and tested once. A tool's spec takes one of two shapes:

| Shape | Spec | Made by | Its config (the lens's rules) |
|---|---|---|---|
| **Recipe** | `{recipe: true, op, source, second?, params, asks, logic}`: the library tool (`op`), where its rows come from (`source`: `{"retrieved": "<the records, in words>"}` or `{"tool": "<connector tool>", "args": {...}}`), its parameters, and the rule in words (`logic`) | the analysis (`new_analysis`'s tools stage) | bound to the columns at runtime (§3.2) |
| **Mapped** | `{tool, config, fields, second_fields?}`, or `"steps"`: 2–8 library tools chained | Studio's `generate-spec` | written into the spec by `generate-spec`, checked when the module loads |

### 3.1 Where they come from

1. **Analysis.** The tools stage designs each tool of a workflow step as a recipe. `new_analysis/tools.finish`
   checks every recipe (`tool_mapping.recipe_problems`: an operation the library has, exactly one source, typed
   params, placeholders that name a param, and a connector source among the lens's connector tools with its
   required args), that an operation comparing two record sets has a `second`, and that every step that uses an
   operation has a tool. `new_analysis/build.build()` writes them as `Tool` rows (`source="analysis"`).
2. **Generate System** renders each tool's module from its spec (`tool_mapping.module`). No model is called:
   - a recipe renders as a short module whose function calls `analysis_tool.run_recipe(RECIPE, {params},
     tool_context, reference_date)`;
   - a mapped tool renders from `runtime_src/per_tool/library_tool.py` (`tool_module.render`). Its docstring states
     its rules in plain language, it imports its own library tool (`Classify`), builds its rules as that tool's typed
     settings (`RULES = Classify.Config(...)`, checked when the module loads) and answers with
     `TOOL.answer(RULES, FIELDS, tool_context, reference_date)`.
3. **Studio:** `POST /tools/{tid}/generate-spec` maps one tool onto a library tool
   (`specs._batch_generate_tool_specs`, with `backend/prompts/build/specs.tool_spec_library_system.md` and the library
   as YAML, `backend/prompts/build/tools.yaml`); `tool_mapping.spec_problems` checks the result, and a failing one gets
   one correction call. `/generate-code` re-renders its module. `POST /tools/{tid}/connect` answers 409: a tool has no
   code to wire — a system it should reach is added as a data source or an MCP connector.

### 3.2 How they ship and run

- The export renders every tool's module from its spec at export time (`tool_mapping.module`), so the shipped code
  always matches the spec and the current library — never a stale stored copy. Only data-source tools ship their
  stored code, and those are left out of the A2A image.
- A lens with domain agents ships the **whole** tool library (`builtin_tool_files(None)`), because every domain agent
  has the analysis operations, which can run any library tool. A lens without domain agents ships none of it.
- **A mapped tool** reads its records from what the Data Retrieval Agent returned (`peer_records`), typed by its
  `fields`, runs its library tool, and returns a JSON result. Records missing its fields are noted in session state
  (`missing_records`), and the agent pauses for them.
- **A recipe** (`analysis_tool.run_recipe`):
  1. counts the record sets its sources need against those handed with the request. When some are missing it
     records each source's `data_request` (`missing_records`) and returns an error, so the agent pauses and the
     Orchestrator fetches them ([agents.md §4.3](agents.md#43-how-a-domain-agent-runs));
  2. reads its rows: the newest handed record sets, or the connector tool's result through the gateway;
  3. binds its `logic` to those columns: a model writes the operation's config, the library checks it (one
     correction round), and the result is cached per operation, rule and column shape;
  4. runs the operation on every row and returns its result. A rule that cannot be bound returns an error with the
     columns, so the agent can run the operation itself with `run_tool`.
- Missing records, a missing question or a bad date come back as an error the agent can act on.

### 3.3 Adding a library tool

A tool is a `core.Tool` subclass in its category's folder: `NAME`, `GUIDE` (its purpose, then notes on its rules and
result), a nested `Config` (pydantic, every key a `Field(..., description="what it means")`), `check()` and `run()`; a tool whose result is records extends `core.Transform` (`output_fields()`,
`frame()`, `report()`) so steps can chain from it. There is no list to add it to: the registry
(`core.registry.ToolRegistry`) finds every `Tool` class that sets `NAME` in the category folders by reading their
source, imports a tool only when it is first used, and refuses two tools with one name. A tool defined outside the
library joins with `library.TOOLS.register(MyTool)` (also a class decorator). Then regenerate the catalog the build
gives the model — `python -m backend.services.build.tool_catalog` writes `backend/prompts/build/tools.yaml` from the
classes. Test the tool in `backend/tests/test_tool_helpers.py`. New third-party packages go in the image's `pyproject.toml`
(`spice_runtime_templates.py`) and are imported inside `run()`.

---

## 4. Office document tools (Document Agent)

### 4.1 The engine and its tools

The engine is a vendored FastMCP server in `office/engine/`. Leave it byte-identical to upstream. Its tools
(`office/engine/main.py`):

| Tool | Output |
|---|---|
| `create_excel_from_markdown` | .xlsx |
| `create_word_from_markdown` | .docx |
| `create_pdf_from_markdown` | .pdf |
| `create_powerpoint_presentation` | .pptx |
| `create_email_draft` | .eml |
| `create_xml_file` | .xml |

Extra email and DOCX template tools are registered from YAML when a config directory exists.

### 4.2 How it ships

`office/bundle.py` controls packaging:

- `engine_files("src/a2a_mcp/mcp/document_codegen")` copies the engine bytes, skipping `__pycache__`, `output`
  and `.env.example`.
- `font_files()` copies the fonts to `tools/fonts/`.
- `mcp_entrypoint()` writes `src/a2a_mcp/mcp/office_mcp_server.py`. That script adds `document_codegen` to
  `sys.path` and runs `mcp.run(transport="stdio")`.
- `MCP_PACKAGES` is installed into its own virtualenv, `/opt/office-mcp`, by the Dockerfile.

### 4.3 How it runs

- `document_agent.py` launches
  `MCPToolset(StdioServerParameters(command=OFFICE_MCP_PYTHON, args=[OFFICE_MCP_ENTRYPOINT]))`.
- It wraps every engine tool in `_DeliveringTool`. When a tool result contains the local-file handoff,
  `document_delivery.deliver()` does the following:
  1. uploads the file to the object store under `chat-downloads/<assistant_id>/<conversation_id>/<turn_id>/<file>`;
  2. deletes the local copy;
  3. returns the result without the object key.

Beam lists a turn's files from that prefix.

### 4.4 Add a document tool

1. Add an `@mcp.tool()` to the engine (`office/engine/main.py`), following the existing tools. It must return the
   same local-file handoff shape, so delivery picks it up.
2. Add any new engine dependency to `office/bundle.MCP_PACKAGES`.
3. Mention the new format in `agents.yaml` → `document.card` and in `RS/src/a2a_mcp/prompts/document_agent.md`.
4. Verify that `render_a2a_runtime_package` still ships the engine. Run the PowerPoint tests if `python-pptx` is
   installed. In an image, ask for the new file type, then check `logs/document.log` and that the object appears
   under `chat-downloads/`.

---

## 5. Known gaps (not yet fixed)

- `BuiltinTool.env_vars` and `pip_packages` do not reach the A2A image. The frozen templates hard-code them, so
  the registry and the image can drift.
- `TAVILY_API_BASE_URL` is not listed in `.env.example`. The pyproject ships `tavily-python`, which no tool imports.
- A library tool works on what the Data Retrieval Agent returns, up to its row limit: on a large table the figures
  cover part of the data (the result says so, under `incomplete`). Aggregating in the query first is not done yet.
- `calendar_tool` returns a bare `{"error": ...}` instead of `err(...)`.
- A recipe's config is bound to the columns by a model at runtime (`analysis_tool._bind`), not at build time, so the
  config can differ from what the design meant. Binding and checking it at build time is not done yet.
