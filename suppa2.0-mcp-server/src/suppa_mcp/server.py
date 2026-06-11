"""Suppa MCP Server — unified gateway to the Suppa platform."""

from typing import Annotated

from mcp.server.fastmcp import FastMCP
from mcp.types import ToolAnnotations
from pydantic import Field

from suppa_mcp.tools import tasks, docs, entity, forms, migrate
from suppa_mcp.utils import confirm_required

# Tool-behavior hints (MCP spec): clients use these for auto-approval policies.
# _READ touches nothing; _ADD only creates new data; _MUT changes or removes
# existing data (and is additionally approval-gated via confirm=true).
_READ = ToolAnnotations(readOnlyHint=True)
_ADD = ToolAnnotations(readOnlyHint=False, destructiveHint=False, idempotentHint=False)
_MUT = ToolAnnotations(readOnlyHint=False, destructiveHint=True, idempotentHint=True)

# Shared parameter types: Field descriptions land in the tools' inputSchema, so
# the model sees the format guidance at call time — not only in the docstring.
Confirm = Annotated[bool, Field(
    description="Set true ONLY after the user explicitly approved this exact change. "
                "First call without it to get a confirmation preview.")]
ProjectionJson = Annotated[str, Field(
    description='JSON projection of fields to return, e.g. {"id": true, "title": true, '
                '"owner": {"id": true, "fullName": true}}. Enums: {"myEnum": {"value": true}}.')]
RecordValuesJson = Annotated[str, Field(
    description='JSON object of field values. Relations/enums as {"id": N}, e.g. '
                '{"title": "X", "customer": {"id": 7}, "status": {"id": 12}}.')]
TenantArg = Annotated[str, Field(
    description="Tenant alias ('testing'), host ('testing.modern.me'), or full URL.")]
DeadlineArg = Annotated[str | None, Field(
    description="'today', 'tomorrow', '+3d', '+2h', '+30m', '+1w', or ISO datetime "
                "(naive = UTC; prefer an explicit offset like +03:00).")]
BlocksJson = Annotated[str, Field(
    description='JSON array of blocks: [{"type": "head1|text|bulletList|numberedList|'
                'checkList|quote|callout|divider|code|table|toggle", "title": "text or HTML"}].')]
EntityName = Annotated[str, Field(
    description="Exact entity name, e.g. 'Tasks' — discover via suppa_list_entities.")]
TaskSearch = Annotated[str, Field(description="Free-text search over task titles.")]
MyFlag = Annotated[bool, Field(description="Only tasks assigned to the authenticated user.")]
ActiveFlag = Annotated[bool, Field(description="Only tasks whose stage status is active/in-progress.")]
OverdueFlag = Annotated[bool, Field(description="Only active tasks whose deadline has passed.")]
DueTodayFlag = Annotated[bool, Field(description="Only tasks with a deadline today (UTC).")]
ProjectId = Annotated[int | None, Field(description="Project id to scope to.")]
WorkflowId = Annotated[int | None, Field(description="Workflow id — see suppa_list_workflows.")]
StageIdOpt = Annotated[int | None, Field(description="Stage id — see suppa_list_stages.")]
AssigneeId = Annotated[int | None, Field(description="Assignee user id — find via suppa_search_users.")]
TypeId = Annotated[int | None, Field(description="Task type id — see suppa_list_task_types.")]
PriorityId = Annotated[int | None, Field(description="Priority id.")]
TaskDescriptionNew = Annotated[str, Field(
    description="Task description; HTML or plain text (plain is wrapped in <p>).")]
TaskDescriptionUpd = Annotated[str | None, Field(
    description="New description; HTML or plain text (plain is wrapped in <p>).")]
FormColumns = Annotated[int, Field(description="Grid column count for the form layout.")]
GenFields = Annotated[str | None, Field(
    description="Comma-separated entity field names to include/order; default: all client-created fields.")]

