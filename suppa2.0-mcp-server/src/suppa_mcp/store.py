"""Per-tenant credential store backed by the OS keychain (via ``keyring``).

Secrets — the Suppa access + refresh tokens — live in the operating system's
keychain (Windows Credential Manager, macOS Keychain, Secret Service on Linux),
never in plaintext on disk, never in a tool parameter, never in the model
context. Each tenant gets one keychain entry keyed by its host.

If ``keyring`` is unavailable, reads degrade to "no stored credentials" (so the
env-token path keeps working) and writes raise a clear error.
"""

from __future__ import annotations

import json
from dataclasses import asdict, dataclass

SERVICE = "suppa-mcp"


@dataclass
class Credentials:
    """A tenant's tokens. ``*_exp`` are epoch seconds (0 = unknown)."""

    access_token: str = ""
    refresh_token: str = ""
    access_exp: float = 0.0
    refresh_exp: float = 0.0


def _keyring():
    """Return the keyring module, or ``None`` if it cannot be loaded."""
    try:
        import keyring

        return keyring
    except Exception:  # noqa: BLE001 — any import/backend failure means "no store"
        return None


def available() -> bool:
    return _keyring() is not None


def load(host: str) -> Credentials | None:
    """Load credentials for ``host``, or ``None`` if absent / unavailable."""
    kr = _keyring()
    if kr is None:
        return None
    try:
        raw = kr.get_password(SERVICE, host)
    except Exception:  # noqa: BLE001
        return None
    if not raw:
        return None
    try:
        data = json.loads(raw)
        return Credentials(**{k: data[k] for k in data if k in Credentials.__annotations__})
    except Exception:  # noqa: BLE001 — corrupt entry: treat as absent
        return None


def save(host: str, creds: Credentials) -> None:
    """Persist credentials for ``host``. Raises if no keychain backend exists."""
    kr = _keyring()
    if kr is None:
        raise RuntimeError(
            "No OS keychain backend available — install 'keyring' to store Suppa credentials."
        )
    kr.set_password(SERVICE, host, json.dumps(asdict(creds)))


def delete(host: str) -> bool:
    """Delete stored credentials for ``host``. Returns True if something was removed."""
    kr = _keyring()
    if kr is None:
        return False
    try:
        if kr.get_password(SERVICE, host) is None:
            return False
        kr.delete_password(SERVICE, host)
        return True
    except Exception:  # noqa: BLE001
        return False
