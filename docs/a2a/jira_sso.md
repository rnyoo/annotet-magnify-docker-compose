# Jira SSO, and building your own MCP integration

This guide covers:

1. how a Jira source signs each user in, end to end;
2. how to configure Atlassian, Keycloak, Magnify and the lens for it;
3. how to build your own MCP integration, with stored credentials or with per-user sign-in.

Paths are relative to `backend/` unless they start with `frontend/`. `RS/` = `backend/services/a2a/runtime_src/`.
Related: [mcp.md](mcp.md) (every MCP connection in the lens) · [overall_flow.md](overall_flow.md).

---

## 1. Two ways an MCP source authenticates

| | Stored credential (**STDIO**) | Per-user sign-in (**SSE**) |
|---|---|---|
| Examples | GitHub, ServiceNow, Microsoft 365, Salesforce, Custom MCP | Jira |
| Credential | One per lens, entered by the SME, encrypted in Magnify, written into `mcp_config.json` | None stored. Each chat user signs in with their own account |
| Acts as | The account that owns the stored credential | The user who is chatting |
| Server | A subprocess the agent launches (`command`/`args`/`env`) | Mounted **inside the agent's own A2A process**, reached over SSE |
| Agent template | `RS/per_agent/mcp_stdio_agent.py` | `RS/per_agent/mcp_sse_agent.py` |
| Declared in | `mcp/servers.server_spec()` | `SSE_MCP_SOURCES` in `services/a2a/mcp/agents.py` |

Use SSE whenever the external system must enforce each user's own permissions. A shared token would let every
user see everything that token can see.

---

## 2. How Jira SSO works

Three parties hold a piece of the identity:

- **Atlassian** owns the Jira account.
- **Keycloak** owns the Magnify/Beam login, and stores each user's Atlassian token through an **identity
  provider** (alias `Jira`).
- **The lens** exchanges the user's Keycloak token for the Atlassian token on every request. It never stores a
  Jira credential.

```
 SETUP (Magnify, once per SME)                         RUNTIME (lens, every chat request)
 ─────────────────────────────                         ──────────────────────────────────
 Data Sources → Jira → "Connect"                       Beam ── Authorization: Bearer <user KC token> ──► bridge /chat/mcp
   │ GET /api/v1/auth/link-url/Jira                       │ A2A metadata.auth_token
   ▼                                                      ▼
 Keycloak /broker/Jira/link ──► Atlassian consent       Orchestrator ──► Jira agent  (no token? → sign-in card)
   │ Keycloak stores the user's Atlassian token           │ SSE  <own URL>/mcp/jira/sse?token=<KC token>&lens_id=…
   ▼                                                      ▼
 /jira-callback (popup closes)                          jira_server: GET {KC}/realms/{realm}/broker/Jira/token
   │ GET /api/v1/auth/jira/resources                      │   → user's Atlassian token (cached 240 s)
   ▼                                                      │ cloud id: JIRA_CLOUD_ID → Magnify record → first site
 SME picks the Jira site → connection_config.cloud_id     ▼
   (discovered_schema = the 17 Jira tool names)         {ATLASSIAN_API_BASE}/ex/jira/{cloud_id}/rest/api/3/…  as the user
```

### 2.1 Setup in Magnify

| Step | Frontend | Backend |
|---|---|---|
| Link the account | `frontend/src/pages/tabs/DataSourcesTab.jsx` opens a popup with the link URL | `GET /api/v1/auth/link-url/{provider}` → `services/identity_broker.account_link_url()`: Keycloak's client-initiated account linking (`/realms/{realm}/broker/{alias}/link?nonce&hash&client_id&redirect_uri`) |
| Return | Keycloak → Atlassian → Keycloak → `/jira-callback` (`frontend/src/pages/JiraCallbackPage.jsx`), which posts `JIRA_LINK_SUCCESS` to the opener and closes | — |
| Pick the site | The resource picker in `DataSourcesTab.jsx` | `GET /api/v1/auth/jira/resources` → `identity_broker.jira_sites()`: broker exchange, then Atlassian `accessible-resources`, filtered to sites with a Jira scope |
| Save | The source is saved with `connection_config.cloud_id` | `routers/analysis_data_sources.py` sets `discovered_schema = {"type": "Jira", "discovered_tools": jira_tool_names()}`. There is no connection test, because there is no stored credential |
| Unlink | "Disconnect" | `DELETE /api/v1/auth/linked-accounts/{provider}`, through the Keycloak Admin API (a 404 counts as success) |

