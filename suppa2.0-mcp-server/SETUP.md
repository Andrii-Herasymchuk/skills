# Suppa MCP Server — Setup Guide

Connect the Suppa MCP server to Claude (Code or Desktop) on any device, on
Windows or macOS. The server runs **locally over stdio**, is **multi-tenant**,
and needs **no secrets in any config file** — you authenticate at runtime with
your Google account and tokens are kept in your OS keychain and refreshed
automatically.

> **The agent config is identical for everyone on the team.** Onboarding a new
> person is: point the client at `uvx suppa-mcp` → log in once in the browser.

---

## Prerequisites

- **[uv](https://docs.astral.sh/uv/)** (provides `uvx`):
  `winget install astral-sh.uv` (Windows) / `brew install uv` (macOS) /
  `curl -LsSf https://astral.sh/uv/install.sh | sh` (Linux).
  *(Only for the from-source install do you instead need Python 3.10+ and git.)*
- A Claude client: **Claude Code** (CLI/IDE) or **Claude Desktop** (app).
- A Suppa account on each tenant you want to use (your Google identity must be
  a member of that tenant).

> **Claude.ai in the browser is not supported** — a local stdio server can only
> be used by Claude Code or the Claude Desktop app, not the web client.

---

## 1. Install

**Recommended — zero-install via PyPI.** With `uv`, `uvx` fetches and runs the
latest release on demand (the Python equivalent of `npx`) — nothing to clone,
install, or update. You don't even run anything here; just point your client at
`uvx suppa-mcp` (next section). `keyring` and all other dependencies are
resolved automatically.

Smoke test (optional):

```bash
uvx suppa-mcp --check
# OK: connected to https://modern.suppa.me — 142 entities visible.
```

To install the command on PATH instead of running it on demand:

```bash
uv tool install suppa-mcp        # or: pipx install suppa-mcp  /  pip install suppa-mcp
```

### From source (alternative)

Clone into a permanent folder, editable-install into a venv, then point clients
at the venv's Python (Claude clients don't inherit your shell `PATH`):

```powershell
# Windows
$Dir = "C:\Tools\suppa-mcp"
git clone --depth 1 https://git.modern-expo.com/asu/me-development/skills.git $Dir
Set-Location "$Dir\suppa2.0-mcp-server"; python -m venv .venv; .\.venv\Scripts\pip install -e .
echo "$Dir\suppa2.0-mcp-server\.venv\Scripts\python.exe"   # ← path for the config
```

```bash
# macOS / Linux
DIR=~/suppa-mcp
git clone --depth 1 https://git.modern-expo.com/asu/me-development/skills.git "$DIR"
cd "$DIR/suppa2.0-mcp-server"; python3 -m venv .venv; .venv/bin/pip install -e .
echo "$DIR/suppa2.0-mcp-server/.venv/bin/python"           # ← path for the config
```

---

## 2. Connect a client

### Claude Code (CLI / IDE)

```bash
claude mcp add suppa-2.0 --scope user -- uvx --refresh suppa-mcp
claude mcp list          # → suppa-2.0
```

Scopes: `--scope user` = all your projects; `--scope project` = shared via the
repo's `.mcp.json`; omit = current project only.

### Claude Desktop (Windows & macOS)

Claude Desktop → **Settings → Developer → Edit Config**. This opens
`%APPDATA%\Claude\claude_desktop_config.json` (Windows) or
`~/Library/Application Support/Claude/claude_desktop_config.json` (macOS). Add:

```json
{
  "mcpServers": {
    "suppa-2.0": { "command": "uvx", "args": ["--refresh", "suppa-mcp"] }
  }
}
```

Then fully quit and reopen Claude Desktop (on macOS, **Cmd+Q**).

> **Recommended: use the absolute path to `uvx`.** Claude Desktop (a GUI app)
> doesn't inherit your shell `PATH`, so a bare `"uvx"` often isn't found —
> especially on macOS where uv lives in `/opt/homebrew/bin` or `~/.local/bin`.
> Run `which uvx` (macOS/Linux) or `(Get-Command uvx).Source` (Windows) and use
> that full path as `command`:
>
> ```json
> { "mcpServers": { "suppa-2.0": { "command": "/opt/homebrew/bin/uvx", "args": ["--refresh", "suppa-mcp"] } } }
> ```
>
> On Windows escape backslashes (`C:\\Users\\you\\.local\\bin\\uvx.exe`).
>
> If you already have other servers, add `"suppa-2.0": {…}` inside the existing
> `"mcpServers"` object — don't overwrite the file.
>
> **From-source install instead?** Point at the venv Python from step 1:
> `"command": "<…/.venv/…/python>", "args": ["-m", "suppa_mcp"]`.

After restart you should see the **suppa-2.0** tools (58 of them) in the tool
picker / via `/mcp`.

---

## 3. Authenticate & switch tenants

**There is no key or secret to configure.** The first time you ask the agent to
do anything in Suppa while signed out, it will **automatically open a Google
sign-in page in your browser** (a local page at `http://localhost:8080`) — just
pick your account and you're done. Tokens are saved to your OS keychain and
refreshed automatically, so it's a one-time step per tenant. You can also just
say **"log in to Suppa"** to trigger it explicitly.

> If the agent ever asks you for an API key, it's mistaken — there isn't one for
> end users. Tell it to run `suppa_login`.

Talk to the agent in plain language — these map to tools:

