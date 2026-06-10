"""Tasks, Comments, Workflows, Stages, Users tools."""

from datetime import datetime, timezone
from typing import Optional

from suppa_mcp.http_client import (
    search_entity,
    select_entity, insert_entity, update_entity, remove_entity,
)
from suppa_mcp.utils import make_filter, parse_deadline, wrap_html, json_response


# ---------------------------------------------------------------------------
# Field projections
# ---------------------------------------------------------------------------

TASK_LIST_FIELDS = {
    "id": True, "title": True, "shortID": True,
    "deadline": True, "createdAt": True, "updatedAt": True,
    "estimatedDuration": True,
    "assignedTo": {"id": True, "firstName": True, "lastName": True, "fullName": True},
    "author": {"id": True, "fullName": True},
    "project": {"id": True, "title": True},
    "parent": {"id": True, "title": True},
    "stage": {"id": True, "name": True, "color": True,
              "workflow": {"id": True, "name": True},
              "status": {"value": True}},
    "workflow": {"id": True, "name": True},
    "priority": {"id": True, "title": True, "name": True, "value": True},
    "type": {"id": True, "title": True, "color": True},
    "tags": {"id": True, "name": True},
}

TASK_DETAIL_FIELDS = {
    **TASK_LIST_FIELDS,
    "htmlDescription": True,
    "plainDescription": True,
    "closedAt": True,
    "closedBy": {"id": True, "fullName": True},
    "editors": {"id": True, "fullName": True},
    "watchers": {"id": True, "fullName": True},
    "children": {"id": True, "title": True},
    "attachments": {"id": True, "fileName": True, "filePath": True},
}


_ACTIVE_STATES = ["active", "inprogress"]


def _task_filters(
    my: bool = False,
    active: bool = False,
    overdue: bool = False,
    due_today: bool = False,
    project_id: Optional[int] = None,
    workflow_id: Optional[int] = None,
    stage_id: Optional[int] = None,
    assigned_to_id: Optional[int] = None,
) -> list:
    """Build the Tasks filter list shared by search_tasks and count_tasks."""
    filters = []
    if my:
        filters.append(make_filter("assignedTo", "$current-user"))
    if active:
        filters.append(make_filter("stage.status.value", _ACTIVE_STATES, "in"))
    if overdue:
        filters.append(make_filter("deadline", datetime.now(timezone.utc).replace(microsecond=0).isoformat(), "<"))
        filters.append(make_filter("stage.status.value", _ACTIVE_STATES, "in"))
    if due_today:
        now = datetime.now(timezone.utc)
        filters.append(make_filter("deadline", now.replace(hour=0, minute=0, second=0, microsecond=0).isoformat(), ">="))
        filters.append(make_filter("deadline", now.replace(hour=23, minute=59, second=59, microsecond=0).isoformat(), "<="))
    if project_id:
        filters.append(make_filter("project", {"id": project_id}))
    if workflow_id:
        filters.append(make_filter("workflow", {"id": workflow_id}))
    if stage_id:
        filters.append(make_filter("stage", {"id": stage_id}))
    if assigned_to_id:
        filters.append(make_filter("assignedTo", {"id": assigned_to_id}))
    return filters


# ---------------------------------------------------------------------------
# Tools
# ---------------------------------------------------------------------------

def get_me() -> str:
    """Get the current authenticated user's profile."""
    result = select_entity(
        "Users",
        [make_filter("id", "$current-user")],
        {"id": True, "firstName": True, "lastName": True, "fullName": True,
         "position": True, "avatar": {"id": True, "fileName": True},
         "createdAt": True, "roles": {"id": True, "name": True}},
    )
    return json_response(result)


def search_tasks(
    search: str = "",
    my: bool = False,
    active: bool = False,
    overdue: bool = False,
    due_today: bool = False,
    project_id: Optional[int] = None,
    workflow_id: Optional[int] = None,
    stage_id: Optional[int] = None,
    assigned_to_id: Optional[int] = None,
    limit: int = 20,
    offset: int = 0,
) -> str:
    """Search tasks with filters. Use 'my' for current user's tasks, 'active' for open tasks.

    Returns {"tasks": [...], "returned": N, "has_more": bool, "next_offset": int|null}.
    """
    filters = _task_filters(my, active, overdue, due_today,
                            project_id, workflow_id, stage_id, assigned_to_id)
    limit = max(1, min(limit, 500))  # cap a page; deeper results come via offset paging
    # Fetch one extra row so the agent learns whether another page exists.
    rows = search_entity("Tasks", filters, TASK_LIST_FIELDS, limit + 1, offset,
                         search_value=search)
    has_more = len(rows) > limit
    return json_response({
        "tasks": rows[:limit],
        "returned": min(len(rows), limit),
        "has_more": has_more,
        "next_offset": offset + limit if has_more else None,
    })


