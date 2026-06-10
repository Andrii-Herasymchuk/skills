# Connecting the Suppa 2.0 MCP Server to Any Agent

This is a step‑by‑step plan to connect the Suppa 2.0 MCP Server to any
MCP‑compatible AI agent and use it for day‑to‑day development against the Suppa
platform.

---

## 1. How it works (architecture)

```mermaid
flowchart LR
    A[AI Agent\nClaude / Copilot / Cursor] -- MCP stdio --> B[suppa_mcp server\nruns locally]
    B -- HTTPS + Bearer token --> C[(Suppa Platform\nmodern.suppa.me)]
```

- The agent talks to the server over the **MCP stdio transport** — it only sees
  *tool names and results*, never your credentials.
- The server reads `SUPPA_API_KEY` from its **local environment** and adds it to
  the `Authorization` header of each HTTPS request.
- Because the server runs on your machine, there are no CORS/proxy/sandbox‑domain
  problems.

**Security boundary:** the API key never leaves your machine and is never placed
in the model context.

---

## 2. One‑time setup

### 2.1 Prerequisites
- Python **3.10+** on PATH (`python --version`).
- A Suppa token. Either:
  - a **user JWT** (full access incl. Tasks) — copy the `accessToken` cookie from
    the browser while logged into `modern.suppa.me`, or
  - an ** API key** (Docs/Entities/Forms/Users).

### 2.2 Install the server

