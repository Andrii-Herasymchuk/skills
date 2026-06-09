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
    check("iso_to_epoch treats naive as UTC",
          abs(auth._iso_to_epoch("2026-06-14T08:11:51") - auth._iso_to_epoch("2026-06-14T08:11:51+00:00")) < 1)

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


def test_active_tenant_persists_across_calls():
    """The active tenant must survive across separate tool invocations.

    FastMCP runs each sync tool in its own worker thread, so the active tenant
    must live in process-global state, not a ContextVar (which is per-thread and
    would reset to the env default on the next call — the bug this guards). We
    reproduce that dispatch by switching tenants in one worker thread and reading
    it back from a different one.
    """
    import concurrent.futures as cf

    reset()
    tenants.set_active(tenants._default_context())  # start at the env default

    # suppa_use_tenant runs in worker thread A.
    with cf.ThreadPoolExecutor(max_workers=1) as ex:
        switched = json.loads(ex.submit(tenants.use_tenant, "https://testing.stage.suppa.me").result())
    check("use_tenant activates the requested tenant", switched["host"] == "testing.stage.suppa.me")

    # A later tool call runs in a *different* worker thread B — it must still see it.
    with cf.ThreadPoolExecutor(max_workers=1) as ex:
        host_after = ex.submit(lambda: tenants.current().host).result()
    check("active tenant persists into the next tool call", host_after == "testing.stage.suppa.me")
    check("active tenant persists in the main thread", tenants.current().host == "testing.stage.suppa.me")

    tenants.set_active(tenants._default_context())  # don't leak into later tests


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


# --------------------------------------------------------------------------
# Envelope unwrap (must not strip real records with a 'data'/'result' field)
# --------------------------------------------------------------------------

def test_unwrap_envelope():
    u = http_client._unwrap_envelope
    # Bare list / non-dict pass through untouched.
    check("unwrap leaves list", u([1, 2, 3]) == [1, 2, 3])
    # Genuine paginated envelope -> inner payload.
    check("unwrap envelope data+meta", u({"data": [1, 2], "total": 2, "limit": 20}) == [1, 2])
    check("unwrap envelope rows", u({"rows": [{"id": 1}], "totalCount": 1}) == [{"id": 1}])
    # Real record that merely owns a 'data' field must be returned intact
    # (this is the Forms case the old <=3 heuristic would have corrupted).
    form = {"id": 7, "name": "F", "data": {"formShema": []}}
    check("unwrap keeps record with data field", u(form) == form)
    # Wrapper key present but a non-meta sibling -> not an envelope.
    check("unwrap keeps dict with foreign sibling",
          u({"data": [1], "name": "x"}) == {"data": [1], "name": "x"})
    # A wrapper key holding a DICT (not a list) is a real record, never an
    # envelope — pagination always wraps a list. (Closes the lone-{data:{}} strip.)
    check("unwrap keeps lone dict-valued data record", u({"data": {"x": 1}}) == {"data": {"x": 1}})
    check("unwrap keeps dict-valued data + meta",
          u({"data": {"x": 1}, "total": 1}) == {"data": {"x": 1}, "total": 1})


# --------------------------------------------------------------------------
# count_tasks pages ids (no native count / aggregates on the platform)
# --------------------------------------------------------------------------

def test_count_tasks_paging():
    from suppa_mcp.tools import tasks

    orig = tasks.search_entity
    calls = {"n": 0}

    # 250 matching rows over a page size of 200 -> two pages (200 + 50).
    def fake_search(entity, filters, fields, limit, offset=0, search_value=""):
        calls["n"] += 1
        remaining = max(0, 250 - offset)
        return [{"id": i} for i in range(min(limit, remaining))]

    tasks.search_entity = fake_search
    try:
        out = json.loads(tasks.count_tasks())
    finally:
        tasks.search_entity = orig
    check("count_tasks counts across pages", out.get("count") == 250)
    check("count_tasks stops on short page", calls["n"] == 2 and "capped" not in out)


# --------------------------------------------------------------------------
# Block content healing: \uXXXX-escaped text from ensure_ascii clients
# --------------------------------------------------------------------------

