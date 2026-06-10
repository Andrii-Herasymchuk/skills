"""Docs, Pages, and PageBlocks tools."""

import re
from typing import Optional

from suppa_mcp.http_client import (
    make_request, data_url, custom_order_url, search_entity,
    select_entity, insert_entity, update_entity, remove_entity,
)
from suppa_mcp.utils import (
    make_filter, strip_html, json_response, wrap_html, unescape_unicode, parse_json_param,
)


# ---------------------------------------------------------------------------
# Constants
# ---------------------------------------------------------------------------

ENTITY_DOCS = "Docs"
ENTITY_PAGES = "Pages"
ENTITY_PAGE_BLOCKS = "PageBlocks"

DOC_FIELDS = {
    "id": True, "title": True, "createdAt": True, "updatedAt": True,
    "createdBy": {"id": True, "fullName": True},
    "isPublic": True, "icon": True,
}

PAGE_FIELDS = {
    "id": True, "title": True, "description": True,
    "doc": {"id": True, "title": True},
    "parent": {"id": True, "title": True},
    "createdAt": True, "updatedAt": True, "status": True,
    "isPublic": True, "isArchived": True, "icon": True,
    "createdBy": {"id": True, "fullName": True},
}

BLOCK_FIELDS = {
    "id": True, "type": True, "properties": True, "format": True,
    "parent": {"id": True},
    "children": "#expand_tree(10)",
    "createdAt": True,
}


# ---------------------------------------------------------------------------
# Block content helpers
# ---------------------------------------------------------------------------

def _block_to_text(block: dict, list_index: int = 1) -> str:
    """Convert a block to readable text. ``list_index`` numbers numberedList items."""
    btype = block.get("type", "")
    props = block.get("properties", {})
    title = strip_html(props.get("title", ""))

    if btype in ("head1", "head2", "head3"):
        level = int(btype[-1])
        return "#" * level + " " + title
    if btype == "text":
        return title
    if btype == "bulletList":
        return "• " + title
    if btype == "numberedList":
        return f"{list_index}. {title}"
    if btype == "checkList":
        checked = props.get("checked", False)
        return f"[{'x' if checked else ' '}] {title}"
    if btype == "quote":
        return "> " + title
    if btype == "code":
        lang = props.get("language", "")
        return f"```{lang}\n{title}\n```"
    if btype == "divider":
        return "---"
    if btype == "table":
        return f"[Table: {title or 'untitled'}]"
    if btype == "callout":
        return f"💡 {title}"
    return f"[{btype}] {title}" if title else f"[{btype}]"


def _build_block_properties(btype: str, title: str = "", table: dict | None = None) -> dict:
    """Build properties object for a block type."""
    if btype == "table" and table:
        return table
    if btype == "divider":
        return {}
    # Heal \uXXXX-escaped text for prose blocks; leave code/source verbatim.
    props: dict = {"title": wrap_html(title, heal=btype != "code")}
    if btype == "code":
        props["language"] = ""
    if btype == "checkList":
        props["checked"] = False
    return props


def _blocks_from_json(page_id: int, blocks_json: str) -> list[dict]:
    """Parse a blocks_json array into PageBlocks insert payloads.

    Raises ValueError (with an actionable message) on malformed JSON or a
    non-array payload — callers turn that into a structured tool error.
    """
    parsed = parse_json_param(blocks_json, "blocks_json", list)
    insert_fields = []
    for bd in parsed:
        if not isinstance(bd, dict):
            raise ValueError(
                f"blocks_json entries must be objects like {{\"type\": \"text\", "
                f"\"title\": \"...\"}}, got {type(bd).__name__}."
            )
        btype = bd.get("type", "text")
        if isinstance(bd.get("properties"), dict):
            props = bd["properties"]
            # Heal \uXXXX-escaped title text even on the explicit-properties path
            # (skip code, where such sequences may be genuine source).
            if btype != "code" and isinstance(props.get("title"), str):
                props["title"] = unescape_unicode(props["title"])
        else:
            props = _build_block_properties(btype, bd.get("title", ""), bd.get("table"))
        insert_fields.append({
            "page": {"id": page_id},
            "type": btype,
            "properties": props,
            "format": bd.get("format", {"block_color": ""}),
        })
    return insert_fields