mcp = FastMCP(
    "suppa-2.0",
    instructions="""Suppa Platform MCP Server — manage Tasks, Docs/Pages, Entities, Forms, and file attachments on modern.suppa.me.

AUTHENTICATION — RESOLVE THIS BEFORE ANY OTHER SUPPA WORK
- Auth is an interactive Google browser sign-in. There is NO API key for an end user to find or paste — so NEVER ask the user for a token, key, or password. If you're tempted to ask for credentials, call suppa_login instead.
- At the start of Suppa work, if you don't already know the user is signed in, call suppa_list_tenants (cheap, read-only). Look at the ACTIVE tenant: if "authenticated": false or "needs_login": true, the user is not signed in.
- Whenever the user is not signed in — OR any tool returns "No Suppa credentials" / HTTP 401 / "session could not be refreshed" / a ReloginRequired error — DO NOT STOP and DO NOT ask for a key. Authenticate yourself:
    1. Call suppa_login  (or suppa_login(tenant="<alias|host|url>") to target a specific instance; default is the active tenant). This OPENS A GOOGLE SIGN-IN PAGE in the user's default browser — a local page served at http://localhost:8080.
    2. Tell the user in plain words: "I've opened a Google sign-in page in your browser — pick your account to finish signing in." If the browser didn't open, the tool result carries the URL; give it to them to open manually.
    3. suppa_login blocks until they finish and returns {"status":"ok"}. THEN retry the original action. Tokens are stored in the OS keychain and auto-refresh, so this is a one-time step per tenant — you won't need to repeat it next session.
- A static SUPPA_API_KEY in the client env is supported (CI / single-tenant) and, when present, means no login is needed — but it is optional and most users won't have one.
- Use suppa_diagnostics to validate the whole setup; it reports the login_origin that must be whitelisted. ONE-TIME ORG SETUP: the loopback origin (http://localhost:8080) must be added to the Google OAuth client's "Authorized JavaScript origins". If the sign-in page opens but never completes, that missing whitelist entry is almost always why — surface this to the user so an admin can add it.
- suppa_use_tenant switches the active instance for ALL later calls; suppa_list_tenants shows what's known and authenticated.

DATA BASICS
- IDs are integers (not UUIDs).
- Dates are ISO-8601 strings. A naive datetime (no offset) is treated as UTC — include an explicit offset (e.g. +03:00) or pre-convert local times to UTC to avoid a silent shift.
- Task deadlines also accept 'today', 'tomorrow', '+3d', '+2h', '+30m', '+1w'.
- WRITE relations as {"id": N} and enum fields as {"id": <enumValueId>} — a bare number/string would return 201 but silently store null; suppa_create_record/suppa_update_record therefore REFUSE malformed shapes with guidance.
- READ enum fields back as objects: project {"myEnum": {"value": true}} and read .value, never as a bare string.
- HTML content (descriptions, comments, blocks): plain text is auto-wrapped in <p>…</p>; to pass raw HTML start the string with <.
- A document's LAST page cannot be deleted (platform rule) — delete the doc itself instead.

SEARCH & FILTERS
- Filters: {"field": "name", "value": "...", "comparator": "="} — comparators: =, !=, <, >, <=, >=, like, in, is null, is not null.
- 'like' requires SQL wildcards: %substring%. 'in' takes a JSON array value.
- Filters combine with AND by default; pass match_any=true (search_records) for OR.
- Dotted field paths work in filters: "stage.status.value", "owner.id".
- Magic value "$current-user" resolves to the authenticated user's ID.
- Project only the fields you need (fields_json) — it keeps responses small and fast.
- suppa_search_tasks / suppa_search_records return {…, "has_more", "next_offset"}: when has_more is true, re-call with offset=next_offset to page; never assume the first page is everything.
- One record by id: suppa_get_record (any entity) / suppa_get_task / suppa_get_doc — no filters needed.
- Discover schema first when unsure: suppa_list_entities → suppa_describe_entity, then suppa_search_records.

APPROVAL GATES (human-in-the-loop)
- Every update/move/close/delete tool returns {"status": "confirmation_required"} when called without confirm=true, and performs NOTHING.
- On that response: show the user what will change, get explicit approval, then re-call the same tool with confirm=true. Never set confirm=true on the first call without the user's go-ahead.
- Create/read tools (and comments) need no confirmation.

ENTITY BUILDER (add-only by design)
- Real field types only: text, numeric, integer, serial, boolean, timestamp, json, uuid, multi-language, icon, enum, multi-enum, file, multi-file, many-to-one, one-to-many, many-to-many, many-to-many-backref. There is NO date/datetime/richtext/email/url/phone type — use timestamp (+sub_type='date') or multi-language.
- Relations need relation_entity; enums need enum_name (qualified 'Entity.field') with values added via suppa_add_enum_values.
- Removing/altering existing fields is UI-only by design — this server can only add.

MIGRATION (Suppa 1.0 → 2.0)
- Always dry-run first: suppa_migrate_entities_from_v1(dry_run=true, output_file="plan.json"), review/edit the plan, then execute with plan_file="plan.json", dry_run=false.
""",
)


# ---------------------------------------------------------------------------
# Tasks tools
# ---------------------------------------------------------------------------

@mcp.tool(annotations=_READ)
def suppa_get_me() -> str:
    """Get the current authenticated user's profile (name, position, roles)."""
    return tasks.get_me()


@mcp.tool(annotations=_READ)
def suppa_search_tasks(
    search: TaskSearch = "",
    my: MyFlag = False,
    active: ActiveFlag = False,
    overdue: OverdueFlag = False,
    due_today: DueTodayFlag = False,
    project_id: ProjectId = None,
    workflow_id: WorkflowId = None,
    stage_id: StageIdOpt = None,
    assigned_to_id: AssigneeId = None,
    limit: int = 20,
    offset: int = 0,
) -> str:
    """Search tasks. Use my=true for your tasks, active=true for open tasks, or search by title substring."""
    return tasks.search_tasks(search, my, active, overdue, due_today,
                             project_id, workflow_id, stage_id, assigned_to_id, limit, offset)


@mcp.tool(annotations=_READ)
def suppa_count_tasks(
    my: MyFlag = False,
    active: ActiveFlag = False,
    project_id: ProjectId = None,
    workflow_id: WorkflowId = None,
    search: TaskSearch = "",
    overdue: OverdueFlag = False,
    due_today: DueTodayFlag = False,
) -> str:
    """Count tasks matching filters without returning full data."""
    return tasks.count_tasks(my, active, project_id, workflow_id, search, overdue, due_today)


@mcp.tool(annotations=_READ)
def suppa_get_task(task_id: int) -> str:
    """Get full details of a task by its ID."""
    return tasks.get_task(task_id)


@mcp.tool(annotations=_ADD)
def suppa_create_task(
    title: str,
    description: TaskDescriptionNew = "",
    assigned_to_id: AssigneeId = None,
    project_id: ProjectId = None,
    workflow_id: WorkflowId = None,
    stage_id: StageIdOpt = None,
    type_id: TypeId = None,
    priority_id: PriorityId = None,
    deadline: DeadlineArg = None,
    parent_id: Annotated[int | None, Field(description="Parent task id — makes this a subtask.")] = None,
) -> str:
    """Create a new task. Deadline accepts: 'today', 'tomorrow', '+3d', '+2h', '+30m', '+1w', or ISO datetime."""
    return tasks.create_task(title, description, assigned_to_id, project_id,
                            workflow_id, stage_id, type_id, priority_id, deadline, parent_id)


