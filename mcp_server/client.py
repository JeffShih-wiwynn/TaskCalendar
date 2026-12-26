from __future__ import annotations

import os
from typing import Any

import httpx

DEFAULT_TIMEOUT_SECONDS = 20.0


class TaskCalendarClientError(RuntimeError):
    """Raised when the TaskCalendar API returns an error or cannot be reached."""


class TaskCalendarClient:
    def __init__(
        self,
        *,
        base_url: str,
        api_token: str,
        timeout: float = DEFAULT_TIMEOUT_SECONDS,
        transport: httpx.BaseTransport | None = None,
    ) -> None:
        cleaned_url = base_url.strip().rstrip("/")
        if not cleaned_url:
            raise ValueError("TASKCALENDAR_BASE_URL must not be empty")
        cleaned_token = api_token.strip()
        if not cleaned_token:
            raise ValueError("TASKCALENDAR_API_TOKEN must not be empty")

        self.base_url = cleaned_url
        self._client = httpx.Client(
            base_url=cleaned_url,
            headers={
                "Authorization": f"Bearer {cleaned_token}",
                "Accept": "application/json",
            },
            timeout=timeout,
            transport=transport,
        )

    @classmethod
    def from_env(cls) -> "TaskCalendarClient":
        return cls(
            base_url=os.environ.get("TASKCALENDAR_BASE_URL", ""),
            api_token=os.environ.get("TASKCALENDAR_API_TOKEN", ""),
        )

    def close(self) -> None:
        self._client.close()

    def _request(
        self,
        method: str,
        path: str,
        *,
        params: dict[str, Any] | None = None,
        json_body: dict[str, Any] | None = None,
    ) -> Any:
        try:
            response = self._client.request(method, path, params=params, json=json_body)
        except httpx.HTTPError as exc:
            raise TaskCalendarClientError(f"Failed to reach TaskCalendar API: {exc}") from exc

        if response.status_code == 401:
            raise TaskCalendarClientError(
                "Authentication failed (401). Check that TASKCALENDAR_API_TOKEN is valid and not revoked or expired."
            )
        if response.status_code == 403:
            detail = _extract_error_detail(response)
            raise TaskCalendarClientError(
                f"Permission denied (403): {detail or 'API token lacks the required scope.'}"
            )
        if response.status_code >= 400:
            detail = _extract_error_detail(response)
            raise TaskCalendarClientError(
                f"TaskCalendar API error ({response.status_code}): {detail or response.text}"
            )

        if response.status_code == 204 or not response.content:
            return {"ok": True}
        return response.json()

    def get_daily_brief(
        self,
        *,
        date: str | None = None,
        include_unscheduled: bool = True,
        include_text: bool = True,
    ) -> dict[str, Any]:
        params: dict[str, Any] = {
            "include_unscheduled": include_unscheduled,
            "include_text": include_text,
        }
        if date:
            params["date"] = date
        return self._request("GET", "/api/ai/daily-brief", params=params)

    def get_upcoming_reminders(
        self,
        *,
        window_minutes: int = 120,
        include_overdue: bool = True,
    ) -> dict[str, Any]:
        return self._request(
            "GET",
            "/api/ai/upcoming-reminders",
            params={
                "window_minutes": window_minutes,
                "include_overdue": include_overdue,
            },
        )

    def list_tasks(
        self,
        *,
        range_start: str | None = None,
        range_end: str | None = None,
        completed: bool | None = None,
        list_id: str | None = None,
    ) -> list[dict[str, Any]]:
        params: dict[str, Any] = {}
        if range_start is not None:
            params["from"] = range_start
        if range_end is not None:
            params["to"] = range_end
        if completed is not None:
            params["completed"] = completed
        if list_id is not None:
            params["list_id"] = list_id
        return self._request("GET", "/api/tasks", params=params)

    def list_task_lists(self) -> list[dict[str, Any]]:
        return self._request("GET", "/api/task-lists")

    def create_task(self, payload: dict[str, Any]) -> dict[str, Any]:
        cleaned = {k: v for k, v in payload.items() if v is not None}
        return self._request("POST", "/api/tasks", json_body=cleaned)

    def update_task(
        self,
        task_id: str,
        payload: dict[str, Any],
        *,
        update_scope: str = "single",
    ) -> dict[str, Any]:
        cleaned = {k: v for k, v in payload.items() if v is not None}
        return self._request(
            "PATCH",
            f"/api/tasks/{task_id}",
            params={"update_scope": update_scope},
            json_body=cleaned,
        )

    def complete_task(self, task_id: str) -> dict[str, Any]:
        return self._request("POST", f"/api/tasks/{task_id}/complete")

    def uncomplete_task(self, task_id: str) -> dict[str, Any]:
        return self._request("POST", f"/api/tasks/{task_id}/uncomplete")

    def delete_task(self, task_id: str, *, delete_scope: str = "single") -> dict[str, Any]:
        return self._request(
            "DELETE",
            f"/api/tasks/{task_id}",
            params={"delete_scope": delete_scope},
        )


def _extract_error_detail(response: httpx.Response) -> str | None:
    try:
        body = response.json()
    except ValueError:
        return None
    detail = body.get("detail") if isinstance(body, dict) else None
    if isinstance(detail, str):
        return detail
    if detail is not None:
        return str(detail)
    return None
