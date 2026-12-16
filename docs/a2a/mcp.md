# MCP in the A2A lens

This doc covers:

- every place the lens speaks the Model Context Protocol;
- how an MCP data source's tools reach the domain agents that use it, through the lens's connector gateway;
- step-by-step instructions for adding a new MCP source type, and how provider-hosted MCPs with per-user sign-in
  (Jira, Gmail, Google Drive, Slack) work.

Paths are relative to `backend/services/a2a/` unless they start with `backend/` or `frontend/`. `RS/` stands for
`backend/services/a2a/runtime_src/`.

Related: [agents.md](agents.md) · [tools.md](tools.md) · [overall_flow.md](overall_flow.md) ·
[hosted_mcp_sso.md](hosted_mcp_sso.md) · [mcp_providers_setup.md](mcp_providers_setup.md)

---

## 1. Where MCP is used

| Connection | Client (agent) | Server | Transport | Credentials |
|---|---|---|---|---|
| **Spice engine** | Data Retrieval Agent (frozen) | `spiced` built-in MCP, `SPICE_MCP_URL` (default `http://localhost:8090/v1/mcp`) | StreamableHTTP | `X-API-Key: SPICE_API_KEY`, `x-assistant-id` per assistant |
| **Office documents** | Document Agent | `src/a2a_mcp/mcp/office_mcp_server.py` (vendored engine) | stdio subprocess in `/opt/office-mcp` | none |
| **Superset charts** | Dashboard Agent | Beam's Superset MCP, `SUPERSET_MCP_URL` | StreamableHTTP, **one session per request** | a short-lived token from `BEAM_API_URL/.../dashboard/mcp-token`, granted per user |
| **Connectors** (every `backend/yaml/mcp_providers.yml` entry: Gmail, GitHub, Jira, ServiceNow, Custom MCP, …) | the **domain agents** bound to them, through the **connector gateway** (`RS/src/a2a_mcp/gateway/`) | per kind: the provider's server (`mcp_url`), a server Magnify ships run inside the gateway (`lens_server`), or a stdio server from `mcp_config.json` (`credentials`) | agent → gateway: HTTP; gateway → server: StreamableHTTP / in-process / stdio | sign-in kinds: the user's provider token, brokered per request by Keycloak; credential kinds: stored per lens |

Choosing between them:

- **Adding a new kind of external system the SME connects per lens** means adding an **MCP source type** (§3).
  Use this when the system can run as a stdio server with static credentials.
- **Each end user must act as themselves** (OAuth or SSO) and the provider hosts an MCP server means one
  `mcp_providers.yml` entry (§4).
- **Every lens uses it and no credentials are per lens** means a built-in tool ([tools.md](tools.md)), or a
  default agent with its own MCP client ([agents.md](agents.md)). The Dashboard Agent is the model to copy for a
  per-request MCP session.

---

## 2. The lifecycle of one MCP data source

```
SME picks a type in Data Sources  ─►  AnalysisDataSource row (connection_config, secrets Fernet-wrapped)
        │
        ├─ Test connection (not for sign-in sources) ─► data_source_validators._validate_mcp ─► server_spec() ─► spawn, list_tools, probe
        │                                                               └─► discovered_schema {"discovered_tools": [...]}
        ├─ Test connection / account link / Magnify start (built-in servers) ─► services/connectors/inventory.record ─► connector_tools (effect, entities)
        ├─ ⓘ on a connector (Data Sources, a need's choices) ─► GET /api/v1/connectors/{provider}: its mcp_providers.yml details + connector_tools
        ├─ Analysis: the agents pass lists each domain agent's "connectors" (CONNECTORS in its input)
        ├─ services/connectors/bindings.sync ─► agent_connectors (agent → connector, tool filter, write policy)
        └─ Export:
              mcp_config.json        ◄─ servers.get_mcp_config_files()  (stdio servers only, secrets unwrapped)
              sf_login.sh, sf_startup.sh ◄─ the source's `credentials.files` from mcp_providers.yml (Salesforce)
              src/a2a_mcp/gateway/   ◄─ mcp/gateway.gateway_files (gateway.json: connectors + each agent's bindings)
              run.sh: gateway first  ◄─ templates/launch.render_run_sh(gateway=True)
```

