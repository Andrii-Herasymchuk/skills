"""Authentication for Suppa tenants: Google browser login + automatic refresh.

Two responsibilities, both transparent to tools:

1. :func:`maybe_refresh` — called from ``tenants.ensure_valid`` before every
   request. If the stored access token is near expiry it POSTs the refresh
   endpoint (under a per-tenant single-flight lock), persists the **rotated**
   access *and* refresh tokens, and lets the request proceed. If the refresh
   token itself is gone/expired it raises :class:`ReloginRequired`.

2. :func:`login` — opens a local page in the browser that runs Google Identity
   Services, captures the Google ID token, exchanges it at the tenant's
   ``/api/auth/accounts/oauth2`` endpoint, and stores the resulting Suppa
   tokens in the keychain. After this, (1) keeps the session alive for as long
   as the refresh token's rolling window allows.

This module talks to the network directly (not via ``http_client``) so refresh
never recurses through ``ensure_valid`` and never carries a stale access token.
"""

from __future__ import annotations

import base64
import json
import secrets
import threading
import time
import urllib.error
import urllib.request
import webbrowser

from suppa_mcp import config, store, tenants
from suppa_mcp.store import Credentials

REFRESH_PATH = "/api/auth/accounts/refresh-token"
OAUTH2_PATH = "/api/auth/accounts/oauth2"
EXPIRY_SKEW = 30.0  # seconds — refresh this long before the token actually expires


class ReloginRequired(RuntimeError):
    """The stored session can no longer be refreshed; suppa_login is needed."""

    def __init__(self, host: str):
        super().__init__(
            f"Suppa session expired for '{host}'. Run suppa_login to re-authenticate."
        )
        self.host = host


# ---------------------------------------------------------------------------
# Token helpers
# ---------------------------------------------------------------------------

def _b64url_json(segment: str) -> dict:
    pad = "=" * (-len(segment) % 4)
    return json.loads(base64.urlsafe_b64decode(segment + pad))


def jwt_exp(token: str) -> float:
    """Return a JWT's ``exp`` (epoch seconds), or 0.0 if it can't be read."""
    try:
        return float(_b64url_json(token.split(".")[1]).get("exp", 0))
    except Exception:  # noqa: BLE001
        return 0.0


def _iso_to_epoch(value: str) -> float:
    from datetime import datetime, timezone

    try:
        dt = datetime.fromisoformat(value.replace("Z", "+00:00"))
        # An offset-less timestamp is treated as UTC (not host-local), so token
        # expiries don't skew by the machine's timezone.
        if dt.tzinfo is None:
            dt = dt.replace(tzinfo=timezone.utc)
        return dt.timestamp()
    except Exception:  # noqa: BLE001
        return 0.0


def _extract_credentials(body: dict, set_cookies: list[str]) -> Credentials:
    """Build Credentials from a login/refresh response body and/or Set-Cookie.

    Handles the observed shape ``{access:{token,expiredAt}, refresh:{...}}`` as
    well as flat fields and httpOnly cookies, so the same parser serves both
    the oauth2 and refresh-token endpoints.
    """
    access = refresh = ""
    a_exp = r_exp = 0.0

    if isinstance(body, dict):
        acc, ref = body.get("access"), body.get("refresh")
        if isinstance(acc, dict):
            access = acc.get("token", "") or ""
            a_exp = _iso_to_epoch(acc.get("expiredAt", "") or "")
        if isinstance(ref, dict):
            refresh = ref.get("token", "") or ""
            r_exp = _iso_to_epoch(ref.get("expiredAt", "") or "")
        access = access or body.get("accessToken", "") or body.get("access_token", "") or ""
        refresh = refresh or body.get("refreshToken", "") or body.get("refresh_token", "") or ""

    for cookie in set_cookies:
        name, _, rest = cookie.partition("=")
        val = rest.split(";", 1)[0].strip()
        if name.strip() == "accessToken" and not access:
            access = val
        elif name.strip() == "refreshToken" and not refresh:
            refresh = val

    if access and not a_exp:
        a_exp = jwt_exp(access)
    if refresh and not r_exp:
        r_exp = jwt_exp(refresh)
    return Credentials(access, refresh, a_exp, r_exp)


# ---------------------------------------------------------------------------
# Low-level network (auth endpoints only — no tenant auth headers)
# ---------------------------------------------------------------------------

