"""Migration connector: copy entity schemas from Suppa 1.0 into Suppa 2.0.

Reads entities and their fields from a Suppa 1.0 backend (source) and recreates
them on the active Suppa 2.0 tenant (target) using the entity-builder helpers.
Names are normalized (entities PascalCase, fields camelCase, semantic renames),
types are mapped to the real 2.0 type system, and relations are created in a
second pass once their targets exist.

Source (1.0) endpoints:
  GET  api/all_entities         -> list of entities (tables)
  GET  api/entity_props/:id     -> list of fields (properties) for one entity

Target (2.0) is written via suppa_mcp.tools.entity helpers (active tenant).
"""

import json
import urllib.request
import urllib.error
from typing import Any, Optional

from suppa_mcp import config, tenants
from suppa_mcp.tools import entity as entity_tools
from suppa_mcp.tools.name_map import normalize_entity_name, normalize_field_name
from suppa_mcp.utils import json_response


# ---------------------------------------------------------------------------
# Suppa 1.0 (source) HTTP client
# ---------------------------------------------------------------------------

def _v1_headers() -> dict[str, str]:
    h = {
        "Accept": "application/json, text/plain, */*",
        "Content-Type": "application/json; charset=UTF-8",
    }
    # Access token takes priority over API key (mirrors the 1.0 MCP server).
    if config.V1_ACCESS_TOKEN:
        h["X-Access-Token"] = config.V1_ACCESS_TOKEN
    elif config.V1_API_KEY:
        h["Authorization"] = f"Bearer {config.V1_API_KEY}"
    return h


def _v1_request(path: str, *, timeout: int = 60) -> Any:
    """GET request against the Suppa 1.0 API. Returns parsed JSON."""
    if not config.V1_API_KEY and not config.V1_ACCESS_TOKEN:
        raise RuntimeError(
            "Suppa 1.0 credentials missing: set SUPPA_V1_API_KEY or SUPPA_V1_ACCESS_TOKEN"
        )

    url = f"{config.V1_BASE_URL}/{path.lstrip('/')}"
    req = urllib.request.Request(url, headers=_v1_headers(), method="GET")
    try:
        with urllib.request.urlopen(req, timeout=timeout) as resp:
            raw = resp.read().decode("utf-8")
            return json.loads(raw) if raw.strip() else None
    except urllib.error.HTTPError as e:
        body = ""
        try:
            body = e.read().decode("utf-8", errors="replace")
        except Exception:
            pass
        raise RuntimeError(f"Suppa 1.0 HTTP {e.code} {e.reason}: {body}") from e
    except urllib.error.URLError as e:
        raise RuntimeError(f"Suppa 1.0 connection error: {e.reason}") from e


# ---------------------------------------------------------------------------
# Field-type mapping: Suppa 1.0 -> Suppa 2.0
# ---------------------------------------------------------------------------

# Real 2.0 types: text, numeric, integer, serial, boolean, timestamp, json,
# uuid, multi-language, enum, multi-enum, file, multi-file, one-to-many,
# many-to-one, many-to-many, many-to-many-backref, icon.
#
# Suppa 1.0 reports a Capitalized `type` plus a `sub_type` that often carries
# the real intent (e.g. String + MultilingualString = localized text).

_TYPE_MAP = {
    "string": "text",
    "text": "text",
    "longtext": "text",
    "integer": "integer",
    "int": "integer",
    "float": "numeric",
    "double": "numeric",
    "decimal": "numeric",
    "numeric": "numeric",
    "money": "numeric",
    "boolean": "boolean",
    "bool": "boolean",
    "datetime": "timestamp",
    "date": "timestamp",
    "timestamp": "timestamp",
    "json": "json",
    "jsonb": "json",
    "uuid": "uuid",
    "custom_enum": "enum",
    "enum": "enum",
    "multi_enum": "multi-enum",
    "attachment": "file",
    "file": "file",
    "image": "file",
}

# Suppa 1.0 relation sub_type -> 2.0 relation type.
_RELATION_MAP = {
    "one-to-many": "many-to-one",   # 1.0 "one-to-many" on a FK column = 2.0 many-to-one
    "many-to-one": "many-to-one",
    "many-to-many": "many-to-many",
}


