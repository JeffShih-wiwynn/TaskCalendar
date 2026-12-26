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