@mcp.tool(annotations=_MUT)
def suppa_update_task(
    task_id: int,
    title: str | None = None,
    description: TaskDescriptionUpd = None,
    assigned_to_id: AssigneeId = None,
    project_id: ProjectId = None,
    workflow_id: WorkflowId = None,
    stage_id: StageIdOpt = None,
    type_id: TypeId = None,
    priority_id: PriorityId = None,
    deadline: DeadlineArg = None,
    confirm: Confirm = False,
) -> str:
    """Update fields on an existing task. Only provided fields are changed.

    APPROVAL GATE: without confirm=true this returns a confirmation request and
    changes nothing. Get the user's approval, then re-call with confirm=true."""
    if not confirm:
        changes = {k: v for k, v in {
            "title": title, "description": description, "assigned_to_id": assigned_to_id,
            "project_id": project_id, "workflow_id": workflow_id, "stage_id": stage_id,
            "type_id": type_id, "priority_id": priority_id, "deadline": deadline,
        }.items() if v is not None}
        return confirm_required("update task", {"task_id": task_id}, changes)
    return tasks.update_task(task_id, title, description, assigned_to_id, project_id,
                           workflow_id, stage_id, type_id, priority_id, deadline)


@mcp.tool(annotations=_MUT)
def suppa_delete_task(task_id: int, confirm: Confirm = False) -> str:
    """Soft-delete a task.

    APPROVAL GATE: without confirm=true this returns a confirmation request and
    deletes nothing. Get the user's approval, then re-call with confirm=true."""
    if not confirm:
        return confirm_required("delete task", {"task_id": task_id})
    return tasks.delete_task(task_id)


@mcp.tool(annotations=_MUT)
def suppa_move_task(task_id: int, stage_id: Annotated[int, Field(description="Target stage id; must belong to the task's workflow (suppa_list_stages).")], confirm: Confirm = False) -> str:
    """Move a task to a different workflow stage.

    APPROVAL GATE: without confirm=true this returns a confirmation request and
    changes nothing. Get the user's approval, then re-call with confirm=true."""
    if not confirm:
        return confirm_required("move task", {"task_id": task_id}, {"stage_id": stage_id})
    return tasks.move_task(task_id, stage_id)


@mcp.tool(annotations=_MUT)
def suppa_close_task(task_id: int, confirm: Confirm = False) -> str:
    """Close a task by moving it to the workflow's completed stage.

    APPROVAL GATE: without confirm=true this returns a confirmation request and
    changes nothing. Get the user's approval, then re-call with confirm=true."""
    if not confirm:
        return confirm_required("close task", {"task_id": task_id})
    return tasks.close_task(task_id)


@mcp.tool(annotations=_ADD)
def suppa_add_comment(
    task_id: int,
    content: Annotated[str, Field(description="Comment text; plain text is wrapped in <p>, raw HTML passes through.")],
    mention_ids: Annotated[str | None, Field(description="@mentions as comma-separated 'userId:Name' pairs, e.g. '15:Ivan Petrenko'.")] = None,
) -> str:
    """Add a comment to a task. Supports HTML. mention_ids: comma-separated 'userId:Name' pairs for @mentions."""
    return tasks.add_comment(task_id, content, mention_ids)


@mcp.tool(annotations=_READ)
def suppa_get_comments(task_id: int, limit: int = 30) -> str:
    """Get the latest N comments on a task, in chronological (oldest-first) order."""
    return tasks.get_comments(task_id, limit)


@mcp.tool(annotations=_ADD)
def suppa_attach_file(
    task_id: int,
    file_path: Annotated[str, Field(description="Absolute local path of the file to upload (max 100 MiB).")],
) -> str:
    """Upload a local file and attach it to a task."""
    return tasks.attach_file(task_id, file_path)


@mcp.tool(annotations=_READ)
def suppa_list_workflows(name: str | None = None) -> str:
    """List all workflows. Optionally filter by name."""
    return tasks.list_workflows(name)


@mcp.tool(annotations=_READ)
def suppa_list_stages(workflow_id: Annotated[int, Field(description="Workflow id — see suppa_list_workflows.")]) -> str:
    """List all stages in a specific workflow."""
    return tasks.list_stages(workflow_id)


@mcp.tool(annotations=_READ)
def suppa_list_task_types() -> str:
    """List all available task types."""
    return tasks.list_task_types()


@mcp.tool(annotations=_READ)
def suppa_search_users(name: Annotated[str, Field(description="Substring of the full name; returned ids feed assigned_to_id and mentions.")] = "", limit: int = 20) -> str:
    """Search users by name."""
    return tasks.search_users(name, limit)


# ---------------------------------------------------------------------------
# Docs tools
# ---------------------------------------------------------------------------

@mcp.tool(annotations=_READ)
def suppa_list_docs(search: Annotated[str, Field(description="Case-insensitive substring of the doc title.")] = "", limit: int = 20) -> str:
    """List documents, optionally filtering by title."""
    return docs.list_docs(search, limit)


@mcp.tool(annotations=_READ)
def suppa_get_doc(doc_id: int) -> str:
    """Get a document by ID including its page tree."""
    return docs.get_doc(doc_id)


@mcp.tool(annotations=_ADD)
def suppa_create_doc(title: str, is_public: bool = False) -> str:
    """Create a new document."""
    return docs.create_doc(title, is_public)