def _map_type(v1_type: str, sub_type: Optional[str] = None) -> Optional[str]:
    """Map a Suppa 1.0 field type to a Suppa 2.0 field type. None if unsupported.

    Special cases:
      - String + MultilingualString -> multi-language
      - DateTime + Date sub_type    -> timestamp (with subType='date', handled by caller)
    """
    t = (v1_type or "").strip().lower()
    s = (sub_type or "").strip().lower()

    if s == "multilingualstring":
        return "multi-language"

    if t in _TYPE_MAP:
        return _TYPE_MAP[t]
    if s in _TYPE_MAP:
        return _TYPE_MAP[s]
    return None


def _date_sub_type(v1_type: str, sub_type: Optional[str]) -> Optional[str]:
    """Return 'date' when a timestamp field is date-only, else None (datetime)."""
    s = (sub_type or "").strip().lower()
    t = (v1_type or "").strip().lower()
    if s == "date" or t == "date":
        return "date"
    return None


def _enum_name_for(entity_name: str, field_name: str) -> str:
    """Stable enum bucket name for a migrated enum field (avoids cross-entity clashes)."""
    return f"{entity_name}_{field_name}"


# ---------------------------------------------------------------------------
# Planning
# ---------------------------------------------------------------------------

def _build_plan(
    entity_names: str = "",
    include_builtin: bool = False,
    skip_relations: bool = False,
) -> dict:
    """Fetch the 1.0 schema and build a structured migration plan."""
    all_entities = _v1_request("api/all_entities")
    if not isinstance(all_entities, list):
        raise RuntimeError("Unexpected response from api/all_entities (expected a list)")

    wanted = {n.strip().lower() for n in entity_names.split(",") if n.strip()}

    selected = []
    for e in all_entities:
        if not isinstance(e, dict):
            continue
        if e.get("builtin") and not include_builtin:
            continue
        name = str(e.get("name", ""))
        alias = str(e.get("alias", "") or name)
        if wanted and name.lower() not in wanted and alias.lower() not in wanted:
            continue
        selected.append(e)

    # Relation targets in 1.0 may reference an entity by its *alias* rather than
    # its canonical name. Build a resolver from both name and alias -> v2 name.
    target_resolver: dict[str, str] = {}
    for e in selected:
        v2 = normalize_entity_name(str(e.get("name", "")))
        for key in (str(e.get("name", "")), str(e.get("alias", "") or "")):
            if key:
                target_resolver[key.lower()] = v2

    plan_entities = []
    warnings: list[str] = []

    for e in selected:
        ent_name = str(e.get("name", ""))
        ent_title = str(e.get("alias", "") or ent_name)
        ent_id = e.get("id")
        v2_ent_name = normalize_entity_name(ent_name)

        try:
            props = _v1_request(f"api/entity_props/{ent_id}")
        except RuntimeError as ex:
            warnings.append(f"{ent_name}: failed to read props ({ex})")
            props = []
        if not isinstance(props, list):
            props = []

        scalar_fields: list[dict] = []
        enum_fields: list[dict] = []
        relation_fields: list[dict] = []

        for p in props:
            if not isinstance(p, dict):
                continue
            if p.get("system"):
                # System/built-in fields (id, createdAt, *_id, ...) are auto-created in 2.0.
                continue

            fname = str(p.get("name", ""))
            v2_fname = normalize_field_name(fname)
            ftitle = str(p.get("title", "") or fname)
            ftype = str(p.get("type", ""))
            fsub = p.get("sub_type") if isinstance(p.get("sub_type"), str) else None
            required = str(p.get("required", "never")).lower() not in ("", "never", "false")

            # max_length: 0 (or None) means "unlimited" in 1.0 -> omit in 2.0.
            raw_len = p.get("max_length")
            max_length = int(raw_len) if isinstance(raw_len, int) and raw_len > 0 else None
            raw_prec = p.get("precision")
            decimal_places = int(raw_prec) if isinstance(raw_prec, int) and raw_prec > 0 else None

            # Relations are identified by the 1.0 top-level type == "relation".
            if ftype.lower() == "relation":
                if skip_relations:
                    continue
                rel = p.get("relation") or {}
                target = str(rel.get("relation_target_entity_name", "")) if isinstance(rel, dict) else ""
                rel_type = _RELATION_MAP.get((fsub or "").lower(), "many-to-one")
                v2_target = target_resolver.get(target.lower())
                in_set = v2_target is not None
                if target and not in_set:
                    warnings.append(
                        f"{ent_name}.{fname}: relation target '{target}' is not in the migration set"
                    )
                relation_fields.append({
                    "v1_name": fname,
                    "name": v2_fname,
                    "title": ftitle,
                    "type": rel_type,
                    "required": required,
                    "relation_entity": v2_target or (normalize_entity_name(target) if target else None),
                    "target_in_set": in_set,
                })
                continue

            mapped = _map_type(ftype, fsub)
            if mapped is None:
                warnings.append(f"{ent_name}.{fname}: unsupported type '{ftype}/{fsub}' — skipped")
                continue

            if mapped == "enum":
                items = p.get("items") if isinstance(p.get("items"), list) else []
                values = [str(i.get("name") or i.get("id")) for i in items if isinstance(i, dict)]
                enum_fields.append({
                    "v1_name": fname,
                    "name": v2_fname,
                    "title": ftitle,
                    "type": "enum",
                    "required": required,
                    "enum_name": _enum_name_for(v2_ent_name, v2_fname),
                    "values": values,
                })
                continue

            multilingual = (fsub or "").lower() == "multilingualstring"
            sub = _date_sub_type(ftype, fsub) if mapped == "timestamp" else None
            field = {
                "v1_name": fname,
                "name": v2_fname,
                "title": ftitle,
                "type": mapped,
                "required": required,
                "sub_type": sub,
                "max_length": max_length if mapped == "text" else None,
                "decimal_places": decimal_places if mapped == "numeric" else None,
                "multilingual": multilingual,
            }
            scalar_fields.append(field)

        # Choose the entity title field: prefer 'name', then 'title', else first scalar.
        scalar_names = [f["name"] for f in scalar_fields]
        if "name" in scalar_names:
            title_field = "name"
        elif "title" in scalar_names:
            title_field = "title"
        else:
            title_field = scalar_names[0] if scalar_names else "name"

        plan_entities.append({
            "v1_name": ent_name,
            "name": v2_ent_name,
            "title": ent_title,
            "title_field_name": title_field,
            "scalar_fields": scalar_fields,
            "enum_fields": enum_fields,
            "relation_fields": relation_fields,
        })

    return {
        "source": config.V1_BASE_URL,
        "target": tenants.current().base_url,
        "entity_count": len(plan_entities),
        "entities": plan_entities,
        "warnings": warnings,
    }