def count_tasks(
    my: bool = False,
    active: bool = False,
    project_id: Optional[int] = None,
    workflow_id: Optional[int] = None,
    search: str = "",
    overdue: bool = False,
    due_today: bool = False,
) -> str:
    """Count tasks matching filters without returning full data."""
    filters = _task_filters(my=my, active=active, overdue=overdue, due_today=due_today,
                            project_id=project_id, workflow_id=workflow_id)

    # The platform has no count endpoint and ignores an `aggregates` request
    # (the search endpoint always returns a bare list of rows, and rejects
    # limit=0 with "limit must be a positive number"). So count by paging the
    # ids until a short page, capping the work for very large result sets.
    PAGE = 200
    MAX_PAGES = 50  # safety cap: up to 10 000 rows
    total = 0
    for page in range(MAX_PAGES):
        rows = search_entity("Tasks", filters, {"id": True}, limit=PAGE,
                             offset=page * PAGE, search_value=search)
        total += len(rows)
        if len(rows) < PAGE:
            return json_response({"count": total})
    return json_response({
        "count": total,
        "capped": True,
        "note": f"stopped after {MAX_PAGES * PAGE} rows — there may be more",
    })


def get_task(task_id: int) -> str:
    """Get full details of a single task by ID."""
    result = select_entity("Tasks", [make_filter("id", task_id)], TASK_DETAIL_FIELDS)
    return json_response(result)


def create_task(
    title: str,
    description: str = "",
    assigned_to_id: Optional[int] = None,
    project_id: Optional[int] = None,
    workflow_id: Optional[int] = None,
    stage_id: Optional[int] = None,
    type_id: Optional[int] = None,
    priority_id: Optional[int] = None,
    deadline: Optional[str] = None,
    parent_id: Optional[int] = None,
) -> str:
    """Create a new task. Description supports HTML. Deadline accepts 'today', 'tomorrow', '+3d', or ISO datetime."""
    if not title or not title.strip():
        return json_response({"error": "Task title must not be empty."})
    fields: dict = {"title": title.strip()}
    if description:
        fields["htmlDescription"] = wrap_html(description)
    if assigned_to_id:
        fields["assignedTo"] = {"id": assigned_to_id}
    if project_id:
        fields["project"] = {"id": project_id}
    if workflow_id:
        fields["workflow"] = {"id": workflow_id}
    if stage_id:
        fields["stage"] = {"id": stage_id}
    if type_id:
        fields["type"] = {"id": type_id}
    if priority_id:
        fields["priority"] = {"id": priority_id}
    if deadline:
        try:
            fields["deadline"] = parse_deadline(deadline)
        except ValueError as e:
            return json_response({"error": str(e)})
    if parent_id:
        fields["parent"] = {"id": parent_id}

    result = insert_entity("Tasks", [fields])
    return json_response(result[0] if result else None)


def update_task(
    task_id: int,
    title: Optional[str] = None,
    description: Optional[str] = None,
    assigned_to_id: Optional[int] = None,
    project_id: Optional[int] = None,
    workflow_id: Optional[int] = None,
    stage_id: Optional[int] = None,
    type_id: Optional[int] = None,
    priority_id: Optional[int] = None,
    deadline: Optional[str] = None,
) -> str:
    """Update fields on an existing task."""
    fields: dict = {}
    if title is not None:
        fields["title"] = title
    if description is not None:
        fields["htmlDescription"] = wrap_html(description)
    if assigned_to_id is not None:
        fields["assignedTo"] = {"id": assigned_to_id}
    if project_id is not None:
        fields["project"] = {"id": project_id}
    if workflow_id is not None:
        fields["workflow"] = {"id": workflow_id}
    if stage_id is not None:
        fields["stage"] = {"id": stage_id}
    if type_id is not None:
        fields["type"] = {"id": type_id}
    if priority_id is not None:
        fields["priority"] = {"id": priority_id}
    if deadline is not None:
        try:
            fields["deadline"] = parse_deadline(deadline)
        except ValueError as e:
            return json_response({"error": str(e)})

    if not fields:
        return json_response({"error": "No fields to update"})

    result = update_entity("Tasks", task_id, fields)
    return json_response(result)


def delete_task(task_id: int) -> str:
    """Soft-delete a task by ID."""
    result = remove_entity("Tasks", [make_filter("id", task_id)])
    return json_response(result)


def move_task(task_id: int, stage_id: int) -> str:
    """Move a task to a different stage."""
    result = update_entity("Tasks", task_id, {"stage": {"id": stage_id}})
    return json_response(result)


def close_task(task_id: int) -> str:
    """Close a task by moving it to the workflow's completed stage."""
    # Get task's workflow
    task = select_entity("Tasks", [make_filter("id", task_id)],
                        {"id": True, "workflow": {"id": True, "name": True},
                         "stage": {"id": True, "name": True, "status": {"id": True, "value": True}}})
    if not task or not task.get("workflow"):
        return json_response({"error": "Task has no workflow — cannot close"})

    wf_id = task["workflow"]["id"]
    # Find the completed stage
    stages = search_entity("StageWorkflows",
                          [make_filter("workflow", {"id": wf_id}),
                           make_filter("status.value", "completed")],
                          {"id": True, "name": True, "status": {"id": True, "value": True}},
                          limit=5)
    if not stages:
        return json_response({"error": f"No completed stage found in workflow {wf_id}"})

    closed_stage_id = stages[0]["id"]
    result = update_entity("Tasks", task_id, {"stage": {"id": closed_stage_id}})
    return json_response(result)


