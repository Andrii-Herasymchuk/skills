"""Migration connector: copy entity schemas from Suppa 1.0 into Suppa 2.0.

Reads entities and their fields from a Suppa 1.0 backend (source) and recreates
them on the Suppa 2.0 backend (target) using the existing entity-builder helpers.

Source (1.0) endpoints:
  GET  api/all_entities         -> list of entities (tables)
  GET  api/entity_props/:id     -> list of fields (properties) for one entity

Target (2.0) is written via suppa_mcp.tools.entity helpers.
"""

import json
import urllib.request
import urllib.error
from typing import Any, Optional

from suppa_mcp import config, tenants
from suppa_mcp.tools import entity as entity_tools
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

# 2.0 supported types: text, integer, numeric, boolean, date, datetime, enum,
#                      relation, file, json, richtext, email, url, phone
_TYPE_MAP = {
    "string": "text",
    "text": "text",
    "longtext": "text",
    "varchar": "text",
    "char": "text",
    "integer": "integer",
    "int": "integer",
    "bigint": "integer",
    "smallint": "integer",
    "numeric": "numeric",
    "decimal": "numeric",
    "float": "numeric",
    "double": "numeric",
    "money": "numeric",
    "boolean": "boolean",
    "bool": "boolean",
    "date": "date",
    "datetime": "datetime",
    "timestamp": "datetime",
    "time": "datetime",
    "enum": "enum",
    "relation": "relation",
    "file": "file",
    "image": "file",
    "json": "json",
    "jsonb": "json",
    "object": "json",
    "array": "json",
    "richtext": "richtext",
    "html": "richtext",
    "email": "email",
    "url": "url",
    "link": "url",
    "phone": "phone",
}


def _map_type(v1_type: str, sub_type: Optional[str] = None) -> Optional[str]:
    """Map a Suppa 1.0 field type to a Suppa 2.0 field type. None if unsupported."""
    if v1_type:
        mapped = _TYPE_MAP.get(v1_type.lower())
        if mapped:
            return mapped
    if sub_type:
        return _TYPE_MAP.get(sub_type.lower())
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

    selected_names = {str(e.get("name", "")) for e in selected}

    plan_entities = []
    warnings: list[str] = []

    for e in selected:
        ent_name = str(e.get("name", ""))
        ent_title = str(e.get("alias", "") or ent_name)
        ent_id = e.get("id")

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
        title_field = "title"

        for p in props:
            if not isinstance(p, dict):
                continue
            if p.get("system"):
                # System/built-in fields (id, createdAt, ...) are auto-created in 2.0.
                continue

            fname = str(p.get("name", ""))
            ftitle = str(p.get("title", "") or fname)
            ftype = str(p.get("type", ""))
            fsub = p.get("sub_type")
            required = str(p.get("required", "never")).lower() not in ("", "never", "false")
            mapped = _map_type(ftype, fsub if isinstance(fsub, str) else None)

            if mapped is None:
                warnings.append(f"{ent_name}.{fname}: unsupported type '{ftype}' — skipped")
                continue

            if mapped == "relation":
                rel = p.get("relation") or {}
                target = str(rel.get("relation_target_entity_name", "")) if isinstance(rel, dict) else ""
                if skip_relations:
                    continue
                if target and target not in selected_names:
                    warnings.append(
                        f"{ent_name}.{fname}: relation target '{target}' is not in the migration set"
                    )
                relation_fields.append({
                    "name": fname,
                    "title": ftitle,
                    "type": "relation",
                    "required": required,
                    "relation_entity": target or None,
                })
            elif mapped == "enum":
                items = p.get("items") if isinstance(p.get("items"), list) else []
                values = [str(i.get("name") or i.get("id")) for i in items if isinstance(i, dict)]
                enum_fields.append({
                    "name": fname,
                    "title": ftitle,
                    "type": "enum",
                    "required": required,
                    "enum_name": _enum_name_for(ent_name, fname),
                    "values": values,
                })
            else:
                # Pick a reasonable title field for the entity.
                if fname in ("name", "title") and title_field == "title":
                    title_field = fname
                scalar_fields.append({
                    "name": fname,
                    "title": ftitle,
                    "type": mapped,
                    "required": required,
                })

        # Ensure the chosen title field actually exists among the migrated
        # scalar fields; otherwise 2.0 would reference a non-existent column.
        scalar_names = [f["name"] for f in scalar_fields]
        if title_field not in scalar_names:
            title_field = scalar_names[0] if scalar_names else "title"

        plan_entities.append({
            "name": ent_name,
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
    """Apply the migration plan to the Suppa 2.0 target. Two-pass for relations."""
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
                    name, f["name"], f["type"], f["title"], f["required"], False, None, None
                )
                steps.append({"action": f"add_field:{f['name']}", "ok": True, "result": _parse(res)})
            except Exception as ex:  # noqa: BLE001
                steps.append({"action": f"add_field:{f['name']}", "ok": False, "error": str(ex)})

        for f in ent["enum_fields"]:
            try:
                if f["values"]:
                    entity_tools.add_enum_values(f["enum_name"], ",".join(f["values"]))
                res = entity_tools.add_field(
                    name, f["name"], "enum", f["title"], f["required"], False, None, f["enum_name"]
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
            try:
                res = entity_tools.add_field(
                    name, f["name"], "relation", f["title"], f["required"], False,
                    f.get("relation_entity"), None,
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
    """Migrate entity schemas from Suppa 1.0 into Suppa 2.0.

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