@mcp.tool(annotations=_MUT)
def suppa_update_doc(doc_id: int, title: str | None = None, is_public: bool | None = None,
                     confirm: Confirm = False) -> str:
    """Update a document's title or visibility.

    APPROVAL GATE: without confirm=true this returns a confirmation request and
    changes nothing. Get the user's approval, then re-call with confirm=true."""
    if not confirm:
        changes = {k: v for k, v in {"title": title, "is_public": is_public}.items() if v is not None}
        return confirm_required("update doc", {"doc_id": doc_id}, changes)
    return docs.update_doc(doc_id, title, is_public)


@mcp.tool(annotations=_MUT)
def suppa_delete_doc(doc_id: int, confirm: Confirm = False) -> str:
    """Delete a document (and its pages).

    APPROVAL GATE: without confirm=true this returns a confirmation request and
    deletes nothing. Get the user's approval, then re-call with confirm=true."""
    if not confirm:
        return confirm_required("delete doc", {"doc_id": doc_id})
    return docs.delete_doc(doc_id)


@mcp.tool(annotations=_READ)
def suppa_list_pages(doc_id: int, limit: int = 50) -> str:
    """List all pages in a document."""
    return docs.list_pages(doc_id, limit)


@mcp.tool(annotations=_READ)
def suppa_get_page(page_id: int) -> str:
    """Get a page's metadata."""
    return docs.get_page(page_id)


@mcp.tool(annotations=_ADD)
def suppa_create_page(
    doc_id: int,
    title: str,
    parent_id: Annotated[int | None, Field(description="Parent page id — nests this page under it.")] = None,
    description: Annotated[str | None, Field(description="Short subtitle shown under the page title.")] = None,
    icon: str | None = None,
) -> str:
    """Create a new page in a document."""
    return docs.create_page(doc_id, title, parent_id, description, icon)


@mcp.tool(annotations=_MUT)
def suppa_update_page(
    page_id: int,
    title: str | None = None,
    description: str | None = None,
    icon: str | None = None,
    is_public: bool | None = None,
    confirm: Confirm = False,
) -> str:
    """Update a page's metadata.

    APPROVAL GATE: without confirm=true this returns a confirmation request and
    changes nothing. Get the user's approval, then re-call with confirm=true."""
    if not confirm:
        changes = {k: v for k, v in {
            "title": title, "description": description, "icon": icon, "is_public": is_public,
        }.items() if v is not None}
        return confirm_required("update page", {"page_id": page_id}, changes)
    return docs.update_page(page_id, title, description, icon, is_public)


@mcp.tool(annotations=_MUT)
def suppa_delete_page(page_id: int, confirm: Confirm = False) -> str:
    """Delete a page. The platform refuses to delete a document's LAST page
    (HTTP 400) — delete the whole doc instead (suppa_delete_doc).

    APPROVAL GATE: without confirm=true this returns a confirmation request and
    deletes nothing. Get the user's approval, then re-call with confirm=true."""
    if not confirm:
        return confirm_required("delete page", {"page_id": page_id})
    return docs.delete_page(page_id)


@mcp.tool(annotations=_READ)
def suppa_get_blocks(page_id: int) -> str:
    """Get all content blocks on a page in order (raw JSON with IDs and properties)."""
    return docs.get_blocks(page_id)


@mcp.tool(annotations=_READ)
def suppa_read_page(page_id: int) -> str:
    """Read a page as human-readable markdown-like text."""
    return docs.read_page(page_id)


@mcp.tool(annotations=_ADD)
def suppa_create_blocks(page_id: int, blocks_json: BlocksJson) -> str:
    """Create content blocks on a page (appended at end). blocks_json: JSON array of {type, title} objects.
    Types: text, head1, head2, head3, bulletList, numberedList, checkList, quote, callout, divider, code, table, toggle."""
    return docs.create_blocks(page_id, blocks_json)


@mcp.tool(annotations=_ADD)
def suppa_insert_block(
    page_id: int,
    blocks_json: BlocksJson,
    after_id: Annotated[int | None, Field(description="Insert after this block id (use suppa_get_blocks for ids).")] = None,
    before_id: Annotated[int | None, Field(description="Insert before this block id (alternative to after_id).")] = None,
) -> str:
    """Insert block(s) at a specific position. Provide after_id OR before_id as anchor.
    blocks_json: JSON array of {type, title} objects."""
    return docs.insert_block(page_id, blocks_json, after_id, before_id)


@mcp.tool(annotations=_MUT)
def suppa_update_block(
    block_id: int,
    title: Annotated[str | None, Field(description="New text/HTML content (simple case).")] = None,
    properties_json: Annotated[str | None, Field(description='Full properties JSON object (advanced; overrides title), e.g. {"title": "<p>x</p>", "checked": true}.')] = None,
    confirm: Confirm = False,
) -> str:
    """Update a block's content. Provide title (text/HTML) or full properties_json.

    APPROVAL GATE: without confirm=true this returns a confirmation request and
    changes nothing. Get the user's approval, then re-call with confirm=true."""
    if not confirm:
        changes = {k: v for k, v in {"title": title, "properties_json": properties_json}.items() if v is not None}
        return confirm_required("update block", {"block_id": block_id}, changes)
    return docs.update_block(block_id, title, properties_json)


@mcp.tool(annotations=_MUT)
def suppa_delete_block(block_id: int, confirm: Confirm = False) -> str:
    """Delete a content block.

    APPROVAL GATE: without confirm=true this returns a confirmation request and
    deletes nothing. Get the user's approval, then re-call with confirm=true."""
    if not confirm:
        return confirm_required("delete block", {"block_id": block_id})
    return docs.delete_block(block_id)


