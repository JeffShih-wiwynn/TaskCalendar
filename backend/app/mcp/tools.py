from __future__ import annotations

import uuid
from collections.abc import Callable
from dataclasses import dataclass
from datetime import date, datetime
from typing import Any

from fastapi import HTTPException
from pydantic import ValidationError
from sqlalchemy.orm import Session

from app.ai import service as ai_service
from app.models.user import User
from app.task_lists import service as task_list_service
from app.task_lists.schemas import TaskListRead
from app.tasks import service as task_service
from app.tasks.schemas import ScheduledTaskCreate, ScheduledTaskRead, ScheduledTaskUpdate


class ToolExecutionError(Exception):
    """Raised when an MCP tool call fails with a user-facing message."""


@dataclass(frozen=True)
class McpToolDefinition:
    name: str
    description: str
    required_scope: str
    input_schema: dict[str, Any]
    handler: Callable[[Session, User, dict[str, Any]], Any]

    def to_mcp_dict(self) -> dict[str, Any]:
        return {
            "name": self.name,
            "description": self.description,
            "inputSchema": self.input_schema,
        }


def _parse_optional_uuid(value: Any, field_name: str) -> uuid.UUID | None:
    if value is None or value == "":
        return None
    if not isinstance(value, str):
        raise ToolExecutionError(f"{field_name} must be a UUID string.")
    try:
        return uuid.UUID(value)
    except ValueError as exc:
        raise ToolExecutionError(f"Invalid UUID for {field_name}: {value}") from exc


def _parse_required_uuid(value: Any, field_name: str) -> uuid.UUID:
    parsed = _parse_optional_uuid(value, field_name)
    if parsed is None:
        raise ToolExecutionError(f"{field_name} is required.")
    return parsed


def _parse_optional_datetime(value: Any, field_name: str) -> datetime | None:
    if value is None or value == "":
        return None
    if not isinstance(value, str):
        raise ToolExecutionError(f"{field_name} must be an ISO datetime string.")
    try:
        return datetime.fromisoformat(value.replace("Z", "+00:00"))
    except ValueError as exc:
        raise ToolExecutionError(f"Invalid ISO datetime for {field_name}: {value}") from exc


def _parse_optional_date(value: Any, field_name: str) -> date | None:
    if value is None or value == "":
        return None
    if not isinstance(value, str):
        raise ToolExecutionError(f"{field_name} must be a YYYY-MM-DD date string.")
    try:
        return date.fromisoformat(value)
    except ValueError as exc:
        raise ToolExecutionError(f"Invalid date for {field_name}: {value}") from exc


def _serialize_task(task: Any) -> dict[str, Any]:
    return ScheduledTaskRead.model_validate(task).model_dump(mode="json")


def _serialize_task_list(task_list: Any) -> dict[str, Any]:
    return TaskListRead.model_validate(task_list).model_dump(mode="json")


def _handle_get_daily_brief(db: Session, user: User, args: dict[str, Any]) -> dict[str, Any]:
    target_date = _parse_optional_date(args.get("date"), "date")
    include_unscheduled = bool(args.get("include_unscheduled", True))
    include_text = bool(args.get("include_text", True))
    result = ai_service.get_daily_brief(
        db,
        user=user,
        target_date=target_date,
        include_unscheduled=include_unscheduled,
        include_text=include_text,
    )
    return result.model_dump(mode="json")


def _handle_get_upcoming_reminders(db: Session, user: User, args: dict[str, Any]) -> dict[str, Any]:
    raw_window = args.get("window_minutes", 120)
    try:
        window_minutes = int(raw_window)
    except (TypeError, ValueError) as exc:
        raise ToolExecutionError("window_minutes must be an integer between 1 and 10080.") from exc
    if not (1 <= window_minutes <= 10_080):
        raise ToolExecutionError("window_minutes must be between 1 and 10080.")
    include_overdue = bool(args.get("include_overdue", True))
    result = ai_service.get_upcoming_reminders(
        db,
        user=user,
        window_minutes=window_minutes,
        include_overdue=include_overdue,
    )
    return result.model_dump(mode="json")


def _handle_list_tasks(db: Session, user: User, args: dict[str, Any]) -> dict[str, Any]:
    range_start = _parse_optional_datetime(args.get("range_start"), "range_start")
    range_end = _parse_optional_datetime(args.get("range_end"), "range_end")
    completed_raw = args.get("completed")
    if completed_raw is not None and not isinstance(completed_raw, bool):
        raise ToolExecutionError("completed must be a boolean.")
    list_id = _parse_optional_uuid(args.get("list_id"), "list_id")

    tasks = task_service.list_tasks(
        db,
        user_id=user.id,
        range_start=range_start,
        range_end=range_end,
        completed=completed_raw,
        list_id=list_id,
    )
    return {"tasks": [_serialize_task(task) for task in tasks]}