def test_block_unicode_healing():
    from suppa_mcp.tools import docs
    from suppa_mcp.utils import unescape_unicode

    # Inputs are genuine \uXXXX literal runs (the bug, written with doubled
    # backslashes); expected outputs are real chars: en-dash, guillemets, emoji.
    escaped = "\\u041e\\u043d\\u043e (R1\\u2013R6) \\u00abx\\u00bb \\ud83d\\udca1"
    check("healer decodes \\uXXXX incl. surrogate pair", unescape_unicode(escaped) == "Оно (R1–R6) «x» 💡")
    check("healer idempotent on real text", unescape_unicode("Оно «x» 💡") == "Оно «x» 💡")
    check("healer keeps non-escape backslash", unescape_unicode("C:\\users\\n") == "C:\\users\\n")
    check("healer leaves lone surrogate", unescape_unicode("\\ud83d nope") == "\\ud83d nope")
    check("healer no-op on plain ascii", unescape_unicode("hello") == "hello")
    # \UXXXXXXXX can exceed the Unicode range — must not crash, left untouched.
    check("healer leaves out-of-range \\U untouched", unescape_unicode("\\U00110000") == "\\U00110000")
    check("healer leaves huge \\U untouched", unescape_unicode("x\\UFFFFFFFFy") == "x\\UFFFFFFFFy")

    # Prose block heals; code block keeps the \u literal verbatim.
    bj = json.dumps([{"type": "callout", "title": "\\u041e\\u043a"}], ensure_ascii=False)
    check("callout block healed", docs._blocks_from_json(1, bj)[0]["properties"]["title"] == "<p>Ок</p>")
    code_bj = json.dumps([{"type": "code", "title": "x=\\u0041"}], ensure_ascii=False)
    check("code block left verbatim", "\\u0041" in docs._blocks_from_json(1, code_bj)[0]["properties"]["title"])
    # Explicit-properties path heals the title too (non-code).
    ep = json.dumps([{"type": "text", "properties": {"title": "<p>\\u0410</p>"}}], ensure_ascii=False)
    check("explicit-properties title healed", docs._blocks_from_json(1, ep)[0]["properties"]["title"] == "<p>А</p>")


# --------------------------------------------------------------------------
# Block read order: must use the #custom_order orderBy + flatten the tree
# --------------------------------------------------------------------------

def test_block_custom_order_read():
    from suppa_mcp.tools import docs

    captured = {}
    # Top-level [X(children X1,X2), Y]; flatten must be depth-first, children dropped.
    tree = [
        {"id": 10, "properties": {"title": "<p>X</p>"}, "children": [
            {"id": 11, "properties": {"title": "<p>X1</p>"}, "children": []},
            {"id": 12, "properties": {"title": "<p>X2</p>"}, "children": []},
        ]},
        {"id": 20, "properties": {"title": "<p>Y</p>"}, "children": []},
    ]
    orig = docs.make_request
    docs.make_request = lambda method, path, body=None, **k: captured.update(path=path, body=body) or tree
    try:
        rows = docs._fetch_blocks(77)
    finally:
        docs.make_request = orig

    ob = captured["body"]["orderBy"][0]
    check("fetch uses #custom_order function", ob.get("function") == "#custom_order" and ob.get("args") == [77])
    filters = captured["body"]["conditions"]["filters"]
    check("fetch filters page.id", any(f.get("field") == "page.id" and f.get("value") == 77 for f in filters))
    check("fetch filters parent IS null", any(f.get("field") == "parent" and f.get("value") is None for f in filters))
    check("fetch hits the select endpoint", "/PageBlocks/select" in captured["path"])
    check("flatten is depth-first in order", [r["id"] for r in rows] == [10, 11, 12, 20])
    check("flatten drops nested children arrays", all("children" not in r for r in rows))


# --------------------------------------------------------------------------
# Approval gate on delete/update tools (human-in-the-loop)
# --------------------------------------------------------------------------

