"""Content-integrity audit: create artifacts with edge-case text, read every
byte back, and compare EXACTLY (==, not substring). Also audits the residue
earlier runs left on the tenant (schema, enums, forms). Cleans up its records.

    python scripts/content_audit.py testing-stage.test.suppa.me
"""

import json
import os
import re
import sys
import time

_ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, os.path.join(_ROOT, "src"))

TENANT = sys.argv[1] if len(sys.argv) > 1 else ""
if "test" not in TENANT:
    sys.exit("Refusing: pass a tenant host containing 'test'")

import suppa_mcp.server as srv  # noqa: E402

ENTITY = "McpSelfTest"
results = []


def check(name, ok, detail=""):
    results.append((name, bool(ok), detail))
    print(f"{'PASS' if ok else 'FAIL'} {name}" + (f" - {detail}" if not ok and detail else ""))


def eq(name, actual, expected):
    check(name, actual == expected, f"stored={actual!r} expected={expected!r}")


def j(s):
    return json.loads(s)


# Mojibake / corruption detectors
_MOJIBAKE = re.compile(r"[ÐÑÂ][\x80-\xbf-¿]|�|\?\?\?")


def clean(name, text):
    """No UTF-8-as-Latin-1 mojibake, no U+FFFD, no ???-replacement runs."""
    bad = _MOJIBAKE.search(text or "")
    check(name + " [no corruption]", bad is None, f"suspicious sequence {bad.group(0)!r} in {text!r}" if bad else "")


print(f"=== Content audit on {TENANT} ===")
assert j(srv.suppa_use_tenant(TENANT)).get("authenticated")
ME = j(srv.suppa_get_me())["id"]

# ---------------------------------------------------------------------------
# PART 1 — residue from earlier runs (schema, enums, forms)
# ---------------------------------------------------------------------------
print("\n--- Part 1: residue audit (schema / enums / forms from earlier runs) ---")

schema = srv.suppa_describe_entity(ENTITY)
sj = j(schema)
fields = {f["name"]: f for f in (sj.get("fields") or sj.get("properties") or []) if isinstance(f, dict)}
for fname, ftype in [("title", "text"), ("amount", "numeric"), ("dueDate", "timestamp"),
                     ("kind", "enum"), ("scan", "multi-file")]:
    f = fields.get(fname)
    check(f"schema field {fname} exists+typed", f is not None and ftype in str(f.get("type", "")).lower(),
          f"got {f and f.get('type')!r}")
check("schema relation owner -> Users", "owner" in fields
      and "Users" in json.dumps(fields.get("owner", {})), json.dumps(fields.get("owner", {}))[:120])
clean("entity schema text", schema)

enum_rows = j(srv.suppa_search_records(
    "Enums", json.dumps([{"field": "name", "value": f"{ENTITY}.kind", "comparator": "="}]),
    '{"id":true,"value":true,"name":true}', 50))["records"]
vals = [r["value"] for r in enum_rows]
eq("enum values exact set (3 runs, deduped)", sorted(vals), ["alpha", "beta", "gamma"])
check("enum values no duplicates across runs", len(vals) == len(set(vals)), f"values={vals}")
check("enum qualified name exact", all(r["name"] == f"{ENTITY}.kind" for r in enum_rows))

forms = j(srv.suppa_list_forms(entity_name=ENTITY, limit=20))
check("residual forms found", len(forms) >= 1, f"found {len(forms)}")
for fm in forms:
    clean(f"form name '{fm.get('name')}'", fm.get("name", ""))
fid = forms[-1]["id"]
fdata = j(srv.suppa_get_form(fid))["data"]
shema = fdata["formShema"]
structural = all(
    isinstance(f.get("id"), str) and f.get("name") and f.get("type")
    and isinstance(f.get("label"), dict) and isinstance((f.get("position") or {}).get("lg"), dict)
    for f in shema)
check(f"form {fid} schema structurally intact ({len(shema)} fields)", structural,
      json.dumps(shema[:1], ensure_ascii=False)[:160])
check("form settings columnsNumber preserved", fdata["formSettings"].get("columnsNumber") == 2,
      str(fdata["formSettings"].get("columnsNumber")))
clean("form schema text", json.dumps(fdata, ensure_ascii=False))

# Soft-deleted records from prior runs must NOT surface in normal search.
ghosts = j(srv.suppa_search_records(
    ENTITY, json.dumps([{"field": "title", "value": "%запис%", "comparator": "like"}]), '{"id":true}', 10))
check("prior runs' deleted records stay invisible", len(ghosts["records"]) == 0,
      f"visible ids: {[r['id'] for r in ghosts['records']]}")

# ---------------------------------------------------------------------------
# PART 2 — fresh creation with byte-exact round-trip checks
# ---------------------------------------------------------------------------
print("\n--- Part 2: fresh creation, byte-exact round-trips ---")

EDGE = "Замовлення №7 — «driver's» test 💡 émigré ™ … \\not-an-escape"
rec = j(srv.suppa_create_record(ENTITY, json.dumps({
    "title": EDGE, "amount": 1234567.89, "dueDate": "2026-06-15",
    "owner": {"id": ME},
}, ensure_ascii=False)))
RID = rec.get("id") or j(srv.suppa_search_records(
    ENTITY, json.dumps([{"field": "title", "value": EDGE, "comparator": "="}], ensure_ascii=False),
    '{"id":true}', 1))["records"][0]["id"]