@mcp.tool(annotations=_MUT)
def suppa_reorder_blocks(
    page_id: int,
    block_ids: Annotated[str, Field(description="Comma-separated block ids to move, in the order they should appear.")],
    after_id: Annotated[int | None, Field(description="Place the moved blocks after this block id.")] = None,
    before_id: Annotated[int | None, Field(description="Place the moved blocks before this block id.")] = None,
) -> str:
    """Reorder blocks on a page. block_ids: comma-separated IDs to move. Provide after_id or before_id as anchor."""
    return docs.reorder_blocks(page_id, block_ids, after_id, before_id)


# ---------------------------------------------------------------------------
# Entity tools
# ---------------------------------------------------------------------------

@mcp.tool(annotations=_READ)
def suppa_list_entities(search: Annotated[str, Field(description="Case-insensitive substring of the entity name/title.")] = "", full: Annotated[bool, Field(description="true = raw schema rows; default returns a slim summary per entity.")] = False) -> str:
    """List all entities (database tables) on the platform. Optionally filter by name."""
    return entity.list_entities(search, full)


@mcp.tool(annotations=_READ)
def suppa_describe_entity(entity_name: EntityName) -> str:
    """Get the full schema of an entity — all fields, types, relations, and constraints."""
    return entity.describe_entity(entity_name)


@mcp.tool(annotations=_READ)
def suppa_search_records(
    entity_name: Annotated[str, Field(description="Exact entity name, e.g. 'Tasks', 'Users' — see suppa_list_entities.")],
    filters_json: Annotated[str, Field(description='JSON array of filters: [{"field": "status.value", "value": "active", "comparator": "="}]. \'like\' needs %wildcards%; dotted paths allowed.')] = "[]",
    fields_json: ProjectionJson = '{"id": true}',
    limit: int = 20,
    offset: int = 0,
    search: Annotated[str, Field(description="Free-text search across the entity's searchable fields.")] = "",
    order_by: Annotated[str, Field(description="'field:asc' or 'field:desc', e.g. 'createdAt:desc'.")] = "createdAt:desc",
    match_any: Annotated[bool, Field(description="true = combine filters with OR instead of AND.")] = False,
) -> str:
    """Search records of any entity. filters_json: [{field, value, comparator}]. fields_json: {field: true}.
    match_any=true combines filters with OR instead of AND.
    Returns {records, returned, has_more, next_offset} — page with offset until has_more is false.

    Enum fields read back as objects {value, title, id} — project them as
    {"myEnum": {"value": true}} and read .value, not as a bare string."""
    return entity.search_records(entity_name, filters_json, fields_json, limit, offset, search,
                                 order_by, match_any)


@mcp.tool(annotations=_READ)
def suppa_get_record(entity_name: EntityName, record_id: int, fields_json: ProjectionJson = '{"id": true}') -> str:
    """Get a single record of any entity by id. fields_json: {field: true} projection —
    request only the fields you need (relations as nested objects, e.g. {"owner": {"id": true, "fullName": true}})."""
    return entity.get_record(entity_name, record_id, fields_json)


@mcp.tool(annotations=_ADD)
def suppa_create_entity(name: Annotated[str, Field(description="PascalCase entity name, e.g. 'CustomerOrders'.")], title: str, title_field_name: Annotated[str, Field(description="Field shown as each record's display title (default 'title').")] = "title") -> str:
    """Create a new entity (database table)."""
    return entity.create_entity(name, title, title_field_name)


@mcp.tool(annotations=_ADD)
def suppa_add_field(
    entity_name: EntityName,
    field_name: Annotated[str, Field(description="camelCase field name, e.g. 'orderDate'.")],
    field_type: Annotated[str, Field(description="A real Suppa 2.0 type (see suppa_list_field_types). NO date/richtext/email type exists — use 'timestamp' (+sub_type='date') or 'multi-language'.")],
    title: str | None = None,
    required: bool = False,
    unique: bool = False,
    relation_entity: Annotated[str | None, Field(description="Target entity name — REQUIRED for relation types (many-to-one etc.).")] = None,
    enum_name: Annotated[str | None, Field(description="Qualified enum key 'Entity.field' — REQUIRED for enum/multi-enum.")] = None,
    sub_type: Annotated[str | None, Field(description="'date' makes a timestamp date-only.")] = None,
    max_length: Annotated[int | None, Field(description="Max text length (text type); omit for unlimited.")] = None,
    min_length: Annotated[int | None, Field(description="Min text length (text type).")] = None,
    decimal_places: Annotated[int | None, Field(description="Decimal places (numeric type).")] = None,
    min_value: Annotated[float | None, Field(description="Lower bound (numeric type).")] = None,
    max_value: Annotated[float | None, Field(description="Upper bound (numeric type).")] = None,
    only_positive: Annotated[bool, Field(description="Restrict numeric to positive values.")] = False,
) -> str:
    """Add a field to an entity.

    field_type: a real Suppa 2.0 type — text, numeric, integer, serial, boolean,
    timestamp, json, uuid, multi-language, icon, enum, multi-enum, file, multi-file,
    one-to-many, many-to-one, many-to-many, many-to-many-backref. There is NO
    date/datetime/richtext/email/url/phone type — use timestamp (+sub_type='date'
    for date-only) and multi-language for localized text. 'relation' is accepted
    as an alias for many-to-one. Provide relation_entity for relations, enum_name
    for enums. Constraints: max_length/min_length (text), decimal_places /
    min_value / max_value / only_positive (numeric)."""
    return entity.add_field(
        entity_name, field_name, field_type, title, required, unique,
        relation_entity, enum_name, sub_type, max_length, min_length,
        decimal_places, min_value, max_value, only_positive,
    )


