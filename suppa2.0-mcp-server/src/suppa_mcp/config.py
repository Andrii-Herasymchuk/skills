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


def _load_env_file(path: Path) -> None:
    """Import SUPPA_*-prefixed keys from one .env file into the process env.

    Only SUPPA_* keys are loaded: the walk-up search can land on an unrelated
    project's .env, and importing its entire contents would both leak that
    project's secrets into this process and let foreign variables silently
    reconfigure the server. Real env vars always win over the file.
    """
    with open(path, encoding="utf-8") as f:
        for line in f:
            line = line.strip()
            if not line or line.startswith("#") or "=" not in line:
                continue
            key, _, value = line.partition("=")
            key = key.strip()
            value = value.strip().strip("\"'")
            if key.startswith("SUPPA_") and key not in os.environ:
                os.environ[key] = value


def _load_dotenv() -> None:
    """Minimal .env loader — no external dependency. First match wins."""
    for candidate in _candidate_env_files():
        if candidate.is_file():
            _load_env_file(candidate)
            break


_load_dotenv()

BASE_URL: str = os.environ.get("SUPPA_BASE_URL", "https://modern.suppa.me").rstrip("/")
API_KEY: str = os.environ.get("SUPPA_API_KEY") or os.environ.get("SUPPA_TOKEN") or ""
LANG: str = os.environ.get("SUPPA_LANG", "en")
TZ: str = os.environ.get("SUPPA_TZ", "Europe/Kyiv")
TASKS_ENTITY_ID: int = int(os.environ.get("SUPPA_TASKS_ENTITY_ID", "37"))

# Default per-request timeout (seconds); uploads use at least 120s.
HTTP_TIMEOUT: int = int(os.environ.get("SUPPA_HTTP_TIMEOUT", "60"))
# When truthy, log each request line (method, URL, status, duration) to stderr.
DEBUG: bool = os.environ.get("SUPPA_MCP_DEBUG", "").lower() in ("1", "true", "yes")

# ---------------------------------------------------------------------------
# Suppa 1.0 (source platform) — used by the migration connector
# ---------------------------------------------------------------------------
V1_BASE_URL: str = os.environ.get("SUPPA_V1_BASE_URL", "https://sp.modern-expo.com").rstrip("/")
V1_API_KEY: str = os.environ.get("SUPPA_V1_API_KEY") or os.environ.get("SUPPA_V1_TOKEN") or ""
V1_ACCESS_TOKEN: str = os.environ.get("SUPPA_V1_ACCESS_TOKEN") or ""

# ---------------------------------------------------------------------------
# Google login (browser loopback) — used by suppa_login
# ---------------------------------------------------------------------------
# Shared across all tenants (the Suppa product's Google OAuth client). The
# loopback origin http://localhost:<LOGIN_PORT> must be added to this client's
# "Authorized JavaScript origins" in Google Cloud for the in-browser flow.
GOOGLE_CLIENT_ID: str = os.environ.get(
    "SUPPA_GOOGLE_CLIENT_ID",
    "294101885657-gl7ee19of4e2h5g8fj99q21ct74l0etg.apps.googleusercontent.com",
)
LOGIN_PORT: int = int(os.environ.get("SUPPA_MCP_LOGIN_PORT", "8080"))


def masked_key(value: str = "") -> str:
    """Return a masked preview of a secret for safe logging."""
    secret = value or API_KEY
    if not secret:
        return "(not set)"
    if len(secret) <= 12:
        return "set"
    return f"{secret[:6]}…{secret[-4:]} (len={len(secret)})"

