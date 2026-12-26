import sys
from pathlib import Path

import httpx
import pytest

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from client import TaskCalendarClient, TaskCalendarClientError  # noqa: E402


def test_get_daily_brief_sends_bearer_token_and_params() -> None:
    def handler(request: httpx.Request) -> httpx.Response:
        assert request.headers["Authorization"] == "Bearer tc_test"
        assert request.url.path == "/api/ai/daily-brief"
        assert request.url.params["date"] == "2026-12-26"
        return httpx.Response(200, json={"date": "2026-12-26", "counts": {"today": 1}})

    client = TaskCalendarClient(
        base_url="https://calendar.example.com",
        api_token="tc_test",
        transport=httpx.MockTransport(handler),
    )
    result = client.get_daily_brief(date="2026-12-26")
    assert result["counts"]["today"] == 1
    client.close()


def test_permission_denied_raises_clear_error() -> None:
    def handler(_request: httpx.Request) -> httpx.Response:
        return httpx.Response(403, json={"detail": "Missing required API token scope: tasks:delete"})

    client = TaskCalendarClient(
        base_url="https://calendar.example.com",
        api_token="tc_test",
        transport=httpx.MockTransport(handler),
    )
    with pytest.raises(TaskCalendarClientError, match="tasks:delete"):
        client.delete_task("task-1")
    client.close()


def test_unauthorized_raises_clear_error() -> None:
    def handler(_request: httpx.Request) -> httpx.Response:
        return httpx.Response(401, json={"detail": "Could not validate credentials"})

    client = TaskCalendarClient(
        base_url="https://calendar.example.com",
        api_token="tc_revoked",
        transport=httpx.MockTransport(handler),
    )
    with pytest.raises(TaskCalendarClientError, match="401"):
        client.list_tasks()
    client.close()