def test_confirm_gate():
    import suppa_mcp.server as srv
    from suppa_mcp.tools import entity, tasks, docs, forms

    # delete_record: without confirm -> confirmation_required, impl NOT called.
    called = {"n": 0}
    orig = entity.delete_record
    entity.delete_record = lambda *a, **k: called.__setitem__("n", called["n"] + 1) or "[]"
    try:
        g = json.loads(srv.suppa_delete_record("Widget", 5))
        check("delete_record gated without confirm", g.get("status") == "confirmation_required")
        check("gated delete performs nothing", called["n"] == 0)
        check("gate names the target", g.get("target") == {"entity": "Widget", "record_id": 5})
        srv.suppa_delete_record("Widget", 5, confirm=True)
        check("delete_record runs with confirm=true", called["n"] == 1)
    finally:
        entity.delete_record = orig

    # update_record gate carries the proposed changes.
    orig2 = entity.update_record
    entity.update_record = lambda *a, **k: "ok"
    try:
        g = json.loads(srv.suppa_update_record("Widget", 5, '{"note":"x"}'))
        check("update_record gated + shows changes",
              g.get("status") == "confirmation_required" and g.get("proposed_changes") == '{"note":"x"}')
    finally:
        entity.update_record = orig2

    # Representative gates across the other domains (task/doc/page/block/form).
    for tool_name, impl_mod, impl_name, call, target in [
        ("suppa_delete_task", tasks, "delete_task", lambda: srv.suppa_delete_task(931), {"task_id": 931}),
        ("suppa_delete_doc", docs, "delete_doc", lambda: srv.suppa_delete_doc(7), {"doc_id": 7}),
        ("suppa_delete_page", docs, "delete_page", lambda: srv.suppa_delete_page(8), {"page_id": 8}),
        ("suppa_delete_block", docs, "delete_block", lambda: srv.suppa_delete_block(9), {"block_id": 9}),
        ("suppa_update_form", forms, "update_form", lambda: srv.suppa_update_form(3, name="x"), {"form_id": 3}),
    ]:
        o = getattr(impl_mod, impl_name)
        setattr(impl_mod, impl_name, lambda *a, **k: "ok")
        try:
            g = json.loads(call())
            check(f"{tool_name} gated", g.get("status") == "confirmation_required" and g.get("target") == target)
        finally:
            setattr(impl_mod, impl_name, o)


# --------------------------------------------------------------------------
# Block read hardening + update_block code exemption
# --------------------------------------------------------------------------

def test_block_read_hardening():
    from suppa_mcp.tools import docs

    # _flatten_block_tree: non-list children ignored, non-dict skipped, ids de-duped.
    rows = [
        {"id": 1, "children": "#expand_tree(10)"},          # un-expanded sentinel -> not a list
        {"id": 2, "children": [{"id": 3, "children": []}]},
        {"id": 2, "children": []},                          # duplicate id -> dropped
        "not-a-dict",                                       # skipped, no crash
    ]
    flat = docs._flatten_block_tree(rows)
    check("flatten survives non-list children + non-dict", [r["id"] for r in flat] == [1, 2, 3])
    check("flatten de-dupes ids", [r["id"] for r in flat].count(2) == 1)

    # update_block heals a text block but leaves a code block's \u literal intact
    # (it looks up the block type, since the tool has no type arg).
    captured = {}
    orig_sel, orig_upd = docs.select_entity, docs.update_entity
    docs.update_entity = lambda ent, bid, fields: captured.update(fields=fields) or {}
    try:
        docs.select_entity = lambda ent, filt, fields: {"id": 1, "type": "code"}
        docs.update_block(1, title="x=\\u0041")
        check("update_block leaves code \\u literal", captured["fields"]["properties"]["title"] == "<p>x=\\u0041</p>")
        docs.select_entity = lambda ent, filt, fields: {"id": 2, "type": "text"}
        docs.update_block(2, title="\\u0410")
        check("update_block heals text block", captured["fields"]["properties"]["title"] == "<p>А</p>")
    finally:
        docs.select_entity, docs.update_entity = orig_sel, orig_upd


# --------------------------------------------------------------------------
# Entity builder request formats (match what the platform actually accepts)
# --------------------------------------------------------------------------

def test_entity_builder_formats():
    from suppa_mcp.tools import entity

    captured = []
    orig_mr, orig_ie = entity.make_request, entity.insert_entity
    entity.make_request = lambda method, path, body=None, **k: captured.append((method, path, body)) or {}
    entity.insert_entity = lambda ent, fields, returning=None: captured.append(("INSERT", ent, fields)) or [{}]
    try:
        entity.create_entity("Widget", "Widget", "title")
        entity.add_field("Widget", "owner", "relation", relation_entity="Users")
        entity.add_enum_values("Widget.kind", "a,b")
    finally:
        entity.make_request, entity.insert_entity = orig_mr, orig_ie

    ce = captured[0][2]
    check("create_entity i18n title object", isinstance(ce.get("title"), dict) and ce["title"]["en"] == "Widget")
    check("create_entity sends fields array", ce.get("fields") == [])

    method, path, af = captured[1]
    check("add_field path is /builder/{Entity}/add-fields", path == "/api/core/builder/Widget/add-fields")
    check("add_field body is a bare array", isinstance(af, list) and af[0]["name"] == "owner")
    check("add_field relation -> many-to-one", af[0]["type"] == "many-to-one")
    check("add_field relation uses relationTarget", af[0].get("relationTarget") == "Users")
    check("add_field no legacy entityName/relationEntity wrapper",
          "relationEntity" not in af[0])

    en = captured[2]
    check("add_enum_values uses insert action (not data-bulk)", en[0] == "INSERT" and en[1] == "Enums")
    check("add_enum_values sends qualified name + batch",
          len(en[2]) == 2 and en[2][0]["name"] == "Widget.kind" and en[2][0]["value"] == "a")