def _handle_list_task_lists(db: Session, user: User, _args: dict[str, Any]) -> dict[str, Any]:
    lists = task_list_service.list_task_lists(db, user_id=user.id)
    return {"task_lists": [_serialize_task_list(item) for item in lists]}


def _handle_create_task(db: Session, user: User, args: dict[str, Any]) -> dict[str, Any]:
    payload = {key: value for key, value in args.items() if value is not None}
    if "timezone" not in payload and user.timezone:
        payload["timezone"] = user.timezone
    try:
        data = ScheduledTaskCreate.model_validate(payload)
    except ValidationError as exc:
        raise ToolExecutionError(f"Invalid task fields: {exc.errors()}") from exc
    task = task_service.create_task(db, data, user_id=user.id)
    return _serialize_task(task)


def _handle_update_task(db: Session, user: User, args: dict[str, Any]) -> dict[str, Any]:
    task_id = _parse_required_uuid(args.get("task_id"), "task_id")
    update_scope = args.get("update_scope", "single")
    if update_scope not in {"single", "series"}:
        raise ToolExecutionError("update_scope must be 'single' or 'series'.")

    payload = {
        key: value
        for key, value in args.items()
        if key not in {"task_id", "update_scope"} and value is not None
    }
    try:
        data = ScheduledTaskUpdate.model_validate(payload)
    except ValidationError as exc:
        raise ToolExecutionError(f"Invalid update fields: {exc.errors()}") from exc

    task = task_service.update_task(
        db,
        task_id,
        data,
        user_id=user.id,
        update_scope=update_scope,
    )
    return _serialize_task(task)


def _handle_complete_task(db: Session, user: User, args: dict[str, Any]) -> dict[str, Any]:
    task_id = _parse_required_uuid(args.get("task_id"), "task_id")
    task = task_service.complete_task(db, task_id, user_id=user.id)
    return _serialize_task(task)


def _handle_uncomplete_task(db: Session, user: User, args: dict[str, Any]) -> dict[str, Any]:
    task_id = _parse_required_uuid(args.get("task_id"), "task_id")
    task = task_service.uncomplete_task(db, task_id, user_id=user.id)
    return _serialize_task(task)


def _handle_delete_task(db: Session, user: User, args: dict[str, Any]) -> dict[str, Any]:
    task_id = _parse_required_uuid(args.get("task_id"), "task_id")
    delete_scope = args.get("delete_scope", "single")
    if delete_scope not in {"single", "following"}:
        raise ToolExecutionError("delete_scope must be 'single' or 'following'.")
    task_service.delete_task(db, task_id, user_id=user.id, delete_scope=delete_scope)
    return {"ok": True, "deleted_task_id": str(task_id)}


