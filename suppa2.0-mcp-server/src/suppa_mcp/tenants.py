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
their keychain credentials. Phase 2 fills :func:`ensure_valid` to refresh
expired access tokens transparently.
"""

from __future__ import annotations

import json
from contextvars import ContextVar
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


def _is_authenticated(host: str) -> bool:
    creds = store.load(host)
    if creds and creds.access_token:
        return True
    return host == _default_host() and bool(config.API_KEY)


# --------------------------------------------------------------------------
# Active tenant
# --------------------------------------------------------------------------

_active: ContextVar[Optional[TenantContext]] = ContextVar("active_tenant", default=None)


def current() -> TenantContext:
    """Return the active tenant, falling back to the env-configured default."""
    ctx = _active.get()
    if ctx is None:
        ctx = _default_context()
        _active.set(ctx)
    return ctx


def set_active(ctx: TenantContext) -> None:
    _active.set(ctx)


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


# --------------------------------------------------------------------------
# Resolution + registration (used by switching tools and, later, by login)
# --------------------------------------------------------------------------

def resolve(name: str) -> Optional[tuple[str, str, str]]:
    """Resolve a user-supplied tenant name to ``(base_url, host, alias)``.

    Accepts: a known alias, a known/explicit host (``testing.modern.me``), or a
    full URL. Returns ``None`` if a bare unknown word can't be turned into a host.
    """
    name = (name or "").strip()
    if not name:
        return None

    reg = registry.load()
    if name in reg:
        info = reg[name]
        return info["base_url"], info["host"], name

    # Match the env default by host or its alias.
    dhost = _default_host()
    if name in (dhost, _alias_of(dhost), "default"):
        return config.BASE_URL, dhost, _alias_of(dhost)

    # Match a registered host (or its first-label alias).
    for alias, info in reg.items():
        if name in (info["host"], _alias_of(info["host"])):
            return info["base_url"], info["host"], alias

    # Treat as an explicit URL or host.
    if "://" in name:
        host = _host_of(name)
        return name.rstrip("/"), host, _alias_of(host)
    if "." in name:
        return f"https://{name}", name, _alias_of(name)

    return None


def register(base_url: str, host: str = "") -> tuple[str, str]:
    """Add a tenant to the registry. Returns ``(alias, host)``."""
    host = host or _host_of(base_url)
    alias = _alias_of(host)
    registry.add(alias, base_url, host)
    return alias, host


# --------------------------------------------------------------------------
# Tool-facing operations (return JSON strings)
# --------------------------------------------------------------------------

def use_tenant(name: str) -> str:
    resolved = resolve(name)
    if resolved is None:
        return json.dumps(
            {
                "error": f"Unknown tenant '{name}'. Pass a known alias, a host "
                "(e.g. 'testing.modern.me'), or a full URL.",
                "known": list(registry.load().keys()) or [_alias_of(_default_host())],
            },
            ensure_ascii=False,
        )

    base_url, host, alias = resolved
    # Persist non-default tenants so they show up next time.
    if host != _default_host():
        registry.add(alias, base_url, host)

    activate(base_url, host)
    authed = _is_authenticated(host)
    return json.dumps(
        {
            "active": alias,
            "host": host,
            "base_url": base_url,
            "authenticated": authed,
            "hint": None if authed else "Not authenticated — run suppa_login for this tenant.",
        },
        ensure_ascii=False,
    )


def list_tenants() -> str:
    active_host = current().host
    rows: list[dict] = []
    seen: set[str] = set()

    # Always surface the env default first.
    dhost = _default_host()
    rows.append(
        {
            "alias": _alias_of(dhost),
            "host": dhost,
            "base_url": config.BASE_URL,
            "authenticated": _is_authenticated(dhost),
            "active": dhost == active_host,
            "default": True,
        }
    )
    seen.add(dhost)

    for alias, info in registry.load().items():
        if info["host"] in seen:
            continue
        seen.add(info["host"])
        rows.append(
            {
                "alias": alias,
                "host": info["host"],
                "base_url": info["base_url"],
                "authenticated": _is_authenticated(info["host"]),
                "active": info["host"] == active_host,
                "default": False,
            }
        )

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