def _custom_order_by(page_id: int) -> list[dict]:
    """The orderBy that returns PageBlocks in display (custom) order.

    Block order lives in a custom-order index, not a scalar field, so it must be
    read with the platform's ``#custom_order`` orderBy function keyed by the page
    context — exactly as the Suppa UI does. A plain orderBy returns insertion order.
    """
    return [{"field": "page", "order": "desc", "function": "#custom_order", "args": [page_id]}]


def _flatten_block_tree(rows: list, _seen: set | None = None) -> list:
    """Depth-first flatten of the parent/children tree, preserving order.

    The custom-order read returns only top-level blocks (parent IS null) with
    their nested blocks under ``children`` (#expand_tree). Downstream helpers want
    a single ordered list, so we inline the children in place and drop the now
    redundant nested arrays. Defensive against a malformed response: non-dict
    rows and non-list ``children`` are skipped, and ids are de-duplicated so an
    includeDeletedRelations echo can't surface the same block twice.
    """
    seen = _seen if _seen is not None else set()
    out: list = []
    for r in rows:
        if not isinstance(r, dict):
            continue
        children = r.pop("children", None)
        bid = r.get("id")
        if bid is not None and bid in seen:
            continue
        if bid is not None:
            seen.add(bid)
        out.append(r)
        if isinstance(children, list) and children:
            out.extend(_flatten_block_tree(children, seen))
    return out


def _fetch_blocks(page_id: int) -> list:
    """Fetch a page's blocks in custom (display) order (used by get_blocks/read_page)."""
    body = {
        "fields": BLOCK_FIELDS,
        "conditions": {"operator": "and", "filters": [
            {"field": "page.id", "comparator": "=", "value": page_id},
            {"field": "parent", "comparator": "=", "value": None},
        ]},
        "orderBy": _custom_order_by(page_id),
        "includeDeletedRelations": True,
    }
    rows = make_request("POST", data_url(ENTITY_PAGE_BLOCKS, "select") + "?markAsView=false", body)
    return _flatten_block_tree(rows if isinstance(rows, list) else [])


# ---------------------------------------------------------------------------
# Docs tools
# ---------------------------------------------------------------------------

def list_docs(search: str = "", limit: int = 20) -> str:
    """List all documents, optionally filtering by title."""
    filters = []
    if search:
        filters.append(make_filter("title", f"%{search}%", "like"))
    results = search_entity(ENTITY_DOCS, filters, DOC_FIELDS, limit)
    return json_response(results)


def get_doc(doc_id: int) -> str:
    """Get a document by ID, including its pages."""
    result = select_entity(ENTITY_DOCS, [make_filter("id", doc_id)], {
        **DOC_FIELDS,
        "pages": {"id": True, "title": True, "status": True, "parent": {"id": True}},
    })
    return json_response(result)


def create_doc(title: str, is_public: bool = False) -> str:
    """Create a new document."""
    result = insert_entity(ENTITY_DOCS, [{"title": unescape_unicode(title), "isPublic": is_public}])
    return json_response(result[0] if result else None)


def update_doc(doc_id: int, title: Optional[str] = None, is_public: Optional[bool] = None) -> str:
    """Update a document's title or visibility."""
    fields: dict = {}
    if title is not None:
        fields["title"] = unescape_unicode(title)
    if is_public is not None:
        fields["isPublic"] = is_public
    if not fields:
        return json_response({"error": "No fields to update"})
    result = update_entity(ENTITY_DOCS, doc_id, fields)
    return json_response(result)


def delete_doc(doc_id: int) -> str:
    """Delete a document."""
    result = remove_entity(ENTITY_DOCS, [make_filter("id", doc_id)])
    return json_response(result)


# ---------------------------------------------------------------------------
# Pages tools
# ---------------------------------------------------------------------------

def list_pages(doc_id: int, limit: int = 50) -> str:
    """List all pages in a document."""
    results = search_entity(
        ENTITY_PAGES,
        [make_filter("doc", {"id": doc_id})],
        PAGE_FIELDS, limit,
        order_by=[{"field": "createdAt", "order": "asc"}],
    )
    return json_response(results)