@mcp.tool(annotations=_ADD)
def suppa_add_enum_values(
    enum_name: Annotated[str, Field(description="Qualified 'Entity.field' enum key, e.g. 'Receipts.type'.")],
    values: Annotated[str, Field(description="Comma-separated values to add; existing ones are skipped.")],
) -> str:
    """Add values to an enum (lookup table). enum_name: qualified 'Entity.field'
    key (e.g. 'Receipts.type'). values: comma-separated list."""
    return entity.add_enum_values(enum_name, values)


@mcp.tool(annotations=_READ)
def suppa_list_field_types() -> str:
    """List all available field types for entity/form creation."""
    return entity.list_field_types()


@mcp.tool(annotations=_ADD)
def suppa_create_record(entity_name: EntityName, fields_json: RecordValuesJson) -> str:
    """Create a record in any entity. fields_json: JSON object of field values.

    Write relations as {"id": N} and enum fields as {"id": <enumValueId>} —
    a bare number/string returns HTTP 201 but silently stores null."""
    return entity.create_record(entity_name, fields_json)


@mcp.tool(annotations=_MUT)
def suppa_update_record(entity_name: EntityName, record_id: int, fields_json: RecordValuesJson, confirm: Confirm = False) -> str:
    """Update a record in any entity. fields_json: JSON object of fields to change.

    Write relations as {"id": N} and enum fields as {"id": <enumValueId>} —
    a bare number/string returns HTTP 201 but silently stores null.

    APPROVAL GATE: without confirm=true this returns a confirmation request and
    changes nothing. Get the user's approval, then re-call with confirm=true."""
    if not confirm:
        import json as _json
        try:  # show the changes as structured JSON; fall back to the raw string
            proposed = _json.loads(fields_json)
        except (TypeError, ValueError):
            proposed = fields_json
        return confirm_required("update record", {"entity": entity_name, "record_id": record_id}, proposed)
    return entity.update_record(entity_name, record_id, fields_json)


@mcp.tool(annotations=_MUT)
def suppa_delete_record(entity_name: EntityName, record_id: int, confirm: Confirm = False) -> str:
    """Delete a record (instance) from any entity.

    Removes a single instance, not the entity/schema. Entity definitions and
    fields are add-only here (create_entity / add_field) — removing or modifying
    fields is UI-only by design.

    APPROVAL GATE: without confirm=true this returns a confirmation request and
    deletes nothing. Get the user's approval, then re-call with confirm=true."""
    if not confirm:
        return confirm_required("delete record", {"entity": entity_name, "record_id": record_id})
    return entity.delete_record(entity_name, record_id)


@mcp.tool(annotations=_ADD)
def suppa_attach_file_to_record(
    entity_name: EntityName,
    record_id: int,
    file_path: Annotated[str, Field(description="Absolute local path of the file to upload (max 100 MiB).")],
    field_name: Annotated[str | None, Field(description="Target file field; only needed when the entity has more than one file field.")] = None,
) -> str:
    """Attach a local file to a record (instance) of any entity.

    Auto-detects the entity's file/attachment field from its schema; pass
    field_name only when the entity has more than one file field. Provide the
    absolute file_path."""
    return entity.attach_file_to_record(entity_name, record_id, file_path, field_name)


# ---------------------------------------------------------------------------
# Migration connector (Suppa 1.0 -> Suppa 2.0)
# ---------------------------------------------------------------------------

@mcp.tool(annotations=_ADD)
def suppa_migrate_entities_from_v1(
    dry_run: Annotated[bool, Field(description="true (default) = only build/return the plan, write nothing to 2.0.")] = True,
    entity_names: Annotated[str, Field(description="Comma-separated 1.0 entity names/aliases to migrate; empty = all custom entities.")] = "",
    include_builtin: Annotated[bool, Field(description="Include builtin/system 1.0 entities (default: custom only).")] = False,
    skip_relations: Annotated[bool, Field(description="Skip relation/foreign-key fields entirely.")] = False,
    output_file: Annotated[str, Field(description="Write the plan JSON here for review/editing before execution.")] = "",
    plan_file: Annotated[str, Field(description="Execute this (possibly hand-edited) plan JSON instead of re-reading 1.0.")] = "",
) -> str:
    """Migrate entity schemas (tables + fields + enums) from a Suppa 1.0 backend into this Suppa 2.0 platform.

    Reads entities and their fields from Suppa 1.0 (configured via SUPPA_V1_API_KEY / SUPPA_V1_ACCESS_TOKEN
    and SUPPA_V1_BASE_URL) and recreates them here. Relations are created in a second pass.

    Recommended workflow:
      1. Dry run + export:  dry_run=true, output_file="migration_plan.json"  → review/edit the file.
      2. Execute the file:  dry_run=false, plan_file="migration_plan.json".

    dry_run: when True (default), returns the migration plan without writing anything to 2.0.
    entity_names: comma-separated 1.0 entity names/aliases to migrate (empty = all).
    include_builtin: include builtin/system entities (default: custom only).
    skip_relations: skip relation/foreign-key fields.
    output_file: write the plan as JSON to this path (for review/editing).
    plan_file: load the plan from this JSON file instead of reading from Suppa 1.0.
    """
    return migrate.migrate_entities(
        dry_run, entity_names, include_builtin, skip_relations, output_file, plan_file
    )


# ---------------------------------------------------------------------------
# Forms tools
# ---------------------------------------------------------------------------

@mcp.tool(annotations=_READ)
def suppa_list_forms(
    entity_name: Annotated[str | None, Field(description="Only forms bound to this entity.")] = None,
    form_type: Annotated[str | None, Field(description="e.g. 'elementForm'.")] = None,
    limit: int = 50,
) -> str:
    """List forms. Optionally filter by entity name or form type (e.g. 'elementForm')."""
    return forms.list_forms(entity_name, form_type, limit)


