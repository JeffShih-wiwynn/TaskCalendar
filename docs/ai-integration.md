# TaskCalendar AI Integration (REST API & MCP)

TaskCalendar supports scoped Personal Access Tokens (`tc_...`) so Codex, Antigravity, and other AI tools can read daily briefs, check upcoming schedule reminders, and manage tasks safely.

## 1. Create an API Token

1. Log in to TaskCalendar in your browser.
2. Open **Settings -> Data -> API Tokens**.
3. Enter a token name (e.g. `Codex Desktop`), select scopes, and choose an expiration.
   - Default scopes: `tasks:read` and `tasks:write`
   - `tasks:delete` is off by default; enable it only if you want AI tools to delete tasks.
4. Copy the generated `tc_...` token immediately. It is shown only once.

### Security Boundaries

- API tokens can access only `/api/tasks`, `/api/task-lists`, and `/api/ai/*` according to their scopes.
- Account management, API token management (`/api/api-tokens`), admin, backup, settings, and Google OAuth endpoints require a browser JWT session.

## 2. AI Endpoints

- `GET /api/ai/daily-brief?date=YYYY-MM-DD&include_unscheduled=true&include_text=true` (`tasks:read`)
- `GET /api/ai/upcoming-reminders?window_minutes=120&include_overdue=true` (`tasks:read`)
- Standard CRUD endpoints remain at `/api/tasks` and `/api/task-lists`.

Example with `curl`:

```sh
curl -H "Authorization: Bearer tc_YOUR_TOKEN" \
  "https://calendar.example.com/api/ai/daily-brief"
```

```sh
curl -H "Authorization: Bearer tc_YOUR_TOKEN" \
  "https://calendar.example.com/api/ai/upcoming-reminders?window_minutes=180"
```

## 3. Install & Configure the Local `stdio` MCP Server

Because the MCP server runs locally over `stdio` and calls your TaskCalendar HTTPS API (localhost, Tailscale, or Cloudflare Tunnel), no extra MCP port needs to be exposed.

```sh
cd mcp_server
python3 -m venv .venv
source .venv/bin/activate
pip install -e .
```

### Codex (`~/.codex/config.toml`)

```toml
[mcp_servers.taskcalendar]
command = "/absolute/path/to/calendar/mcp_server/.venv/bin/python"
args = ["/absolute/path/to/calendar/mcp_server/server.py"]

[mcp_servers.taskcalendar.env]
TASKCALENDAR_BASE_URL = "https://calendar.example.com"
TASKCALENDAR_API_TOKEN = "tc_YOUR_TOKEN"
```

### Antigravity MCP config (`mcp_config.json`)

```json
{
  "mcpServers": {
    "taskcalendar": {
      "command": "/absolute/path/to/calendar/mcp_server/.venv/bin/python",
      "args": ["/absolute/path/to/calendar/mcp_server/server.py"],
      "env": {
        "TASKCALENDAR_BASE_URL": "https://calendar.example.com",
        "TASKCALENDAR_API_TOKEN": "tc_YOUR_TOKEN"
      }
    }
  }
}
```

## 4. Connect Gemini Web via Remote Streamable HTTP `/mcp` + OAuth 2.1

FastAPI exposes a stateless Streamable HTTP MCP endpoint at `/mcp` and a minimal OAuth 2.1 Authorization Server (`/oauth/*`, `/.well-known/*`) directly inside the backend so Gemini web (`gemini.google.com`) can connect through your HTTPS reverse proxy or Cloudflare Tunnel.

### Backend Environment Variables (`backend/.env`)

```env
APP_BASE_URL=https://calendar.example.com
MCP_ENABLED=true
MCP_OAUTH_CLIENT_ID=taskcalendar-gemini
MCP_OAUTH_CLIENT_SECRET=replace-with-a-long-random-secret
MCP_OAUTH_ENABLE_DCR=false
MCP_OAUTH_ALLOWED_REDIRECT_HOSTS=oauth-redirect.googleusercontent.com,vertexaisearch.cloud.google.com,gemini.google.com,localhost,127.0.0.1
```

- `MCP_OAUTH_ENABLE_DCR=false` (default) uses only the static client credentials above. Enable it (`true`) only if a client requires RFC 7591 Dynamic Client Registration.
- On the OAuth login/consent screen, `tasks:read` and `tasks:write` are checked by default, while `tasks:delete` is unchecked by default and opt-in.
- OAuth access tokens (`tco_...`) are accepted only on `/mcp`, never on `/api/api-tokens`, `/admin/*`, `/backup/*`, or `/auth/*`.
- `/mcp` also accepts `tc_...` API tokens as `Authorization: Bearer` headers for direct testing or HTTP-capable MCP clients.

### Cloudflare Tunnel / WAF Checklist

Ensure Cloudflare Access (login wall), Bot Fight Mode, or WAF challenge rules do **not** block these paths from Google's servers:

- `/.well-known/oauth-protected-resource`
- `/.well-known/oauth-protected-resource/mcp`
- `/.well-known/oauth-authorization-server`
- `/oauth/token`
- `/oauth/register` (only if `MCP_OAUTH_ENABLE_DCR=true`)
- `/mcp`

### Gemini Connector Fields (`gemini.google.com`)

Open **Connected Apps -> Connect to MCP server** (連接器 -> 連線至 MCP 伺服器):

- **MCP server URL (MCP 伺服器網址)**: `https://calendar.example.com/mcp`
- **Other settings -> Client ID (用戶端 ID)**: `<MCP_OAUTH_CLIENT_ID>`
- **Other settings -> Client secret (用戶端密鑰)**: `<MCP_OAUTH_CLIENT_SECRET>`

Click **Continue (繼續)**, sign in with your TaskCalendar username/password on the consent screen, review the requested scopes, and approve.

### Quick Verification

```sh
curl -i "https://calendar.example.com/.well-known/oauth-protected-resource"
curl -i "https://calendar.example.com/.well-known/oauth-authorization-server"
curl -i -X POST "https://calendar.example.com/mcp"
```

`POST /mcp` without a token should return `401` with a `WWW-Authenticate` header containing `resource_metadata="https://calendar.example.com/.well-known/oauth-protected-resource"`.