def _post(url: str, *, cookie: str = "", body: dict | None = None, timeout: int = 60):
    headers = {"Accept": "application/json, text/plain, */*"}
    if cookie:
        headers["Cookie"] = cookie
    data = None
    if body is not None:
        data = json.dumps(body, ensure_ascii=False).encode("utf-8")
        headers["Content-Type"] = "application/json; charset=UTF-8"
    req = urllib.request.Request(url, data=data, headers=headers, method="POST")
    try:
        with urllib.request.urlopen(req, timeout=timeout) as resp:
            raw = resp.read().decode("utf-8")
            cookies = resp.headers.get_all("Set-Cookie") or []
            parsed = json.loads(raw) if raw.strip() else {}
            return parsed, cookies
    except urllib.error.HTTPError as e:
        detail = ""
        try:
            detail = e.read().decode("utf-8", errors="replace")
        except Exception:  # noqa: BLE001
            pass
        raise RuntimeError(f"HTTP {e.code} {e.reason}: {detail}") from e
    except urllib.error.URLError as e:
        raise RuntimeError(f"Connection error: {e.reason}") from e
    except TimeoutError as e:  # read timeout surfaces bare, not wrapped in URLError
        raise RuntimeError(f"Auth request to {url} timed out after {timeout}s.") from e


# ---------------------------------------------------------------------------
# Refresh (single-flight per tenant)
# ---------------------------------------------------------------------------

_locks: dict[str, threading.Lock] = {}
_locks_guard = threading.Lock()


def _lock_for(host: str) -> threading.Lock:
    with _locks_guard:
        lock = _locks.get(host)
        if lock is None:
            lock = _locks[host] = threading.Lock()
        return lock


def _access_expiring(creds: Credentials) -> bool:
    exp = creds.access_exp or jwt_exp(creds.access_token)
    if not exp:
        return True  # unknown expiry -> refresh to be safe
    return time.time() >= exp - EXPIRY_SKEW


def _refresh_dead(creds: Credentials) -> bool:
    exp = creds.refresh_exp or jwt_exp(creds.refresh_token)
    return not creds.refresh_token or (bool(exp) and time.time() >= exp)


def maybe_refresh(ctx) -> None:
    """Refresh ``ctx``'s access token if needed. No-op when there's no session."""
    creds = store.load(ctx.host)
    if not creds or not creds.access_token:
        return  # env-token tenant or not logged in — nothing to refresh
    if not _access_expiring(creds):
        return

    with _lock_for(ctx.host):
        creds = store.load(ctx.host)  # re-read under lock (another thread may have refreshed)
        if not creds or not creds.access_token or not _access_expiring(creds):
            return
        if _refresh_dead(creds):
            raise ReloginRequired(ctx.host)
        _do_refresh(ctx.base_url, ctx.host, creds)


def force_refresh(ctx) -> bool:
    """Refresh now regardless of local expiry (called after a 401). Returns success.

    Robust to clock skew and server-side early invalidation: even if our local
    clock thinks the access token is valid, a 401 means it isn't — so we refresh
    unconditionally (single-flight) and let the caller retry.
    """
    creds = store.load(ctx.host)
    if not creds or _refresh_dead(creds):
        return False
    with _lock_for(ctx.host):
        creds = store.load(ctx.host)
        if not creds or _refresh_dead(creds):
            return False
        try:
            _do_refresh(ctx.base_url, ctx.host, creds)
            return True
        except Exception:  # noqa: BLE001 — caller surfaces the original 401 if this fails
            return False


def _do_refresh(base_url: str, host: str, creds: Credentials) -> Credentials:
    body, cookies = _post(base_url + REFRESH_PATH, cookie=f"refreshToken={creds.refresh_token}")
    new = _extract_credentials(body, cookies)
    if not new.access_token:
        raise ReloginRequired(host)
    if not new.refresh_token:  # server didn't rotate — keep the existing one
        new.refresh_token = creds.refresh_token
        new.refresh_exp = creds.refresh_exp
    store.save(host, new)
    return new


# ---------------------------------------------------------------------------
# Google login (browser loopback + GIS)
# ---------------------------------------------------------------------------

_LOGIN_HTML = """<!doctype html>
<html><head><meta charset="utf-8"><title>Suppa login</title>
<script src="https://accounts.google.com/gsi/client" async></script>
<style>body{font-family:system-ui,sans-serif;display:flex;flex-direction:column;
align-items:center;justify-content:center;height:100vh;margin:0;gap:1.5rem}
#msg{color:#444}</style></head>
<body>
<h2>Sign in to Suppa &mdash; __HOST__</h2>
<div id="g_id_onload" data-client_id="__CLIENT_ID__" data-callback="onCred"
     data-auto_select="false" data-ux_mode="popup"></div>
<div class="g_id_signin" data-type="standard" data-size="large"
     data-text="signin_with" data-shape="rectangular"></div>
<div id="msg"></div>
<script>
function onCred(resp){
  document.getElementById('msg').textContent='Signing in…';
  fetch('/callback',{method:'POST',headers:{'Content-Type':'application/json'},
    body:JSON.stringify({credential:resp.credential,state:"__STATE__"})})
   .then(r=>r.text()).then(t=>{document.body.innerHTML=
     '<h2>'+t+'</h2><p>You can close this tab and return to your agent.</p>';});
}
</script>
</body></html>"""


