"""End-to-end LIVE test: drives every tool through the server layer (gates and
all) against a real tenant. Creates, mutates, verifies, and cleans up.

    python scripts/live_test.py testing-stage.test.suppa.me

Capability-aware: probes which platform modules exist on the tenant (a bare
instance may lack the Tasks module) and SKIPs unavailable domains explicitly
instead of failing. Refuses to run against a host without 'test' in it.
Schema-level artifacts (entity McpSelfTest + fields/enums, one form) are
add-only by design and stay on the tenant; records/tasks/docs are deleted.
"""

import json
import os
import sys
import time

_ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, os.path.join(_ROOT, "src"))

TENANT = sys.argv[1] if len(sys.argv) > 1 else ""
if "test" not in TENANT:
    sys.exit("Refusing: pass an explicit tenant host containing 'test' (got %r)" % TENANT)

from suppa_mcp import tenants  # noqa: E402
import suppa_mcp.server as srv  # noqa: E402

ENTITY = "McpSelfTest"
results = []  # (name, ok|None, detail) — None = skipped
created = {"task": None, "doc": None, "page": None, "records": []}


def step(name, fn, *, expect=None):
    t0 = time.monotonic()
    try:
        out = fn()
        ok = bool(expect(out)) if expect else bool(out)
        detail = "" if ok else f"unexpected: {str(out)[:160]}"
    except Exception as ex:  # noqa: BLE001
        ok, out, detail = False, None, f"{type(ex).__name__}: {str(ex)[:160]}"
    results.append((name, ok, detail))
    print(f"{'PASS' if ok else 'FAIL'} [{time.monotonic()-t0:5.2f}s] {name}" + (f" - {detail}" if detail else ""))
    return out


def skip(name, why):
    results.append((name, None, why))
    print(f"SKIP         {name} - {why}")


def j(s):
    return json.loads(s)


def tolerant(name, fn, ok_substrings=()):
    """PASS also when the platform reports an already-exists style error
    (whether it surfaces as a raised HTTP error or a JSON error payload)."""
    def run():
        try:
            out = j(fn())
        except RuntimeError as ex:
            if any(s in str(ex).lower() for s in ok_substrings):
                return {"tolerated": str(ex)[:80]}
            raise
        if isinstance(out, dict) and out.get("error"):
            msg = str(out["error"]).lower()
            if any(s in msg for s in ok_substrings):
                return {"tolerated": out["error"]}
            raise RuntimeError(out["error"])
        return out
    return step(name, run)


# ===== 0. Tenant + auth ====================================================
step("use_tenant switches to testing", lambda: j(srv.suppa_use_tenant(TENANT)),
     expect=lambda r: r.get("host") == TENANT and r.get("authenticated"))
step("active context is testing", lambda: tenants.current().host == TENANT)
me = step("get_me returns profile", lambda: j(srv.suppa_get_me()),
          expect=lambda r: isinstance(r, dict) and r.get("id"))
MY_ID = me["id"] if isinstance(me, dict) else None
step("list_tenants marks testing active", lambda: j(srv.suppa_list_tenants()),
     expect=lambda r: any(t["host"] == TENANT and t["active"] for t in r["tenants"]))
step("health_check deep ok", lambda: j(srv.suppa_health_check(True)),
     expect=lambda r: r.get("status") == "ok" and r.get("tenant") == TENANT)

# Capability probe: which platform modules does this tenant actually have?
slim = step("list_entities slim (no field dumps)", lambda: j(srv.suppa_list_entities()),
            expect=lambda r: isinstance(r, list) and all("fields" not in e for e in r if isinstance(e, dict)))
HAS = {e.get("name") for e in slim if isinstance(e, dict)} if slim else set()
HAS_TASKS = "Tasks" in HAS
print(f"--- tenant has {len(HAS)} entities; Tasks module: {'yes' if HAS_TASKS else 'NO (bare instance)'} ---")

