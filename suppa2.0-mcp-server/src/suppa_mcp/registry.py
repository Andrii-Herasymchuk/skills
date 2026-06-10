"""Non-secret registry of known tenants, keyed by host.

Stored as JSON under the user config dir (``~/.suppa-mcp/tenants.json`` by
default, overridable with ``SUPPA_MCP_HOME``). Contains no secrets — tokens
live in :mod:`suppa_mcp.store`. Keyed by **host** (``testing.modern.me``) so
tenants on different domains that share a first label never collide; the
friendly ``alias`` is just a field.

Schema: ``{ host: {"alias": str, "base_url": str} }``.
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


def _normalize(data: dict) -> dict[str, dict]:
    """Coerce stored data into host-keyed form, tolerating the legacy
    alias-keyed shape ``{alias: {host, base_url}}`` from earlier builds."""
    out: dict[str, dict] = {}
    for key, val in data.items():
        if not isinstance(val, dict) or "base_url" not in val:
            continue
        if "host" in val:  # legacy alias-keyed entry
            host = val["host"]
            out[host] = {"alias": key, "base_url": val["base_url"]}
        else:  # already host-keyed
            out[key] = {"alias": val.get("alias", key.split(".", 1)[0]), "base_url": val["base_url"]}
    return out


def load() -> dict[str, dict]:
    """Return ``{host: {"alias": str, "base_url": str}}`` (empty if none)."""
    p = _path()
    if not p.is_file():
        return {}
    try:
        data = json.loads(p.read_text(encoding="utf-8"))
        return _normalize(data) if isinstance(data, dict) else {}
    except Exception:  # noqa: BLE001 — corrupt file: start fresh rather than crash
        return {}


def save(reg: dict[str, dict]) -> None:
    p = _path()
    p.parent.mkdir(parents=True, exist_ok=True)
    # Atomic write: a crash mid-write must not leave a corrupt tenants.json
    # (load() would then silently discard every registered tenant).
    tmp = p.with_suffix(".json.tmp")
    tmp.write_text(json.dumps(reg, ensure_ascii=False, indent=2), encoding="utf-8")
    os.replace(tmp, p)


def add(host: str, alias: str, base_url: str) -> None:
    reg = load()
    reg[host] = {"alias": alias, "base_url": base_url}
    save(reg)


def remove(host: str) -> bool:
    reg = load()
    if host in reg:
        del reg[host]
        save(reg)
        return True
    return False