def get_page(page_id: int) -> str:
    """Get a page by ID with metadata."""
    result = select_entity(ENTITY_PAGES, [make_filter("id", page_id)], PAGE_FIELDS)
    return json_response(result)


def create_page(
    doc_id: int,
    title: str,
    parent_id: Optional[int] = None,
    description: Optional[str] = None,
    icon: Optional[str] = None,
) -> str:
    """Create a new page in a document."""
    fields: dict = {"doc": {"id": doc_id}, "title": unescape_unicode(title)}
    if parent_id:
        fields["parent"] = {"id": parent_id}
    if description:
        fields["description"] = unescape_unicode(description)
    if icon:
        fields["icon"] = icon
    result = insert_entity(ENTITY_PAGES, [fields])
    return json_response(result[0] if result else None)


def update_page(
    page_id: int,
    title: Optional[str] = None,
    description: Optional[str] = None,
    icon: Optional[str] = None,
    is_public: Optional[bool] = None,
) -> str:
    """Update a page's metadata."""
    fields: dict = {}
    if title is not None:
        fields["title"] = unescape_unicode(title)
    if description is not None:
        fields["description"] = unescape_unicode(description)
    if icon is not None:
        fields["icon"] = icon
    if is_public is not None:
        fields["isPublic"] = is_public
    if not fields:
        return json_response({"error": "No fields to update"})
    result = update_entity(ENTITY_PAGES, page_id, fields)
    return json_response(result)


def delete_page(page_id: int) -> str:
    """Delete a page."""
    result = remove_entity(ENTITY_PAGES, [make_filter("id", page_id)])
    return json_response(result)


# ---------------------------------------------------------------------------
# Blocks tools
# ---------------------------------------------------------------------------

def get_blocks(page_id: int) -> str:
    """Get all blocks on a page (creation order)."""
    return json_response(_fetch_blocks(page_id))


def read_page(page_id: int) -> str:
    """Read a page's content as human-readable text (markdown-like)."""
    lines = []
    number = 0  # running counter for consecutive numberedList blocks
    for block in _fetch_blocks(page_id):
        number = number + 1 if block.get("type") == "numberedList" else 0
        lines.append(_block_to_text(block, list_index=max(number, 1)))
    return "\n\n".join(lines) if lines else "(empty page)"


def create_blocks(page_id: int, blocks_json: str) -> str:
    """Create blocks on a page. blocks_json is a JSON array of {type, title, properties?, format?} objects.
    Supported types: text, head1, head2, head3, bulletList, numberedList, checkList, quote, callout, divider, code, table, toggle, image, embed, bookmark, linkToPage, columns, button.
    """
    try:
        payload = _blocks_from_json(page_id, blocks_json)
    except ValueError as e:
        return json_response({"error": str(e)})
    result = insert_entity(
        ENTITY_PAGE_BLOCKS, payload,
        returning={"id": True, "type": True},
    )
    return json_response(result)