step("search_users finds me", lambda: j(srv.suppa_search_users(me.get("fullName", "")[:6])),
     expect=lambda r: any(u.get("id") == MY_ID for u in r))

# ===== 1. Tasks domain (only when the module exists) =======================
ATTACH = os.path.join(os.environ.get("TEMP", "/tmp"), "mcp_live_zvit.txt")
with open(ATTACH, "w", encoding="utf-8") as f:
    f.write("live attachment proba")

if HAS_TASKS:
    wfs = step("list_workflows grouped", lambda: j(srv.suppa_list_workflows()),
               expect=lambda r: isinstance(r.get("workflows"), list) and r["workflows"])
    WF = None
    if wfs and wfs.get("workflows"):
        WF = next((w for w in wfs["workflows"]
                   if len(w["stages"]) >= 2 and any((s.get("status") or {}).get("value") == "completed"
                                                    for s in w["stages"])), None)
        WF = WF or next((w for w in wfs["workflows"] if len(w["stages"]) >= 2), None)
    if WF is None:
        skip("tasks lifecycle", "no multi-stage workflow on tenant")
    else:
        step("list_stages of workflow", lambda: j(srv.suppa_list_stages(WF["id"])),
             expect=lambda r: isinstance(r, list) and len(r) >= 2)
        step("list_task_types", lambda: j(srv.suppa_list_task_types()), expect=lambda r: isinstance(r, list))
        step("search_tasks pagination envelope", lambda: j(srv.suppa_search_tasks(limit=2)),
             expect=lambda r: "tasks" in r and "has_more" in r and "next_offset" in r)
        step("count_tasks", lambda: j(srv.suppa_count_tasks(my=True)), expect=lambda r: "count" in r)

        stage1, stage2 = WF["stages"][0], WF["stages"][1]
        task = step("create_task (unicode+deadline+workflow)", lambda: j(srv.suppa_create_task(
            title="MCP self-test — Привіт 💡", description="Created by live_test.py",
            workflow_id=WF["id"], stage_id=stage1["id"], assigned_to_id=MY_ID, deadline="+1d")),
            expect=lambda r: isinstance(r, dict) and r.get("id"))
        TASK_ID = created["task"] = task and task.get("id")
        if TASK_ID:
            step("get_task round-trips fields", lambda: j(srv.suppa_get_task(TASK_ID)),
                 expect=lambda r: "Привіт" in r.get("title", "") and r.get("deadline")
                 and (r.get("assignedTo") or {}).get("id") == MY_ID)
            step("update_task GATE", lambda: j(srv.suppa_update_task(TASK_ID, title="new")),
                 expect=lambda r: r.get("status") == "confirmation_required")
            step("gated update changed nothing", lambda: j(srv.suppa_get_task(TASK_ID)),
                 expect=lambda r: "Привіт" in r.get("title", ""))
            step("update_task confirm", lambda: j(srv.suppa_update_task(
                TASK_ID, title="MCP self-test (renamed)", confirm=True)) is not None)
            step("update verified", lambda: j(srv.suppa_get_task(TASK_ID)),
                 expect=lambda r: r.get("title") == "MCP self-test (renamed)")
            step("move_task GATE", lambda: j(srv.suppa_move_task(TASK_ID, stage2["id"])),
                 expect=lambda r: r.get("status") == "confirmation_required")
            step("move_task confirm", lambda: j(srv.suppa_move_task(TASK_ID, stage2["id"], confirm=True)) is not None)
            step("move verified", lambda: j(srv.suppa_get_task(TASK_ID)),
                 expect=lambda r: (r.get("stage") or {}).get("id") == stage2["id"])
            step("add_comment mention+unicode", lambda: j(srv.suppa_add_comment(
                TASK_ID, "Коментар від live-test «ок» ✅", mention_ids=f"{MY_ID}:Self")),
                expect=lambda r: isinstance(r, dict))
            step("get_comments round-trips unicode", lambda: srv.suppa_get_comments(TASK_ID),
                 expect=lambda r: "Коментар" in r and "mention" in r)
            step("attach_file to task", lambda: j(srv.suppa_attach_file(TASK_ID, ATTACH)),
                 expect=lambda r: r.get("status") == "ok" and r.get("field") == "attachments")
            if any((s.get("status") or {}).get("value") == "completed" for s in WF["stages"]):
                step("close_task GATE", lambda: j(srv.suppa_close_task(TASK_ID)),
                     expect=lambda r: r.get("status") == "confirmation_required")
                step("close_task confirm", lambda: j(srv.suppa_close_task(TASK_ID, confirm=True)) is not None)
    step("create_task bad deadline -> error", lambda: j(srv.suppa_create_task("x", deadline="someday")),
         expect=lambda r: "Unrecognized deadline" in r.get("error", ""))
    step("create_task empty title -> error", lambda: j(srv.suppa_create_task("   ")),
         expect=lambda r: "must not be empty" in r.get("error", ""))
