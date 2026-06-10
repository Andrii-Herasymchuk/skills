"""Adversarial probe for SILENT platform failures: writes that return 201/200
but store something other than what was sent (null, dropped field, coerced
type). Documents the platform's actual behavior for each trap.

    python scripts/silent_error_probe.py testing-stage.test.suppa.me
"""

import json
import os
import sys

_ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, os.path.join(_ROOT, "src"))

TENANT = sys.argv[1] if len(sys.argv) > 1 else ""
if "test" not in TENANT:
    sys.exit("Refusing: pass a tenant host containing 'test'")

import suppa_mcp.server as srv  # noqa: E402

ENTITY = "McpSelfTest"
PROJ = ('{"id":true,"title":true,"amount":true,"dueDate":true,'
        '"owner":{"id":true},"kind":{"id":true,"value":true}}')
findings = []
cleanup_ids = []


def j(s):
    return json.loads(s)


def latest_id():
    r = j(srv.suppa_search_records(ENTITY, "[]", '{"id":true}', 1, 0, "", "id:desc"))
    return r["records"][0]["id"] if r["records"] else None


def probe(name, fields: dict, inspect):
    """Attempt a create; classify: REJECTED (clean error) / SILENT-x / OK."""
    try:
        res = j(srv.suppa_create_record(ENTITY, json.dumps(fields, ensure_ascii=False)))
    except RuntimeError as e:
        findings.append((name, "REJECTED", str(e)[:140]))
        print(f"REJECTED  {name}\n          -> {str(e)[:120]}")
        return
    if isinstance(res, dict) and res.get("error"):
        findings.append((name, "REJECTED", res["error"][:140]))
        print(f"REJECTED  {name}\n          -> {res['error'][:120]}")
        return
    rid = (res or {}).get("id") or latest_id()
    cleanup_ids.append(rid)
    stored = j(srv.suppa_get_record(ENTITY, rid, PROJ))
    verdict, detail = inspect(stored)
    findings.append((name, verdict, detail))
    print(f"{verdict:9s} {name}\n          -> stored: {json.dumps(stored, ensure_ascii=False)[:160]}")


print(f"=== Silent-failure probes on {TENANT} (entity {ENTITY}) ===\n")
assert j(srv.suppa_use_tenant(TENANT)).get("authenticated")
ME = j(srv.suppa_get_me())["id"]
enums = j(srv.suppa_search_records(
    "Enums", json.dumps([{"field": "name", "value": f"{ENTITY}.kind", "comparator": "="}]),
    '{"id":true,"value":true}', 10))["records"]
ALPHA_ID = next(x["id"] for x in enums if x["value"] == "alpha")

# 0. Control: a fully correct record — every field must store exactly.
probe("CONTROL: correct formats for all 5 field types",
      {"title": "control", "amount": 10.5, "dueDate": "2026-06-20",
       "owner": {"id": ME}, "kind": {"id": ALPHA_ID}},
      lambda s: ("OK", "all stored") if (
          s.get("title") == "control" and abs(float(s.get("amount", 0)) - 10.5) < 1e-9
          and str(s.get("dueDate", "")).startswith("2026-06-20")
          and (s.get("owner") or {}).get("id") == ME
          and (s.get("kind") or {}).get("value") == "alpha")
      else ("SILENT-LOSS", json.dumps(s, ensure_ascii=False)[:140]))

# 1. The documented trap: enum as bare id (not {"id": N}).
probe("enum as bare number 'kind': <id>",
      {"title": "t-enum-bare", "kind": ALPHA_ID},
      lambda s: ("SILENT-NULL", "201 but kind stored as null — instructions warning confirmed")
      if s.get("kind") in (None, {}) else ("OK", f"stored {s.get('kind')}"))

# 2. Enum as bare string value.
probe("enum as bare string 'kind': 'alpha'",
      {"title": "t-enum-str", "kind": "alpha"},
      lambda s: ("SILENT-NULL", "201 but kind stored as null")
      if s.get("kind") in (None, {}) else ("OK", f"stored {s.get('kind')}"))

# 3. Relation as bare number.
probe("relation as bare number 'owner': <userId>",
      {"title": "t-rel-bare", "owner": ME},
      lambda s: ("SILENT-NULL", "201 but owner stored as null")
      if s.get("owner") in (None, {}) else ("OK", f"stored {s.get('owner')}"))

# 4. Unknown field name (agent typo) — dropped silently or rejected?
probe("unknown field 'amout' (typo)",
      {"title": "t-typo", "amout": 5},
      lambda s: ("SILENT-DROP", "201; unknown key ignored — typo means silent data loss")
      if s.get("amount") in (None, 0) else ("OK", f"amount={s.get('amount')}"))

# 5. Wrong type into numeric.
probe("string into numeric 'amount': 'abc'",
      {"title": "t-badnum", "amount": "abc"},
      lambda s: ("SILENT-NULL", "201 but amount null/garbage")
      if s.get("amount") in (None, "") else ("OK", f"amount={s.get('amount')!r}"))

# 6. Numeric string into numeric (lenient coercion?).
probe("numeric string into numeric 'amount': '12.5'",
      {"title": "t-numstr", "amount": "12.5"},
      lambda s: ("OK", f"coerced to {s.get('amount')!r}")
      if s.get("amount") not in (None, "") else ("SILENT-NULL", "201 but amount null"))

# 7. Garbage date.
probe("garbage into date 'dueDate': 'next week'",
      {"title": "t-baddate", "dueDate": "next week"},
      lambda s: ("SILENT-NULL", "201 but dueDate null")
      if not s.get("dueDate") else ("OK", f"dueDate={s.get('dueDate')!r}"))

# 8. Nonexistent relation target id.
probe("relation to nonexistent user 'owner': {'id': 99999999}",
      {"title": "t-ghostrel", "owner": {"id": 99999999}},
      lambda s: ("SILENT-NULL", "201 but owner null (dangling id dropped)")
      if s.get("owner") in (None, {}) else ("OK", f"stored {s.get('owner')} — DANGLING REF"))

# 9. Nonexistent enum value id.
probe("enum with nonexistent id 'kind': {'id': 99999999}",
      {"title": "t-ghostenum", "kind": {"id": 99999999}},
      lambda s: ("SILENT-NULL", "201 but kind null (dangling id dropped)")
      if s.get("kind") in (None, {}) else ("OK", f"stored {s.get('kind')} — DANGLING REF"))

# Cleanup all probe records.
for rid in cleanup_ids:
    if rid:
        j(srv.suppa_delete_record(ENTITY, rid, confirm=True))
left = j(srv.suppa_search_records(ENTITY, "[]", '{"id":true}', 5))
print(f"\ncleanup: {len(cleanup_ids)} probe records deleted; remaining visible: {len(left['records'])}")

print("\n" + "=" * 70)
print("VERDICT TABLE (platform behavior per malformed write):")
for name, verdict, detail in findings:
    print(f"  {verdict:12s} {name}")
    print(f"               {detail}")
silent = [f for f in findings if f[1].startswith("SILENT")]
print(f"\n{len(silent)} silent-failure mode(s) confirmed on the platform.")