@mcp.tool(annotations=_READ)
def suppa_get_form(form_id: int) -> str:
    """Get a form by ID with full schema (data.formShema) and settings."""
    return forms.get_form(form_id)


@mcp.tool(annotations=_ADD)
def suppa_create_form(
    name: str,
    form_type: Annotated[str, Field(description="Platform form type; 'elementForm' (default) is the standard record form.")] = "elementForm",
    entity_name: Annotated[str | None, Field(description="Entity to bind the form to.")] = None,
    alias: str | None = None,
    is_public: bool = False,
    schema_json: Annotated[str | None, Field(description="JSON array of field objects, or {formShema, formSettings} (platform spelling 'formShema' is intentional).")] = None,
    settings_json: Annotated[str | None, Field(description="JSON object of formSettings overrides; wins over the columns/form_type args.")] = None,
    generate_from_entity: Annotated[bool, Field(description="true = auto-build the fields from entity_name's schema.")] = False,
    fields: GenFields = None,
    columns: FormColumns = 1,
    module_code: Annotated[str | None, Field(description="Optional JS module (data.formModul).")] = None,
) -> str:
    """Create a new form. Provide schema_json (array of fields or {formShema}), or set
    generate_from_entity=True with entity_name to auto-build fields from the entity.
    Form names are UNIQUE platform-wide — a duplicate name fails; pick a distinct one."""
    return forms.create_form(
        name, form_type, entity_name, alias, is_public, schema_json,
        settings_json, generate_from_entity, fields, columns, module_code,
    )


@mcp.tool(annotations=_MUT)
def suppa_update_form(
    form_id: int,
    name: str | None = None,
    schema_json: Annotated[str | None, Field(description="JSON array of field objects, or {formShema, formSettings} — replaces data.formShema (platform spelling intentional).")] = None,
    settings_json: Annotated[str | None, Field(description="JSON object merged into formSettings.")] = None,
    module_code: Annotated[str | None, Field(description="JS module (data.formModul); replaces the existing one.")] = None,
    confirm: Confirm = False,
) -> str:
    """Update a form's name, schema (data.formShema), settings, or module code.
    Form names are UNIQUE platform-wide — renaming to an existing name fails.

    APPROVAL GATE: without confirm=true this returns a confirmation request and
    changes nothing. Get the user's approval, then re-call with confirm=true."""
    if not confirm:
        changes = {k: v for k, v in {
            "name": name, "schema_json": schema_json,
            "settings_json": settings_json, "module_code": module_code,
        }.items() if v is not None}
        return confirm_required("update form", {"form_id": form_id}, changes)
    return forms.update_form(form_id, name, schema_json, settings_json, module_code)


@mcp.tool(annotations=_READ)
def suppa_generate_form_schema(
    entity_name: EntityName,
    columns: FormColumns = 1,
    fields: GenFields = None,
) -> str:
    """Auto-generate a form schema (formShema + formSettings) from an entity's fields.
    Returns JSON usable as create_form's schema_json. 'fields' limits/orders included fields."""
    return forms.generate_form_schema(entity_name, columns, fields)


@mcp.tool(annotations=_ADD)
def suppa_add_field_to_form(
    form_id: int,
    field_name: Annotated[str, Field(description="Field key in the submitted form data.")],
    field_type: Annotated[str, Field(description="Form field type (see suppa_list_form_field_types); note 'toogle' is the platform's spelling.")] = "text",
    label: str | None = None,
    required: bool = False,
    extra_json: Annotated[str | None, Field(description='JSON object of extra field props merged in, e.g. {"inputType": "number", "rules": ["numeric"]}.')] = None,
    confirm: Confirm = False,
) -> str:
    """Append a field to a form's schema. Types: text, textarea, richtext, date, select, userSelect, files, toogle, etc.

    This modifies an existing form (data.formShema). APPROVAL GATE: without
    confirm=true this returns a confirmation request and changes nothing. Get
    the user's approval, then re-call with confirm=true."""
    if not confirm:
        changes = {k: v for k, v in {
            "field_name": field_name, "field_type": field_type, "label": label,
            "required": required or None, "extra_json": extra_json,
        }.items() if v is not None}
        return confirm_required("add field to form", {"form_id": form_id}, changes)
    return forms.add_field_to_form(form_id, field_name, field_type, label, required, extra_json)


@mcp.tool(annotations=_READ)
def suppa_list_form_field_types() -> str:
    """List the available form field types."""
    return forms.list_form_field_types()


# ---------------------------------------------------------------------------
# Multi-tenant — switch between Suppa instances (modern.suppa.me, testing.…)
# ---------------------------------------------------------------------------

@mcp.tool(annotations=_ADD)
def suppa_login(tenant: TenantArg = "") -> str:
    """Sign in to a Suppa tenant via Google — call this whenever the user is not
    authenticated (no need to ask them for a key; there isn't one).

    Opens a Google sign-in page in the user's default browser (a local page at
    http://localhost:8080) and BLOCKS until they pick an account, then exchanges
    the Google identity for Suppa tokens and stores them in the OS keychain
    (auto-refreshed afterwards — a one-time step per tenant). Tell the user a
    sign-in page has opened and to finish there; if the browser didn't open, the
    returned JSON includes a URL to open manually. Returns {"status":"ok", ...}
    on success, or {"error": ...} (e.g. the localhost origin isn't whitelisted in
    the Google OAuth client, or the account isn't a member of that tenant).
    After a successful login, retry whatever the user originally asked for.

    tenant: alias / host / URL (default: the active tenant)."""
    from suppa_mcp import auth
    return auth.login(tenant)