# Resolved current-user ids, keyed by (host, access token). The token key means
# a re-login as a different account naturally misses the cache; bounded so
# rotating tokens can't grow it without limit.
_user_id_cache: dict[tuple, int] = {}


def _resolve_current_user_id() -> int:
    """Resolve (and cache) the numeric id of the authenticated user."""
    from suppa_mcp import tenants
    ctx = tenants.current()
    key = (ctx.host, ctx.get_token())
    cached = _user_id_cache.get(key)
    if cached is not None:
        return cached

    me = select_entity("Users", [make_filter("id", "$current-user")],
                       {"id": True, "fullName": True})
    if isinstance(me, dict) and me.get("id") is not None:
        uid = int(me["id"])
        if len(_user_id_cache) > 32:
            _user_id_cache.clear()
        _user_id_cache[key] = uid
        return uid
    raise RuntimeError("Could not resolve current user id")


def add_comment(
    task_id: int,
    content: str,
    mention_ids: Optional[str] = None,
) -> str:
    """Add a comment to a task. Content supports HTML. mention_ids: comma-separated 'id:Name' pairs."""
    html = content

    # Process mentions (prepended, matching platform format)
    if mention_ids:
        for part in mention_ids.split(","):
            part = part.strip()
            if ":" in part:
                uid, name = part.split(":", 1)
                uid = uid.strip()
                name = name.strip()
                mention_tag = (
                    f'<a class="mention-user" id="mention-{uid}" '
                    f'data-id="{uid}">@{name}</a>&nbsp;'
                )
                html = mention_tag + html

    if not html.lstrip().startswith("<"):
        html = wrap_html(html)

    fields: dict = {
        "owner": {"id": task_id},
        "user": {"id": _resolve_current_user_id()},
        "content": html,
    }
    result = insert_entity("TasksComments", [fields])
    return json_response(result[0] if result else None)


def get_comments(task_id: int, limit: int = 30) -> str:
    """Get the latest N comments for a task, oldest-first.

    Fetches newest-first then reverses: on a long thread the *latest* comments
    are what matters — ascending fetch would return only the oldest N.
    """
    results = search_entity(
        "TasksComments",
        [make_filter("owner.id", task_id)],
        {"id": True, "content": True, "createdAt": True, "updatedAt": True,
         "user": {"id": True, "fullName": True}},
        limit=limit,
        order_by=[{"field": "createdAt", "order": "desc"}],
    )
    return json_response(list(reversed(results)))


def attach_file(task_id: int, file_path: str) -> str:
    """Upload a file and attach it to a task. Provide the absolute file path."""
    from suppa_mcp.tools import entity
    return entity.attach_file_to_record("Tasks", task_id, file_path, "attachments")


def list_workflows(name: Optional[str] = None) -> str:
    """List workflows with their stages, grouped per workflow.

    The name filter matches the *workflow* name (filtering the bare "name"
    field here would match stage names — a different thing entirely).
    """
    filters = []
    if name:
        filters.append(make_filter("workflow.name", f"%{name}%", "like"))

    rows = search_entity(
        "StageWorkflows",
        filters,
        {"id": True, "name": True, "workflow": {"id": True, "name": True},
         "status": {"id": True, "value": True}, "order": True},
        limit=500,
        order_by=[{"field": "order", "order": "asc"}],
    )

    # Group the stage rows into one entry per workflow (stages keep their order).
    grouped: dict[int, dict] = {}
    for r in rows:
        if not isinstance(r, dict):
            continue
        wf = r.get("workflow") or {}
        wf_id = wf.get("id")
        if wf_id is None:
            continue
        entry = grouped.setdefault(wf_id, {"id": wf_id, "name": wf.get("name"), "stages": []})
        entry["stages"].append({
            "id": r.get("id"), "name": r.get("name"),
            "status": r.get("status"), "order": r.get("order"),
        })
    return json_response({"workflows": list(grouped.values())})


def list_stages(workflow_id: int) -> str:
    """List all stages in a workflow."""
    results = search_entity(
        "StageWorkflows",
        [make_filter("workflow", {"id": workflow_id})],
        {"id": True, "name": True, "status": {"id": True, "value": True}, "order": True},
        limit=100,
        order_by=[{"field": "order", "order": "asc"}],
    )
    return json_response(results)


def list_task_types() -> str:
    """List all available task types."""
    results = search_entity(
        "TasksTypes",
        [],
        {"id": True, "title": True},
        limit=100,
    )
    return json_response(results)


def search_users(name: str = "", limit: int = 20) -> str:
    """Search users by name."""
    filters = []
    if name:
        filters.append(make_filter("fullName", f"%{name}%", "like"))
    results = search_entity(
        "Users", filters,
        {"id": True, "fullName": True, "firstName": True, "lastName": True,
         "position": True, "avatar": {"id": True, "fileName": True}},
        limit=limit,
    )
    return json_response(results)
