"""Tenant context — resolves the base URL + auth token for each request.

Phase 0 (this file): a single *default* tenant built from environment config,
so existing single-tenant setups keep working unchanged. The seams here are
deliberately shaped for what comes next:

- Phase 1 adds a keychain-backed registry + runtime tenant switching
  (``set_active`` / ``register`` / ``list_tenants``).
- Phase 2 plugs automatic token refresh into ``TokenProvider`` and fills in
  ``ensure_valid`` — without touching ``http_client`` or any tool.

``http_client`` only ever calls :func:`current`, :func:`ensure_valid`, and
``ctx.get_token()`` — so the whole credential model can evolve behind this
module while every tool stays byte-for-byte the same.
"""

from __future__ import annotations

from contextvars import ContextVar
from dataclasses import dataclass
from typing import Callable, Optional

from suppa_mcp import config

# A callable that returns a currently-valid access token (JWT) or API key.
# It may transparently refresh an expired token before returning. Injected by
# the auth layer in Phase 2; ``None`` means "use the static token below".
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
        """Return a usable access token, preferring the (refreshing) provider."""
        if self.token_provider is not None:
            return self.token_provider()
        return self.static_token


def _host_of(base_url: str) -> str:
    """``https://modern.suppa.me/`` -> ``modern.suppa.me``."""
    return base_url.split("://", 1)[-1].rstrip("/")


def _default_context() -> TenantContext:
    """Build the default tenant from environment config (backward compatible)."""
    return TenantContext(
        base_url=config.BASE_URL,
        host=_host_of(config.BASE_URL),
        lang=config.LANG,
        tz=config.TZ,
        static_token=config.API_KEY,
    )


# The active tenant for the current execution context. A ContextVar (not a
# plain global) so that future async / multi-session servers stay isolated.
_active: ContextVar[Optional[TenantContext]] = ContextVar("active_tenant", default=None)


def current() -> TenantContext:
    """Return the active tenant, falling back to the env-configured default."""
    ctx = _active.get()
    if ctx is None:
        ctx = _default_context()
        _active.set(ctx)
    return ctx


def set_active(ctx: TenantContext) -> None:
    """Make ``ctx`` the active tenant for subsequent requests."""
    _active.set(ctx)


def ensure_valid(ctx: TenantContext) -> None:
    """Refresh the access token if it is missing or near expiry.

    No-op in Phase 0 (the default tenant carries a static env token). Phase 2
    fills this in: when ``ctx`` is backed by a refreshable session and the
    access token is within the expiry skew, it POSTs the refresh endpoint
    under a single-flight lock and updates the keychain — all transparently to
    callers.
    """
    return None
