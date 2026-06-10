"""Entity, Schema, Fields, and Enums tools."""

import json
import os
from typing import Optional

from suppa_mcp.http_client import (
    make_request, make_request_raw_bytes, search_entity, select_entity, insert_entity,
)
from suppa_mcp.utils import build_file_upload, make_filter, json_response, parse_json_param

# Builder field types that accept file uploads.
FILE_FIELD_TYPES = ("file", "multi-file")

RELATION_FIELD_TYPES = ("many-to-one", "one-to-many", "many-to-many", "many-to-many-backref")

# Every type the 2.0 builder accepts — used to reject typos client-side with a
# clear message instead of an opaque server 400.
VALID_FIELD_TYPES = (
    "text", "numeric", "integer", "serial", "boolean", "timestamp", "json",
    "uuid", "multi-language", "icon", "enum", "multi-enum", "file", "multi-file",
) + RELATION_FIELD_TYPES


# ---------------------------------------------------------------------------
# Tools
# ---------------------------------------------------------------------------

# Keys kept per entity in the default (slim) list_entities output. The raw
# schema listing can carry full field definitions per entity — hundreds of KB
# the model rarely needs at the listing stage (describe_entity has the rest).
_ENTITY_SUMMARY_KEYS = ("id", "name", "title", "alias", "titleFieldName",
                        "system", "builtin", "description")


def list_entities(search: str = "", full: bool = False) -> str:
    """List all entities (tables) available on the platform.

    Default output is a slim summary per entity; pass full=True for the raw rows.
    """
    result = make_request("GET", "/api/core/schema")
    if isinstance(result, list) and search:
        search_lower = search.lower()
        result = [e for e in result if isinstance(e, dict) and (
            search_lower in str(e.get("name", "")).lower()
            or search_lower in str(e.get("title", "")).lower()
        )]
    if isinstance(result, list) and not full:
        result = [
            {k: e[k] for k in _ENTITY_SUMMARY_KEYS if k in e} if isinstance(e, dict) else e
            for e in result
        ]
    return json_response(result)


def describe_entity(entity_name: str) -> str:
    """Get full schema of an entity including all fields, relations, and their types."""
    result = make_request("GET", f"/api/core/schema/{entity_name}")
    return json_response(result)


def search_records(
    entity_name: str,
    filters_json: str = "[]",
    fields_json: str = '{"id": true}',
    limit: int = 20,
    offset: int = 0,
    search: str = "",
    order_by: str = "createdAt:desc",
    match_any: bool = False,
) -> str:
    """Search records of any entity with filters.
    filters_json: JSON array of filter objects [{field, value, comparator}].
    fields_json: JSON object specifying which fields to return.
    order_by: 'field:direction' (e.g. 'createdAt:desc').
    match_any: when True, filters are combined with OR instead of AND.

    Returns {"records": [...], "returned": N, "has_more": bool, "next_offset": int|null}.
    """
    try:
        filters = parse_json_param(filters_json, "filters_json")
        fields = parse_json_param(fields_json, "fields_json")
    except ValueError as e:
        return json_response({"error": str(e)})

    # Tolerate common near-miss shapes instead of erroring:
    # a single filter object -> one-element list; a list of field names -> projection.
    if isinstance(filters, dict):
        filters = [filters]
    if isinstance(fields, list):
        fields = {str(f): True for f in fields}

    field, _, direction = order_by.partition(":")
    direction = direction.strip().lower() or "desc"
    if direction not in ("asc", "desc"):
        return json_response({"error": f"order_by direction must be 'asc' or 'desc', got '{direction}'."})
    order = [{"field": field.strip() or "createdAt", "order": direction}]

    # Fetch one extra row so the agent learns whether another page exists.
    # Cap at 500/page: larger responses blow the model's context — page instead.
    limit = max(1, min(limit, 500))
    rows = search_entity(entity_name, filters, fields, limit + 1, offset, order, search,
                         operator="or" if match_any else "and")
    has_more = len(rows) > limit
    return json_response({
        "records": rows[:limit],
        "returned": min(len(rows), limit),
        "has_more": has_more,
        "next_offset": offset + limit if has_more else None,
    })