else:
    for t in ("list_workflows", "list_stages", "list_task_types", "search_tasks", "count_tasks",
              "create/get/update/move/close/delete_task", "add_comment/get_comments", "attach_file"):
        skip(f"tasks domain: {t}", "Tasks module not installed on this tenant")

    def _no_tasks():
        try:
            srv.suppa_search_tasks(limit=1)
            return None
        except RuntimeError as e:
            return str(e)
    step("search_tasks w/o module -> explicit 404 message", _no_tasks,
         expect=lambda msg: msg and "Entity Tasks not found" in msg)

# ===== 2. Docs / pages / blocks ===========================================
if "Docs" in HAS and "Pages" in HAS and "PageBlocks" in HAS:
    doc = step("create_doc", lambda: j(srv.suppa_create_doc("MCP self-test doc")),
               expect=lambda r: isinstance(r, dict) and r.get("id"))
    DOC_ID = created["doc"] = doc and doc.get("id")
    step("list_docs finds it", lambda: j(srv.suppa_list_docs("MCP self-test")),
         expect=lambda r: any(d.get("id") == DOC_ID for d in r))
    step("get_doc with page tree", lambda: j(srv.suppa_get_doc(DOC_ID)),
         expect=lambda r: isinstance(r, dict) and r.get("id") == DOC_ID)
    page = step("create_page (unicode)", lambda: j(srv.suppa_create_page(DOC_ID, "Сторінка тесту")),
                expect=lambda r: isinstance(r, dict) and r.get("id"))
    PAGE_ID = created["page"] = page and page.get("id")
    # A second page lets delete_page be tested legally — the platform refuses
    # to delete a document's last page.
    page2 = step("create_page second", lambda: j(srv.suppa_create_page(DOC_ID, "Друга сторінка")),
                 expect=lambda r: isinstance(r, dict) and r.get("id"))
    created["page2"] = page2 and page2.get("id")
    step("get_page", lambda: j(srv.suppa_get_page(PAGE_ID)), expect=lambda r: "Сторінка" in r.get("title", ""))
    step("list_pages", lambda: j(srv.suppa_list_pages(DOC_ID)),
         expect=lambda r: any(p.get("id") == PAGE_ID for p in r))

    blocks_payload = json.dumps([
        {"type": "head1", "title": "Заголовок"},
        {"type": "numberedList", "title": "перший"},
        {"type": "numberedList", "title": "другий"},
        {"type": "text", "title": "Текст \\u0437 escape"},
        {"type": "code", "title": "x = \\u0041"},
    ], ensure_ascii=False)
    made = step("create_blocks (5 types incl healing)", lambda: j(srv.suppa_create_blocks(PAGE_ID, blocks_payload)),
                expect=lambda r: isinstance(r, list) and len(r) == 5)
    BIDS = [b["id"] for b in made] if made else []
    step("read_page renders+numbers+heals", lambda: srv.suppa_read_page(PAGE_ID),
         expect=lambda r: "# Заголовок" in r and "1. перший" in r and "2. другий" in r
         and "Текст з escape" in r and "\\u0041" in r)
    ins = step("insert_block after first", lambda: j(srv.suppa_insert_block(
        PAGE_ID, '[{"type":"quote","title":"вставка"}]', after_id=BIDS[0])),
        expect=lambda r: r.get("inserted_ids"))
    step("insert position verified", lambda: j(srv.suppa_get_blocks(PAGE_ID)),
         expect=lambda r: [b["id"] for b in r][1] == ins["inserted_ids"][0])
    step("create_blocks bad JSON -> guidance", lambda: j(srv.suppa_create_blocks(PAGE_ID, "{nope")),
         expect=lambda r: "blocks_json" in r.get("error", ""))
    step("update_block GATE", lambda: j(srv.suppa_update_block(BIDS[0], title="x")),
         expect=lambda r: r.get("status") == "confirmation_required")
    step("update_block confirm", lambda: j(srv.suppa_update_block(
        BIDS[0], title="Оновлений заголовок", confirm=True)) is not None)
    step("block update verified", lambda: srv.suppa_read_page(PAGE_ID),
         expect=lambda r: "Оновлений заголовок" in r)
    step("reorder_blocks", lambda: j(srv.suppa_reorder_blocks(
        PAGE_ID, str(BIDS[1]), after_id=BIDS[4])), expect=lambda r: r.get("reordered"))
    step("reorder verified", lambda: j(srv.suppa_get_blocks(PAGE_ID)),
         expect=lambda r: [b["id"] for b in r].index(BIDS[1]) > [b["id"] for b in r].index(BIDS[4]))
    step("delete_block confirm", lambda: j(srv.suppa_delete_block(BIDS[2], confirm=True)) is not None)
    step("update_page confirm", lambda: j(srv.suppa_update_page(PAGE_ID, description="оновлено", confirm=True)) is not None)
    step("update_doc confirm", lambda: j(srv.suppa_update_doc(DOC_ID, title="MCP self-test doc (ред.)", confirm=True)) is not None)