### 2.1 Types and identity: `mcp/sources.py`

Every MCP type is an entry in `backend/yaml/mcp_providers.yml`; nothing is listed in code.

| Set | Members | Meaning |
|---|---|---|
| `_SIGN_IN_TYPES` | entries with `keycloak` (`jira`, `gmail`, `slack`, …) | Each user links their own account |
| `_CREDENTIAL_TYPES` | entries with `credentials` (`servicenow`, `salesforce`, `custom mcp`) | The SME enters a credential once; the lens launches the server |
| `_NAMED_BY_SOURCE` | entries with `named_by_source: true` (`custom mcp`) | The type says nothing about the source, so the SME's name is the identity |
| `MCP_SOURCE_TYPES` | sign-in ∪ credential | What `mcp_sources_from()` filters on (lower-case comparison) |
| `RETIRED_MCP_TYPES` | `postgres` | Old lenses only; never launched |

There is no agent per source. `mcp_agent_identity(source, siblings)` produces the **one name** a source is known by:
its connector's `service` name in `gateway.json`, its tool prefix (`agent_safe_name(identity)`, so tools are named
`servicenow_<tool>`), and its `mcp_config.json` key:

| Case | Identity |
|---|---|
| Typed source (ServiceNow, Jira, …) | the type, e.g. `ServiceNow`, tools `servicenow_<tool>` |
| `named_by_source` type (Custom MCP) | the SME's source name |
| Two sources of the same type | `"<type> <name>"` |

### 2.2 Fields and secrets

- Sign-in types have no fields: each user links their own account.
- Credential types take their form from `credentials.fields` in the yaml (`key`, `label`, `placeholder`, `secret`,
  `optional`, `default`). `source_types.SOURCE_TYPE_FIELDS` reads them; the UI gets them from
  `GET /api/v1/data-infra/source-types` (`connectors`).
- On save, `routers/analysis_data_sources._encrypt_connection_config` wraps every `secret` field as
  `{"_enc": "<fernet>"}`. Responses mask it.
- At export, `export_common._merge_ds_config` overlays the rows onto the legacy JSONB, and
  `get_mcp_config_files` **unwraps secrets to plaintext into `mcp_config.json`** inside the image.

### 2.3 The launch spec: `mcp/servers.server_spec(stype, cfg, unwrap)`

The single description of how a credential type's server starts, used by **both** Test connection and the export.
It fills the entry's `credentials.command`, `args` and `env`, replacing each `{field}` with the field's value. An
`args` or `env` given as one `"{field}"` takes that field's JSON (Custom MCP); `args` may also be shell words.