def get_record(entity_name: str, record_id: int, fields_json: str = '{"id": true}') -> str:
    """Get a single record of any entity by its numeric id."""
    try:
        fields = parse_json_param(fields_json, "fields_json", dict)
    except ValueError as e:
        return json_response({"error": str(e)})
    result = select_entity(entity_name, [make_filter("id", record_id)], fields)
    if result is None:
        return json_response({
            "error": f"No record {record_id} in '{entity_name}' (wrong id, deleted, or no access)."
        })
    return json_response(result)


def create_entity(
    name: str,
    title: str,
    title_field_name: str = "title",
) -> str:
    """Create a new entity (database table) on the platform."""
    # The builder rejects a plain-string title and a missing `fields` key
    # (400: "title must be object or array", "fields must be an array"), so
    # send an i18n title object and an explicit (possibly empty) fields list.
    body = {
        "name": name,
        "title": title if isinstance(title, dict) else {"en": title},
        "titleFieldName": title_field_name,
        "fields": [],
    }
    result = make_request("POST", "/api/core/builder/create-entity", body)
    return json_response(result)


def add_field(
    entity_name: str,
    field_name: str,
    field_type: str,
    title: Optional[str] = None,
    required: bool = False,
    unique: bool = False,
    relation_entity: Optional[str] = None,
    enum_name: Optional[str] = None,
    sub_type: Optional[str] = None,
    max_length: Optional[int] = None,
    min_length: Optional[int] = None,
    decimal_places: Optional[int] = None,
    min_value: Optional[float] = None,
    max_value: Optional[float] = None,
    only_positive: bool = False,
) -> str:
    """Add a field to an existing entity.

    field_type: a real Suppa 2.0 type — text, numeric, integer, serial, boolean,
    timestamp, json, uuid, multi-language, icon, enum, multi-enum, file, multi-file,
    one-to-many, many-to-one, many-to-many, many-to-many-backref.
    There is NO date/datetime/richtext/email/url/phone/string type:
      - date-only  → field_type='timestamp' with sub_type='date'
      - localized  → field_type='multi-language'
    The legacy alias 'relation' is accepted and mapped to 'many-to-one'.
    For relation fields, provide relation_entity. For enum fields, provide enum_name.
    Constraints: max_length/min_length (text), decimal_places (numeric),
    min_value/max_value/only_positive (numeric).
    """
    # The platform has no relation type literally called "relation"; a foreign
    # key is "many-to-one" with the target entity in `relationTarget`.
    resolved_type = "many-to-one" if field_type == "relation" else field_type
    if relation_entity and resolved_type not in RELATION_FIELD_TYPES:
        resolved_type = "many-to-one"

    # Validate client-side: the builder's own errors for these are opaque.
    if resolved_type not in VALID_FIELD_TYPES:
        return json_response({
            "error": f"Unknown field_type '{field_type}'. There is no date/datetime/"
                     "richtext/email/url/phone/string type — use 'timestamp' "
                     "(+sub_type='date' for date-only) or 'multi-language'.",
            "valid_types": list(VALID_FIELD_TYPES),
        })
    if resolved_type in RELATION_FIELD_TYPES and not relation_entity:
        return json_response({
            "error": f"Field type '{resolved_type}' is a relation — pass relation_entity "
                     "with the target entity name (e.g. relation_entity='Users').",
        })
    if resolved_type in ("enum", "multi-enum") and not enum_name:
        return json_response({
            "error": f"Field type '{resolved_type}' requires enum_name — the qualified "
                     f"'{entity_name}.{field_name}'-style enum key. Create its values "
                     "with suppa_add_enum_values.",
        })

    field_def: dict = {
        "name": field_name,
        "type": resolved_type,
        "title": title if isinstance(title, dict) else {"en": title or field_name},
        "required": required,
        "unique": unique,
    }
    if sub_type:
        field_def["subType"] = sub_type
    # max_length / min_length of 0 means "no limit" in the source — omit them.
    if max_length is not None and max_length > 0:
        field_def["maxLength"] = max_length
    if min_length is not None and min_length > 0:
        field_def["minLength"] = min_length
    if decimal_places is not None:
        field_def["decimalPlaces"] = decimal_places
    if min_value is not None:
        field_def["minValue"] = min_value
    if max_value is not None:
        field_def["maxValue"] = max_value
    if only_positive:
        field_def["isOnlyPositive"] = True
    if relation_entity:
        field_def["relationTarget"] = relation_entity
    if enum_name:
        field_def["enumName"] = enum_name

    # Correct endpoint is /builder/{Entity}/add-fields and the body is the bare
    # array of field defs (the old /builder/add-fields with an {entityName,fields}
    # wrapper 404s).
    result = make_request("POST", f"/api/core/builder/{entity_name}/add-fields", [field_def])
    return json_response(result)


