"""Tenant context — resolves the base URL + auth token for each request.

Layers:
- :mod:`suppa_mcp.store`    — secrets (tokens) in the OS keychain, per tenant.
- :mod:`suppa_mcp.registry` — non-secret alias -> base_url map on disk.
- this module               — the *active* tenant for the session and the
  ``current()`` / ``ensure_valid()`` / ``get_token()`` surface that
  ``http_client`` calls. Every tool stays untouched as this evolves.

A TenantContext's token is resolved lazily through a provider that prefers a
stored access token (keychain) and falls back to the env token — so the
default tenant keeps working with ``SUPPA_API_KEY`` while logged-in tenants use
their keychain credentials. :func:`ensure_valid` refreshes expired access
tokens transparently before each request.
"""

from __future__ import annotations

import json
from dataclasses import dataclass
from typing import Callable, Optional

from suppa_mcp import config, registry, store

TokenProvider = Callable[[], str]


@dataclass
class TenantContext:
    """Everything :mod:`http_client` needs to talk to one Suppa tenant."""

    base_url: str
    host: str
    lang: str = config.LANG
    tz: str = config.TZ
    token_provider: Optional[TokenProvider] = None
    static_token: str = ""

    def get_token(self) -> str:
        if self.token_provider is not None:
            return self.token_provider()
        return self.static_token


# --------------------------------------------------------------------------
# Helpers
# --------------------------------------------------------------------------

def _host_of(base_url: str) -> str:
    """``https://modern.suppa.me/`` -> ``modern.suppa.me``."""
    return base_url.split("://", 1)[-1].rstrip("/").split("/", 1)[0]


def _alias_of(host: str) -> str:
    """First DNS label as a friendly alias: ``testing.modern.me`` -> ``testing``."""
    return host.split(".", 1)[0]


def _token_provider_for(host: str, env_fallback: str = "") -> TokenProvider:
    def provider() -> str:
        creds = store.load(host)
        if creds and creds.access_token:
            return creds.access_token
        return env_fallback

    return provider


def _context_for(base_url: str, host: str, env_fallback: str = "") -> TenantContext:
    return TenantContext(
        base_url=base_url,
        host=host,
        lang=config.LANG,
        tz=config.TZ,
        token_provider=_token_provider_for(host, env_fallback),
    )


def _default_host() -> str:
    return _host_of(config.BASE_URL)


def _default_context() -> TenantContext:
    """The env-configured tenant (backward compatible)."""
    return _context_for(config.BASE_URL, _default_host(), env_fallback=config.API_KEY)


# --------------------------------------------------------------------------
# Active tenant
# --------------------------------------------------------------------------

# Deliberately a plain module global, NOT a ContextVar. FastMCP dispatches each
# tool call in its own execution context (a fresh asyncio task, and in some
# versions a worker thread), so a ContextVar set inside suppa_use_tenant is
# discarded before the next tool call runs — every subsequent request then
# silently falls back to the env default tenant (verified by
# test_active_tenant_persists_across_calls). The active tenant is a process-wide
# session setting (one logical session per stdio process), so a module global is
# the correct scope: it persists across all tool invocations. Nothing may swap
# it temporarily — code needing a different tenant for one call passes an
# explicit ctx to make_request (see _probe) so concurrent tool calls are safe.
_active: Optional[TenantContext] = None


def current() -> TenantContext:
    """Return the active tenant, falling back to the env-configured default."""
    global _active
    if _active is None:
        _active = _default_context()
    return _active


def set_active(ctx: TenantContext) -> None:
    global _active
    _active = ctx


def activate(base_url: str, host: str) -> TenantContext:
    """Build a context for ``base_url``/``host`` and make it the active tenant."""
    env_fallback = config.API_KEY if host == _default_host() else ""
    ctx = _context_for(base_url, host, env_fallback=env_fallback)
    set_active(ctx)
    return ctx


def ensure_valid(ctx: TenantContext) -> None:
    """Refresh the tenant's access token if it is missing or near expiry.

    Delegates to the auth layer (lazily imported to avoid an import cycle).
    No-op for tenants with no stored session (e.g. the env-token default).
    """
    from suppa_mcp import auth

    auth.maybe_refresh(ctx)