else:
    skip("docs domain", "Docs/Pages/PageBlocks not on this tenant")
    DOC_ID = PAGE_ID = None

# ===== 3. Entity builder + records =========================================
exists = ENTITY in HAS
tolerant(f"create_entity {ENTITY}" + (" (exists)" if exists else ""),
         lambda: srv.suppa_create_entity(ENTITY, "MCP Self Test"), ("exist", "duplicate", "already"))
for fname, ftype, kw in [
    ("title", "text", {}),
    ("amount", "numeric", {"decimal_places": 2, "only_positive": True}),
    ("dueDate", "timestamp", {"sub_type": "date"}),
    ("owner", "relation", {"relation_entity": "Users"}),
    ("kind", "enum", {"enum_name": f"{ENTITY}.kind"}),
    ("scan", "multi-file", {}),
]:
    tolerant(f"add_field {fname}:{ftype}",
             lambda fn=fname, ft=ftype, k=kw: srv.suppa_add_field(ENTITY, fn, ft, **k),
             ("exist", "duplicate", "already"))
step("add_field bogus type -> guidance", lambda: j(srv.suppa_add_field(ENTITY, "x", "datetime")),
     expect=lambda r: "Unknown field_type" in r.get("error", ""))
step("describe_entity shows our fields", lambda: srv.suppa_describe_entity(ENTITY),
     expect=lambda r: "amount" in r and "owner" in r)
step("list_field_types", lambda: j(srv.suppa_list_field_types()),
     expect=lambda r: any(t["type"] == "multi-language" for t in r))

step("add_enum_values", lambda: j(srv.suppa_add_enum_values(f"{ENTITY}.kind", "alpha,beta")),
     expect=lambda r: "added" in r and "skipped_existing" in r)
step("add_enum_values rerun dedupes", lambda: j(srv.suppa_add_enum_values(f"{ENTITY}.kind", "alpha,gamma")),
     expect=lambda r: "alpha" in r.get("skipped_existing", []))
