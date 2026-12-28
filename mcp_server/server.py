from __future__ import annotations

from typing import Any, Literal

try:
    from mcp.server.mcpserver import MCPServer
except ModuleNotFoundError:
    from mcp.server.fastmcp import FastMCP as MCPServer

from client import TaskCalendarClient

mcp = MCPServer("taskcalendar")


def _get_client() -> TaskCalendarClient:
    return TaskCalendarClient.from_env()


@mcp.tool()
def get_daily_brief(
    date: str | None = None,
    include_unscheduled: bool = True,
    include_text: bool = True,
) -> dict[str, Any]:
    """Get today's (or a specific YYYY-MM-DD date's) work brief: today, overdue, and unscheduled tasks."""
    client = _get_client()
    try:
        return client.get_daily_brief(
            date=date,
            include_unscheduled=include_unscheduled,
            include_text=include_text,
        )
    finally:
        client.close()


@mcp.tool()
def get_upcoming_reminders(
    window_minutes: int = 120,
    include_overdue: bool = True,
) -> dict[str, Any]:
    """Get upcoming scheduled tasks, due tasks, and notifications within the next window_minutes."""
    client = _get_client()
    try:
        return client.get_upcoming_reminders(
            window_minutes=window_minutes,
            include_overdue=include_overdue,
        )
    finally:
        client.close()


@mcp.tool()
def list_tasks(
    range_start: str | None = None,
    range_end: str | None = None,
    completed: bool | None = None,
    list_id: str | None = None,
) -> list[dict[str, Any]]:
    """List tasks with optional ISO datetime range (range_start/range_end), completed status, or list_id."""
    client = _get_client()
    try:
        return client.list_tasks(
            range_start=range_start,
            range_end=range_end,
            completed=completed,
            list_id=list_id,
        )
    finally:
        client.close()


@mcp.tool()
def list_task_lists() -> list[dict[str, Any]]:
    """List all task lists (categories) for the authenticated user."""
    client = _get_client()
    try:
        return client.list_task_lists()
    finally:
        client.close()


@mcp.tool()
def create_task(
    title: str,
    scheduled_start: str | None = None,
    scheduled_end: str | None = None,
    all_day: bool | None = None,
    due_at: str | None = None,
    notes: str | None = None,
    list_id: str | None = None,
    priority: int | None = None,
    timezone: str | None = None,
    recurrence_rule: str | None = None,
    notification_enabled: bool | None = None,
    notification_offset_minutes: int | None = None,
) -> dict[str, Any]:
    """Create a new scheduled or unscheduled task in TaskCalendar. For non-all-day tasks, omitted scheduled_end defaults to scheduled_start + 5 minutes; minimum duration is 5 minutes."""
    client = _get_client()
    try:
        return client.create_task(
            {
                "title": title,
                "scheduled_start": scheduled_start,
                "scheduled_end": scheduled_end,
                "all_day": all_day,
                "due_at": due_at,
                "notes": notes,
                "list_id": list_id,
                "priority": priority,
                "timezone": timezone,
                "recurrence_rule": recurrence_rule,
                "notification_enabled": notification_enabled,
                "notification_offset_minutes": notification_offset_minutes,
            }
        )
    finally:
        client.close()


@mcp.tool()
def update_task(
    task_id: str,
    title: str | None = None,
    scheduled_start: str | None = None,
    scheduled_end: str | None = None,
    all_day: bool | None = None,
    due_at: str | None = None,
    notes: str | None = None,
    list_id: str | None = None,
    priority: int | None = None,
    notification_enabled: bool | None = None,
    notification_offset_minutes: int | None = None,
    update_scope: Literal["single", "series"] = "single",
) -> dict[str, Any]:
    """Update an existing task's title, schedule, notes, list, or notification settings. Non-all-day tasks require at least 5 minutes duration and scheduled_end requires scheduled_start."""
    client = _get_client()
    try:
        return client.update_task(
            task_id,
            {
                "title": title,
                "scheduled_start": scheduled_start,
                "scheduled_end": scheduled_end,
                "all_day": all_day,
                "due_at": due_at,
                "notes": notes,
                "list_id": list_id,
                "priority": priority,
                "notification_enabled": notification_enabled,
                "notification_offset_minutes": notification_offset_minutes,
            },
            update_scope=update_scope,
        )
    finally:
        client.close()


@mcp.tool()
def complete_task(task_id: str) -> dict[str, Any]:
    """Mark a task as completed."""
    client = _get_client()
    try:
        return client.complete_task(task_id)
    finally:
        client.close()


@mcp.tool()
def uncomplete_task(task_id: str) -> dict[str, Any]:
    """Mark a completed task as incomplete again."""
    client = _get_client()
    try:
        return client.uncomplete_task(task_id)
    finally:
        client.close()


@mcp.tool()
def delete_task(
    task_id: str,
    delete_scope: Literal["single", "following"] = "single",
) -> dict[str, Any]:
    """Delete a task. Requires an API token with the tasks:delete scope."""
    client = _get_client()
    try:
        return client.delete_task(task_id, delete_scope=delete_scope)
    finally:
        client.close()


def main() -> None:
    mcp.run(transport="stdio")


if __name__ == "__main__":
    main()