# --------------------------------------------------------------------------
# Migration name normalization (entities PascalCase, fields camelCase, semantics)
# --------------------------------------------------------------------------

def test_name_map():
    from suppa_mcp.tools import name_map as nm

    check("entity PascalCase", nm.normalize_entity_name("NPS_Types_problems") == "NpsTypesProblems")
    check("entity semantic rename", nm.normalize_entity_name("zakaz") == "Order")
    check("entity semantic in token", nm.normalize_entity_name("zakaz_pozicii") == "OrderPozicii")
    check("field camelCase", nm.normalize_field_name("CompanyName") == "companyName")
    check("field from snake", nm.normalize_field_name("order_processing_rating") == "orderProcessingRating")
    check("cyrillic transliterated", nm.normalize_field_name("Найменування") == "naimenuvannia")
    check("field semantic rename", nm.normalize_field_name("summa") == "amount")


# --------------------------------------------------------------------------
# Migration type mapping (real 2.0 types; no fake date/richtext/etc.)
# --------------------------------------------------------------------------

def test_migrate_type_map():
    from suppa_mcp.tools import migrate as mg

    check("String -> text", mg._map_type("String", "String") == "text")
    check("MultilingualString -> multi-language", mg._map_type("String", "MultilingualString") == "multi-language")
    check("DateTime -> timestamp", mg._map_type("DateTime", None) == "timestamp")
    check("date sub_type flagged", mg._date_sub_type("DateTime", "Date") == "date")
    check("datetime no sub_type", mg._date_sub_type("DateTime", None) is None)
    check("custom_enum -> enum", mg._map_type("custom_enum", None) == "enum")
    check("attachment -> file", mg._map_type("attachment", None) == "file")
    check("Float -> numeric", mg._map_type("Float", None) == "numeric")
    check("unknown -> None", mg._map_type("GeoPoint", None) is None)
    check("relation sub_type maps", mg._RELATION_MAP.get("many-to-many") == "many-to-many")


# --------------------------------------------------------------------------
# File attachments: filename sanitisation + generic attach-to-record logic
# --------------------------------------------------------------------------

def test_attachment_filename_safety():
    from suppa_mcp import utils

    # CR/LF stripped (no header injection), quote/backslash escaped.
    evil = utils._content_disposition_filename('a";\r\nX-Inject: 1\\b.txt')
    check("filename strips CRLF", "\r" not in evil and "\n" not in evil)
    check("filename escapes quote+backslash", 'filename="a\\";X-Inject: 1\\\\b.txt"' in evil)
    check("filename no injected header survives", "\r\nX-Inject" not in evil)

    # Non-ASCII name is KEPT verbatim in filename= (server reads it as UTF-8) and
    # ALSO gets an RFC 5987 filename* — never replaced with '?'.
    uni = utils._content_disposition_filename("звіт.pdf")
    check("non-ascii filename kept verbatim", 'filename="звіт.pdf"' in uni)
    check("non-ascii filename has filename*", "filename*=UTF-8''" in uni)


def test_build_file_upload(tmp=None):
    from suppa_mcp import utils

    path = os.path.join(os.environ["SUPPA_MCP_HOME"], "att.txt")
    with open(path, "wb") as f:
        f.write(b"hello-bytes")
    meta = {"entityId": 9, "recordId": 1, "entityFieldName": "files", "entityName": "E", "type": None}
    body, ctype = utils.build_file_upload(meta, path)

    check("upload content-type is multipart", ctype.startswith("multipart/form-data; boundary="))
    # meta MUST be a plain form field (no Content-Type) or the server double-parses it.
    check("upload meta part is plain (no Content-Type)",
          b'name="meta"\r\n\r\n' in body and b'name="meta"\r\nContent-Type' not in body)
    check("upload carries file bytes", b"hello-bytes" in body)
    check("upload references field name in meta", b'"entityFieldName": "files"' in body)

    missing = False
    try:
        utils.build_file_upload(meta, path + ".nope")
    except FileNotFoundError:
        missing = True
    check("build_file_upload raises on missing file", missing)