# ---------------------------------------------------------------------------
# Execution
# ---------------------------------------------------------------------------

def _parse(result: str) -> Any:
    try:
        return json.loads(result)
    except (TypeError, ValueError):
        return result


def _execute(plan: dict) -> dict:
    """Apply the migration plan to the active Suppa 2.0 tenant. Two-pass for relations."""
    report: list[dict] = []

    # Pass 1: create entities with scalar + enum fields.
    for ent in plan["entities"]:
        name = ent["name"]
        steps: list[dict] = []

        try:
            res = entity_tools.create_entity(name, ent["title"], ent["title_field_name"])
            steps.append({"action": "create_entity", "ok": True, "result": _parse(res)})
        except Exception as ex:  # noqa: BLE001 - report and continue
            steps.append({"action": "create_entity", "ok": False, "error": str(ex)})

        for f in ent["scalar_fields"]:
            try:
                res = entity_tools.add_field(
                    name,
                    f["name"],
                    f["type"],
                    title=f["title"],
                    required=f.get("required", False),
                    sub_type=f.get("sub_type"),
                    max_length=f.get("max_length"),
                    decimal_places=f.get("decimal_places"),
                )
                steps.append({"action": f"add_field:{f['name']}", "ok": True, "result": _parse(res)})
            except Exception as ex:  # noqa: BLE001
                steps.append({"action": f"add_field:{f['name']}", "ok": False, "error": str(ex)})

        for f in ent["enum_fields"]:
            try:
                if f["values"]:
                    entity_tools.add_enum_values(f["enum_name"], ",".join(f["values"]))
                res = entity_tools.add_field(
                    name, f["name"], "enum", title=f["title"],
                    required=f.get("required", False), enum_name=f["enum_name"],
                )
                steps.append({"action": f"add_enum_field:{f['name']}", "ok": True, "result": _parse(res)})
            except Exception as ex:  # noqa: BLE001
                steps.append({"action": f"add_enum_field:{f['name']}", "ok": False, "error": str(ex)})

        report.append({"entity": name, "pass": 1, "steps": steps})

    # Pass 2: add relation fields (targets now exist).
    for ent in plan["entities"]:
        name = ent["name"]
        if not ent["relation_fields"]:
            continue
        steps = []
        for f in ent["relation_fields"]:
            if not f.get("relation_entity") or not f.get("target_in_set", True):
                steps.append({
                    "action": f"add_relation:{f['name']}", "ok": False,
                    "error": f"relation target not in migration set ({f.get('relation_entity')}) — skipped",
                })
                continue
            try:
                res = entity_tools.add_field(
                    name, f["name"], f["type"], title=f["title"],
                    required=f.get("required", False),
                    relation_entity=f.get("relation_entity"),
                )
                steps.append({"action": f"add_relation:{f['name']}", "ok": True, "result": _parse(res)})
            except Exception as ex:  # noqa: BLE001
                steps.append({"action": f"add_relation:{f['name']}", "ok": False, "error": str(ex)})
        report.append({"entity": name, "pass": 2, "steps": steps})

    return {"executed": True, "report": report}