@mcp.tool(annotations=_ADD)
def suppa_use_tenant(tenant: TenantArg) -> str:
    """Switch the active Suppa tenant for this session. Accepts a known alias
    ('testing'), a host ('testing.modern.me'), or a full URL. New tenants are
    remembered. Subsequent tool calls hit the selected tenant."""
    from suppa_mcp import tenants
    return tenants.use_tenant(tenant)


@mcp.tool(annotations=_READ)
def suppa_list_tenants() -> str:
    """List known Suppa tenants — which one is active and whether each is authenticated."""
    from suppa_mcp import tenants
    return tenants.list_tenants()


@mcp.tool(annotations=_MUT)
def suppa_logout(tenant: TenantArg = "") -> str:
    """Remove stored keychain credentials for a tenant (default: the active one)."""
    from suppa_mcp import tenants
    return tenants.logout(tenant)


@mcp.tool(annotations=_READ)
def suppa_diagnostics(deep: Annotated[bool, Field(description="true = also make a live authenticated call per tenant (exercises token refresh).")] = True) -> str:
    """Validate the whole multi-tenant setup in one report.

    Checks environment prerequisites (keychain backend, Google client id, login
    origin to whitelist, registry) and, per known tenant, its registration,
    stored credentials, expiry and — when deep=true — a live authenticated call
    that also exercises token refresh. Use this to confirm tenants are
    configured correctly. Returns JSON with a status, per-tenant rows, and warnings."""
    from suppa_mcp import tenants
    return tenants.diagnostics(deep)


# ---------------------------------------------------------------------------
# Prompts — guided workflows clients can expose as slash commands
# ---------------------------------------------------------------------------

@mcp.prompt(name="plan_my_day", description="Triage my Suppa tasks into a prioritized day plan")
def plan_my_day() -> str:
    return (
        "Build my day plan from Suppa:\n"
        "1. suppa_get_me for who I am; suppa_count_tasks(my=true, active=true) for scale.\n"
        "2. suppa_search_tasks(my=true, overdue=true) and suppa_search_tasks(my=true, due_today=true) — page with next_offset if has_more.\n"
        "3. Also fetch suppa_search_tasks(my=true, active=true, limit=20) for context.\n"
        "4. Produce a prioritized plan: overdue first (oldest deadline first), then due today, then notable active items. "
        "For each: title, project, deadline, stage, and a one-line suggested next action.\n"
        "5. Don't change anything — read-only. Offer to move/close/comment on specific tasks afterwards."
    )


@mcp.prompt(name="build_entity",
            description="Guided: design and create a new entity with fields, enums, and an auto-generated form")
def build_entity(entity_purpose: str) -> str:
    return (
        f"Help me create a new Suppa entity for: {entity_purpose}\n\n"
        "Follow this workflow:\n"
        "1. Check suppa_list_entities for an existing entity covering this — never duplicate.\n"
        "2. Propose a design: PascalCase entity name, camelCase fields with real 2.0 types "
        "(suppa_list_field_types; remember: timestamp+sub_type='date' for dates, multi-language for localized text, "
        "many-to-one + relation_entity for references, enum + enum_name for fixed choices). Show the design and wait for my approval.\n"
        "3. Create it: suppa_create_entity, then suppa_add_field per field; for enums add values first via suppa_add_enum_values "
        "(qualified 'Entity.field' key).\n"
        "4. Verify with suppa_describe_entity.\n"
        "5. Offer a form: suppa_create_form(generate_from_entity=true, entity_name=...). \n"
        "Schema is add-only — fields cannot be removed via this server, so get the design right before creating."
    )


@mcp.prompt(name="migrate_from_v1",
            description="Guided Suppa 1.0 → 2.0 schema migration (dry-run, review, execute)")
def migrate_from_v1(entity_names: str = "") -> str:
    scope = f"only these 1.0 entities: {entity_names}" if entity_names else "all custom 1.0 entities"
    return (
        f"Migrate {scope} from Suppa 1.0 into the active 2.0 tenant, safely:\n"
        "1. Confirm the target: suppa_list_tenants — make sure the active tenant is the intended one.\n"
        f"2. Dry run: suppa_migrate_entities_from_v1(dry_run=true, entity_names=\"{entity_names}\", "
        "output_file=\"migration_plan.json\").\n"
        "3. Walk me through the plan: entity/field renames, type mappings, enum values, relation targets, and every warning. "
        "Apply any corrections I ask for by editing migration_plan.json.\n"
        "4. Only after my explicit approval: suppa_migrate_entities_from_v1(dry_run=false, plan_file=\"migration_plan.json\").\n"
        "5. Verify: suppa_describe_entity for each migrated entity; report failures from the execution report."
    )


@mcp.tool(annotations=_READ)
def suppa_health_check(deep: Annotated[bool, Field(description="true = also check upstream connectivity.")] = True) -> str:
    """Health check for stdio clients.

    - deep=false: configuration-only (token present)
    - deep=true: configuration + upstream connectivity check
    """
    import json as _json

    from suppa_mcp import tenants

    ctx = tenants.current()
    body: dict = {
        "service": "suppa-mcp",
        "tenant": ctx.host,
        "base_url": ctx.base_url,
        "token_configured": bool(ctx.get_token()),
    }

    if not ctx.get_token():
        body["status"] = "unconfigured"
        body["error"] = "No credentials for this tenant — set SUPPA_API_KEY or run suppa_login"
        return _json.dumps(body, ensure_ascii=False)

    body["status"] = "ok"
    if deep:
        try:
            res = _json.loads(entity.list_entities(""))
            body["entities_visible"] = len(res) if isinstance(res, list) else None
        except Exception as ex:  # noqa: BLE001
            body["status"] = "degraded"
            body["error"] = str(ex)

    return _json.dumps(body, ensure_ascii=False)