def _browser_google_login(host: str, timeout: int = 180) -> str:
    """Run the Google sign-in page locally and return the Google ID token."""
    from http.server import BaseHTTPRequestHandler, HTTPServer

    holder: dict[str, str] = {}
    done = threading.Event()
    import html as _html

    state = secrets.token_urlsafe(24)  # CSRF guard: a foreign tab can't forge a callback
    # The host comes from user input (suppa_login tenant arg) — escape it so a
    # crafted "tenant" can't inject markup into the local login page.
    page = (
        _LOGIN_HTML.replace("__CLIENT_ID__", _html.escape(config.GOOGLE_CLIENT_ID, quote=True))
        .replace("__HOST__", _html.escape(host))
        .replace("__STATE__", state)
    )
    port = config.LOGIN_PORT

    class Handler(BaseHTTPRequestHandler):
        def log_message(self, *args):  # silence default stderr logging
            return

        def do_GET(self):  # noqa: N802
            self.send_response(200)
            self.send_header("Content-Type", "text/html; charset=utf-8")
            self.end_headers()
            self.wfile.write(page.encode("utf-8"))

        def do_POST(self):  # noqa: N802
            length = int(self.headers.get("Content-Length", "0") or 0)
            try:
                data = json.loads(self.rfile.read(length) or b"{}")
            except Exception:  # noqa: BLE001
                data = {}
            cred = data.get("credential", "")
            if data.get("state") != state:
                holder["error"] = "state mismatch (possible CSRF) — login rejected"
                msg = "Login rejected."
            elif cred:
                holder["id_token"] = cred
                msg = "Signed in successfully."
            else:
                holder["error"] = "no credential returned by Google"
                msg = "Login failed."
            self.send_response(200)
            self.send_header("Content-Type", "text/plain; charset=utf-8")
            self.end_headers()
            self.wfile.write(msg.encode("utf-8"))
            done.set()

    try:
        server = HTTPServer(("127.0.0.1", port), Handler)
    except OSError as e:
        raise RuntimeError(
            f"Could not start the login server on port {port} ({e}). "
            "Close whatever is using it or set SUPPA_MCP_LOGIN_PORT."
        ) from e

    thread = threading.Thread(target=server.serve_forever, daemon=True)
    thread.start()
    url = f"http://localhost:{port}/"
    opened = webbrowser.open(url)
    try:
        if not done.wait(timeout):
            raise RuntimeError(
                f"Login timed out after {timeout}s. "
                + ("" if opened else f"Open {url} manually and sign in.")
            )
    finally:
        server.shutdown()
        server.server_close()

    if "error" in holder:
        raise RuntimeError(f"Google sign-in failed: {holder['error']}")
    return holder["id_token"]


def login(tenant: str = "") -> str:
    """Authenticate to a tenant via Google and store the tokens. Returns JSON status."""
    if tenant:
        resolved = tenants.resolve(tenant)
        if resolved is None:
            return json.dumps(
                {"error": f"Unknown tenant '{tenant}'. Pass an alias, host, or URL."},
                ensure_ascii=False,
            )
        base_url, host, alias = resolved
    else:
        ctx = tenants.current()
        base_url, host, alias = ctx.base_url, ctx.host, host_alias(ctx.host)

    try:
        id_token = _browser_google_login(host)
    except Exception as ex:  # noqa: BLE001
        return json.dumps({"error": str(ex), "host": host}, ensure_ascii=False)

    try:
        body, cookies = _post(
            base_url + OAUTH2_PATH,
            body={"token": id_token, "clientId": config.GOOGLE_CLIENT_ID, "clientUrl": host},
        )
    except Exception as ex:  # noqa: BLE001
        return json.dumps({"error": f"Token exchange failed: {ex}", "host": host}, ensure_ascii=False)

    creds = _extract_credentials(body, cookies)
    if not creds.access_token:
        return json.dumps(
            {"error": "Login exchange returned no access token.", "host": host}, ensure_ascii=False
        )

    store.save(host, creds)
    tenants.register(base_url, host)
    tenants.activate(base_url, host)
    return json.dumps(
        {
            "status": "ok",
            "tenant": alias,
            "host": host,
            "base_url": base_url,
            "authenticated": True,
            "access_expires_at": creds.access_exp,
            "refresh_expires_at": creds.refresh_exp,
        },
        ensure_ascii=False,
    )


def host_alias(host: str) -> str:
    return host.split(".", 1)[0]