def insert_block(
    page_id: int,
    blocks_json: str,
    after_id: Optional[int] = None,
    before_id: Optional[int] = None,
) -> str:
    """Insert block(s) at a specific position on a page.
    Provide after_id to insert after that block, or before_id to insert before it.
    blocks_json: JSON array of {type, title, properties?, format?}.
    """
    if not after_id and not before_id:
        return json_response({"error": "Provide after_id or before_id to specify position"})

    try:
        payload = _blocks_from_json(page_id, blocks_json)
    except ValueError as e:
        return json_response({"error": str(e)})
    res = make_request("POST", data_url(ENTITY_PAGE_BLOCKS, "insert"),
                      {"fields": payload,
                       "returning": {"id": True, "type": True}})
    # The insert action normally returns a list of inserted rows, but an empty
    # body unwraps to None and some endpoints return a bare dict — coerce before
    # iterating so a successful-but-empty response can't crash the tool.
    rows = res if isinstance(res, list) else ([res] if isinstance(res, dict) else [])
    new_ids = [r["id"] for r in rows if isinstance(r, dict) and r.get("id") is not None]
    if not new_ids:
        return json_response({"error": "Insert returned no block ids; nothing to position.", "raw": res})

    # Reorder — API reverses multi-block order, so we always reverse
    reorder_body: dict = {
        "instanceIds": list(reversed(new_ids)),
        "contextFieldName": "page",
        "contextValue": page_id,
        "updates": {},
    }
    if after_id:
        reorder_body["beforeInstanceId"] = after_id
    elif before_id:
        reorder_body["afterInstanceId"] = before_id

    # The blocks already exist at this point. If only the positioning fails,
    # report partial success with the ids — raising would hide the insert and
    # bait the agent into retrying, which duplicates the blocks.
    try:
        make_request("POST", custom_order_url(ENTITY_PAGE_BLOCKS), reorder_body)
    except RuntimeError as e:
        return json_response({
            "inserted_ids": new_ids,
            "warning": f"Blocks were created (at the end of the page) but positioning failed: {e}. "
                       "Do NOT re-insert — use suppa_reorder_blocks with these ids instead.",
        })
    return json_response({"inserted_ids": new_ids, "position": "after" if after_id else "before", "anchor": after_id or before_id})


def update_block(block_id: int, title: Optional[str] = None, properties_json: Optional[str] = None) -> str:
    """Update a block's content. Provide title (HTML) or full properties_json."""
    fields: dict = {}
    if properties_json:
        try:
            props = parse_json_param(properties_json, "properties_json", dict)
        except ValueError as e:
            return json_response({"error": str(e)})
        # Heal \uXXXX-escaped title text on this path too (same rule as
        # _blocks_from_json): prose blocks are healed, code blocks left verbatim.
        if isinstance(props.get("title"), str):
            existing = select_entity(ENTITY_PAGE_BLOCKS, [make_filter("id", block_id)],
                                     {"id": True, "type": True})
            if not (isinstance(existing, dict) and existing.get("type") == "code"):
                props["title"] = unescape_unicode(props["title"])
        fields["properties"] = props
    elif title is not None:
        # The title path heals \uXXXX escapes — but not for code blocks, where the
        # escapes may be genuine source. update_block has no type arg, so look it up.
        existing = select_entity(ENTITY_PAGE_BLOCKS, [make_filter("id", block_id)], {"id": True, "type": True})
        is_code = isinstance(existing, dict) and existing.get("type") == "code"
        fields["properties"] = {"title": wrap_html(title, heal=not is_code)}
    else:
        return json_response({"error": "Provide title or properties_json"})
    result = update_entity(ENTITY_PAGE_BLOCKS, block_id, fields)
    return json_response(result)


def delete_block(block_id: int) -> str:
    """Delete a single block."""
    result = remove_entity(ENTITY_PAGE_BLOCKS, [make_filter("id", block_id)])
    return json_response(result)


def reorder_blocks(
    page_id: int,
    block_ids: str,
    after_id: Optional[int] = None,
    before_id: Optional[int] = None,
) -> str:
    """Reorder blocks within a page. block_ids: comma-separated IDs to move.
    Provide after_id to place them after that block, or before_id to place before it.
    """
    if not after_id and not before_id:
        return json_response({"error": "Provide after_id or before_id"})

    try:
        ids = [int(x.strip()) for x in block_ids.split(",") if x.strip()]
    except ValueError:
        return json_response({"error": f"block_ids must be comma-separated integers, got '{block_ids}'."})
    if not ids:
        return json_response({"error": "block_ids is empty — pass at least one block id."})

    # API reverses multi-block order, so we always reverse
    body: dict = {
        "instanceIds": list(reversed(ids)),
        "contextFieldName": "page",
        "contextValue": page_id,
        "updates": {},
    }
    if after_id:
        body["beforeInstanceId"] = after_id
    elif before_id:
        body["afterInstanceId"] = before_id

    make_request("POST", custom_order_url(ENTITY_PAGE_BLOCKS), body)
    return json_response({"reordered": ids, "position": "after" if after_id else "before", "anchor": after_id or before_id})
