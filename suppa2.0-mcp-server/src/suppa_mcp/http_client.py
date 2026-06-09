"""Shared HTTP client for the Suppa REST API."""

import json
import urllib.request
import urllib.error
from typing import Any

from suppa_mcp import tenants
from suppa_mcp.tenants import TenantContext


def _headers(ctx: TenantContext, token: str, extra: dict | None = None) -> dict[str, str]:
    h = {
        "Authorization": f"Bearer {token}",
        "Accept": "application/json, text/plain, */*",
        "x-current-language": ctx.lang,
        "x-timezone": ctx.tz,
        "x-view-mode": "view",
    }
    # The platform authenticates the browser via the accessToken cookie (its
    # preferred path). Send it only for JWTs — putting a non-JWT API key in the
    # cookie can make the server reject it, so those keep the Bearer-only path.
    if token.count(".") == 2:
        h["Cookie"] = f"accessToken={token}"
    if extra:
        h.update(extra)
    return h


def _no_token_error(ctx: TenantContext) -> RuntimeError:
    return RuntimeError(
        f"No Suppa credentials for tenant '{ctx.host}'. "
        "Set SUPPA_API_KEY (env/.env) or authenticate with suppa_login."
    )


# Keys a paginated envelope wraps its payload under, and the only sibling keys
# such an envelope may carry. The Suppa data endpoints return bare lists today,
# so this is a forward-compatible safety net — and it must NEVER strip a real
# record that merely happens to own a field called "data" (e.g. a Form).
_ENVELOPE_KEYS = ("data", "rows", "items", "result")
_ENVELOPE_META_KEYS = frozenset({
    "total", "count", "totalCount", "limit", "offset",
    "page", "pages", "pageCount", "totalPages", "hasMore", "hasNext",
})


def _unwrap_envelope(result):
    """Return the inner payload iff ``result`` is a pagination envelope.

    An envelope is a dict with exactly one recognised wrapper key holding a
    **list**, whose only other keys are pagination metadata. Anything else
    (a real record, a schema object) is returned unchanged.

    The wrapper value must be a list: pagination envelopes always wrap a list of
    rows, whereas a real record may legitimately own a *dict* under ``data`` (a
    Form's ``data`` object, say). Unwrapping a dict value would silently replace
    the record with its inner field — so we only unwrap lists.
    """
    if not isinstance(result, dict):
        return result
    for key in _ENVELOPE_KEYS:
        if key in result and isinstance(result[key], list):
            if set(result) - {key} <= _ENVELOPE_META_KEYS:
                return result[key]
    return result


def _send_with_reauth(ctx, build_headers, method, url, data, timeout, *, unwrap: bool) -> Any:
    """Send the request; on HTTP 401 refresh the token once and retry.

    A 401 means the access token is invalid regardless of what our local clock
    thought — so we force a refresh and retry exactly once before surfacing the
    error. This makes requests resilient to clock skew and server-side early
    token invalidation, on top of the proactive ``ensure_valid`` refresh.
    """
    for attempt in (0, 1):
        token = ctx.get_token()
        if not token:
            raise _no_token_error(ctx)
        req = urllib.request.Request(url, data=data, headers=build_headers(token), method=method)
        try:
            with urllib.request.urlopen(req, timeout=timeout) as resp:
                raw = resp.read().decode("utf-8")
                if not raw or not raw.strip():
                    return None
                result = json.loads(raw)
                return _unwrap_envelope(result) if unwrap else result
        except urllib.error.HTTPError as e:
            if e.code == 401 and attempt == 0 and tenants.reauth(ctx):
                continue  # token refreshed — retry once
            error_body = ""
            try:
                error_body = e.read().decode("utf-8", errors="replace")
            except Exception:
                pass
            if e.code == 401:
                raise RuntimeError(
                    f"HTTP 401 for tenant '{ctx.host}': session could not be refreshed. "
                    f"Run suppa_login. {error_body}"
                ) from e
            raise RuntimeError(f"HTTP {e.code} {e.reason}: {error_body}") from e
        except urllib.error.URLError as e:
            raise RuntimeError(f"Connection error: {e.reason}") from e


def make_request(
    method: str,
    path: str,
    body: Any = None,
    *,
    timeout: int = 60,
    extra_headers: dict | None = None,
) -> Any:
    """Make an HTTP request to the active tenant's Suppa API. Returns parsed JSON or None."""
    ctx = tenants.current()
    tenants.ensure_valid(ctx)
    url = f"{ctx.base_url}{path}" if path.startswith("/") else path

    data = None
    extra = dict(extra_headers or {})
    if body is not None:
        data = json.dumps(body, ensure_ascii=False).encode("utf-8")
        extra["Content-Type"] = "application/json; charset=UTF-8"

    return _send_with_reauth(
        ctx, lambda t: _headers(ctx, t, extra), method, url, data, timeout, unwrap=True
    )


def make_request_raw_bytes(
    method: str,
    path: str,
    data: bytes,
    content_type: str,
    *,
    timeout: int = 120,
) -> Any:
    """Make a raw-bytes request (for multipart uploads)."""
    ctx = tenants.current()
    tenants.ensure_valid(ctx)
    url = f"{ctx.base_url}{path}" if path.startswith("/") else path

    return _send_with_reauth(
        ctx, lambda t: _headers(ctx, t, {"Content-Type": content_type}),
        method, url, data, timeout, unwrap=False,
    )


# ---------------------------------------------------------------------------
# High-level entity helpers
# ---------------------------------------------------------------------------

def data_url(entity: str, action: str) -> str:
    return f"/api/core/data/{entity}/{action}"


def custom_order_url(entity: str) -> str:
    return f"/api/core/data/custom-order/{entity}"


def search_entity(
    entity: str,
    filters: list | None = None,
    fields: dict | None = None,
    limit: int = 50,
    offset: int = 0,
    order_by: list | None = None,
    search_value: str = "",
) -> list:
    body = {
        "conditions": {"operator": "and", "filters": filters if filters is not None else []},
        "fields": fields or {"id": True},
        "limit": limit,
        "offset": offset,
        "orderBy": order_by if order_by is not None else [{"field": "createdAt", "order": "desc"}],
        "searchValue": search_value,
        "getAccessByFields": True,
        "includeDeletedRelations": False,
    }
    result = make_request("POST", data_url(entity, "search"), body)
    return result if isinstance(result, list) else []


def select_entity(
    entity: str,
    filters: list,
    fields: dict | None = None,
) -> dict | None:
    body = {
        "conditions": {"operator": "and", "filters": filters},
        "fields": fields or {"id": True},
        "getAccessByFields": True,
        "includeDeletedRelations": False,
    }
    result = make_request("POST", data_url(entity, "select") + "?markAsView=false", body)
    # The select endpoint returns a list of matching rows; return the first.
    if isinstance(result, list):
        return result[0] if result else None
    return result if isinstance(result, dict) else None


def insert_entity(entity: str, fields_list: list[dict], returning: dict | None = None) -> list:
    body: dict[str, Any] = {"fields": fields_list}
    if returning:
        body["returning"] = returning
    result = make_request("POST", data_url(entity, "insert"), body)
    return result if isinstance(result, list) else [result] if result else []


def update_entity(entity: str, instance_id: int, fields: dict) -> Any:
    body = {"fields": fields}
    return make_request("POST", data_url(entity, "update") + f"/{instance_id}", body)


def remove_entity(entity: str, filters: list) -> Any:
    body = {"conditions": {"operator": "and", "filters": filters}}
    return make_request("POST", data_url(entity, "remove"), body)
