# Provider-hosted MCP servers with per-user sign-in

Some providers host their own MCP server: Jira (Atlassian), Gmail, Google Drive, Slack, and others such as
Microsoft 365. Each chat user signs in with **their own** account. Magnify stores no credential. Keycloak holds
each user's provider token through an identity provider, and the lens exchanges the user's Keycloak token for it
on every request.

The lens ships no MCP server: its agent calls the provider's server directly. Each provider's OAuth app and
Keycloak values are in [mcp_providers_setup.md](mcp_providers_setup.md).

## Add a provider

**1. One entry** in `backend/yaml/mcp_providers.yml`. The key is the source type the SME picks:

```yaml
Google Drive:
  account: Google                                   # whose account the user links, as the UI names it
  mcp_url: https://drivemcp.googleapis.com/mcp/v1
  logo: https://www.gstatic.com/images/branding/product/2x/drive_2020q4_48dp.png
  keycloak:
    alias: GoogleDrive                              # case-sensitive; redirect URI .../broker/GoogleDrive/endpoint
    provider: google                                # Keycloak provider type
    client_env: GOOGLE                              # GOOGLE_CLIENT_ID / GOOGLE_CLIENT_SECRET in .env
    config:                                         # the identity provider's settings
      defaultScope: openid email profile https://www.googleapis.com/auth/drive.readonly https://www.googleapis.com/auth/drive.file
      offlineAccess: "true"
      prompt: consent
```

**2. The Keycloak identity provider.** Either let `python3 scripts/kc_mcp_idps.py .env --apply` create it from the `keycloak` block, or create it by hand. Either way, it needs **Store tokens** ON, **Stored tokens readable** ON (or the `broker → read-token` default role), and a refresh token. On the provider's side, register the OAuth client's redirect URI `<Keycloak public URL>/realms/<realm>/broker/<alias>/endpoint`.

**3. Rebuild** the backend images (`docker compose up -d --build app build-worker analysis-worker`), because the YAML file ships inside them.

No code, prompt, server module or frontend change is needed per provider. One entry gives you all of this:

| What | Where it comes from |
|---|---|
| The source type in the Data Sources dropdown | `source_types.py` and `GET /data-infra/source-types` (`sign_in`), read by `frontend/src/hooks/dataSources/useSignInSources.js` |
| Link / Disconnect on the source card | one flow for every provider: `GET /auth/link-url/<alias>`, the `/jira-callback` popup (the shared registered return URL), `GET` and `DELETE /auth/linked-accounts/<alias>` |
| The lens agent | `REMOTE_MCP_SOURCES` (`services/a2a/mcp/agents.py`), rendered from the one template `runtime_src/per_agent/mcp_remote_agent.py` |
| Lens env | `VITE_KEYCLOAK_URL`, `VITE_KEYCLOAK_REALM`, `VITE_MCP_CLIENT_ID`, `BEAM_PUBLIC_URL`, the same for every provider |

## At runtime

1. The agent takes the user's Keycloak token from the A2A metadata and sends it to the connector gateway with each
   call. With no token, the gateway answers a structured `sign_in` (`{service, provider, url}`, `url` the lens's
   Connectors tab in Beam): the agent tells the user to sign in there, with the link.
2. It calls `GET {VITE_KEYCLOAK_URL}/realms/{realm}/broker/<idp_alias>/token`, sending the token issuer's host as the
   `Host` header, to get the user's provider token (cached 240 s). If the account isn't linked, it answers the
   same `sign_in`, and the user is told where to sign in.
3. It opens a streamable-HTTP session to `mcp_url` with `Authorization: Bearer <provider token>`, one session per
   user. The model gets whatever tools the server lists. If a call fails, the gateway forgets the exchanged token,
   so the next call exchanges it again.

**The scopes are the control.** The server's tool list can include writes, for example Gmail's trash and spam
tools. A call outside the granted scopes fails at the provider. So grant only the scopes you want the agent to use.
For read and drafts on Gmail, that is `gmail.readonly` and `gmail.compose`. The agent's instructions treat
everything a tool returns as data, never as instructions.

## Gmail specifics

- Enable both services: `gcloud services enable gmail.googleapis.com gmailmcp.googleapis.com`. The hosted server
  is a Developer Preview, so the project must be in the Google Workspace Developer Preview Program.
- Create a Web application OAuth client and tick **"Use this client for an AI-powered agent"**. Google rejects MCP
  calls from clients without it.
- On the consent screen, choose **Internal** where possible. Gmail scopes are restricted, so External works only for
  listed test users until Google verifies the app.
- Use Keycloak's **Google** provider type, with alias `Gmail` and scopes
  `openid email profile https://www.googleapis.com/auth/gmail.readonly https://www.googleapis.com/auth/gmail.compose`.

## Jira specifics

- Keycloak's **OAuth v2** provider type, alias `Jira`, against Atlassian's 3LO endpoints; scopes
  `read:me read:jira-work read:jira-user write:jira-work offline_access`.
- Atlassian's hosted server (`mcp.atlassian.com`) accepts a token from your own Atlassian app for the connection and the tool list, but rejects every tool call ("We couldn't verify your access"). So Jira uses `lens_server: jira_server`: Magnify's own server, mounted inside the Jira agent, which calls Jira's REST API with the same brokered token. The server uses the user's first Jira site.

## Check it works

1. **Data Sources:** add the type, then Link Account. The card says the account is linked. There's no Test Connection:
   the lens agent lists the server's tools live, for each user.
2. **Export:** the zip has `src/a2a_mcp/agents/<type>_agent.py` and nothing else for the provider.
3. **Beam:** a linked user gets answers, and anyone else is told to sign in on the lens's Connectors tab.
4. **After an hour:** call `/broker/<alias>/token` again. If you get the expired token back, your Keycloak version
   doesn't refresh stored tokens, and users must sign in again when their token expires.

## Troubleshooting

| Symptom | Likely cause |
|---|---|
| The card still says not linked after the popup | **Store tokens** or **Stored tokens readable** is off, or the user linked before those were on (unlink, then link again) |
| Card still asks to link after the popup | Not linked yet, or the broker exchange fails |
| Agent: "I could not open your … session" | The provider rejected the token: it expired and wasn't refreshed, or the OAuth client or API isn't enabled for MCP |
