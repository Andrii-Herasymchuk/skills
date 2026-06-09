"""Entity, Schema, Fields, and Enums tools."""

import json
from typing import Optional

from suppa_mcp.http_client import (
    make_request, search_entity, insert_entity,
)
from suppa_mcp.utils import make_filter, json_response


# ---------------------------------------------------------------------------
# Tools
# ---------------------------------------------------------------------------

def list_entities(search: str = "") -> str:
    """List all entities (tables) available on the platform."""
    result = make_request("GET", "/api/core/schema")
    if isinstance(result, list) and search:
        search_lower = search.lower()
        result = [e for e in result if isinstance(e, dict) and (
            search_lower in str(e.get("name", "")).lower()
            or search_lower in str(e.get("title", "")).lower()
        )]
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
) -> str:
    """Search records of any entity with filters.
    filters_json: JSON array of filter objects [{field, value, comparator}].
    fields_json: JSON object specifying which fields to return.
    order_by: 'field:direction' (e.g. 'createdAt:desc').
    """
    filters = json.loads(filters_json)
    fields = json.loads(fields_json)

    order_parts = order_by.split(":")
    order = [{"field": order_parts[0], "order": order_parts[1] if len(order_parts) > 1 else "desc"}]

    results = search_entity(entity_name, filters, fields, limit, offset, order, search)
    return json_response(results)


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
    relation_types = ("many-to-one", "one-to-many", "many-to-many", "many-to-many-backref")
    if relation_entity and resolved_type not in relation_types:
        resolved_type = "many-to-one"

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
    """
    value_list = [v.strip() for v in values.split(",") if v.strip()]
    fields_list = [{"name": enum_name, "value": v} for v in value_list]

    # The /api/core/data-bulk/{entity} endpoint returns 201 but silently
    # persists nothing; the regular insert action actually stores the batch.
    result = insert_entity("Enums", fields_list)
    return json_response(result)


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


def create_record(entity_name: str, fields_json: str) -> str:
    """Create a new record in any entity. fields_json: JSON object of field values."""
    fields = json.loads(fields_json)
    result = insert_entity(entity_name, [fields])
    return json_response(result[0] if result else None)


def update_record(entity_name: str, record_id: int, fields_json: str) -> str:
    """Update a record in any entity. fields_json: JSON object of field values to update."""
    from suppa_mcp.http_client import update_entity
    fields = json.loads(fields_json)
    result = update_entity(entity_name, record_id, fields)
    return json_response(result)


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