def add_enum_values(
    enum_name: str,
    values: str,
) -> str:
    """Add values to an enum (lookup table). values: comma-separated list of values to add.

    enum_name must be the qualified ``Entity.field`` key (e.g. ``Receipts.type``).
    Values that already exist in the enum are skipped, so a retried call can't
    create duplicate rows.
    """
    value_list = [v.strip() for v in values.split(",") if v.strip()]
    if not value_list:
        return json_response({"error": "No values provided — pass a comma-separated list."})

    existing_rows = search_entity(
        "Enums", [make_filter("name", enum_name)], {"id": True, "value": True}, limit=1000)
    existing = {str(r.get("value")) for r in existing_rows if isinstance(r, dict)}
    new_values = [v for v in value_list if v not in existing]
    skipped = [v for v in value_list if v in existing]

    result = []
    if new_values:
        # The /api/core/data-bulk/{entity} endpoint returns 201 but silently
        # persists nothing; the regular insert action actually stores the batch.
        result = insert_entity("Enums", [{"name": enum_name, "value": v} for v in new_values])
    return json_response({
        "added": new_values,
        "skipped_existing": skipped,
        "result": result,
    })


def list_field_types() -> str:
    """List the real Suppa 2.0 builder field types.

    Note: 2.0 has no date/datetime/richtext/email/url/phone/string type —
    use timestamp(+subType='date') for dates and multi-language for localized text.
    """
    types = [
        {"type": "text", "description": "Single-/multi-line text (max_length/min_length optional)"},
        {"type": "integer", "description": "Whole number"},
        {"type": "numeric", "description": "Decimal number (decimal_places/min_value/max_value optional)"},
        {"type": "serial", "description": "Auto-incrementing integer"},
        {"type": "boolean", "description": "True/false"},
        {"type": "timestamp", "description": "Date+time; for date-only set sub_type='date'"},
        {"type": "multi-language", "description": "Localized text object ({en, uk, ...})"},
        {"type": "json", "description": "JSON object/array"},
        {"type": "uuid", "description": "UUID value"},
        {"type": "icon", "description": "Icon reference"},
        {"type": "enum", "description": "Single lookup value (requires enum_name)"},
        {"type": "multi-enum", "description": "Multiple lookup values"},
        {"type": "many-to-one", "description": "Relation: many records → one target (requires relation_entity)"},
        {"type": "one-to-many", "description": "Relation: one record → many targets"},
        {"type": "many-to-many", "description": "Relation: many ↔ many"},
        {"type": "many-to-many-backref", "description": "Back-reference side of a many-to-many"},
        {"type": "file", "description": "Single file attachment"},
        {"type": "multi-file", "description": "Multiple file attachments"},
    ]
    return json_response(types)


# Field types whose values MUST be reference objects. A bare number/string for
# these returns HTTP 201 but the platform silently stores NULL (verified live
# via scripts/silent_error_probe.py) — the worst failure mode an agent can hit.
_SINGLE_REF_TYPES = ("enum", "many-to-one")
_MULTI_REF_TYPES = ("multi-enum", "many-to-many", "many-to-many-backref", "one-to-many")