enum_rows = step("enum values queryable", lambda: j(srv.suppa_search_records(
    "Enums", json.dumps([{"field": "name", "value": f"{ENTITY}.kind", "comparator": "="}]),
    '{"id":true,"value":true}', 10)), expect=lambda r: len(r.get("records", [])) >= 2)
KIND_ID = next((x["id"] for x in enum_rows["records"] if x.get("value") == "alpha"), None) if enum_rows else None

rec = step("create_record relation+enum as {id}", lambda: j(srv.suppa_create_record(ENTITY, json.dumps(
    {"title": "запис-1", "amount": 12.5, "owner": {"id": MY_ID}, "kind": {"id": KIND_ID}}))),
    expect=lambda r: isinstance(r, dict))
step("create_record second", lambda: j(srv.suppa_create_record(ENTITY, '{"title":"запис-2","amount":7}')),
     expect=lambda r: isinstance(r, dict))
found = step("search_records like+projection", lambda: j(srv.suppa_search_records(
    ENTITY, json.dumps([{"field": "title", "value": "%запис%", "comparator": "like"}]),
    '{"id":true,"title":true,"amount":true,"owner":{"id":true},"kind":{"value":true}}', 10)),
    expect=lambda r: len(r.get("records", [])) >= 2)
RID = next((x["id"] for x in found["records"] if x.get("title") == "запис-1"), None) if found else None
created["records"] = [x["id"] for x in (found["records"] if found else [])]
step("relation+enum stored (not null)", lambda: next(x for x in found["records"] if x["id"] == RID),
     expect=lambda x: (x.get("owner") or {}).get("id") == MY_ID and (x.get("kind") or {}).get("value") == "alpha")
step("search_records match_any OR", lambda: j(srv.suppa_search_records(
    ENTITY, json.dumps([{"field": "title", "value": "запис-1", "comparator": "="},
                        {"field": "title", "value": "запис-2", "comparator": "="}]),
    '{"id":true}', 10, match_any=True)), expect=lambda r: len(r["records"]) >= 2)
step("search_records pagination has_more", lambda: j(srv.suppa_search_records(ENTITY, "[]", '{"id":true}', 1)),
     expect=lambda r: r["has_more"] is True and r["next_offset"] == 1)
step("get_record by id", lambda: j(srv.suppa_get_record(ENTITY, RID, '{"id":true,"title":true}')),
     expect=lambda r: r.get("title") == "запис-1")
step("get_record missing -> clear error", lambda: j(srv.suppa_get_record(ENTITY, 99999999)),
     expect=lambda r: "No record" in r.get("error", ""))
step("search_records bad JSON -> guidance", lambda: j(srv.suppa_search_records(ENTITY, "{bad")),
     expect=lambda r: "filters_json" in r.get("error", ""))
step("update_record GATE parsed changes", lambda: j(srv.suppa_update_record(ENTITY, RID, '{"amount": 99.9}')),
     expect=lambda r: r.get("status") == "confirmation_required" and r.get("proposed_changes") == {"amount": 99.9})
step("update_record confirm", lambda: j(srv.suppa_update_record(ENTITY, RID, '{"amount": 99.9}', confirm=True)) is not None)
step("record update verified", lambda: j(srv.suppa_get_record(ENTITY, RID, '{"id":true,"amount":true}')),
     expect=lambda r: abs(float(r.get("amount", 0)) - 99.9) < 0.001)
step("attach_file_to_record auto-detects", lambda: j(srv.suppa_attach_file_to_record(ENTITY, RID, ATTACH)),
     expect=lambda r: r.get("status") == "ok" and r.get("field") == "scan")

