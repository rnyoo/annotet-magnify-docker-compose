# MCP provider setup

How to configure every connector in `backend/yaml/mcp_providers.yml`: the provider's app, the Keycloak identity provider, and the values Magnify needs. For how these sources work in the code, see [hosted_mcp_sso.md](hosted_mcp_sso.md) and [mcp.md](mcp.md).

There are two kinds of connector:

- **Sign-in connectors** have a `keycloak:` block. Each user clicks **Link Account** once; Keycloak stores that user's provider token and Magnify brokers it on every request. You set up an OAuth app at the provider and an identity provider in Keycloak.
- **Credential connectors** have a `credentials:` block. Whoever adds the source enters the credentials once in **Data Sources**; the lens starts the server over stdio with them. Nothing is configured in Keycloak.

| Source type | Kind | Keycloak alias | `.env` prefix | MCP server |
|---|---|---|---|---|
| [Gmail, Google Drive, Docs, Sheets, Slides, Calendar, Chat, People, Classroom](#google-workspace) | sign-in | `Gmail`, `GoogleDrive`, … | `GOOGLE` | Google hosted (`*.googleapis.com/mcp/v1`) |
| [Jira](#atlassian-jira-and-confluence) | sign-in | `Jira` | `JIRA` | Magnify's `jira_server`, inside the lens |
| [Confluence](#atlassian-jira-and-confluence) | sign-in | `Jira` (shared) | `JIRA` | Magnify's `confluence_server`, inside the lens |
| [Slack](#slack) | sign-in | `Slack` | `SLACK` | `https://mcp.slack.com/mcp` |
| [GitHub](#github) | sign-in | `github` | `GITHUB` | `https://api.githubcopilot.com/mcp/` |
| [Asana](#asana) | sign-in | `Asana` | `ASANA` | `https://mcp.asana.com/v2/mcp` |
| [HubSpot](#hubspot) | sign-in | `HubSpot` | `HUBSPOT` | `https://mcp.hubspot.com/` |
| [ServiceNow](#servicenow) | credentials | – | – | `uvx mcp-server-servicenow` |
| [Salesforce](#salesforce) | credentials | – | – | `npx @salesforce/mcp` |
| [Microsoft 365](#microsoft-365) | sign-in | `SharePoint` | `SHAREPOINT` | Magnify's `microsoft365_server`, inside the lens |
| [Custom MCP](#custom-mcp) | credentials | – | – | any stdio command |

---

## Common setup for sign-in connectors

Every sign-in connector follows the same pattern. The provider sections below give only what differs.

1. **Redirect URI.** Register this at the provider. The alias is case-sensitive and must match `keycloak.alias`:
   ```
   <Keycloak public URL>/realms/<realm>/broker/<alias>/endpoint
   ```
   Locally that is `http://localhost:8083/realms/annotet/broker/<alias>/endpoint`.
2. **Credentials.** Put the provider app's client ID and secret in `magnify/.env` (and `beam/.env` for a Beam install) as `<PREFIX>_CLIENT_ID` / `<PREFIX>_CLIENT_SECRET`, using the prefix in `keycloak.client_env`. Keycloak never shows a stored secret again, so `.env` is where you keep it.
3. **Keycloak identity provider.** Use the `keycloak.provider` type, with every key under `keycloak.config` as the identity provider's settings. Always set these:

   | Field | Value |
   |---|---|
   | **Store tokens** | **On** |
   | Stored tokens readable | On, or the `broker → read-token` default role (realm `annotet` has it) |
   | Account linking only | Off (the lens's "Sign in to …" link signs in through the provider) |
   | Hide on login page | On |
   | Sync mode | Import |

4. **Fresh Beam installs** get every identity provider from the realm import. `beam/resources/realm-example.json` lists them all with `${<PREFIX>_CLIENT_ID}` placeholders, and `beam/docker-compose.yaml` passes each `<PREFIX>_CLIENT_ID` / `_CLIENT_SECRET` from `beam/.env` to Keycloak. Keycloak imports a realm only if it doesn't exist yet. On an existing Keycloak, add or change the provider by hand.
5. **Magnify front end.** `magnify-frontend` must allow `<Magnify frontend URL>/jira-callback` as a redirect URI. Every provider's link popup returns there; it's already allowed locally.
6. **Rebuild** after changing `mcp_providers.yml`: `docker compose up -d --build app build-worker analysis-worker`.
7. **Check.** Go to **Data Sources → Add → Connectors →** the source **→ Link Account**. The popup closes and the card says *linked*: Keycloak handed back the user's token, which is the same check the lens makes on each chat turn.

### Common troubleshooting

| Symptom | Fix |
|---|---|
| The provider says the redirect URI doesn't match | The URI registered at the provider must exactly match `…/broker/<alias>/endpoint` |
| `invalid_scope` on the consent screen | Keycloak asks for a scope the provider app doesn't have. Add it to the app, or remove it from `defaultScope` |
| Keycloak error after you approve | Wrong client secret, or the user-info step failed: check User Info URL and the ID claim |
| Card still asks to link | **Store tokens** is off, or the alias doesn't match `keycloak.alias` exactly. Unlink, then link again |
| Asked to link again every hour | No refresh token: the provider's offline scope or setting is missing (Google `offlineAccess`, Atlassian `offline_access`) |
| A tool call fails with a scope or 403 error | The token lacks that scope, or the user lacks that permission at the provider. Add the scope, then **Disconnect → Link Account** |

---

## Google Workspace

Each Google product is its own Magnify source with its **own Keycloak identity provider**, so a user links only the products a lens uses and grants only their scopes. All of them share **one Google OAuth client** (`GOOGLE_CLIENT_ID` / `GOOGLE_CLIENT_SECRET`). Google hosts the MCP servers as a **Developer Preview**: the project (`227557644941`) must be enrolled before any tool call works. Scopes below are under `https://www.googleapis.com/auth/`.

| Source type | Keycloak alias | MCP server | Enable | Scopes |
|---|---|---|---|---|
| Gmail | `Gmail` | `https://gmailmcp.googleapis.com/mcp/v1` | `gmail.googleapis.com`, `gmailmcp.googleapis.com` | `gmail.readonly` `gmail.compose` |
| Google Drive | `GoogleDrive` | `https://drivemcp.googleapis.com/mcp/v1` | `drive.googleapis.com`, `drivemcp.googleapis.com` | `drive.readonly` `drive.file` |
| Google Docs | `GoogleDocs` | `https://docsmcp.googleapis.com/mcp/v1` | `docs.googleapis.com`, `docsmcp.googleapis.com` | `drive.readonly` `drive.file` `documents.readonly` `documents` |
| Google Sheets | `GoogleSheets` | `https://sheetsmcp.googleapis.com/mcp/v1` | `sheets.googleapis.com`, `sheetsmcp.googleapis.com` | `drive.readonly` `drive.file` `spreadsheets.readonly` `spreadsheets` |
| Google Slides | `GoogleSlides` | `https://slidesmcp.googleapis.com/mcp/v1` | `slides.googleapis.com`, `slidesmcp.googleapis.com` | `drive.readonly` `drive.file` `presentations.readonly` `presentations` |
| Google Calendar | `GoogleCalendar` | `https://calendarmcp.googleapis.com/mcp/v1` | `calendar-json.googleapis.com`, `calendarmcp.googleapis.com` | `calendar.calendarlist.readonly` `calendar.events.freebusy` `calendar.events.readonly` |
| Google Chat | `GoogleChat` | `https://chatmcp.googleapis.com/mcp/v1` | `chat.googleapis.com`, `chatmcp.googleapis.com` | `chat.spaces.readonly` `chat.memberships.readonly` `chat.messages.readonly` `chat.messages.create` `chat.users.readstate` |
| Google People | `GooglePeople` | `https://people.googleapis.com/mcp/v1` | `people.googleapis.com` | `directory.readonly` `userinfo.profile` `contacts.readonly` |
| Google Classroom | `GoogleClassroom` | `https://classroommcp.googleapis.com/mcp/v1` | `classroom.googleapis.com`, `classroommcp.googleapis.com` | `classroom.announcements` `classroom.courses.readonly` `classroom.coursework.students` `classroom.courseworkmaterials` `classroom.rosters.readonly` `classroom.student-submissions.students.readonly` `classroom.topics.readonly` |

Google Drive also gets the gateway's `google_drive_upload_document` and `google_drive_ingest_document` ([mcp.md §2.7](mcp.md)). The upload calls Drive's REST API (`drive.googleapis.com`) directly with the user's token and the `drive.file` scope, so it needs no extra scope.

### Progress

- [x] Project created; Developer Preview form submitted (waiting for approval)
- [x] Gmail and Drive: APIs, scopes, redirect URIs, Keycloak providers
- [ ] Other products: enable APIs (§2), add scopes (§3), add redirect URIs (§4), Chat app (§5)
- [ ] Keycloak providers for the other products (Part 2)
- [ ] Link Account for each source a lens uses (Part 3)

### Part 1: Google Cloud console

#### 1. Project and Developer Preview
Use the project that owns your OAuth client (number `227557644941`). Enrol it with the [Developer Preview form](https://docs.google.com/forms/d/e/1FAIpQLSd7BiMXXHDlUDkF7G0TSY5zfJbQwFNH3m6K_ZYFi3vCHLFbng/viewform?resourcekey=0-1uHeVg8junj3PPTLNcn7WQ). Approval usually takes a couple of days. Until then, tool calls fail with "project needs to be enrolled" or "The caller does not have permission".

#### 2. Enable the APIs and MCP services
In **APIs & Services → Library**, enable every service in the *Enable* column. With gcloud:
```bash
gcloud services enable calendar-json.googleapis.com calendarmcp.googleapis.com chat.googleapis.com chatmcp.googleapis.com classroom.googleapis.com classroommcp.googleapis.com docs.googleapis.com docsmcp.googleapis.com drive.googleapis.com drivemcp.googleapis.com gmail.googleapis.com gmailmcp.googleapis.com people.googleapis.com sheets.googleapis.com sheetsmcp.googleapis.com slides.googleapis.com slidesmcp.googleapis.com --project=PROJECT_ID
```

#### 3. Consent screen
In **Google Auth Platform**:
- **Branding:** app name and support email. **Authorized domains:** nothing for localhost. For a deployed Keycloak, add its top-level domain (for example `beamx.co`). Keep domains other apps rely on, such as `n8n.cloud`.
- **Audience:** **Internal** (all users are in your Workspace), so Google doesn't need to verify the app.
- **Data Access → Add or remove scopes → Manually add scopes:** paste this one line, click **Add to table**, then **Update** and **Save**:

```
https://www.googleapis.com/auth/gmail.readonly,https://www.googleapis.com/auth/gmail.compose,https://www.googleapis.com/auth/drive.readonly,https://www.googleapis.com/auth/drive.file,https://www.googleapis.com/auth/documents.readonly,https://www.googleapis.com/auth/documents,https://www.googleapis.com/auth/spreadsheets.readonly,https://www.googleapis.com/auth/spreadsheets,https://www.googleapis.com/auth/presentations.readonly,https://www.googleapis.com/auth/presentations,https://www.googleapis.com/auth/calendar.calendarlist.readonly,https://www.googleapis.com/auth/calendar.events.freebusy,https://www.googleapis.com/auth/calendar.events.readonly,https://www.googleapis.com/auth/chat.spaces.readonly,https://www.googleapis.com/auth/chat.memberships.readonly,https://www.googleapis.com/auth/chat.messages.readonly,https://www.googleapis.com/auth/chat.messages.create,https://www.googleapis.com/auth/chat.users.readstate,https://www.googleapis.com/auth/directory.readonly,https://www.googleapis.com/auth/userinfo.profile,https://www.googleapis.com/auth/contacts.readonly,https://www.googleapis.com/auth/classroom.announcements,https://www.googleapis.com/auth/classroom.courses.readonly,https://www.googleapis.com/auth/classroom.coursework.students,https://www.googleapis.com/auth/classroom.courseworkmaterials,https://www.googleapis.com/auth/classroom.rosters.readonly,https://www.googleapis.com/auth/classroom.student-submissions.students.readonly,https://www.googleapis.com/auth/classroom.topics.readonly
```

#### 4. OAuth client
In **Google Auth Platform → Clients**, open your Web application client (**Use this client for an AI-powered agent** must be ticked) and add all of these **Authorized redirect URIs**:
```
http://localhost:8083/realms/annotet/broker/Gmail/endpoint
http://localhost:8083/realms/annotet/broker/GoogleDrive/endpoint
http://localhost:8083/realms/annotet/broker/GoogleDocs/endpoint
http://localhost:8083/realms/annotet/broker/GoogleSheets/endpoint
http://localhost:8083/realms/annotet/broker/GoogleSlides/endpoint
http://localhost:8083/realms/annotet/broker/GoogleCalendar/endpoint
http://localhost:8083/realms/annotet/broker/GoogleChat/endpoint
http://localhost:8083/realms/annotet/broker/GooglePeople/endpoint
http://localhost:8083/realms/annotet/broker/GoogleClassroom/endpoint
```
Copy the client ID and secret into `.env` as `GOOGLE_CLIENT_ID` / `GOOGLE_CLIENT_SECRET`.

Google's own guides are written for Antigravity and the Gemini CLI. **Don't** add `https://antigravity.google/oauth-callback`, and **skip** the `mcp_config.json` steps: Magnify signs users in through Keycloak and keeps the server URLs in `backend/yaml/mcp_providers.yml`.

#### 5. Google Chat only
In **Google Chat API → Configuration**: app name `Chat MCP`, description `Chat MCP server`, **Enable interactive features** off, **Logs → Log errors to Logging** on.

Google Classroom needs a test class with at least one test student.

### Part 2: Keycloak identity providers

For each alias in the table, go to **Identity providers → Add provider → Google** (the Google type, not OAuth v2):

| Field | Value |
|---|---|
| Alias | the table's alias (case-sensitive, can't be changed later). The Redirect URI it shows must match one in §4 |
| Display name | the source type |
| Client ID / Client Secret | `GOOGLE_CLIENT_ID` / `GOOGLE_CLIENT_SECRET` |
| Hosted domain | `beamx.co` |
| **Request refresh token** | **On** |
| Prompt | `consent` |
| **Scopes** (Advanced) | `openid email profile` plus that row's scopes, each with the `https://www.googleapis.com/auth/` prefix |
| Trust Email | On |

Plus the common settings ([Common setup](#common-setup-for-sign-in-connectors) §3).

### Part 3: Check it works

1. **Data Sources → Add → Connectors →** a Google source **→ Link Account**; the card says *linked*.
2. Export the lens and ask a question per source in Beam. Failed tool calls are logged with Google's reply in the lens's `logs/<source>.log`.
3. After an hour, reload Data Sources. *Linked* still means Keycloak refreshes the token; if it asks to link again, Request refresh token is off.

### Troubleshooting

| Symptom | Fix |
|---|---|
| `access_denied` / app not verified | Audience is External: switch to Internal, or add the user under Test users |
| "project needs to be enrolled" or "The caller does not have permission" | Developer Preview not approved yet (§1). Check the token's scopes with `https://oauth2.googleapis.com/tokeninfo?access_token=…` to rule out scopes |
| Insufficient scopes | The scope isn't on the provider, or the user unticked it in Google's consent: Disconnect, then Link Account again |
| Asked to sign in every hour | No refresh token: turn on Request refresh token, revoke the app at https://myaccount.google.com/permissions, link again |

---

## Atlassian: Jira and Confluence

| | Value |
|---|---|
| MCP servers | Magnify's own, shipped in the lens: `lens_server: jira_server` (17 tools: search with JQL, read and create issues, comments, transitions, users) and `lens_server: confluence_server` (8 tools: CQL search, spaces, pages, child pages, comments, create page, add comment) |
| APIs called | `https://api.atlassian.com/ex/jira/<site>/rest/api/3` and the Confluence REST API on the same site |
| Atlassian OAuth | authorize at `https://auth.atlassian.com/authorize`, get the token from `https://auth.atlassian.com/oauth/token` |
| Keycloak | **one** identity provider, alias `Jira`, used by both sources. The Confluence entry has only `alias: Jira` |

Atlassian's hosted server (`mcp.atlassian.com`) accepts a token from your own Atlassian app for the connection and the tool list, but rejects every tool call ("We couldn't verify your access"). So both sources run Magnify's own servers, mounted inside the lens, which call Atlassian's REST APIs with the same brokered token. They use the user's first Atlassian site.

### Progress

- [ ] Part 1 §1 OAuth 2.0 (3LO) app
- [ ] Part 1 §2 Permissions (Jira and Confluence)
- [ ] Part 1 §3 Callback URL
- [ ] Part 1 §4 Distribution, with the credentials saved in `.env`
- [x] Part 2 Keycloak identity provider `Jira`
- [ ] Part 3 Link Account

### Part 1: Atlassian developer console (https://developer.atlassian.com/console/myapps/)

#### 1. Create the app
Choose **Create → OAuth 2.0 integration** and give it a name.

#### 2. Permissions
Go to **Permissions** and add:

| API | Scopes |
|---|---|
| Jira API | `read:jira-work` `read:jira-user` `write:jira-work` |
| Confluence API | `search:confluence` `read:space:confluence` `read:page:confluence` `read:comment:confluence` `write:page:confluence` `write:comment:confluence` |
| User identity API | `read:me` (Keycloak reads the user's profile) |

`offline_access` isn't a console permission: Keycloak requests it, and Atlassian then issues a refresh token.

#### 3. Callback URL
Go to **Authorization → OAuth 2.0 (3LO) → Configure** and enter `http://localhost:8083/realms/annotet/broker/Jira/endpoint`. The alias in the path must be `Jira`.

#### 4. Distribution and credentials
- **Distribution:** share the app with the Atlassian organisations whose users will sign in.
- **Settings:** copy the **Client ID** and **Secret** into `.env` as `JIRA_CLIENT_ID` / `JIRA_CLIENT_SECRET`.

### Part 2: Keycloak identity provider

Keycloak has no built-in Atlassian provider, so use **Identity providers → Add provider → OAuth v2**:

| Field | Value |
|---|---|
| Alias | `Jira` |
| Display name | `Jira` |
| Use discovery endpoint | Off |
| Authorization URL | `https://auth.atlassian.com/authorize?audience=api.atlassian.com&prompt=select_account` |
| Token URL | `https://auth.atlassian.com/oauth/token` |
| User Info URL | `https://api.atlassian.com/me` |
| Client authentication | Client secret sent in the request body (`client_secret_post`) |
| Client ID / Client Secret | `JIRA_CLIENT_ID` / `JIRA_CLIENT_SECRET` |
| Scopes | `read:me read:jira-work read:jira-user write:jira-work offline_access search:confluence read:space:confluence read:page:confluence read:comment:confluence write:page:confluence write:comment:confluence` |
| PKCE | Off |
| Prompt | `consent` |
| ID Claim / Username Claim / Email Claim / Name Claim | `account_id` / `email` / `email` / `name` |

Plus the common settings ([Common setup](#common-setup-for-sign-in-connectors) §3).

### Part 3: Check it works

1. **Data Sources → Add → Connectors → Jira → Link Account**. Sign in with Atlassian and approve; the card says *linked*. A Confluence source is then linked too, because it shares the provider. There's no Test Connection: the lens agent lists the server's tools live, for each user.
2. Export the lens: the zip has the Jira agent, with the server mounted inside it.
3. In Beam, ask "list my Jira projects" or "search Confluence for onboarding". A linked user gets an answer; anyone else gets a "Sign in to Jira" card.

### Troubleshooting

| Symptom | Fix |
|---|---|
| Keycloak error after you approve | Also check that `read:me` is granted and the ID claim is `account_id` |
| Confluence tools fail but Jira works | The Confluence scopes are missing from the app (§2) or from Keycloak's Scopes. Add them, then Disconnect → Link Account |
| Users must link again every hour | `offline_access` is missing from the Keycloak scopes |

---

## Slack

| | Value |
|---|---|
| Slack MCP server | `https://mcp.slack.com/mcp` (streamable HTTP; needs a user token on **every** request, including `initialize`) |
| Slack OAuth | authorize at `https://slack.com/oauth/v2_user/authorize`, get the token from `https://slack.com/api/oauth.v2.user.access` |
| Slack app | `assistant`: App ID `A0BEYR2KFP1`, Client ID `38814719075.11508852661783` |

Slack doesn't support dynamic client registration, so you need your own Slack app. Only internal apps and Slack Marketplace apps may use the MCP server.

### Progress

- [x] Part 1 Slack app: created, MCP on, redirect URL, user token scopes, installed
- [x] Part 2 Keycloak identity provider `Slack`
- [x] Part 3 Link Account

### Part 1: Slack app (https://api.slack.com/apps → `assistant`)

1. **Create the app:** **Create New App → From scratch**, pick your workspace. Keep it an internal app.
2. **Turn on MCP:** **Features → Agents →** switch on **Model Context Protocol**. Without it, Slack answers "App is not enabled for Slack MCP server access". Leave **MCP Servers** alone: that page registers *your own* MCP server for Slackbot.
3. **Redirect URL:** **OAuth & Permissions → Redirect URLs → Add New Redirect URL**: `http://localhost:8083/realms/annotet/broker/Slack/endpoint`, then **Save URLs**. If Slack refuses an `http://` URL, put Keycloak behind HTTPS (for example a tunnel to `localhost:8083`) and use that address here and in Keycloak.
4. **User Token Scopes** (not Bot Token Scopes: the MCP server uses user tokens), under **OAuth & Permissions → Scopes**:

   | Tool | Scopes |
   |---|---|
   | Search messages and channels | `search:read.public` `search:read.private` `search:read.mpim` `search:read.im` |
   | Read channels and threads | `channels:history` `groups:history` `mpim:history` `im:history` |
   | Search and read users | `search:read.users` `users:read` `users:read.email` |
   | List channels and members | `channels:read` `groups:read` `im:read` `mpim:read` |
   | Files, canvases, lists, emoji, reactions (read) | `search:read.files` `files:read` `canvases:read` `lists:read` `emoji:read` `reactions:read` |
   | Writes, only if the agent should write | `chat:write` `canvases:write` `files:write` `lists:write` `channels:write` `groups:write` `im:write` `mpim:write` `reactions:write` |

   At minimum, add `search:read.public channels:history channels:read users:read`.
5. **Install:** **Settings → Install App → Install to Workspace** (or **Reinstall**), then **Allow**. Reinstall after every scope change; an admin may have to approve it.
6. **Credentials:** **Settings → Basic Information → App Credentials**: copy the **Client ID** and **Client Secret** into `.env` as `SLACK_CLIENT_ID` / `SLACK_CLIENT_SECRET`.

### Part 2: Keycloak identity provider

Keycloak has no built-in Slack provider, so use **Identity providers → Add provider → OAuth v2**:

| Field | Value |
|---|---|
| Alias | `Slack` |
| Display name | `Slack` |
| Use discovery endpoint | **Off**: Slack's discovery document has no user-info URL |
| Authorization URL | `https://slack.com/oauth/v2_user/authorize` |
| Token URL | `https://slack.com/api/oauth.v2.user.access` (returns the user token, `xoxp-…`, at the top level, which Keycloak needs) |
| User Info URL | `https://slack.com/api/auth.test` (returns `user_id`, `user`, `team_id`; no email) |
| Client authentication | Client secret sent in the request body |
| Client ID / Client Secret | `SLACK_CLIENT_ID` / `SLACK_CLIENT_SECRET` |
| Scopes | the scopes from Part 1 §4, separated by spaces (the yml's `defaultScope` has all 30) |
| PKCE | Off |
| ID Claim / Username Claim / Name Claim | `user_id` / `user` / `user` |
| Email Claim | `email`. The form requires a value; it stays empty because `auth.test` returns no email. Linking still works, because the user is already signed in to Keycloak |
| Trust Email | Off |

Plus the common settings ([Common setup](#common-setup-for-sign-in-connectors) §3).

### Part 3: Check it works

1. **Data Sources → Add → Connectors → Slack → Link Account**; approve in Slack, and the card says *linked*.
2. Slack lists only the tools the token's scopes allow. After adding scopes, reinstall the app and **Disconnect → Link Account**.
3. Without Magnify, `sri_unused/mcp_examples/oauth_mcp.py` signs in and lists the tools: `oauth_token("https://mcp.slack.com/mcp", CLIENT_ID, CLIENT_SECRET, scopes=...)`, then `list_tools(...)`. Its redirect URL is `http://localhost:8765/callback`, so add that in Part 1 §3 too.

### Troubleshooting

| Symptom | Fix |
|---|---|
| "App is not enabled for Slack MCP server access" | Part 1 §2 |
| `invalid_scope` | Request only scopes added in Part 1 §4, then reinstall |
| `missing_token` from the MCP server | The request had no Slack user token |

Sources: [Slack: MCP server](https://docs.slack.dev/ai/mcp-server/) · [LiteLLM: Slack MCP](https://docs.litellm.ai/docs/mcp_servers/slack)

---

## GitHub

| | Value |
|---|---|
| MCP server | `https://api.githubcopilot.com/mcp/` (GitHub's hosted server; takes the user's OAuth token as a bearer token) |
| Keycloak | built-in **GitHub** provider, alias `github` (lower case) |
| `.env` | `GITHUB_CLIENT_ID` / `GITHUB_CLIENT_SECRET` |

### Part 1: GitHub OAuth App

1. **GitHub → Settings → Developer settings → OAuth Apps → New OAuth App** (create it under the organisation's settings if the org should own it).
2. **Homepage URL:** the Magnify front end. **Authorization callback URL:** `http://localhost:8083/realms/annotet/broker/github/endpoint`.
3. **Generate a new client secret**, and copy the client ID and secret into `.env`.
4. If the organisation restricts OAuth app access, an org owner must approve the app (**Organization → Settings → Third-party access → OAuth app policy**). Until then, the token sees only public data of that org.

### Part 2: Keycloak identity provider

**Identity providers → Add provider → GitHub**:

| Field | Value |
|---|---|
| Alias | `github` |
| Client ID / Client Secret | `GITHUB_CLIENT_ID` / `GITHUB_CLIENT_SECRET` |
| Scopes (Advanced) | `repo read:org read:user user:email read:packages write:packages read:project project gist notifications` |
| Trust Email | On |

Plus the common settings ([Common setup](#common-setup-for-sign-in-connectors) §3).

Keycloak's GitHub provider stores the token response form-encoded (`access_token=…&scope=…`), not as JSON. Magnify's broker reads both forms. GitHub OAuth App tokens don't expire, so there's no refresh token; a user links again only after revoking the app.

### Troubleshooting

| Symptom | Fix |
|---|---|
| Tools see no private repos of an org | The org hasn't approved the OAuth app (Part 1 §4), or `repo` is missing from the scopes |
| A tool call fails with 403 | The scope for it isn't in Keycloak's Scopes. Add it, then Disconnect → Link Account (GitHub only grants scopes asked for at sign-in) |

---

## Asana

| | Value |
|---|---|
| MCP server | `https://mcp.asana.com/v2/mcp` |
| Keycloak | **OpenID Connect v1.0** provider, alias `Asana` |
| `.env` | `ASANA_CLIENT_ID` / `ASANA_CLIENT_SECRET` |

### Part 1: Asana app

1. In the **Asana developer console** (https://app.asana.com/0/my-apps), create an app registered for the **MCP server**. Its tokens only work on `mcp.asana.com`, not on Asana's REST API, which is why Keycloak takes the user from the ID token (below).
2. **OAuth → Redirect URLs:** `http://localhost:8083/realms/annotet/broker/Asana/endpoint`.
3. Make sure the app may use the **OpenID Connect** scopes (`openid email profile`) as well as `default`.
4. Copy the client ID and secret into `.env`.

### Part 2: Keycloak identity provider

**Identity providers → Add provider → OpenID Connect v1.0**:

| Field | Value |
|---|---|
| Alias | `Asana` |
| Use discovery endpoint | Off |
| Issuer | `https://app.asana.com/api/1.0` |
| Authorization URL | `https://app.asana.com/-/oauth_authorize` |
| Token URL | `https://app.asana.com/-/oauth_token` |
| Validate signatures / Use JWKS URL | On / On |
| JWKS URL | `https://app.asana.com/api/1.0/openid_connect/jwks` |
| Disable user info | **On** (the MCP-only token can't call Asana's user-info endpoint) |
| Client authentication | Client secret sent in the request body |
| Client ID / Client Secret | `ASANA_CLIENT_ID` / `ASANA_CLIENT_SECRET` |
| PKCE | On, `S256` |
| Scopes | `default openid email profile` |
| Prompt | `consent` |
| Trust Email | On |

Plus the common settings ([Common setup](#common-setup-for-sign-in-connectors) §3).

### Troubleshooting

| Symptom | Fix |
|---|---|
| Keycloak error "invalid signature" or "wrong issuer" | Issuer and JWKS URL must be exactly as above |
| Keycloak error at user info | **Disable user info** is off |
| MCP server rejects the token | The app isn't registered for the MCP server (Part 1 §1); a regular Asana app's token doesn't work there |

---

## HubSpot

| | Value |
|---|---|
| MCP server | `https://mcp.hubspot.com/` |
| Keycloak | **OAuth v2** provider, alias `HubSpot` |
| `.env` | `HUBSPOT_CLIENT_ID` / `HUBSPOT_CLIENT_SECRET`, plus `MAGNIFY_INTERNAL_URL` for Keycloak |

HubSpot names the user only through `https://api.hubapi.com/oauth/v1/access-tokens/<token>`, with the token in the URL path, which Keycloak can't call. So Keycloak's User Info URL points at Magnify's adapter, `GET /api/v1/auth/userinfo/HubSpot`. It calls that HubSpot URL with the bearer token and returns `{sub: user_id, email: user}`. The mapping comes from the entry's `userinfo:` block.

### Part 1: HubSpot MCP connector app

1. In HubSpot, go to **Development → MCP Connectors** and create a connector app. Its scopes are set on the app, so Keycloak doesn't send any.
2. **Redirect URL:** `http://localhost:8083/realms/annotet/broker/HubSpot/endpoint`.
3. Copy the client ID and secret into `.env`.

### Part 2: Keycloak identity provider

**Identity providers → Add provider → OAuth v2**:

| Field | Value |
|---|---|
| Alias | `HubSpot` |
| Use discovery endpoint | Off |
| Authorization URL | `https://mcp.hubspot.com/oauth/authorize/user` |
| Token URL | `https://mcp.hubspot.com/oauth/v3/token` |
| User Info URL | `<MAGNIFY_INTERNAL_URL>/api/v1/auth/userinfo/HubSpot`, for example `http://magnify-app-1:8000/api/v1/auth/userinfo/HubSpot` |
| Client authentication | Client secret sent in the request body |
| Client ID / Client Secret | `HUBSPOT_CLIENT_ID` / `HUBSPOT_CLIENT_SECRET` |
| PKCE | On, `S256` |
| Scopes | leave empty |
| Prompt | `consent` |
| ID Claim / Username Claim / Email Claim | `sub` / `email` / `email` |
| Trust Email | Off |

Plus the common settings ([Common setup](#common-setup-for-sign-in-connectors) §3).

`MAGNIFY_INTERNAL_URL` is how **Keycloak's container** reaches Magnify's backend. `beam/docker-compose.yaml` defaults it to `http://magnify-app-1:8000`, which works when both run on the same Docker network.

### Troubleshooting

| Symptom | Fix |
|---|---|
| Keycloak error after you approve, Magnify log shows nothing | Keycloak can't reach `MAGNIFY_INTERNAL_URL`: put both containers on one network, or use an address Keycloak can resolve |
| Adapter returns 401 "HubSpot rejected the token" | The token is from a different app, or expired: Disconnect → Link Account |
| Adapter returns 404 "No user-info mapping" | The `HubSpot` entry lost its `userinfo:` block, or the alias in the URL doesn't match |

---

## Microsoft 365

One connector and one sign-in for SharePoint, OneDrive, Outlook mail and calendar, and Teams. It was the SharePoint connector, so its Keycloak alias and `SHAREPOINT_*` settings keep that name: the redirect URI and every linked account stay valid.

| | Value |
|---|---|
| MCP server | Magnify's own, shipped in the lens: `lens_server: microsoft365_server` (34 tools: 24 read, 9 write, 1 destructive), plus the gateway's `upload_document`, `ingest_document` and `ingest_status` |
| API called | Microsoft Graph `https://graph.microsoft.com/v1.0`, with delegated permissions |
| Microsoft OAuth | an Entra ID app registration in the company's tenant; Keycloak signs in at `https://login.microsoftonline.com/<tenant-id>/oauth2/v2.0/authorize` |
| Keycloak | identity provider `SharePoint`, type **OpenID Connect v1.0** |

Each user links their own Microsoft account, and the lens calls Graph as that user, so they reach only what they can already open.

| Service | Reads | Changes, each approved by the user first |
|---|---|---|
| People | who the user is, find a person's address | |
| Outlook mail | search, read | send, save a draft, reply |
| Calendar | list, read | create, update, cancel (cancel always asks) |
| Teams | chats, teams, channels, messages | send in a chat, post in a channel |
| OneDrive | search, list, read | upload a file |
| SharePoint | search, sites, libraries, folders, files, lists | add or change a list item, upload a file |

Nothing is deleted: the only destructive tool cancels a meeting the user organises.

How it works in the lens:
- The lens works with one site by default: the one picked on the source's card in **Data Sources** (search the sites you can open, or paste a site URL), saved as the source's `site_id` and shipped in the lens's gateway config when it is published; `SHAREPOINT_SITE_ID` in the lens's environment overrides it. The tools also take a `site_id` (an id from `sharepoint_list_sites`, or the site's URL), and search covers every site the user can open when there is no site. The card's endpoints are `GET /api/v1/auth/sharepoint/status`, `/sites` and `/sites/resolve` (`routers/sharepoint_sso.py`, Graph as the signed-in user through the broker).
- An upload (`upload_document`) goes to the document library of the lens's site, else the user's OneDrive. A missing folder path is created, and a file of the same name is kept beside the new one.
- `sharepoint_read_file` and `onedrive_read_file` return text for text formats, Word and PowerPoint. Any other file (PDF, Excel, an image) comes back as the file itself, and a text too long to read is caught by the read limit. Either way the user is asked whether to add the file to the assistant's knowledge base, as for every connector that holds files ([mcp.md](mcp.md)).
- `SHAREPOINT_IDP_ALIAS` in the lens's environment overrides the alias, which defaults to `keycloak.alias`.

### Moving from the SharePoint connector

The app registration, secret and redirect URI stay. Three things change, in this order:

1. In Entra, add the permissions in Part 1 §6 and grant admin consent again.
2. In Keycloak, set the provider's **Scopes** to the value in Part 2 and its display name to `Microsoft 365`.
3. Each user clicks **Link Account** again, so their token carries the new permissions. Republish lenses to get the new tools.

Do step 1 before step 2: sign-in fails for scopes the tenant has not consented to.

### Progress

- [ ] Part 1 Entra ID app registration, with the credentials saved in `.env`
- [ ] Part 2 Keycloak identity provider `SharePoint`
- [ ] Part 3 Link Account

### Part 1: Microsoft Entra ID app registration (https://entra.microsoft.com)

Sign in with a **work account of the company whose SharePoint you want to use**. Personal Microsoft accounts have no SharePoint.

1. Go to **Applications → App registrations → New registration**. Name it, e.g. `Magnify Microsoft 365`.
2. **Supported account types:** **Single tenant**, so only your company's accounts can link. Choose multitenant only if users come from several companies; each company's admin must then consent once.
3. **Redirect URI:** platform **Web**, `http://localhost:8083/realms/annotet/broker/SharePoint/endpoint`. The alias in the path must be `SharePoint`.
4. From **Overview**, copy the **Application (client) ID** and the **Directory (tenant) ID**.
5. Under **Certificates & secrets → New client secret**, copy the **Value** (not the Secret ID); it is shown only once. Put the client ID, secret and tenant ID in `beam/.env` as `SHAREPOINT_CLIENT_ID` / `SHAREPOINT_CLIENT_SECRET` / `SHAREPOINT_TENANT_ID`: `beam/docker-compose.yaml` passes them to Keycloak, and the `SharePoint` entry in `beam/resources/realm-example.json` reads them on import ([Common setup](#common-setup-for-sign-in-connectors) §4).
6. Under **API permissions → Add a permission → Microsoft Graph → Delegated**, add `openid`, `profile`, `email`, `offline_access`, `User.Read`, `User.ReadBasic.All`, `Mail.ReadWrite`, `Mail.Send`, `Calendars.ReadWrite`, `Files.ReadWrite.All`, `Sites.ReadWrite.All`, `Chat.Read`, `ChatMessage.Send`, `Team.ReadBasic.All`, `Channel.ReadBasic.All`, `ChannelMessage.Read.All` and `ChannelMessage.Send`.
7. Click **Grant admin consent for <company>**. Every row should show *Granted*.

### Part 2: Keycloak identity provider

Use **Identity providers → Add provider → OpenID Connect v1.0** (not the "Microsoft" tile). **Set the alias first:** it can't be renamed later.

| Field | Value |
|---|---|
| Alias | `SharePoint` |
| Display name | `Microsoft 365` |
| Discovery endpoint | `https://login.microsoftonline.com/<tenant-id>/v2.0/.well-known/openid-configuration` (fills the URLs in `keycloak.config`) |
| Client authentication | Client secret sent in the request body (`client_secret_post`) |
| Client ID / Client Secret | `SHAREPOINT_CLIENT_ID` / `SHAREPOINT_CLIENT_SECRET` |
| Issuer | `https://login.microsoftonline.com/<tenant-id>/v2.0` |
| Logout URL | **Empty.** Discovery fills it in; left there, logging out of Magnify or Beam lands on Microsoft's sign-out page |
| Scopes | `openid profile email offline_access https://graph.microsoft.com/User.Read https://graph.microsoft.com/User.ReadBasic.All https://graph.microsoft.com/Mail.ReadWrite https://graph.microsoft.com/Mail.Send https://graph.microsoft.com/Calendars.ReadWrite https://graph.microsoft.com/Files.ReadWrite.All https://graph.microsoft.com/Sites.ReadWrite.All https://graph.microsoft.com/Chat.Read https://graph.microsoft.com/ChatMessage.Send https://graph.microsoft.com/Team.ReadBasic.All https://graph.microsoft.com/Channel.ReadBasic.All https://graph.microsoft.com/ChannelMessage.Read.All https://graph.microsoft.com/ChannelMessage.Send` |
| Prompt | `select_account`, so Microsoft asks which account to link |

Plus the common settings ([Common setup](#common-setup-for-sign-in-connectors) §3). Request **Graph scopes only**: Entra issues one access token per resource, and adding SharePoint REST scopes (`https://<tenant>.sharepoint.com/...`) makes sign-in fail with `AADSTS28000`.

### Part 3: Check it works

1. **Data Sources → Add → Connectors → Microsoft 365 → Link Account**. Sign in with Microsoft; the card says *Signed in as …*. Pick the lens's site under **Target Site** and save it.
2. Publish the lens and ask in Beam: "find the travel policy on SharePoint and summarise it", or "add the Q3 report from SharePoint to the knowledge base". A linked user gets an answer (the second asks to approve adding the file); anyone else gets a "Sign in to Microsoft SharePoint" card.

Microsoft access tokens last 60–90 minutes. Whether Keycloak refreshes an expired stored token depends on its version: link an account, wait past the expiry and ask again. If the user is asked to sign in again, Keycloak is not refreshing it.

### Troubleshooting

| Symptom | Fix |
|---|---|
| "Keycloak refused to release the Microsoft token" | The user lacks `broker` → `read-token`, or hasn't logged out and back in since getting it ([Common setup](#common-setup-for-sign-in-connectors) §3) |
| Linking does nothing, or `…/broker/oidc/…` in URLs | The alias isn't `SharePoint`. Delete the provider and create it again, setting the alias first |
| `AADSTS28000` during sign-in | Scopes for more than one resource were requested. Use Graph scopes only |
| `AADSTS65001`, or a consent prompt for every user | Admin consent hasn't been granted (Part 1 §7) |
| "Microsoft 365 denied access (403)" | The user has no permission on that item, consent is missing, or the user linked before the permissions were added and must link again |
| "Give site_id" | No site was named and the lens has none: pick one on the source's card and republish, or the agent finds one with `sharepoint_list_sites` |

---

## Credential connectors

These need no Keycloak setup. In **Data Sources → Add → Connectors**, pick the type and fill in the fields from its `credentials.fields`. **Test Connection** first runs the entry's `probe` (an HTTP call or a script), then starts the server over stdio, lists its tools, and calls one health tool from `probe.call_any` if the server has one. The values are stored for the source and passed to the server as the `env` in its entry.

`npx` servers (Salesforce) are pre-installed in the lens image. `uvx` servers (ServiceNow) download on first launch, so the first chat turn is slower and the lens needs internet access.

### ServiceNow

| Field | Value |
|---|---|
| Instance URL | `https://<instance>.service-now.com` |
| Username / Password | a ServiceNow user with REST API access and read access to the tables the agent should use (for example the `itil` role for incidents) |

The probe calls `GET {instance_url}/api/now/table/sys_user?sysparm_limit=1` with basic auth; any status under 400 passes. Use a dedicated integration user, not a personal account, and turn off multi-factor sign-in for it, since basic auth can't complete it.

### Salesforce

| Field | Value |
|---|---|
| SFDX Auth URL | `force://PlatformCLI::…@<instance>.my.salesforce.com` |
| Target Org Alias | any name; default `default-org` |

Get the auth URL from the Salesforce CLI after signing in to the org once:
```bash
sf org login web --alias my-org
sf org display --target-org my-org --verbose --json   # copy result.sfdxAuthUrl
```
The URL holds a refresh token, so treat it like a password. The lens writes it to a temporary file, signs in with `sf org login sfdx-url` (`sf_login.sh`), then starts `@salesforce/mcp` with the `orgs,metadata,data,users` toolsets (`sf_startup.sh`). The probe is that same sign-in script; exit code 0 passes.

### Custom MCP

Any stdio MCP server:

| Field | Value |
|---|---|
| Command | the executable, for example `npx` or `uvx` |
| Arguments | a JSON array, for example `["-y", "@your-org/your-mcp-server"]` |
| Environment Variables | a JSON object, for example `{"API_KEY": "…"}` (optional) |

The source's name, not the type, names its agent. Test Connection starts the server and lists its tools, then calls `ping`, `healthcheck`, `health_check`, `status` or `get_status` if the server has one. The command must exist in the lens image (`npx` and `uvx` do).
