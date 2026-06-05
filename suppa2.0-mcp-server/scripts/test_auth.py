"""Offline tests for the multi-tenant auth layer.

No network, no keychain, no pytest — runs anywhere Python does:

    python scripts/test_auth.py

Exercises token parsing, refresh (rotation / skip / relogin / force), the
401-retry path, tenant resolution, host-keyed registry (incl. legacy
migration), and the JWT-only cookie rule.
"""

import base64
import json
import os
import sys
import tempfile
import time
import urllib.error

# Make src importable and isolate the registry to a temp dir.
_ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, os.path.join(_ROOT, "src"))
os.environ["SUPPA_MCP_HOME"] = tempfile.mkdtemp(prefix="suppa-test-")
os.environ.setdefault("SUPPA_BASE_URL", "https://modern.suppa.me")
os.environ.setdefault("SUPPA_API_KEY", "")  # default tenant unauthenticated unless overridden

from suppa_mcp import auth, http_client, registry, store, tenants  # noqa: E402
from suppa_mcp.store import Credentials  # noqa: E402

_results = []


def check(name, cond):
    _results.append((name, bool(cond)))
    print(("PASS" if cond else "FAIL"), "-", name)


def jwt(exp_epoch):
    """Build a syntactically valid (unsigned) JWT carrying an exp claim."""
    payload = base64.urlsafe_b64encode(json.dumps({"exp": int(exp_epoch)}).encode()).decode().rstrip("=")
    return f"hdr.{payload}.sig"


# In-memory keychain so tests don't touch the OS store.
_MEM = {}
store.load = lambda host: _MEM.get(host)
store.save = lambda host, creds: _MEM.__setitem__(host, creds)
store.delete = lambda host: (_MEM.pop(host, None) is not None)
store.available = lambda: True


def reset():
    _MEM.clear()
    p = registry._path()
    if p.is_file():
        p.unlink()


# --------------------------------------------------------------------------
# Token helpers
# --------------------------------------------------------------------------

def test_token_helpers():
    far = time.time() + 10_000
    check("jwt_exp reads exp", abs(auth.jwt_exp(jwt(far)) - int(far)) < 1)
    check("jwt_exp bad token -> 0", auth.jwt_exp("not-a-jwt") == 0.0)
    check("iso_to_epoch parses", auth._iso_to_epoch("2026-06-14T08:11:51+00:00") > 0)

    body = {
        "access": {"token": "A", "expiredAt": "2099-01-01T00:00:00+00:00"},
        "refresh": {"token": "R", "expiredAt": "2099-01-10T00:00:00+00:00"},
    }
    c = auth._extract_credentials(body, [])
    check("extract nested access/refresh", c.access_token == "A" and c.refresh_token == "R")
    check("extract sets expiries", c.access_exp > 0 and c.refresh_exp > 0)

    c2 = auth._extract_credentials({}, ["accessToken=AA; Path=/; HttpOnly", "refreshToken=RR; Path=/"])
    check("extract cookie fallback", c2.access_token == "AA" and c2.refresh_token == "RR")


# --------------------------------------------------------------------------
# Refresh
# --------------------------------------------------------------------------

class Ctx:
    host = "testing.modern.me"
    base_url = "https://testing.modern.me"


def test_refresh_rotation():
    reset()
    store.save(Ctx.host, Credentials("old", "oldR", time.time() - 1, time.time() + 9e8))
    seen = {}

    def fake_post(url, cookie="", body=None, timeout=60):
        seen["url"], seen["cookie"] = url, cookie
        return (
            {"access": {"token": "NA", "expiredAt": "2099-01-01T00:00:00+00:00"},
             "refresh": {"token": "NR", "expiredAt": "2099-01-10T00:00:00+00:00"}},
            [],
        )

    auth._post = fake_post
    tenants.ensure_valid(Ctx())  # goes through maybe_refresh
    new = store.load(Ctx.host)
    check("refresh hits refresh endpoint", seen["url"].endswith(auth.REFRESH_PATH))
    check("refresh sends refreshToken cookie", seen["cookie"] == "refreshToken=oldR")
    check("refresh rotates access", new.access_token == "NA")
    check("refresh rotates refresh", new.refresh_token == "NR")


def test_refresh_skips_when_valid():
    reset()
    store.save(Ctx.host, Credentials("a", "r", time.time() + 9999, time.time() + 99999))
    calls = {"n": 0}
    auth._post = lambda *a, **k: calls.__setitem__("n", calls["n"] + 1) or ({}, [])
    tenants.ensure_valid(Ctx())
    check("no refresh when access valid", calls["n"] == 0)


def test_relogin_required():
    reset()
    store.save(Ctx.host, Credentials("a", "r", time.time() - 1, time.time() - 1))
    try:
        tenants.ensure_valid(Ctx())
        check("ReloginRequired on dead refresh", False)
    except auth.ReloginRequired:
        check("ReloginRequired on dead refresh", True)


def test_no_session_noop():
    reset()
    calls = {"n": 0}
    auth._post = lambda *a, **k: calls.__setitem__("n", calls["n"] + 1) or ({}, [])
    tenants.ensure_valid(Ctx())  # nothing stored
    check("no-op when no session", calls["n"] == 0)


def test_force_refresh():
    reset()
    store.save(Ctx.host, Credentials("a", "r", time.time() + 9999, time.time() + 99999))
    auth._post = lambda *a, **k: (
        {"access": {"token": "FA", "expiredAt": "2099-01-01T00:00:00+00:00"},
         "refresh": {"token": "FR", "expiredAt": "2099-01-10T00:00:00+00:00"}}, [])
    ok = auth.force_refresh(Ctx())
    check("force_refresh succeeds even when 'valid'", ok and store.load(Ctx.host).access_token == "FA")

    reset()
    store.save(Ctx.host, Credentials("a", "r", time.time() - 1, time.time() - 1))
    check("force_refresh fails on dead refresh", auth.force_refresh(Ctx()) is False)