def _ref_shape_problems(entity_name: str, fields: dict) -> list[str]:
    """Detect relation/enum values the platform would silently store as NULL.

    Conservative on purpose: only flags values whose field type is positively
    identified as a reference type AND whose shape is definitely wrong. If the
    schema can't be read, validation is skipped — never block a write on a
    transient schema error.
    """
    try:
        schema = make_request("GET", f"/api/core/schema/{entity_name}")
        defs = _extract_fields(schema)
    except Exception:  # noqa: BLE001
        return []
    types = {f.get("name"): str(f.get("type", "")).strip().lower().replace("_", "-")
             for f in defs if f.get("name")}

    def is_ref(v) -> bool:
        return isinstance(v, dict) and v.get("id") is not None

    problems = []
    for key, val in fields.items():
        ftype = types.get(key, "")
        if val is None:  # explicit clear is fine
            continue
        if ftype in _SINGLE_REF_TYPES and not is_ref(val):
            problems.append(
                f"'{key}' is a {ftype} field — write it as {{\"id\": N}} "
                f"(got {json.dumps(val, ensure_ascii=False)[:60]}). A bare value "
                "returns 201 but the platform silently stores NULL.")
        elif ftype in _MULTI_REF_TYPES and not (
                is_ref(val)
                or (isinstance(val, list) and all(is_ref(x) for x in val))):
            problems.append(
                f"'{key}' is a {ftype} field — write it as [{{\"id\": N}}, ...] "
                f"(got {json.dumps(val, ensure_ascii=False)[:60]}).")
    return problems


def _refuse_silent_null(entity_name: str, fields: dict):
    problems = _ref_shape_problems(entity_name, fields)
    if problems:
        return json_response({
            "error": "Refused: these values would be SILENTLY stored as NULL by the platform.",
            "problems": problems,
            "hint": "Look up ids via suppa_search_records (Enums for enum values; the "
                    "target entity for relations), then re-send as {\"id\": N}.",
        })
    return None


def create_record(entity_name: str, fields_json: str) -> str:
    """Create a new record in any entity. fields_json: JSON object of field values.

    Relation/enum values are shape-checked against the schema first — a bare
    number/string for those fields is refused with guidance, because the
    platform would return 201 and silently store NULL."""
    try:
        fields = parse_json_param(fields_json, "fields_json", dict)
    except ValueError as e:
        return json_response({"error": str(e)})
    refusal = _refuse_silent_null(entity_name, fields)
    if refusal:
        return refusal
    result = insert_entity(entity_name, [fields])
    return json_response(result[0] if result else None)


def update_record(entity_name: str, record_id: int, fields_json: str) -> str:
    """Update a record in any entity. fields_json: JSON object of field values to update.

    Relation/enum values are shape-checked against the schema first (see
    create_record) — malformed shapes are refused instead of silently nulled."""
    from suppa_mcp.http_client import update_entity
    try:
        fields = parse_json_param(fields_json, "fields_json", dict)
    except ValueError as e:
        return json_response({"error": str(e)})
    refusal = _refuse_silent_null(entity_name, fields)
    if refusal:
        return refusal
    result = update_entity(entity_name, record_id, fields)
    return json_response(result)


def _extract_fields(schema) -> list:
    """Pull the field list out of an entity schema, tolerant of response shape.

    The schema endpoint may return the field list directly, or a dict carrying it
    under ``fields``/``properties``/``columns``, or a name→def mapping.
    """
    if isinstance(schema, list):
        return [f for f in schema if isinstance(f, dict)]
    if isinstance(schema, dict):
        for key in ("fields", "properties", "columns"):
            val = schema.get(key)
            if isinstance(val, list):
                return [f for f in val if isinstance(f, dict)]
            if isinstance(val, dict):  # name -> definition mapping
                out = []
                for name, fdef in val.items():
                    if isinstance(fdef, dict):
                        out.append({**fdef, "name": fdef.get("name", name)})
                return out
    return []