def test_attach_file_to_record():
    from suppa_mcp.tools import entity

    path = os.path.join(os.environ["SUPPA_MCP_HOME"], "doc.pdf")
    with open(path, "wb") as f:
        f.write(b"%PDF-1.4 test")

    SCHEMAS = {
        "OneFile": {"id": 41, "fields": [
            {"name": "title", "type": "text"}, {"name": "scan", "type": "file"}]},
        "MultiFile": {"id": 42, "fields": [
            {"name": "a", "type": "file"}, {"name": "b", "type": "multi-file"}]},
        "NoFile": {"id": 43, "fields": [{"name": "title", "type": "text"}]},
    }
    captured = {}
    orig_mr, orig_raw = entity.make_request, entity.make_request_raw_bytes

    def fake_mr(method, path, body=None, **k):
        if path.startswith("/api/core/schema/"):
            return SCHEMAS.get(path.rsplit("/", 1)[1])
        return None  # entity id resolved from the schema dict, list not needed

    entity.make_request = fake_mr
    entity.make_request_raw_bytes = lambda m, p, b, c, **k: captured.update(
        method=m, path=p, ctype=c, body=b) or {"id": 777}
    try:
        # 1. single file field is auto-detected
        r1 = json.loads(entity.attach_file_to_record("OneFile", 5, path))
        check("attach auto-detects single file field", r1.get("field") == "scan" and r1.get("status") == "ok")
        check("attach posts to files/upload", captured["path"] == "/api/core/files/upload")
        check("attach meta uses resolved entityId", b'"entityId": 41' in captured["body"])

        # 2. multiple file fields -> must specify field_name
        r2 = json.loads(entity.attach_file_to_record("MultiFile", 5, path))
        check("attach refuses ambiguous file field", "multiple file fields" in r2.get("error", ""))
        r2b = json.loads(entity.attach_file_to_record("MultiFile", 5, path, "b"))
        check("attach honours explicit field_name", r2b.get("field") == "b")

        # 3. no file field -> clear error
        r3 = json.loads(entity.attach_file_to_record("NoFile", 5, path))
        check("attach reports no file field", "no file" in r3.get("error", "").lower())

        # 4. bogus explicit field_name rejected
        r4 = json.loads(entity.attach_file_to_record("OneFile", 5, path, "nope"))
        check("attach rejects unknown field_name", "does not exist" in r4.get("error", ""))

        # 5. missing file short-circuits before any HTTP
        r5 = json.loads(entity.attach_file_to_record("OneFile", 5, path + ".x"))
        check("attach reports missing file", "File not found" in r5.get("error", ""))
    finally:
        entity.make_request, entity.make_request_raw_bytes = orig_mr, orig_raw


def test_tasks_attach_delegates():
    """tasks.attach_file should delegate to the generic attach with Tasks/attachments."""
    from suppa_mcp.tools import tasks, entity

    calls = []
    orig = entity.attach_file_to_record
    entity.attach_file_to_record = lambda *a, **k: calls.append(a) or "{}"
    try:
        tasks.attach_file(99, "/tmp/x.png")
    finally:
        entity.attach_file_to_record = orig
    check("tasks.attach_file delegates to Tasks/attachments",
          calls and calls[0][0] == "Tasks" and calls[0][3] == "attachments")


def test_insert_block_response_guard():
    """insert_block must not crash on an empty/None or dict insert response."""
    from suppa_mcp.tools import docs

    orig = docs.make_request
    seen = {}
    def fake(method, path, body=None, **k):
        seen["path"] = path
        if "custom-order" in path:
            return None  # reorder response is ignored
        return seen["insert"]  # the insert response under test
    docs.make_request = fake
    try:
        seen["insert"] = None
        g = json.loads(docs.insert_block(68, '[{"type":"text","title":"x"}]', after_id=10))
        check("insert_block None response -> error, no crash", g.get("error", "").startswith("Insert returned no"))

        seen["insert"] = {"unexpected": "dict-without-id"}
        g = json.loads(docs.insert_block(68, '[{"type":"text","title":"x"}]', after_id=10))
        check("insert_block dict-without-id -> error, no crash", "no block ids" in g.get("error", ""))

        seen["insert"] = [{"id": 501, "type": "text"}, {"id": 502, "type": "text"}]
        g = json.loads(docs.insert_block(68, '[{"type":"text"},{"type":"text"}]', after_id=10))
        check("insert_block normal list -> ids", g.get("inserted_ids") == [501, 502])
    finally:
        docs.make_request = orig