| Ask the agent…                    | Tool                 | Effect                                               |
| --------------------------------- | -------------------- | ---------------------------------------------------- |
| "Log in to Suppa modern.suppa.me" | `suppa_login`        | Browser Google sign-in; tokens saved to the keychain |
| "Switch to the testing tenant"    | `suppa_use_tenant`   | Make another tenant active                           |
| "List my Suppa tenants"           | `suppa_list_tenants` | Show tenants, the active one, and auth status        |
| "Log out of testing.modern.me"    | `suppa_logout`       | Remove that tenant's stored tokens                   |

**Multiple tenants, same product, different domain + DB:** just
`suppa_login <host>` for each one (e.g. `testing.modern.me`). Same Google client,
no extra setup — the token carries the tenant, so the server routes to the right
database. First time use the full host; after that the short alias works.

> Tokens (access + refresh) live only in the OS keychain. Access tokens are
> short-lived and refreshed automatically; you stay signed in for as long as you
> use a tenant within its refresh window (~10 days idle).

---

## 4. Verify the setup

Ask the agent to **"run Suppa diagnostics"** (`suppa_diagnostics`). A healthy
report looks like:

```jsonc
{
  "status": "ok",
  "environment": {
    "keychain_available": true,
    "google_client_id_set": true,
    "login_origin": "http://localhost:8080",
    "default_env_token": false
  },
  "tenants": [
    { "host": "modern.suppa.me", "authenticated": true,
      "connectivity": { "ok": true, "entities_visible": 142 } }
  ],
  "summary": { "total": 1, "healthy": 1 },
  "warnings": []
}
```

`status: ok`, every tenant `connectivity.ok: true`, and `warnings: []` means the
setup is correct.

---

## 5. One-time organisation setup (admin)

Browser login uses Google Identity Services on a local page. **Once per Google
OAuth client**, an admin must add the loopback origin to the client's
**Authorized JavaScript origins** in Google Cloud:

```text
http://localhost:8080
```

(Match `SUPPA_MCP_LOGIN_PORT` if you change the port.) This is done once at the
org level — **not** on each device.

---

## Updating

The recommended config launches `uvx --refresh suppa-mcp`, so each time the
client starts the server uv re-resolves and pulls the latest published release —
nothing to do but **restart the client**. (Plain `uvx suppa-mcp` without
`--refresh` would keep using uv's cached version.) To verify or force-refresh
manually:

```bash
uvx --refresh suppa-mcp --version      # or pin: uvx suppa-mcp@1.0.9
```

If you used `uv tool install`: `uv tool upgrade suppa-mcp`.

**From-source install?** `git pull` in your clone; the editable install picks up
the new code on the next server start. Re-run `pip install -e .` only if
dependencies changed.

---

## Optional environment variables

Set these in the client's `env` block only if you need them; none are required.

| Variable                 | Default                   | Purpose                                                                                  |
| ------------------------ | ------------------------- | ---------------------------------------------------------------------------------------- |
| `SUPPA_API_KEY`          | (unset)                   | Static token for the default tenant (CI / single-tenant). Leave unset for browser login. |
| `SUPPA_BASE_URL`         | `https://modern.suppa.me` | Default tenant host                                                                      |
| `SUPPA_LANG`             | `en`                      | `x-current-language` (`en`/`uk`)                                                         |
| `SUPPA_TZ`               | `Europe/Kyiv`             | `x-timezone`                                                                             |
| `SUPPA_MCP_LOGIN_PORT`   | `8080`                    | Local login-page port (must match the Google origin)                                     |
| `SUPPA_GOOGLE_CLIENT_ID` | (Suppa web client)        | Override the Google OAuth client                                                         |
| `SUPPA_MCP_HOME`         | `~/.suppa-mcp`            | Where the tenant registry (`tenants.json`) is stored                                     |
| `SUPPA_HTTP_TIMEOUT`     | `60`                      | Per-request timeout in seconds (uploads use at least 120s)                               |
| `SUPPA_MCP_DEBUG`        | (unset)                   | `1` logs each request (method, URL, status, duration) to stderr                          |

---

## Troubleshooting

| Symptom                                     | Cause                                              | Fix                                                                                |
| ------------------------------------------- | -------------------------------------------------- | ---------------------------------------------------------------------------------- |
| No `suppa` tools / "server failed to start" | `uvx` not found on the PATH Claude uses            | Install uv (see Prerequisites); or use an absolute path to `uvx` / the venv Python |
| `uvx` is not recognized                     | uv not installed                                   | Install uv, then restart the client                                                |
| `HTTP 401 … run suppa_login`                | Session expired and could not refresh              | Run `suppa_login <tenant>` again                                                   |
| Login browser opens but never completes     | Loopback origin not whitelisted                    | Admin adds `http://localhost:8080` to the Google client (step 5)                   |
| Login: "state mismatch"                     | A foreign tab tried to complete the login          | Re-run `suppa_login` and finish in the page that opened                            |
| Token exchange rejected on a new tenant     | Your Google account is not a member of that tenant | Get access provisioned on that Suppa tenant                                        |
| Port 8080 in use                            | Another process holds it                           | Set `SUPPA_MCP_LOGIN_PORT` and update the Google origin to match                   |

---

## New-device quick reference

```bash
# 1. one-time: install uv  (winget install astral-sh.uv / brew install uv)

# 2a. Claude Code
claude mcp add suppa-2.0 --scope user -- uvx --refresh suppa-mcp

# 2b. Claude Desktop → Settings → Developer → Edit Config:
#     { "mcpServers": { "suppa-2.0": { "command": "uvx", "args": ["--refresh", "suppa-mcp"] } } }
#     then restart

# 3. in the chat:  "log in to Suppa modern.suppa.me"  →  "run Suppa diagnostics"
```

Two steps after `uv`, zero secrets in any file.