back = j(srv.suppa_get_record(ENTITY, RID,
         '{"id":true,"title":true,"amount":true,"dueDate":true,"owner":{"id":true,"fullName":true}}'))
eq("record title byte-exact (uk+emoji+quotes+backslash)", back.get("title"), EDGE)
clean("record title", back.get("title", ""))
check("record amount precision", abs(float(back.get("amount", 0)) - 1234567.89) < 1e-6, str(back.get("amount")))
check("record date stored (date-only field)", str(back.get("dueDate", "")).startswith("2026-06-15"),
      str(back.get("dueDate")))
check("record relation intact", (back.get("owner") or {}).get("id") == ME, str(back.get("owner")))
clean("owner fullName", (back.get("owner") or {}).get("fullName", ""))

# tiny record with ASCII to prove no over-healing of literal backslash-u in DATA fields
LIT = "literal \\u0041 must stay"
rec2 = j(srv.suppa_create_record(ENTITY, json.dumps({"title": LIT})))
RID2 = rec2.get("id") or j(srv.suppa_search_records(
    ENTITY, json.dumps([{"field": "title", "value": LIT, "comparator": "="}]), '{"id":true}', 1))["records"][0]["id"]
back2 = j(srv.suppa_get_record(ENTITY, RID2, '{"id":true,"title":true}'))
eq("record field keeps literal \\u sequence (no healing on data)", back2.get("title"), LIT)

# Docs / blocks: exact stored HTML
doc = j(srv.suppa_create_doc("Аудит вмісту — doc"))
DOC = doc["id"]
pg = j(srv.suppa_create_page(DOC, "Сторінка аудиту"))
PG = pg["id"]
pback = j(srv.suppa_get_page(PG))
eq("page title byte-exact", pback.get("title"), "Сторінка аудиту")

blocks_in = json.dumps([
    {"type": "head1", "title": "Звіт №1 — «тест»"},
    {"type": "text", "title": "Plain текст 💡"},
    {"type": "text", "title": "Healed: \\u0417\\u0432\\u0456\\u0442"},   # -> Звіт
    {"type": "code", "title": "print('\\u0041')"},                          # stays verbatim
    {"type": "text", "title": "<b>已-formatted</b> html"},                  # raw HTML passes through
], ensure_ascii=False)
made = j(srv.suppa_create_blocks(PG, blocks_in))
ids = [b["id"] for b in made]
raw = j(srv.suppa_get_blocks(PG))
by_id = {b["id"]: b for b in raw}
titles = [by_id[i]["properties"].get("title") for i in ids]

eq("head1 stored exact <p>-wrapped", titles[0], "<p>Звіт №1 — «тест»</p>")
eq("plain text stored exact", titles[1], "<p>Plain текст 💡</p>")
eq("escaped text healed to real chars", titles[2], "<p>Healed: Звіт</p>")
eq("code block keeps \\u literal verbatim", titles[3], "<p>print('\\u0041')</p>")
eq("raw HTML passes through unwrapped", titles[4], "<b>已-formatted</b> html")
for i, t in enumerate(titles):
    clean(f"block {i} stored title", t or "")

rendered = srv.suppa_read_page(PG)
check("read_page strips to clean text", "Звіт №1 — «тест»" in rendered and "<p>" not in rendered)
clean("read_page output", rendered)

# update round-trip
j(srv.suppa_update_block(ids[1], title="Оновлено — ’апостроф’", confirm=True))
upd = j(srv.suppa_get_blocks(PG))
eq("updated block byte-exact", next(b for b in upd if b["id"] == ids[1])["properties"]["title"],
   "<p>Оновлено — ’апостроф’</p>")

# Attachment with unicode filename: stored fileName must round-trip
AT = os.path.join(os.environ.get("TEMP", "/tmp"), "звіт-аудит ™.txt")
with open(AT, "w", encoding="utf-8") as f:
    f.write("вміст файлу 💡")
att = j(srv.suppa_attach_file_to_record(ENTITY, RID, AT))
check("attach upload ok", att.get("status") == "ok", str(att)[:160])
fback = j(srv.suppa_get_record(ENTITY, RID, '{"id":true,"scan":{"id":true,"fileName":true}}'))
scans = fback.get("scan") or []
scans = scans if isinstance(scans, list) else [scans]
names = [s.get("fileName") for s in scans if isinstance(s, dict)]
check("unicode filename round-trips intact", "звіт-аудит ™.txt" in names, f"stored fileNames={names}")
for n in names:
    clean(f"stored fileName '{n}'", n or "")

# ---------------------------------------------------------------------------
# Cleanup
# ---------------------------------------------------------------------------
for rid in (RID, RID2):
    j(srv.suppa_delete_record(ENTITY, rid, confirm=True))
j(srv.suppa_delete_doc(DOC, confirm=True))
os.unlink(AT)
left = j(srv.suppa_search_records(ENTITY, "[]", '{"id":true}', 5))
check("cleanup: no records left", len(left["records"]) == 0, str(left["records"]))

passed = sum(1 for _, ok, _ in results if ok)
print(f"\n{'='*64}\nCONTENT AUDIT: {passed}/{len(results)} checks passed")
for name, ok, detail in results:
    if not ok:
        print(f"  FAILED: {name} - {detail}")
sys.exit(0 if passed == len(results) else 1)