### 2.2 Export

When the lens has a Jira source:

- `templates/package.py` looks the type up in `SSE_MCP_SOURCES["jira"]` and writes:
  - `src/a2a_mcp/agents/jira_agent.py`, from `RS/per_agent/mcp_sse_agent.py`;
  - `src/a2a_mcp/mcp/jira_server.py`, from `RS/src/a2a_mcp/mcp/jira_server.py`.
- `mcp_config.json` gets a descriptive record only (`transport: sse`, `path: /mcp/jira/sse`). Nothing launches it.
- The Dockerfile bakes `ENV JIRA_CLOUD_ID=<the site the SME picked>`.
- The manifest's `required_env` asks Beam for `VITE_KEYCLOAK_URL`, `VITE_KEYCLOAK_REALM`, `VITE_MCP_CLIENT_ID`,
  `BEAM_PUBLIC_URL` and, optionally, `MAGNIFY_API_URL`.

### 2.3 Runtime, per request

1. The bridge takes the user's Keycloak token from `Authorization: Bearer …` (or the body's `auth_token`). It puts the
   token on the A2A metadata, and the orchestrator re-attaches it on every delegation.
2. The Jira agent (`mcp_sse_agent.py`):
   - **No token, or the account isn't linked:** the gateway answers a structured `sign_in` (`{service, url}`, the
     Keycloak login link with `kc_idp_hint=Jira`). The request pauses, and Beam shows a "Sign in to Jira" card that
     opens the link; the turn continues once the user has signed in.
   - **Otherwise:** it opens, or reuses, one SSE session **per user** at `<its own URL>/mcp/jira/sse?token=…&lens_id=…`.
     - A rotated token rebuilds that user's session.
     - At most `MAX_USER_AGENTS` (32) sessions are kept; the least recently used is closed first.
3. The server (`jira_server.py`):
   1. `MCPAuthMiddleware` stores the token and `lens_id` for the session.
   2. `get_jira_token()` calls `GET {VITE_KEYCLOAK_URL}/realms/{realm}/broker/{JIRA_IDP_ALIAS}/token`. The `Host`
      header is set to the token issuer's host, because Keycloak checks the issuer and the lens reaches Keycloak on
      an internal address. The result is cached for `JIRA_TOKEN_CACHE_TTL_S`.
   3. `get_jira_cloud_id()` takes the first of:
      - this session's value;
      - the cache;
      - `JIRA_CLOUD_ID`;
      - Magnify's data-source record (`MAGNIFY_API_URL`);
      - the user's first accessible Jira site.
   4. Each tool calls `{ATLASSIAN_API_BASE}/ex/jira/{cloud_id}/rest/api/3/…` as the user. Errors come back as
      `{"error": …}` for the model to report.

---

## 3. Configure Jira SSO

### 3.1 Atlassian: an OAuth 2.0 (3LO) app

In the Atlassian developer console, create an **OAuth 2.0 integration**:

| Setting | Value |
|---|---|
| Callback URL | `<Keycloak public URL>/realms/<realm>/broker/Jira/endpoint` (the alias in the path must be `Jira`) |
| Permissions → Jira API | at least `read:jira-work`, `read:jira-user`; add `write:jira-work` for create/update/comment/transition/delete; add `manage:jira-project` only if you need it |
| User identity API | `read:me` (Keycloak reads the user's profile) |
| Refresh tokens | add `offline_access` so Keycloak can refresh the stored token |
| Distribution | share it with the Atlassian organisations whose users will sign in |

Note the **Client ID** and **Secret**.

### 3.2 Keycloak: the identity provider

In the realm Magnify and Beam use (`KEYCLOAK_REALM`, e.g. `annotet`), add an **identity provider**: Identity
providers → add an OAuth 2.0 / OpenID Connect provider. Fields and option names vary between Keycloak versions, so
check them against yours.

| Setting | Value |
|---|---|
| **Alias** | `Jira`. It must equal `JIRA_IDP_ALIAS` (`core/defaults.py`), which is also the value used in the link URL, the broker-token URL and `kc_idp_hint` |
| Authorization URL | `https://auth.atlassian.com/authorize` |
| Token URL | `https://auth.atlassian.com/oauth/token` |
| User info URL | `https://api.atlassian.com/me` |
| Client authentication | client secret sent in the request body |
| Client ID / Secret | from §3.1 |
| Scopes | the scopes from §3.1, space-separated, including `offline_access` |
| Extra auth parameters | `audience=api.atlassian.com`, `prompt=consent` |
| **Store tokens** | **ON**: the broker-token endpoint can only return a token Keycloak stored |
| **Stored tokens readable** | **ON**: it gives users the `broker` client's `read-token` role, without which `/broker/Jira/token` answers 403 |
| Hide on login page | your choice. Magnify links accounts through the Data Sources tab; the lens link uses `kc_idp_hint` |

Users who linked before **Store tokens** was on must unlink and link again.

### 3.3 Keycloak: clients

| Client | Used by | Needs |
|---|---|---|
| Magnify frontend (`KEYCLOAK_FRONTEND_CLIENT_ID`, e.g. `magnify-frontend`) | Account linking from the Data Sources tab | `<Magnify frontend URL>/jira-callback` in **Valid redirect URIs**. Users need the `account` client's `manage-account` and `manage-account-links` roles (default roles in most realms) |
| Lens sign-in (`VITE_MCP_CLIENT_ID`) | The link on the "Sign in to Jira" card | Public client, **implicit flow** enabled (the link asks for `response_type=id_token token`), `BEAM_PUBLIC_URL` in **Valid redirect URIs** |

### 3.4 Magnify backend (`env-examples/backend.env`)

| Variable | Purpose |
|---|---|
| `KEYCLOAK_URL` | Keycloak as the backend container reaches it, for the broker-token call |
| `KEYCLOAK_ISSUER_URL` | Keycloak as the browser reaches it, used to build the account-link URL |
| `KEYCLOAK_REALM`, `KEYCLOAK_FRONTEND_CLIENT_ID` | The realm and the frontend client |
| `KEYCLOAK_ADMIN_USER` / `_PASSWORD` / `_REALM` | Admin API access, used for unlinking |

Fixed defaults live in `core/defaults.py`: `JIRA_IDP_ALIAS = "Jira"`, `ATLASSIAN_API_BASE`, and
`KEYCLOAK_BROKER_TIMEOUT_S = 30`.

### 3.5 The lens (Beam install)

| Variable | Set by | Purpose |
|---|---|---|
| `VITE_KEYCLOAK_URL` | Beam (`required_env`, hidden) | Keycloak as the **lens container** reaches it: broker exchange and sign-in link |
| `VITE_KEYCLOAK_REALM` | Beam | The realm |
| `VITE_MCP_CLIENT_ID` | Beam | The lens sign-in client (§3.3) |
| `BEAM_PUBLIC_URL` | Beam | Where the sign-in link returns the user |
| `MAGNIFY_API_URL` | Beam (optional) | Fallback lookup of the site the SME picked |
| `JIRA_CLOUD_ID` | Baked into the image at export | The site the SME picked; used first |
| `ATLASSIAN_API_BASE`, `JIRA_IDP_ALIAS` | Optional override | Defaults are baked in from `services/a2a/config.py` |

Beam must forward the chatting user's Keycloak token on every chat call, as `Authorization: Bearer <token>`.
Without it, every Jira request pauses with the "Sign in to Jira" card.

Generator settings for the Jira server, in `services/a2a/config.py`:

| Setting | Default | Meaning |
|---|---|---|
| `JIRA_MCP_MOUNT_PATH` | `/mcp/jira` | Where the agent mounts the server in its own app |
| `JIRA_SERVER_NAME` | `jira-mcp` | MCP server name |
| `JIRA_REST_PATH` | `/rest/api/3` | Jira REST API version |
| `JIRA_TOKEN_CACHE_TTL_S` | 240 | Reuse of an exchanged token and a resolved cloud id |
| `JIRA_HTTP_TIMEOUT_S` / `JIRA_HTTP_POOL_SIZE` / `JIRA_HTTP_KEEPALIVE_S` | 60 / 200 / 30 | Outgoing HTTP |
| `JIRA_SEARCH_MAX_RESULTS` / `JIRA_PAGE_MAX_RESULTS` / `JIRA_USER_SEARCH_MAX_RESULTS` | 5000 / 100 / 50 | Per-request result caps |
| `MAX_USER_AGENTS` | 32 | Live per-user sessions per Jira agent |

### 3.6 Check it works

1. **Magnify:** Data Sources → add Jira → Connect. The popup closes by itself and the site list appears. Pick a site
   and save.
2. **Export or publish** the lens. Check the zip has `src/a2a_mcp/agents/jira_agent.py`,
   `src/a2a_mcp/mcp/jira_server.py` and `ENV JIRA_CLOUD_ID` in the `Dockerfile`.
3. **In Beam**, ask "list my Jira projects":
   - signed in and linked: an answer from the Jira agent;
   - no token forwarded: a "Sign in to Jira" card.
4. **Lens logs:** `logs/jira.log` shows the SSE session and the tool calls.

### 3.7 Troubleshooting

| Symptom | Likely cause |
|---|---|
| Link popup shows a Keycloak error | Callback URL in the Atlassian app ≠ `…/broker/Jira/endpoint`, or the alias is not `Jira` |
| `Token missing session_state` | The frontend sent no `session_state` and the token has none: sign in again |
| `/jira/resources` → 400 "Jira account not linked or token expired" | Not linked; **Store tokens** off; the `read-token` role missing; or the stored token expired with no `offline_access` |
| Every Jira request shows the "Sign in to Jira" card | Beam is not forwarding `Authorization`, or the broker exchange fails (see `logs/gateway.log`) |
| "this lens is not configured for Jira sign-in" | `VITE_KEYCLOAK_URL`, `VITE_KEYCLOAK_REALM`, `BEAM_PUBLIC_URL` or `VITE_MCP_CLIENT_ID` is missing in the lens |
| Broker call 401 "invalid token" from the lens | Keycloak checks the issuer: the token's `iss` host must be one Keycloak accepts. The server already sends it as `Host`, so make sure `VITE_KEYCLOAK_URL` points at the same Keycloak |
| Answers come from the wrong Jira site | `JIRA_CLOUD_ID` is empty in the image: re-pick the site in Magnify and re-export |
| `API Error 403` on a tool | The user lacks that Jira permission, or the scope is missing from §3.1 |

---

## 4. Build your own MCP integration

### 4.1 Which kind?

- **The SME can paste a command, args and env:** no code at all. Add a **Custom MCP** source in Data Sources. Its
  identity is the SME's own name.
- **A reusable source type with a stored credential:** STDIO (§4.2).
- **Each user must act as themselves:** SSE (§4.3).

### 4.2 STDIO type with a stored credential

The full checklist is in [mcp.md §3](mcp.md#3-add-a-new-mcp-source-type-step-by-step). In short, for type `Acme`:

1. **Fields:** in `services/data_sources/source_types.py`, add `"Acme": [FieldMeta(...), FieldMeta("api_key", …, secret=True)]`.
2. **Type:** add `"acme"` to `_MCP_DROPDOWN_TYPES` in `services/a2a/mcp/sources.py`.
3. **Launch:** in `services/a2a/mcp/servers.server_spec()`, add a branch returning `{"command", "args", "env"}`, with
   secrets passed through `unwrap(...)`. The connection test and the export both use it.
4. **Test connection:** in `services/data_sources/data_source_validators.py`, add
   `"Acme": partial(_validate_mcp, source_type="Acme")` to `_HANDLERS`.
5. **Frontend:** add the type to the Data Sources lists (`frontend/src/lib/constants.js`, `DataSourcesTab.jsx`).
6. **Image:** `npx -y` / `uvx` fetch the server at first launch. To pre-install it, the frozen Dockerfile template
   needs its owner to add it.

### 4.3 SSE type with per-user sign-in

This is what Jira does, and every part of it is generic. For a provider **Foo** whose users sign in through a
Keycloak identity provider with alias `Foo`:

1. **External app and Keycloak.** Repeat §3.1–3.3 for Foo: an OAuth app at the provider, a Keycloak identity provider
   with alias `Foo`, **Store tokens** and **Stored tokens readable** on, and the callback URL
   `…/broker/Foo/endpoint`.

2. **Defaults.**
   - In `core/defaults.py`: `FOO_IDP_ALIAS = "Foo"` and the provider's API base URL.
   - In `services/a2a/config.py`: `FOO_MCP_MOUNT_PATH = "/mcp/foo"` plus any caps and timeouts.

3. **Server**, `RS/src/a2a_mcp/mcp/foo_server.py`. Copy the structure of `jira_server.py`, which is already split
   into reusable parts:

   ```python
   API_BASE = os.environ.get("FOO_API_BASE", "__API_BASE__").rstrip("/")
   FOO_IDP_ALIAS = os.environ.get("FOO_IDP_ALIAS", "__FOO_IDP_ALIAS__")
   mcp = _MCPServer("__SERVER_NAME__")            # same mcp 1.x / 2.x import shim as jira_server.py

   class MCPAuthMiddleware: ...                     # copy: token from Bearer or ?token=, into a contextvar
   def sign_in_message() -> str: ...                # copy; kc_idp_hint=FOO_IDP_ALIAS, provider name in the text
   async def get_foo_token() -> str: ...            # copy get_jira_token(); broker URL uses FOO_IDP_ALIAS
   async def _request(method, path, *, params=None, payload=None, read_body=True): ...   # base URL for Foo
   async def _tool(name, call, shape=None): ...     # copy unchanged: errors -> {"error": ...}

   @mcp.tool()
   async def foo_list_things(limit: int = 50) -> dict:
       """One line the model reads as the tool's description."""
       return await _tool("foo_list_things", _request("GET", "/things", params={"limit": limit}))

   router = mcp.sse_app()                           # REQUIRED: what the agent mounts
   router.add_middleware(MCPAuthMiddleware)
   ```

   The two names the agent relies on are **`router`** and **`sign_in_message()`**. Values Magnify supplies are
   `__TOKENS__`, which `render()` fills and checks.

4. **Server renderer**, `services/a2a/mcp/foo_server.py`:

   ```python
   def generate_foo_mcp_module() -> str:
       return render("src/a2a_mcp/mcp/foo_server.py", {"API_BASE": ..., "FOO_IDP_ALIAS": ..., "SERVER_NAME": ...})

   def foo_tool_names() -> list[str]: ...   # copy jira_tool_names(): AST scan of the @mcp.tool() functions
   ```

5. **Prompt:** add `RS/src/a2a_mcp/prompts/foo_agent.md`, saying what the agent can do and to page through
   results.

6. **Register the SSE source.** Add one entry in `services/a2a/mcp/agents.py`. That entry is the whole runtime
   wiring:

   ```python
   SSE_MCP_SOURCES = {
       "jira": ...,
       "foo": SseMcpSource(service="Foo", server_module="foo_server", generate_server=generate_foo_mcp_module,
                           prompt="foo_agent", mount_path=config.FOO_MCP_MOUNT_PATH),
   }
   ```

   From it:
   - the export renders `foo_agent.py` from the shared `mcp_sse_agent.py` and writes `foo_server.py`;
   - `mcp_config.json` gets a descriptive record instead of a launch;
   - `__main__.py` mounts the server inside the agent's process.

7. **Source type:**
   - add `"Foo": []` to `source_types.py`;
   - add `"foo"` to `_MCP_DROPDOWN_TYPES`;
   - in `routers/analysis_data_sources.py`, set `discovered_schema` from `foo_tool_names()` on create and
     update, as is done for Jira.

8. **Linking in Magnify.**
   - `GET /api/v1/auth/link-url/Foo` already works for any alias.
   - If users must choose a site or workspace, add a `foo_sites()` beside `jira_sites()` in
     `services/identity_broker.py` (it reuses `broker_token()`) and a route like `/jira/resources`.
   - In the frontend, reuse the Jira connect, callback and picker flow.

9. **Lens environment.** If the server needs more env than the Keycloak values Jira already uses, add it to
   `export_common._spice_required_env`. That sits next to frozen code, so agree it with the owner.

10. **Verify.**
    - Render a package with a Foo source. `src/a2a_mcp/agents/foo_agent.py` and `src/a2a_mcp/mcp/foo_server.py` must
      compile, and `foo_tool_names()` must not be empty.
    - In the image, without a token you get the sign-in link; with one, `logs/foo.log` shows the SSE session and
      tool calls.

### 4.4 Rules for any MCP tool you write

- **Return a dict and never raise.** Errors become `{"error": "..."}` (`_tool()` does this) so the model can say
  what failed.
- **The signature and docstring are the schema the model sees.** Keep parameters few and typed, and write a
  one-line docstring.
- **Cap page sizes** with settings, not literals. Paginate with the API's own cursor.
- **Never log tokens.** Pass identity through contextvars or arguments, never instance state: one server serves
  every user.