# ---------------------------------------------------------------------------
# Public tool entry point
# ---------------------------------------------------------------------------

_REQUIRED_ENTITY_KEYS = (
    "name", "title", "title_field_name",
    "scalar_fields", "enum_fields", "relation_fields",
)


def _validate_plan(plan: Any) -> dict:
    """Validate the shape of a (possibly hand-edited) plan loaded from a file."""
    if not isinstance(plan, dict) or not isinstance(plan.get("entities"), list):
        raise RuntimeError("Invalid plan: expected an object with an 'entities' array")
    for i, ent in enumerate(plan["entities"]):
        if not isinstance(ent, dict):
            raise RuntimeError(f"Invalid plan: entity #{i} is not an object")
        missing = [k for k in _REQUIRED_ENTITY_KEYS if k not in ent]
        if missing:
            raise RuntimeError(
                f"Invalid plan: entity '{ent.get('name', i)}' is missing keys: {missing}"
            )
    plan.setdefault("entity_count", len(plan["entities"]))
    plan.setdefault("warnings", [])
    return plan


def migrate_entities(
    dry_run: bool = True,
    entity_names: str = "",
    include_builtin: bool = False,
    skip_relations: bool = False,
    output_file: str = "",
    plan_file: str = "",
) -> str:
    """Migrate entity schemas from Suppa 1.0 into the active Suppa 2.0 tenant.

    dry_run: when True (default), only returns the plan without writing to 2.0.
    entity_names: comma-separated list of 1.0 entity names/aliases to migrate (empty = all).
    include_builtin: include builtin/system entities (default: custom only).
    skip_relations: skip relation/foreign-key fields entirely.
    output_file: when set, write the migration plan as JSON to this path (for review/editing).
    plan_file: when set, load the plan from this JSON file instead of reading from Suppa 1.0.
    """
    if plan_file:
        with open(plan_file, encoding="utf-8") as f:
            plan = _validate_plan(json.load(f))
    else:
        plan = _build_plan(entity_names, include_builtin, skip_relations)

    written_to: Optional[str] = None
    if output_file:
        with open(output_file, "w", encoding="utf-8") as f:
            json.dump(plan, f, ensure_ascii=False, indent=2)
        written_to = output_file

    if dry_run:
        return json_response({
            "dry_run": True,
            "plan_written_to": written_to,
            "plan": plan,
        })

    result = _execute(plan)
    return json_response({
        "dry_run": False,
        "plan_written_to": written_to,
        "plan_summary": {
            "entity_count": plan["entity_count"],
            "warnings": plan.get("warnings", []),
        },
        **result,
    })