# --------------------------------------------------------------------------
# 401 retry in http_client
# --------------------------------------------------------------------------

def test_401_retry():
    reset()
    tenants.set_active(tenants._context_for(Ctx.base_url, Ctx.host, env_fallback=""))
    store.save(Ctx.host, Credentials(jwt(time.time() + 9999), "r", time.time() + 9999, time.time() + 99999))

    state = {"calls": 0}

    class FakeResp:
        def __enter__(self): return self
        def __exit__(self, *a): return False
        def read(self): return b'{"ok":true}'

    def fake_urlopen(req, timeout=60):
        state["calls"] += 1
        if state["calls"] == 1:
            raise urllib.error.HTTPError(req.full_url, 401, "Unauthorized", {}, None)
        return FakeResp()

    refreshed = {"n": 0}
    orig_reauth = tenants.reauth
    tenants.reauth = lambda ctx: (refreshed.__setitem__("n", refreshed["n"] + 1) or True)
    orig_urlopen = http_client.urllib.request.urlopen
    http_client.urllib.request.urlopen = fake_urlopen
    try:
        out = http_client.make_request("POST", "/api/x", {"a": 1})
        check("401 triggers one reauth", refreshed["n"] == 1)
        check("request retried after refresh", state["calls"] == 2 and out == {"ok": True})
    finally:
        http_client.urllib.request.urlopen = orig_urlopen
        tenants.reauth = orig_reauth
        tenants.set_active(tenants._default_context())


# --------------------------------------------------------------------------
# Headers: cookie only for JWTs
# --------------------------------------------------------------------------

def test_header_cookie_rule():
    ctx = tenants.current()
    hj = http_client._headers(ctx, "aaa.bbb.ccc")
    ha = http_client._headers(ctx, "sk_live_nodots")
    check("JWT gets accessToken cookie", "Cookie" in hj)
    check("API key gets NO cookie", "Cookie" not in ha)
    check("both get Bearer", hj["Authorization"].startswith("Bearer ") and ha["Authorization"].startswith("Bearer "))


# --------------------------------------------------------------------------
# Resolution + registry
# --------------------------------------------------------------------------

def test_resolution_and_registry():
    reset()
    tenants.register("https://testing.modern.me", "testing.modern.me")
    check("register stores host-keyed", "testing.modern.me" in registry.load())

    check("resolve by host", tenants.resolve("testing.modern.me")[1] == "testing.modern.me")
    check("resolve by alias", tenants.resolve("testing")[1] == "testing.modern.me")
    check("resolve full URL", tenants.resolve("https://new.modern.me")[1] == "new.modern.me")
    check("resolve bare host", tenants.resolve("foo.bar.me")[0] == "https://foo.bar.me")
    check("resolve unknown bare word -> None", tenants.resolve("nope") is None)
    check("resolve default alias", tenants.resolve("default")[1] == "modern.suppa.me")

    # Cross-domain same first label must not collide.
    tenants.register("https://testing.other.com", "testing.other.com")
    reg = registry.load()
    check("no alias collision across domains", "testing.modern.me" in reg and "testing.other.com" in reg)


def test_legacy_registry_migration():
    reset()
    # Write the old alias-keyed shape and confirm load() normalizes it.
    registry.save({"prod": {"host": "prod.modern.me", "base_url": "https://prod.modern.me"}})
    reg = registry.load()
    check("legacy alias-keyed normalized to host-keyed",
          "prod.modern.me" in reg and reg["prod.modern.me"]["alias"] == "prod")


def test_diagnostics():
    reset()
    tenants.register("https://testing.modern.me", "testing.modern.me")
    store.save("testing.modern.me", Credentials(jwt(time.time() + 9999), "r",
                                                time.time() + 9999, time.time() + 99999))

    # Patch the connectivity probe's underlying call.
    from suppa_mcp.tools import entity
    orig = entity.list_entities
    entity.list_entities = lambda search="": '[{"id":1},{"id":2}]'
    try:
        report = json.loads(tenants.diagnostics(deep=True))
    finally:
        entity.list_entities = orig

    env = report["environment"]
    check("diagnostics reports environment", "keychain_available" in env and "login_origin" in env)
    check("diagnostics lists default + registered", report["summary"]["total"] == 2)
    row = next(t for t in report["tenants"] if t["host"] == "testing.modern.me")
    check("diagnostics probes tenant connectivity", row["connectivity"]["ok"] is True)
    check("diagnostics counts entities", row["connectivity"]["entities_visible"] == 2)

    # Non-deep skips connectivity.
    shallow = json.loads(tenants.diagnostics(deep=False))
    check("non-deep skips connectivity", "connectivity" not in shallow["tenants"][0])


def main():
    for fn in [
        test_token_helpers, test_refresh_rotation, test_refresh_skips_when_valid,
        test_relogin_required, test_no_session_noop, test_force_refresh, test_401_retry,
        test_header_cookie_rule, test_resolution_and_registry, test_legacy_registry_migration,
        test_diagnostics,
    ]:
        fn()
    passed = sum(1 for _, ok in _results if ok)
    total = len(_results)
    print(f"\n{passed}/{total} checks passed")
    sys.exit(0 if passed == total else 1)


if __name__ == "__main__":
    main()