**Recommended — zero install via `uvx`.** If you have [uv](https://docs.astral.sh/uv/)
(`pip install uv`, `winget install astral-sh.uv`, or `brew install uv`), you don't
install anything by hand — point your agent at `uvx suppa-mcp` and uv fetches the
published package (and even a Python runtime) on first run. This is the Python
equivalent of `npx`; the package is on **PyPI** as `suppa-mcp`, so an
`npx`/npm config will **not** work. Skip to §3.

For a pinned/editable checkout instead:
```bash
# from a clone of the repo
cd suppa2.0-mcp-server
pip install -e .

# …or directly from PyPI
pip install suppa-mcp

# …or directly from the repository
pip install "git+https://git.modern-expo.com/asu/me-development/skills.git#subdirectory=suppa2.0-mcp-server"
```

### 2.3 Authenticate

There are two ways to provide credentials. **For teams and multiple tenants,
prefer browser login (A)** — the agent config then holds no secrets and is
identical for everyone.

#### A. Browser login (recommended, multi-tenant)

Leave `SUPPA_API_KEY` unset. Once connected, ask the agent to **log in**:

- “**Log in to Suppa testing.modern.me**” → runs `suppa_login`, opens a local
  page, you sign in with Google. Tokens are stored in your **OS keychain** and
  **refreshed automatically** — you won't log in again until the refresh window
  lapses (~10 days of inactivity).
- “**Switch to the prod tenant**” → `suppa_use_tenant`.
- “**List my Suppa tenants**” → `suppa_list_tenants`.

**One-time admin setup (per Google OAuth client):** add
`http://localhost:8080` to the client's **Authorized JavaScript origins** in
Google Cloud (match `SUPPA_MCP_LOGIN_PORT` if you change it). Without this,
Google Identity Services won't issue a token to the local page.

#### B. Static token (single tenant / CI)

Create a `.env` next to the project (it is git‑ignored), **or** pass the value
in the agent's `env` block (next section).

```ini
SUPPA_API_KEY=your-jwt-or-api-key
SUPPA_BASE_URL=https://modern.suppa.me
SUPPA_LANG=en
SUPPA_TZ=Europe/Kyiv
```

#### Optional: Suppa 1.0 → 2.0 migration connector
The `suppa_migrate_entities_from_v1` tool reads entity schemas from a **Suppa 1.0**
backend and recreates them on this Suppa 2.0 platform. Set these extra variables to
enable it:

```ini
SUPPA_V1_BASE_URL=https://sp.modern-expo.com
# provide one of the two (access token takes priority):
SUPPA_V1_API_KEY=your-suppa-1.0-api-key
SUPPA_V1_ACCESS_TOKEN=your-suppa-1.0-access-token
```

The tool is **dry-run by default** — call it with `dry_run=false` only after
reviewing the printed plan. It migrates custom entities (set `include_builtin=true`
to include builtin ones) and creates relation fields in a second pass.

**Recommended reviewable workflow** — generate an entity-list file, inspect/edit it,
then create the entities in 2.0 from that exact file:

1. Export the plan (no writes to 2.0):
   `suppa_migrate_entities_from_v1(dry_run=true, output_file="migration_plan.json")`
2. Open `migration_plan.json` and review the `entities` array and `warnings`
   (unsupported field types, out-of-set relation targets). Edit if needed.
3. Create everything in 2.0 from the reviewed file:
   `suppa_migrate_entities_from_v1(dry_run=false, plan_file="migration_plan.json")`

The plan file structure is:

Names are normalized automatically (entities → PascalCase, fields → camelCase,
semantic renames like `Zakaz` → `Order`, Cyrillic transliterated); the original
`v1_name` is kept alongside each new `name` for review. Types map to the **real**
2.0 type system (no `date`/`richtext`/`email` — `timestamp`+`sub_type:"date"` for
dates, `multi-language` for localized fields).

```jsonc
{
  "source": "https://sp.modern-expo.com",
  "target": "https://modern.suppa.me",
  "entity_count": 2,
  "warnings": ["Zakaz.weird: unsupported type 'GeoPoint/None' — skipped"],
  "entities": [
    {
      "v1_name": "Zakaz",
      "name": "Order",                          // PascalCase + semantic rename
      "title": "Zakaz",
      "title_field_name": "name",
      "scalar_fields": [
        { "v1_name": "Nazva", "name": "name", "title": "Nazva", "type": "multi-language",
          "required": true, "sub_type": null, "max_length": null, "decimal_places": null, "multilingual": true },
        { "v1_name": "Data", "name": "date", "title": "Data", "type": "timestamp",
          "required": false, "sub_type": "date", "max_length": null, "decimal_places": null, "multilingual": false },
        { "v1_name": "Summa", "name": "amount", "title": "Summa", "type": "numeric",
          "required": false, "sub_type": null, "max_length": null, "decimal_places": 2, "multilingual": false }
      ],
      "enum_fields": [
        { "v1_name": "Status", "name": "status", "title": "Status", "type": "enum",
          "enum_name": "Order_status", "values": ["Active", "Done"], "required": true }
      ],
      "relation_fields": [
        { "v1_name": "Klient", "name": "customer", "title": "Klient", "type": "many-to-one",
          "relation_entity": "Customer", "required": false, "target_in_set": true }
      ]
    }
  ]
}
```


### 2.4 Smoke test (optional)
```bash
python -m suppa_mcp   # should start and wait on stdio (Ctrl+C to exit)
```

---

## 3. Connect your agent

Two launch styles work in every MCP client:

- **`uvx --refresh suppa-mcp`** — zero install; `--refresh` re-resolves on each launch so you always get the latest published version (recommended).
- **`python -m suppa_mcp`** — when you installed the package (§2.2).

The server label (the key under `mcpServers`) is yours to choose; these examples
use **`suppa-2.0`**.

**Recommended config (uvx, zero install — `--refresh` always pulls the latest on start):**
```json
{
  "mcpServers": {
    "suppa-2.0": {
      "command": "uvx",
      "args": ["--refresh", "suppa-mcp"],
      "env": { "SUPPA_API_KEY": "your-token-here" }
    }
  }
}
```

### Claude Desktop
Edit `claude_desktop_config.json`
(`%APPDATA%/Claude/` on Windows, `~/Library/Application Support/Claude/` on macOS):
```json
{
  "mcpServers": {
    "suppa-2.0": {
      "command": "python",
      "args": ["-m", "suppa_mcp"],
      "env": { "SUPPA_API_KEY": "your-token-here" }
    }
  }
}
```

### VS Code (GitHub Copilot agent mode)
Create `.vscode/mcp.json` in your workspace. Use an **input prompt** so you are
asked for the token in a **masked modal** — it is stored in VS Code's secret
storage (OS keychain) and never written to disk or sent to the chat:
```json
{
  "inputs": [
    {
      "type": "promptString",
      "id": "suppa-token",
      "description": "Suppa API token (user JWT for full Tasks access)",
      "password": true
    }
  ],
  "servers": {
    "suppa-2.0": {
      "command": "python",
      "args": ["-m", "suppa_mcp"],
      "env": { "SUPPA_API_KEY": "${input:suppa-token}" }
    }
  }
}
```
Start the `suppa-2.0` server (or open Copilot Chat **Agent** mode) → VS Code shows the
masked prompt once → the `suppa_*` tools appear in the tool picker.

### Cursor
`Settings → MCP → Add new server`:
```json
{
  "suppa-2.0": {
    "command": "python",
    "args": ["-m", "suppa_mcp"],
    "env": { "SUPPA_API_KEY": "your-token-here" }
  }
}
```

### Windsurf / any other MCP client
Add a stdio server with command `python`, args `["-m", "suppa_mcp"]`, and the
`SUPPA_API_KEY` environment variable. That is all any compliant client needs.

### Claude Code (CLI)
If this server is delivered as a **plugin**, Claude Code prompts for the token in
a **masked modal** at enable time (via the plugin's `userConfig`) and stores it
in your system keychain — no token in chat, no token on disk.

To register the server manually instead, run:
```bash
claude mcp add suppa-2.0 -- uvx --refresh suppa-mcp   # or: -- python -m suppa_mcp
```
Claude Code stores the server config in `~/.claude.json` under your user profile.
Provide the token via your shell environment (`SUPPA_API_KEY`) so it is not
written into a shared config file.

Start a new session and verify with `/mcp` — you should see **suppa-2.0** with 57 tools listed.

> Never paste real tokens into the chat, into a committed `.env`, or into a
> shared config. Prefer the masked modal prompt or your own shell environment.

---

## 4. Verify the connection

Ask the agent:

- “**List my Suppa documents.**” → calls `suppa_list_docs`.
- “**Who am I in Suppa?**” → calls `suppa_get_me` (needs a user JWT).
- “**List the entities in Suppa.**” → calls `suppa_list_entities`.

If these return data, the connection works.

---

## 5. Using it for development

Typical agent‑driven workflows now available without leaving your editor:

| Goal | Ask the agent… | Tools used |
|------|----------------|------------|
| Triage work | “Show my active tasks and overdue ones.” | `suppa_search_tasks` |
| Create work | “Create a task ‘Fix login bug’ assigned to me, due tomorrow.” | `suppa_create_task` |
| Collaborate | “Comment on task 931692 and @mention Andrii.” | `suppa_add_comment` |
| Attach artefacts | “Attach ./build/report.pdf to task 931692.” | `suppa_attach_file` |
| Write docs | “Add a ‘Release notes’ page to doc 23 and fill it.” | `suppa_create_page`, `suppa_create_blocks` |
| Inspect schema | “Describe the Tasks entity fields.” | `suppa_describe_entity` |
| Query data | “Find Applications created this month.” | `suppa_search_records` |
| Build a form | “Generate a form from the Tasks entity and create it.” | `suppa_generate_form_schema`, `suppa_create_form` |

### Good practices
- **IDs are explicit.** Tools take numeric IDs; have the agent *search first*
  (`suppa_search_*` / `suppa_list_*`) then act.
- **HTML content.** Task/comment descriptions and doc blocks accept HTML; the
  server wraps plain text automatically.
- **Dates.** `deadline` accepts `today`, `tomorrow`, `+3d`, `+2h`, `+30m`, or ISO.
- **Tasks need a user JWT.** Swap `SUPPA_API_KEY` to a user token if task tools
  return empty.
- **Reversibility.** Deletes are soft‑deletes; still confirm before bulk changes.
- **Approval gate.** Every `delete`/`update` tool — including `move_task`,
  `close_task`, and `add_field_to_form`, which modify existing records — is
  human-in-the-loop: called without `confirm=true` it performs nothing and
  returns a `confirmation_required` payload (action, target, proposed changes).
  Review it with the user, then re-call with `confirm=true`. Entity *schema* changes are add-only (UI-only for
  field removal); entity definitions cannot be deleted via the API at all.

---

## 6. Troubleshooting

| Symptom | Cause | Fix |
|---------|-------|-----|
| `SUPPA_API_KEY environment variable is not set` | No token in env/.env | Set it in the agent `env` block |
| Empty task results | Integrator key, not a user | Use a user JWT |
| `HTTP 401` | Expired/invalid token | Refresh the token |
| `HTTP 400 Field … not found` | Wrong field projection | Update the server; report the entity/field |
| Agent shows no `suppa_*` tools | Server not launched | Check `python -m suppa_mcp` runs and config path is correct |

---

## 7. Updating

```bash
cd suppa2.0-mcp-server
git pull
pip install -e .   # picks up new tools/fixes
```

Restart the agent (or reload the MCP server) to load changes.