def _file_fields(fields: list) -> list:
    """Names of file-type fields, definite matches first.

    A field is a definite match when its type is exactly ``file``/``multi-file``;
    we also accept any other type ending in ``file`` as a tolerant fallback.
    """
    definite, fuzzy = [], []
    for f in fields:
        name = f.get("name")
        if not name:
            continue
        ftype = str(f.get("type", "")).strip().lower().replace("_", "-")
        if ftype in FILE_FIELD_TYPES:
            definite.append(name)
        elif ftype.endswith("file"):
            fuzzy.append(name)
    return definite + fuzzy


def _resolve_entity_id(entity_name: str, schema) -> Optional[int]:
    """Resolve an entity's numeric id (per-tenant) from its schema or the list."""
    if isinstance(schema, dict) and schema.get("id") is not None:
        try:
            return int(schema["id"])
        except (TypeError, ValueError):
            pass
    listing = make_request("GET", "/api/core/schema")
    if isinstance(listing, list):
        for e in listing:
            if isinstance(e, dict) and str(e.get("name", "")) == entity_name and e.get("id") is not None:
                try:
                    return int(e["id"])
                except (TypeError, ValueError):
                    return None
    return None


def attach_file_to_record(
    entity_name: str,
    record_id: int,
    file_path: str,
    field_name: Optional[str] = None,
) -> str:
    """Upload a local file and attach it to a record (instance) of any entity.

    Detects the entity's file/attachment field automatically: if ``field_name`` is
    omitted it inspects the schema and uses the single file-type field (``file`` or
    ``multi-file``). When several file fields exist you must pass ``field_name``.
    Provide the absolute ``file_path``.
    """
    if not os.path.isfile(file_path):
        return json_response({"error": f"File not found: {file_path}"})

    schema = make_request("GET", f"/api/core/schema/{entity_name}")
    fields = _extract_fields(schema)
    if not fields:
        return json_response({"error": f"Could not read schema for entity '{entity_name}'."})

    file_field_names = _file_fields(fields)

    if field_name:
        if field_name not in {f.get("name") for f in fields}:
            return json_response({
                "error": f"Field '{field_name}' does not exist on '{entity_name}'.",
                "file_fields_available": file_field_names,
            })
    else:
        if not file_field_names:
            return json_response({
                "error": f"Entity '{entity_name}' has no file/attachment field to attach to. "
                         "Add a 'file' or 'multi-file' field first (suppa_add_field).",
            })
        if len(file_field_names) > 1:
            return json_response({
                "error": f"Entity '{entity_name}' has multiple file fields; specify field_name.",
                "file_fields_available": file_field_names,
            })
        field_name = file_field_names[0]

    entity_id = _resolve_entity_id(entity_name, schema)
    if entity_id is None:
        return json_response({"error": f"Could not resolve numeric id for entity '{entity_name}'."})

    meta = {
        "entityId": entity_id,
        "recordId": int(record_id),
        "entityFieldName": field_name,
        "entityName": entity_name,
        "type": None,
    }
    # Keep the error contract consistent with the validation branches above: a
    # failed build (too large) or upload (HTTP/connection error raised by
    # make_request_raw_bytes) returns a structured error rather than throwing.
    try:
        body, content_type = build_file_upload(meta, file_path)
        result = make_request_raw_bytes("POST", "/api/core/files/upload", body, content_type)
    except (OSError, ValueError, RuntimeError) as e:
        return json_response({
            "error": f"Upload failed: {e}",
            "entity": entity_name, "record_id": int(record_id), "field": field_name,
        })
    return json_response({
        "status": "ok",
        "entity": entity_name,
        "record_id": int(record_id),
        "field": field_name,
        "file": os.path.basename(file_path),
        "result": result,
    })


def delete_record(entity_name: str, record_id: int) -> str:
    """Delete a record (instance) from any entity.

    Removes a single instance, NOT the entity/schema. By design this module is
    add-only at the schema level (create_entity / add_field / add_enum_values) —
    there is no update-entity or remove-field operation, so fields can only be
    removed manually via the Suppa UI. Do not add one here.
    """
    from suppa_mcp.http_client import remove_entity
    result = remove_entity(entity_name, [make_filter("id", record_id)])
    return json_response(result)