`get_mcp_config_files()` writes `mcp_config.json` (one server per source, keyed by its identity) and the entry's
`credentials.files` beside it (Salesforce's `sf_login.sh` and `sf_startup.sh`). Sign-in types get a descriptive
entry only.

### 2.4 Test connection: `backend/services/data_sources/data_source_validators.py`

- `POST /api/v1/data-infra/test-connection` → `validate_connection(type, params)` → `_HANDLERS[type]`. Every
  credential type maps to `partial(_validate_mcp, source_type=...)`, and the timeout is at least 25 s.
- `_validate_mcp` writes the entry's `files` to a temporary folder, runs its `probe`, then launches the server from
  `server_spec()` there and lists its tools. The probe kinds, all from the yaml:

  | Probe | Used by | Check |
  |---|---|---|
  | `http` | ServiceNow (GET, basic auth) | a response under 400 |
  | `script` | Salesforce (`sf_login.sh`) | exit code 0 |
  | `call_any` | Custom MCP | the first listed tool among them (ping, health, status) runs without error |

- It returns `{"type", "discovered_tools": [...]}`, saved as `discovered_schema` on the row.

### 2.5 At runtime: the connector gateway (`RS/src/a2a_mcp/gateway/`)

- One process per lens, started by `run.sh` before the agents on `GATEWAY_PORT` (`GATEWAY_URL` in `.env`); the
  readiness gate waits for `/ready`.
- `GET /agents/<agent>/tools` lists the tools the agent's bindings allow, named `<connector>_<tool>`; an unlinked
  sign-in connector lists one `<connector>_sign_in` tool instead. A connector that holds files also lists the
  gateway's own `<connector>_ingest_document` and `<connector>_ingest_status`, and one whose type has `file_store:` in
  `mcp_providers.yml` `<connector>_upload_document` too (§2.7). `POST /agents/<agent>/call`
  runs one, with body `{name, arguments, approved, context}`; `context` is the request's `assistant_id`,
  `conversation_id` and `user_id`, taken from the agent's session, never from the model.
- `policy.py`, Claude's permission model: a tool's effect comes from the inventory, else its MCP annotations, else
  write (the shipped servers annotate every tool: `mcp/atlassian.py` `READ`, `WRITE`, `DESTRUCTIVE`). A binding's
  `tool_filter` (`effects`, `entities`, `allow`, `deny`) decides what is listed; its `write_policy` is its rule for a
  write: `allow`, `confirm` (ask) or `workflow_only` (deny; refused even when approved). A read runs; a destructive
  call always asks, whatever the rule. "Always allow in this chat" on an approval card is a session allow rule: the
  gateway lets that tool run unasked in that conversation for that user (`GATEWAY_CHAT_ALLOW_TTL_S`, 24 h), and for a
  read whose file could not be read, adds such files to the knowledge base without asking. A destructive action does
  not offer it.
- What a call can answer besides the tool's result:
  - `{"needs_confirmation": true, "title", "message", "action": {tool, service, effect, arguments, preview}}`: a write
    under `confirm` that the user has not approved. `title` names the action in plain words ("Send message in
    Slack?"); `preview` (`gateway/previews.py`) shows it from the tool's input schema and the arguments alone, for
    any connector, in the call's order: each argument as a field labelled from the schema (a row; a block of text
    when it is long or on several lines; a list, including a list of objects by each one's name such as attendees'
    emails or files' paths; a table for rows of cells; "key: value" pairs for an object), files by name and size, a
    `label` naming the action in a list of several (its first field that reads as text, else its file), and `form`,
    a typed form of the arguments the user may change
    first (text, a body, number, yes/no, a choice from the tool's enum, a list of names, a date or date-time from the
    schema's format or the value). Files and nested objects are not editable;
  - `{"sign_in": {service, provider, url}}`: no token, or the user's account is not linked (calling
    `<connector>_sign_in` answers this too). `url`: `{BEAM_PUBLIC_URL}/lens-catalog/<lens page>?tab=connectors`, the lens's Connectors tab, from `lens_page` in gateway.json (the lens's Harbor name).

  The agent's `GatewayTool` turns an approval into a question (ADK `request_confirmation`), the domain agent pauses,
  and Beam shows an approval card ([agents.md §2.6](agents.md#26-pausing-for-the-user-and-resuming)). A `sign_in`
  asks nothing: the tool answers that the user must sign in on the lens's Connectors tab in Beam. The
  model never approves a call itself: the agent's `GatewayTool` asks the user through ADK's tool confirmation, and once
  they approve, ADK runs that same call again, once; the tool then sends it with `approved: {edits}`. The gateway
  applies only the edits that fit the preview's form (`interaction.edited`), so an answer never changes what the user
  was not shown.
- Every call is appended to `logs/gateway_audit.jsonl` with the agent and the user it ran for (`user_id` from the
  request); an approved call's entry says so and names the fields the user edited.
- `upstream.py`: `remote` opens a session per call with the user's brokered token; `lens` runs the shipped server
  (Jira, Confluence) in the gateway with the user's Keycloak token in context; `stdio` keeps one server process,
  fed one request at a time.
- Agent side: `RS/src/a2a_mcp/common/gateway.py` (`GatewayToolset`) asks the gateway for the agent's tools each turn
  and sends the user's Keycloak token with every call. The domain agent's instruction gets the connector rules and
  each bound connector's guide (`prompts/<type>_connector.md`).
- A lens with connectors and no domain agents gets one "Assistant" agent bound to all of them.

### 2.6 The image: what is installed

The Dockerfile comes from frozen `spice_runtime_templates.render_dockerfile`. It installs:

- Node 20;
- `npm install -g` of only the packages this lens's sources launch (`_NPM_MCP_PACKAGES`):
  `@modelcontextprotocol/server-github` for GitHub, `@salesforce/cli @salesforce/mcp` for Salesforce.

`uvx` servers (ServiceNow) are **not** pre-installed. `uvx` downloads them on first launch, so the
container needs outbound network access.

### 2.7 Files from any cloud storage: the read limit, the knowledge base, uploads

Every connector that holds files is handled alike, whatever the storage (Google Drive, Microsoft 365, S3, Dropbox, Box,
OneDrive…). It holds files when its provider's `capabilities` in `mcp_providers.yml` include `file storage`,
`documents`, `spreadsheets` or `presentations` (`FILE_CAPABILITIES` in `services/a2a/mcp/gateway.py`, which sets the
connector's `holds_files`). A new storage needs no code: its provider entry and that capability.

**What an agent may read** (`RS/src/a2a_mcp/gateway/file_tools.py`, `unreadable`). Every connector result is taken
apart before it reaches the agent's model: its text, and the files it carries (MCP embedded resources, base64
strings anywhere in it). The text is counted in tokens of the lens's model (`litellm.token_counter` with
`model_name()`). For a connector that holds files:

- a file that arrived as raw file data, a result over the read limit, or a content read (a tool named read, content,
  download, text, extract or export) with no text (a scan or an image) is not passed on. The read answers, with the
  reason, the item that adds it with `<connector>_ingest_document` (`UNREADABLE`); the agent adds every such file in
  one call, and the user approves them together;
- `<connector>_ingest_document(files)` adds files to the knowledge base, every file in one call, one item each: the
  connector's own read of it (`read_tool`, one of its tools the agent may call that read, with `read_arguments`), a
  store file by `file_id` where offered, or a document made in this conversation or a file on the server (`file`). The
  gateway checks every item before asking (a `read_tool` that is not such a read, a missing file, one over the size
  limit: refused with which item and why), so an edited approval cannot turn it into a write. The card names the
  files ("Add q3.pdf, q4.pdf to the knowledge base?"), listed by name and size, and Edit offers them as a tick list:
  only the files left ticked run (`previews.with_edits`). Approved, each file is read as the user, then all are added
  to the assistant's knowledge base in one upload, one Document Manager job (`POST
  /api/v1/assistants/{assistant_id}/files/upload`): the file itself when the connector sent it, named from the
  result's name and mime type, or else its text as a `.txt`. The result gives each file's outcome from the Document
  Manager's answer (`uploaded_documents`, or the `failed_documents` reason naming it: a type it does not take, a
  duplicate); a refused upload (too many files at once) gives its reason for each.
  Processing (text extraction, OCR for scans, indexing) runs in the background;
- `<connector>_ingest_status(file)` gives each matching document's status (`pending`, `processed`, `failed`,
  `action_required`, with the reason); once processed, it can be searched. Both are listed for
  every agent bound to such a connector.

Any other connector's result over the limit becomes a `TOO_LARGE` error asking for a narrower request.

The user is not asked twice for the same thing:

- a file already added in this conversation is not offered again (`INGESTED`); the agent is told it is being
  processed;
- a store's raw-bytes downloads (`raw` in its `STORES` entry, Drive's base64 `download_file_content`) are not listed;
- an `upload_document` or `ingest_document` call that cannot work (no such document, no file named, a `read_tool`
  that is not one of the connector's reads, a store file that is missing or over the size limit) is refused before
  the user is asked (`file_tools.checked`, which runs again on the approved call);
  a store file's name and size are looked up then (`info` in its `STORES` entry), so the card names the file
  ("Add VultureBookworks_MSA.pdf to the knowledge base?") rather than its id;
- an agent stops at its first pause, repeated requests are dropped, and the approvals one agent asks for the same
  tool become one card listing every file ("Add 12 files to the knowledge base?"), approved once with any left out
  ([agents.md §2.6](agents.md#26-pausing-for-the-user-and-resuming)).

The read limit is `READ_LIMIT_TOKENS` in the lens's environment. Beam's lens-studio sets it on every lens runtime from
`LENS_READ_LIMIT_TOKENS` (default 20,000); without it the lens uses `GATEWAY_READ_LIMIT_TOKENS` (20,000). The shared
guide `prompts/file_store_connector.md` goes to every agent bound to a connector that holds files.

**A store's own code (optional).** A provider with `file_store: <name>` and an entry in `STORES` (`file_tools.py`,
the store's adapter module: `gateway/drive_store.py` for Google Drive) gets more:

| From its entry | Gives |
|---|---|
| `info` (by id) | the file's name and size before the user is asked, for the card and the size check |
| `fetch` (by the ids in `ids`) | `ingest_document(file_id)` adds the original file by id: Google Docs and Slides exported as PDF, Sheets as XLSX (`drive_store.EXPORTS`), scans kept whole for OCR; an unreadable read of a store file answers with that call |
| `upload` | `<connector>_upload_document(file, folder)`: puts a file into the store. Google Drive as the user (brokered token, `drive.file` scope). Listed by the binding's tool filter and approved by its write policy |

`file` is a document made in this conversation (its file name: the newest of that name under
`chat-downloads/<assistant>/<conversation>/`) or a file on the lens's disk (an absolute path, only under
`INGEST_ALLOWED_DIRS`, default `/tmp`). Google Drive and Microsoft 365 have entries today. Microsoft 365 only uploads: its reads go through the read-and-ask
path above, since an id means nothing without its drive. Folders for uploads: Google Drive takes a folder name or id
(empty means My Drive); Microsoft 365 takes a path in the lens's site, else in the user's OneDrive.
Files over `GATEWAY_FILE_MAX_BYTES` (100 MB) are refused;
a call has `GATEWAY_FILE_TIMEOUT_S` (100 s).

---

## 3. Add a new MCP source type

Add one entry to `backend/yaml/mcp_providers.yml`; no code changes. A credential entry's keys:

| Key | Meaning |
|---|---|
| `account`, `categories`, `logo` | How the UI names and groups it |
| `summary`, `description`, `made_by` (`name`, `url`), `docs`, `support`, `privacy` | Its details dialog (the ⓘ beside it); every one optional |
| `named_by_source` | `true` when the type says nothing about the source, so the source's own name names it |
| `credentials.fields` | The connection form: `key`, `label`, `placeholder`, `secret` (encrypted), `optional`, `default` |
| `credentials.command`, `args`, `env` | The stdio launch; `{field}` is replaced by the field's value. `args` or `env` given as one `"{field}"` take that field's JSON (`args` may also be shell words) |
| `credentials.files` | Files shipped beside `mcp_config.json`, by name |
| `credentials.npm` | npm packages baked into the lens image |
| `credentials.probe` | Checks on Test connection: `http` (`method`, `url`, `basic_auth`, `form`), `script` (a `files` name), `call_any` (tool names) |

```yaml
Acme:
  account: Acme
  categories: [Operations]
  credentials:
    fields:
      - {key: base_url, label: Base URL, placeholder: "https://acme.example.com"}
      - {key: api_key, label: API key, secret: true}
    command: npx
    args: [-y, "@acme/mcp-server"]
    env:
      ACME_BASE_URL: "{base_url}"
      ACME_API_KEY: "{api_key}"
    npm: ["@acme/mcp-server"]
    probe:
      http: {url: "{base_url}/health"}
```

The dropdown, the form, encryption, Test connection, `mcp_config.json`, the image's npm packages and the gateway
connector (tools `acme_<tool>`, for the domain agents bound to it) all follow from it. For a provider each user
signs in to, use a `keycloak` entry instead (§4).

## 4. Provider-hosted MCP with per-user sign-in

Use this when the external system must be called **as the chatting user** and the provider hosts an MCP server.
Jira, Gmail, Google Drive and Slack work this way. Adding a provider is one entry in
`backend/yaml/mcp_providers.yml` plus its Keycloak identity provider, with no code:
[hosted_mcp_sso.md](hosted_mcp_sso.md#add-a-provider). Each provider's OAuth app and Keycloak values are in
[mcp_providers_setup.md](mcp_providers_setup.md).

### 4.1 How it works

1. **Linking the account (Magnify UI).** One flow for every provider. The frontend gets the list from
   `GET /api/v1/data-infra/source-types` (`sign_in`).
   - `GET /api/v1/auth/link-url/{alias}` builds a Keycloak account-link URL.
   - The popup returns to `<frontend>/jira-callback`, the shared registered return URL.
   - `GET` / `DELETE /api/v1/auth/linked-accounts/{alias}` shows or removes the link.
2. **Export.** The connector is a `remote` (or `lens`) entry in `gateway.json`; `_spice_required_env` adds
   `VITE_KEYCLOAK_URL`, `VITE_KEYCLOAK_REALM`, `VITE_MCP_CLIENT_ID` and `BEAM_PUBLIC_URL`.
3. **Token flow.** The bridge reads `Authorization: Bearer` (or the body's `auth_token`) and passes it on:
   A2A metadata → executor → `stream(auth_token=...)`. The orchestrator re-attaches it on every delegation.
4. **The gateway.**
   - **No token, or the account isn't linked:** the agent sees one `<connector>_sign_in` tool. Calling it, or any
     call whose token exchange fails, answers a structured `sign_in` (`{service, provider, url}`, `url` the lens's
     Connectors tab). Nothing pauses: the agent's `GatewayTool` answers `not_signed_in`, and the agent tells the user
     to sign in on the lens's Connectors tab, with that link, then ask again. That tab lists the
     lens manifest's `components.connectors` (each connector's name, logo and description, from
     `connectors.bindings.manifest_connectors`) with the user's sign-in to each; Beam warns about connectors not
     signed in to when the lens is installed and when one is disconnected.
   - **With a token:** `broker.provider_token` exchanges it at `{VITE_KEYCLOAK_URL}/realms/{realm}/broker/<alias>/token`
     (Host header from the token's `iss`, cached 240 s) and calls `mcp_url` with `Authorization: Bearer <provider token>`.
   - The tools are whatever the provider's server lists, filtered by the agent's binding.
5. **Lens-shipped servers** (`lens_server:` instead of `mcp_url:`: Jira, Confluence and Microsoft 365). Atlassian's hosted server (`mcp.atlassian.com`) accepts a token from your own Atlassian app for the connection and the tool list, but rejects every tool call ("We couldn't verify your access"). So Jira uses `lens_server: jira_server`: Magnify's own server, run inside the connector gateway, which calls Jira's REST API with the same brokered token.
   - `LENS_SERVERS` in `mcp/lens_servers.py` maps the name to its generator; the server is
     `RS/src/a2a_mcp/mcp/<name>.py`, run in-process by the gateway; its guide is `prompts/<type>_connector.md`.
   - The Jira server resolves the site from `JIRA_CLOUD_ID` if set, else the user's first Jira site.

---

## 5. Change existing MCP behaviour

| Change | Where |
|---|---|
| How a type's server is launched | `credentials` in `backend/yaml/mcp_providers.yml` (`mcp/servers.server_spec`) |
| Which connectors an agent uses, which of their tools, and its write policy | `agent_connectors` (`GET/PUT /api/v1/lenses/{id}/connector-bindings`) |
| How every connector call is listed, allowed, confirmed and audited | `RS/src/a2a_mcp/gateway/` |
| Which sources sign in per user, their MCP URL and Keycloak alias | `backend/yaml/mcp_providers.yml` |
| What a provider's agent may do (Jira, Gmail, ...) | the OAuth scopes ([mcp_providers_setup.md](mcp_providers_setup.md)) |
| Data Retrieval's Spice MCP usage | frozen (`agents/data_retrieval_agent.py`) |
| Dashboard's Superset tools | `RS/src/a2a_mcp/agents/dashboard_agent.py` (`CHART_TOOLS`, overridable with `DASHBOARD_AGENT_TOOLS`) |
| Office engine tools | `office/engine/main.py` (see [tools.md §4](tools.md#4-office-document-tools-document-agent)) |

---

## 6. Known gaps (not yet fixed)

- **Plaintext secrets:** MCP credentials are in plaintext in `mcp_config.json` inside the image.
- **No elicitation from connectors:** an MCP server's own requests for input (MCP 2026-07-28 elicitation) are not
  yet passed through the gateway as forms.