def reauth(ctx: TenantContext) -> bool:
    """Force a token refresh (used after a 401). Returns True on success."""
    from suppa_mcp import auth

    return auth.force_refresh(ctx)


# --------------------------------------------------------------------------
# Resolution + registration
# --------------------------------------------------------------------------

def resolve(name: str) -> Optional[tuple[str, str, str]]:
    """Resolve a user-supplied tenant name to ``(base_url, host, alias)``.

    Accepts a known host, a known alias, the env default, or an explicit
    host/URL. Returns ``None`` if a bare unknown word can't be turned into a host.
    """
    name = (name or "").strip()
    if not name:
        return None

    reg = registry.load()  # {host: {"alias", "base_url"}}
    # Hosts and aliases are case-insensitive (DNS is), and users type "TESTING"
    # or "Testing.Modern.Me". Match case-insensitively so we re-use the stored
    # tenant instead of registering a mixed-case duplicate with no credentials.
    key = name.lower()

    # Known host (exact, then case-insensitive).
    if name in reg:
        return reg[name]["base_url"], name, reg[name]["alias"]
    for host, info in reg.items():
        if host.lower() == key or str(info["alias"]).lower() == key:
            return info["base_url"], host, info["alias"]

    # The env default by host or its alias.
    dhost = _default_host()
    if key in (dhost.lower(), _alias_of(dhost).lower(), "default"):
        return config.BASE_URL, dhost, _alias_of(dhost)

    # Explicit URL or host (normalise the host to lower-case; leave URL paths be).
    if "://" in name:
        scheme, _, rest = name.partition("://")
        hostpart, slash, path = rest.partition("/")
        # Lower-case the scheme+host (DNS is case-insensitive) so a mixed-case
        # URL can't register a duplicate tenant with its own keychain entry;
        # any path segment keeps its original case.
        host = hostpart.lower()
        base_url = f"{scheme.lower()}://{host}" + (f"/{path}" if path else "")
        return base_url.rstrip("/"), host, _alias_of(host)
    if "." in name:
        return f"https://{key}", key, _alias_of(key)

    return None


def register(base_url: str, host: str = "") -> tuple[str, str]:
    """Add a tenant to the registry. Returns ``(alias, host)``."""
    host = host or _host_of(base_url)
    alias = _alias_of(host)
    registry.add(host, alias, base_url)
    return alias, host


def _session_status(host: str) -> dict:
    """Auth + expiry status for a host, for display in list_tenants."""
    import time

    creds = store.load(host)
    if creds and creds.access_token:
        exp = creds.refresh_exp or 0.0
        return {
            "authenticated": True,
            "needs_login": bool(exp) and time.time() >= exp,
            "session_expires_at": exp or None,
        }
    if host == _default_host() and config.API_KEY:
        return {"authenticated": True, "needs_login": False, "session_expires_at": None}
    return {"authenticated": False, "needs_login": True, "session_expires_at": None}


# --------------------------------------------------------------------------
# Tool-facing operations (return JSON strings)
# --------------------------------------------------------------------------

def use_tenant(name: str) -> str:
    resolved = resolve(name)
    if resolved is None:
        known = [info["alias"] for info in registry.load().values()] or [_alias_of(_default_host())]
        return json.dumps(
            {
                "error": f"Unknown tenant '{name}'. Pass a known alias, a host "
                "(e.g. 'testing.modern.me'), or a full URL.",
                "known": known,
            },
            ensure_ascii=False,
        )

    base_url, host, alias = resolved
    # Persist non-default tenants so they show up next time.
    if host != _default_host():
        registry.add(host, alias, base_url)

    activate(base_url, host)
    status = _session_status(host)
    return json.dumps(
        {
            "active": alias,
            "host": host,
            "base_url": base_url,
            **status,
            "hint": None if status["authenticated"] else "Run suppa_login to authenticate this tenant.",
        },
        ensure_ascii=False,
    )


def _all_tenants() -> list[tuple[str, str, str, bool]]:
    """Every known tenant as ``(alias, host, base_url, is_default)`` — env
    default first, then registered ones, de-duplicated by host."""
    dhost = _default_host()
    out: list[tuple[str, str, str, bool]] = [(_alias_of(dhost), dhost, config.BASE_URL, True)]
    seen = {dhost}
    for host, info in registry.load().items():
        if host in seen:
            continue
        seen.add(host)
        out.append((info["alias"], host, info["base_url"], False))
    return out


