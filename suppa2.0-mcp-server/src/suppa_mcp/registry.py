"""Non-secret registry of known tenants (alias -> base_url / host).

Stored as JSON under the user config dir (``~/.suppa-mcp/tenants.json`` by
default, overridable with ``SUPPA_MCP_HOME``). Contains no secrets — tokens
live in :mod:`suppa_mcp.store`. Auto-populated when a tenant is first used or
logged in to.
"""

from __future__ import annotations

import json
import os
from pathlib import Path


def home_dir() -> Path:
    base = os.environ.get("SUPPA_MCP_HOME") or str(Path.home() / ".suppa-mcp")
    return Path(base)


def _path() -> Path:
    return home_dir() / "tenants.json"


def load() -> dict[str, dict]:
    """Return ``{alias: {"base_url": str, "host": str}}`` (empty if none)."""
    p = _path()
    if not p.is_file():
        return {}
    try:
        data = json.loads(p.read_text(encoding="utf-8"))
        return data if isinstance(data, dict) else {}
    except Exception:  # noqa: BLE001 — corrupt file: start fresh rather than crash
        return {}


def save(reg: dict[str, dict]) -> None:
    p = _path()
    p.parent.mkdir(parents=True, exist_ok=True)
    p.write_text(json.dumps(reg, ensure_ascii=False, indent=2), encoding="utf-8")


def add(alias: str, base_url: str, host: str) -> None:
    reg = load()
    reg[alias] = {"base_url": base_url, "host": host}
    save(reg)


def remove(alias: str) -> bool:
    reg = load()
    if alias in reg:
        del reg[alias]
        save(reg)
        return True
    return False