MCP_TOOLS: tuple[McpToolDefinition, ...] = (
    McpToolDefinition(
        name="get_daily_brief",
        description="Get today's (or a specific YYYY-MM-DD date's) work brief: today, overdue, and unscheduled tasks.",
        required_scope="tasks:read",
        input_schema={
            "type": "object",
            "properties": {
                "date": {"type": "string", "description": "Optional target date in YYYY-MM-DD format."},
                "include_unscheduled": {"type": "boolean", "default": True},
                "include_text": {"type": "boolean", "default": True},
            },
            "additionalProperties": False,
        },
        handler=_handle_get_daily_brief,
    ),
    McpToolDefinition(
        name="get_upcoming_reminders",
        description="Get upcoming scheduled tasks, due tasks, and notifications within the next window_minutes.",
        required_scope="tasks:read",
        input_schema={
            "type": "object",
            "properties": {
                "window_minutes": {
                    "type": "integer",
                    "minimum": 1,
                    "maximum": 10080,
                    "default": 120,
                },
                "include_overdue": {"type": "boolean", "default": True},
            },
            "additionalProperties": False,
        },
        handler=_handle_get_upcoming_reminders,
    ),
    McpToolDefinition(
        name="list_tasks",
        description="List tasks with optional ISO datetime range (range_start/range_end), completed status, or list_id.",
        required_scope="tasks:read",
        input_schema={
            "type": "object",
            "properties": {
                "range_start": {"type": "string", "description": "Optional ISO datetime start bound."},
                "range_end": {"type": "string", "description": "Optional ISO datetime end bound."},
                "completed": {"type": "boolean"},
                "list_id": {"type": "string", "description": "Optional task list UUID."},
            },
            "additionalProperties": False,
        },
        handler=_handle_list_tasks,
    ),
    McpToolDefinition(
        name="list_task_lists",
        description="List all task lists (categories) for the authenticated user.",
        required_scope="tasks:read",
        input_schema={
            "type": "object",
            "properties": {},
            "additionalProperties": False,
        },
        handler=_handle_list_task_lists,
    ),
    McpToolDefinition(
        name="create_task",
        description="Create a new scheduled or unscheduled task in TaskCalendar.",
        required_scope="tasks:write",
        input_schema={
            "type": "object",
            "properties": {
                "title": {"type": "string", "minLength": 1, "maxLength": 500},
                "scheduled_start": {"type": "string"},
                "scheduled_end": {
                    "type": "string",
                    "description": "Optional ISO datetime end. Requires scheduled_start; for non-all-day tasks, omitted scheduled_end defaults to scheduled_start + 5 minutes and minimum duration is 5 minutes.",
                },
                "all_day": {"type": "boolean"},
                "due_at": {"type": "string"},
                "notes": {"type": "string"},
                "list_id": {"type": "string"},
                "priority": {"type": "integer"},
                "timezone": {"type": "string"},
                "recurrence_rule": {"type": "string"},
                "notification_enabled": {"type": "boolean"},
                "notification_offset_minutes": {"type": "integer", "minimum": 0, "maximum": 10080},
            },
            "required": ["title"],
            "additionalProperties": False,
        },
        handler=_handle_create_task,
    ),
    McpToolDefinition(
        name="update_task",
        description="Update an existing task's title, schedule, notes, list, or notification settings.",
        required_scope="tasks:write",
        input_schema={
            "type": "object",
            "properties": {
                "task_id": {"type": "string"},
                "title": {"type": "string", "minLength": 1, "maxLength": 500},
                "scheduled_start": {"type": "string"},
                "scheduled_end": {
                    "type": "string",
                    "description": "Optional ISO datetime end. Requires scheduled_start; for non-all-day tasks, omitted scheduled_end defaults to scheduled_start + 5 minutes and minimum duration is 5 minutes.",
                },
                "all_day": {"type": "boolean"},
                "due_at": {"type": "string"},
                "notes": {"type": "string"},
                "list_id": {"type": "string"},
                "priority": {"type": "integer"},
                "notification_enabled": {"type": "boolean"},
                "notification_offset_minutes": {"type": "integer", "minimum": 0, "maximum": 10080},
                "update_scope": {"type": "string", "enum": ["single", "series"], "default": "single"},
            },
            "required": ["task_id"],
            "additionalProperties": False,
        },
        handler=_handle_update_task,
    ),
    McpToolDefinition(
        name="complete_task",
        description="Mark a task as completed.",
        required_scope="tasks:write",
        input_schema={
            "type": "object",
            "properties": {"task_id": {"type": "string"}},
            "required": ["task_id"],
            "additionalProperties": False,
        },
        handler=_handle_complete_task,
    ),
    McpToolDefinition(
        name="uncomplete_task",
        description="Mark a completed task as incomplete again.",
        required_scope="tasks:write",
        input_schema={
            "type": "object",
            "properties": {"task_id": {"type": "string"}},
            "required": ["task_id"],
            "additionalProperties": False,
        },
        handler=_handle_uncomplete_task,
    ),
    McpToolDefinition(
        name="delete_task",
        description="Delete a task. Requires the tasks:delete scope.",
        required_scope="tasks:delete",
        input_schema={
            "type": "object",
            "properties": {
                "task_id": {"type": "string"},
                "delete_scope": {"type": "string", "enum": ["single", "following"], "default": "single"},
            },
            "required": ["task_id"],
            "additionalProperties": False,
        },
        handler=_handle_delete_task,
    ),
)

MCP_TOOLS_BY_NAME: dict[str, McpToolDefinition] = {tool.name: tool for tool in MCP_TOOLS}


def list_tools_for_scopes(scopes: frozenset[str]) -> list[dict[str, Any]]:
    return [tool.to_mcp_dict() for tool in MCP_TOOLS if tool.required_scope in scopes]


def call_tool(
    db: Session,
    *,
    user: User,
    scopes: frozenset[str],
    name: str,
    arguments: dict[str, Any] | None,
) -> tuple[bool, Any]:
    tool = MCP_TOOLS_BY_NAME.get(name)
    if tool is None:
        return True, f"Unknown tool: {name}"
    if tool.required_scope not in scopes:
        return True, f"Permission denied: missing required scope '{tool.required_scope}'."

    args = arguments if isinstance(arguments, dict) else {}
    try:
        result = tool.handler(db, user, args)
    except ToolExecutionError as exc:
        return True, str(exc)
    except HTTPException as exc:
        return True, str(exc.detail)
    return False, result
