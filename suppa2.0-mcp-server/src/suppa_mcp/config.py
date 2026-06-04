"""Configuration loaded from environment variables or .env file."""

import os
from pathlib import Path


def _candidate_env_files() -> list[Path]:
    """Return candidate .env locations, in priority order.

    Searches the current working directory and every parent up to the
    filesystem root, then the packaged project root. This makes the server
    work no matter which directory an MCP client launches it from.
    """
    candidates: list[Path] = []

    cwd = Path.cwd()
    for folder in [cwd, *cwd.parents]:
        candidates.append(folder / ".env")

    # Project root relative to this file (…/suppa2.0-mcp-server/.env)
    candidates.append(Path(__file__).resolve().parent.parent.parent / ".env")

    # De-duplicate while preserving order.
    seen: set[str] = set()
    unique: list[Path] = []
    for c in candidates:
        key = str(c)
        if key not in seen:
            seen.add(key)
            unique.append(c)
    return unique


def _load_dotenv() -> None:
    """Minimal .env loader — no external dependency. First match wins."""
    for candidate in _candidate_env_files():
        if candidate.is_file():
            with open(candidate, encoding="utf-8") as f:
                for line in f:
                    line = line.strip()
                    if not line or line.startswith("#") or "=" not in line:
                        continue
                    key, _, value = line.partition("=")
                    key = key.strip()
                    value = value.strip().strip("\"'")
                    if key and key not in os.environ:
                        os.environ[key] = value
            break


_load_dotenv()

BASE_URL: str = os.environ.get("SUPPA_BASE_URL", "https://modern.suppa.me").rstrip("/")
API_KEY: str = os.environ.get("SUPPA_API_KEY") or os.environ.get("SUPPA_TOKEN") or ""
LANG: str = os.environ.get("SUPPA_LANG", "en")
TZ: str = os.environ.get("SUPPA_TZ", "Europe/Kyiv")
TASKS_ENTITY_ID: int = int(os.environ.get("SUPPA_TASKS_ENTITY_ID", "37"))

# ---------------------------------------------------------------------------
# Suppa 1.0 (source platform) — used by the migration connector
# ---------------------------------------------------------------------------
V1_BASE_URL: str = os.environ.get("SUPPA_V1_BASE_URL", "https://sp.modern-expo.com").rstrip("/")
V1_API_KEY: str = os.environ.get("SUPPA_V1_API_KEY") or os.environ.get("SUPPA_V1_TOKEN") or ""
V1_ACCESS_TOKEN: str = os.environ.get("SUPPA_V1_ACCESS_TOKEN") or ""

# ---------------------------------------------------------------------------
# MCP transport — stdio (default, for Claude/VS Code) or http (standalone service)
# ---------------------------------------------------------------------------
# Valid values: "stdio", "http" (alias for "streamable-http"), "sse".
TRANSPORT: str = (os.environ.get("SUPPA_MCP_TRANSPORT") or "stdio").strip().lower()
# Bind address for HTTP transport. Keep 127.0.0.1 unless you add authentication —
# the HTTP endpoint exposes every tool to anyone who can reach the port.
HOST: str = os.environ.get("SUPPA_MCP_HOST", "127.0.0.1")
PORT: int = int(os.environ.get("SUPPA_MCP_PORT", "8000"))


def masked_key(value: str = "") -> str:
    """Return a masked preview of a secret for safe logging."""
    secret = value or API_KEY
    if not secret:
        return "(not set)"
    if len(secret) <= 12:
        return "set"
    return f"{secret[:6]}…{secret[-4:]} (len={len(secret)})"