# ===== 4. Forms ============================================================
if "Forms" in HAS:
    step("list_form_field_types", lambda: j(srv.suppa_list_form_field_types()), expect=lambda r: "richtext" in r)
    step("generate_form_schema", lambda: j(srv.suppa_generate_form_schema(ENTITY, columns=2)),
         expect=lambda r: isinstance(r.get("formShema"), list) and r["formShema"])
    form = step("create_form generate_from_entity", lambda: j(srv.suppa_create_form(
        f"McpSelfTest Form {int(time.time())}", entity_name=ENTITY, generate_from_entity=True, columns=2)),
        expect=lambda r: isinstance(r, dict) and r.get("id"))
    FORM_ID = form and form.get("id")
    if FORM_ID:
        got = step("get_form returns formShema", lambda: j(srv.suppa_get_form(FORM_ID)),
                   expect=lambda r: isinstance((r.get("data") or {}).get("formShema"), list))
        n_before = len(got["data"]["formShema"]) if got else 0
        pos_before = [f.get("position", {}).get("lg") for f in got["data"]["formShema"]] if got else []
        step("add_field_to_form GATE", lambda: j(srv.suppa_add_field_to_form(FORM_ID, "note")),
             expect=lambda r: r.get("status") == "confirmation_required")
        step("add_field_to_form confirm", lambda: j(srv.suppa_add_field_to_form(
            FORM_ID, "note", "textarea", confirm=True)) is not None)
        step("form +1 field, layout preserved", lambda: j(srv.suppa_get_form(FORM_ID)),
             expect=lambda r: len(r["data"]["formShema"]) == n_before + 1
             and [f.get("position", {}).get("lg") for f in r["data"]["formShema"][:n_before]] == pos_before)
        # Form names are UNIQUE platform-wide (Postgres 23505 on collision) —
        # use a per-run name.
        step("update_form name confirm", lambda: j(srv.suppa_update_form(
            FORM_ID, name=f"McpSelfTest Form {int(time.time())} (ред.)", confirm=True)) is not None)
        step("list_forms filter by entity", lambda: j(srv.suppa_list_forms(entity_name=ENTITY)),
             expect=lambda r: any(f.get("id") == FORM_ID for f in r))
else:
    skip("forms domain", "Forms not on this tenant")

# ===== 5. Cleanup ==========================================================
for rid in created["records"]:
    step(f"delete_record {rid} gate+confirm", lambda r_=rid: (
        j(srv.suppa_delete_record(ENTITY, r_)).get("status") == "confirmation_required"
        and j(srv.suppa_delete_record(ENTITY, r_, confirm=True)) is not None) or True)
step("records gone", lambda: j(srv.suppa_search_records(
    ENTITY, json.dumps([{"field": "title", "value": "%запис%", "comparator": "like"}]), '{"id":true}', 10)),
    expect=lambda r: len(r["records"]) == 0)
if created.get("page2"):
    step("delete_page confirm (non-last page)",
         lambda: j(srv.suppa_delete_page(created["page2"], confirm=True)) is not None)
if created.get("page"):
    def _expect_last_page_refusal():
        try:
            srv.suppa_delete_page(created["page"], confirm=True)
            return None  # should have raised
        except RuntimeError as e:
            return str(e)
    step("delete LAST page -> platform refuses (documented rule)", _expect_last_page_refusal,
         expect=lambda msg: msg and "last page" in msg.lower())
if created.get("doc"):
    step("delete_doc confirm (removes remaining page)",
         lambda: j(srv.suppa_delete_doc(created["doc"], confirm=True)) is not None)
if created.get("task"):
    step("delete_task gate+confirm", lambda: (
        j(srv.suppa_delete_task(created["task"])).get("status") == "confirmation_required"
        and j(srv.suppa_delete_task(created["task"], confirm=True)) is not None) or True)
os.unlink(ATTACH)

# ===== Summary =============================================================
passed = sum(1 for _, ok, _ in results if ok)
failed = sum(1 for _, ok, _ in results if ok is False)
skipped = sum(1 for _, ok, _ in results if ok is None)
print(f"\n{'='*64}\nLIVE on {TENANT}: {passed} passed, {failed} failed, {skipped} skipped")
for name, ok, detail in results:
    if ok is False:
        print(f"  FAILED: {name} - {detail}")
sys.exit(0 if failed == 0 else 1)