def list_tenants() -> str:
    active_host = current().host
    rows = [
        {
            "alias": alias,
            "host": host,
            "base_url": base_url,
            "active": host == active_host,
            "default": default,
            **_session_status(host),
        }
        for alias, host, base_url, default in _all_tenants()
    ]
    return json.dumps({"tenants": rows, "keychain_available": store.available()}, ensure_ascii=False)


def logout(name: str = "") -> str:
    if name:
        resolved = resolve(name)
        if resolved is None:
            return json.dumps({"error": f"Unknown tenant '{name}'."}, ensure_ascii=False)
        host = resolved[1]
    else:
        host = current().host

    removed = store.delete(host)
    return json.dumps(
        {
            "host": host,
            "credentials_removed": removed,
            "note": "Keychain credentials cleared." if removed else "No stored credentials to remove.",
        },
        ensure_ascii=False,
    )


# --------------------------------------------------------------------------
# Diagnostics — verify the whole multi-tenant setup in one shot
# --------------------------------------------------------------------------

def _probe(base_url: str, host: str) -> dict:
    """Make a cheap authenticated call against one tenant; report ok/error.

    Passes an explicit per-tenant context to ``make_request`` instead of
    temporarily swapping the global active tenant: tools can run in concurrent
    worker threads, and a global swap (even briefly) would route an unrelated
    in-flight request to the wrong tenant. The normal auth/refresh path still
    runs — ``make_request`` calls ``ensure_valid`` on the context it's given.
    """
    from suppa_mcp import http_client  # lazy: avoids an import cycle

    env_fallback = config.API_KEY if host == _default_host() else ""
    ctx = _context_for(base_url, host, env_fallback=env_fallback)
    try:
        res = http_client.make_request("GET", "/api/core/schema", ctx=ctx)
        return {"ok": True, "entities_visible": len(res) if isinstance(res, list) else None}
    except Exception as ex:  # noqa: BLE001
        return {"ok": False, "error": str(ex)[:300]}


def diagnostics(deep: bool = True) -> str:
    """Validate the multi-tenant configuration. Returns a JSON report.

    - environment: keychain backend, Google client, login port, registry.
    - per tenant: registration, stored credentials, expiry, and (deep=True) a
      live authenticated call that also exercises token refresh.
    """
    environment = {
        "keychain_available": store.available(),
        "google_client_id_set": bool(config.GOOGLE_CLIENT_ID),
        "login_origin": f"http://localhost:{config.LOGIN_PORT}",
        "login_origin_hint": "Add this to the Google OAuth client's Authorized JavaScript origins.",
        "registry_path": str(registry._path()),
        "registry_exists": registry._path().is_file(),
        "default_base_url": config.BASE_URL,
        "default_env_token": bool(config.API_KEY),
    }

    tenants_report: list[dict] = []
    for alias, host, base_url, default in _all_tenants():
        row = {
            "alias": alias,
            "host": host,
            "base_url": base_url,
            "default": default,
            **_session_status(host),
        }
        if deep:
            row["connectivity"] = _probe(base_url, host)
        tenants_report.append(row)

    warnings: list[str] = []
    if not environment["keychain_available"]:
        warnings.append("No OS keychain backend — install 'keyring' to store tokens (env token still works).")
    for t in tenants_report:
        if t["needs_login"]:
            warnings.append(f"{t['host']}: not authenticated — run suppa_login.")
        elif deep and not t.get("connectivity", {}).get("ok", True):
            warnings.append(f"{t['host']}: connectivity failed — {t['connectivity'].get('error', '')[:120]}")

    healthy = sum(1 for t in tenants_report if not t["needs_login"]
                  and (not deep or t.get("connectivity", {}).get("ok")))
    return json.dumps(
        {
            "status": "ok" if not warnings else "issues",
            "environment": environment,
            "tenants": tenants_report,
            "summary": {"total": len(tenants_report), "healthy": healthy},
            "warnings": warnings,
        },
        ensure_ascii=False,
        indent=2,
    )