def test_upload_size_guard():
    """build_file_upload caps size; attach_file_to_record reports it as a clean error."""
    from suppa_mcp import utils
    from suppa_mcp.tools import entity

    big = os.path.join(os.environ["SUPPA_MCP_HOME"], "big.bin")
    with open(big, "wb") as f:
        f.write(b"x" * 2048)

    orig_max = utils.MAX_UPLOAD_BYTES
    utils.MAX_UPLOAD_BYTES = 1024
    raised = False
    try:
        try:
            utils.build_file_upload({"a": 1}, big)
        except ValueError:
            raised = True
        check("build_file_upload raises on oversize", raised)

        # attach_file_to_record must turn that into a structured error, not throw.
        orig_mr, orig_raw = entity.make_request, entity.make_request_raw_bytes
        entity.make_request = lambda m, p, b=None, **k: {"id": 9, "fields": [{"name": "doc", "type": "file"}]}
        entity.make_request_raw_bytes = lambda *a, **k: (_ for _ in ()).throw(AssertionError("should not upload"))
        try:
            g = json.loads(entity.attach_file_to_record("E", 1, big))
            check("attach reports oversize as error (no upload, no throw)",
                  "Upload failed" in g.get("error", "") and "limit" in g.get("error", ""))
        finally:
            entity.make_request, entity.make_request_raw_bytes = orig_mr, orig_raw
    finally:
        utils.MAX_UPLOAD_BYTES = orig_max


def test_upload_error_contract():
    """A raised HTTP error during upload becomes a JSON error, not an exception."""
    from suppa_mcp.tools import entity

    f = os.path.join(os.environ["SUPPA_MCP_HOME"], "ok.txt")
    with open(f, "wb") as fh:
        fh.write(b"hi")
    orig_mr, orig_raw = entity.make_request, entity.make_request_raw_bytes
    entity.make_request = lambda m, p, b=None, **k: {"id": 9, "fields": [{"name": "doc", "type": "file"}]}
    def boom(*a, **k):
        raise RuntimeError("HTTP 413 Payload Too Large")
    entity.make_request_raw_bytes = boom
    try:
        g = json.loads(entity.attach_file_to_record("E", 1, f))
        check("upload HTTP error -> structured JSON error", "Upload failed: HTTP 413" in g.get("error", ""))
        check("upload error keeps context", g.get("field") == "doc" and g.get("record_id") == 1)
    finally:
        entity.make_request, entity.make_request_raw_bytes = orig_mr, orig_raw


def test_resolve_case_insensitive():
    """resolve() matches a registered host/alias regardless of case (no dup tenant)."""
    reset()
    registry.add("testing.modern.me", "testing", "https://testing.modern.me")
    for variant in ("TESTING", "Testing", "Testing.Modern.Me", "TESTING.MODERN.ME"):
        r = tenants.resolve(variant)
        ok = r is not None and r[1] == "testing.modern.me" and r[0] == "https://testing.modern.me"
        check(f"resolve('{variant}') -> canonical host", ok)
    # A bare unknown host still normalises to lower-case.
    r = tenants.resolve("NEW.Host.Io")
    check("resolve bare host lower-cases", r == ("https://new.host.io", "new.host.io", "new"))
    reset()


def main():
    for fn in [
        test_token_helpers, test_refresh_rotation, test_refresh_skips_when_valid,
        test_relogin_required, test_no_session_noop, test_force_refresh, test_401_retry,
        test_header_cookie_rule, test_resolution_and_registry, test_legacy_registry_migration,
        test_active_tenant_persists_across_calls,
        test_diagnostics, test_unwrap_envelope, test_count_tasks_paging,
        test_block_unicode_healing, test_block_custom_order_read, test_block_read_hardening,
        test_confirm_gate,
        test_entity_builder_formats, test_name_map, test_migrate_type_map,
        test_attachment_filename_safety, test_build_file_upload,
        test_attach_file_to_record, test_tasks_attach_delegates,
        test_insert_block_response_guard, test_upload_size_guard,
        test_upload_error_contract, test_resolve_case_insensitive,
    ]:
        fn()
    passed = sum(1 for _, ok in _results if ok)
    total = len(_results)
    print(f"\n{passed}/{total} checks passed")
    sys.exit(0 if passed == total else 1)


if __name__ == "__main__":
    main()
