from __future__ import annotations

from collections.abc import Generator

import app.models  # noqa: F401
import pytest
from fastapi.testclient import TestClient
from sqlalchemy import create_engine
from sqlalchemy.orm import Session, sessionmaker
from sqlalchemy.pool import StaticPool

from app.api_tokens.schemas import ApiTokenCreate
from app.api_tokens.service import create_api_token
from app.auth.router import register
from app.auth.schemas import AuthCredentials
from app.auth.security import hash_password
from app.core.config import settings
from app.core.database import Base, get_db
from app.main import create_app
from app.mcp.oauth_service import _create_token_pair
from app.models.user import User


@pytest.fixture()
def mcp_env(monkeypatch) -> Generator[dict[str, object], None, None]:
    monkeypatch.setattr(settings, "app_base_url", "https://calendar.example.com")
    monkeypatch.setattr(settings, "mcp_enabled", True)

    engine = create_engine(
        "sqlite://",
        connect_args={"check_same_thread": False},
        poolclass=StaticPool,
    )
    Base.metadata.create_all(bind=engine)
    TestingSessionLocal = sessionmaker(bind=engine, autoflush=False, autocommit=False)
    session = TestingSessionLocal()

    alice = register(AuthCredentials(username="alice", password="alice-password"), session)
    bob = User(username="bob", password_hash=hash_password("bob-password"), is_admin=False)
    session.add(bob)
    session.commit()
    session.refresh(bob)

    alice_oauth_rw = _create_token_pair(
        session,
        user_id=alice.id,
        client_id="gemini-client",
        scopes=["tasks:read", "tasks:write"],
        resource="https://calendar.example.com/mcp",
    ).access_token
    alice_oauth_rwd = _create_token_pair(
        session,
        user_id=alice.id,
        client_id="gemini-client",
        scopes=["tasks:read", "tasks:write", "tasks:delete"],
        resource="https://calendar.example.com/mcp",
    ).access_token
    bob_oauth_rwd = _create_token_pair(
        session,
        user_id=bob.id,
        client_id="gemini-client",
        scopes=["tasks:read", "tasks:write", "tasks:delete"],
        resource="https://calendar.example.com/mcp",
    ).access_token
    alice_pat = create_api_token(
        session,
        user_id=alice.id,
        data=ApiTokenCreate(name="curl", scopes=["tasks:read", "tasks:write"]),
    ).token

    app = create_app(start_worker=False)

    def override_get_db() -> Generator[Session, None, None]:
        yield session

    app.dependency_overrides[get_db] = override_get_db

    with TestClient(app) as client:
        yield {
            "client": client,
            "alice_oauth_rw": alice_oauth_rw,
            "alice_oauth_rwd": alice_oauth_rwd,
            "bob_oauth_rwd": bob_oauth_rwd,
            "alice_pat": alice_pat,
        }

    app.dependency_overrides.clear()
    session.close()
    Base.metadata.drop_all(bind=engine)


def _rpc(client: TestClient, token: str, method: str, params: dict | None = None, msg_id: int = 1):
    payload: dict[str, object] = {"jsonrpc": "2.0", "id": msg_id, "method": method}
    if params is not None:
        payload["params"] = params
    return client.post(
        "/mcp",
        headers={"Authorization": f"Bearer {token}"},
        json=payload,
    )


def test_mcp_auth_and_transport_methods(mcp_env) -> None:
    client = mcp_env["client"]
    token = mcp_env["alice_oauth_rw"]

    unauth = client.post("/mcp", json={"jsonrpc": "2.0", "id": 1, "method": "ping"})
    assert unauth.status_code == 401
    assert 'resource_metadata="https://calendar.example.com/.well-known/oauth-protected-resource"' in (
        unauth.headers["www-authenticate"]
    )

    assert client.get("/mcp").status_code == 405
    assert client.delete("/mcp").status_code == 204

    init_res = _rpc(client, token, "initialize", {"protocolVersion": "2025-06-18"})
    assert init_res.status_code == 200
    assert init_res.json()["result"]["protocolVersion"] == "2025-06-18"
    assert init_res.json()["result"]["serverInfo"]["name"] == "taskcalendar"

    notif_res = client.post(
        "/mcp",
        headers={"Authorization": f"Bearer {token}"},
        json={"jsonrpc": "2.0", "method": "notifications/initialized"},
    )
    assert notif_res.status_code == 202

    unknown_res = _rpc(client, token, "does/notExist")
    assert unknown_res.status_code == 200
    assert unknown_res.json()["error"]["code"] == -32601

    # Accepts tc_ API tokens as well
    pat_res = _rpc(client, mcp_env["alice_pat"], "ping")
    assert pat_res.status_code == 200
    assert pat_res.json()["result"] == {}


def test_mcp_tools_scope_enforcement_and_user_isolation(mcp_env) -> None:
    client = mcp_env["client"]
    alice_rw = mcp_env["alice_oauth_rw"]
    alice_rwd = mcp_env["alice_oauth_rwd"]
    bob_rwd = mcp_env["bob_oauth_rwd"]

    # rw token hides delete_task from tools/list
    rw_tools = {
        tool["name"] for tool in _rpc(client, alice_rw, "tools/list").json()["result"]["tools"]
    }
    assert "create_task" in rw_tools
    assert "get_daily_brief" in rw_tools
    assert "delete_task" not in rw_tools

    # rwd token exposes all 9 tools
    rwd_tools = {
        tool["name"] for tool in _rpc(client, alice_rwd, "tools/list").json()["result"]["tools"]
    }
    assert len(rwd_tools) == 9
    assert "delete_task" in rwd_tools

    # Create task as alice
    create_res = _rpc(
        client,
        alice_rw,
        "tools/call",
        {
            "name": "create_task",
            "arguments": {
                "title": "Plan sprint",
                "scheduled_start": "2026-12-28T09:00:00+08:00",
                "scheduled_end": "2026-12-28T10:00:00+08:00",
            },
        },
    )
    assert create_res.status_code == 200
    create_result = create_res.json()["result"]
    assert create_result["isError"] is False
    task_id = create_result["structuredContent"]["id"]

    # List, daily brief, upcoming reminders, and task lists
    assert len(_rpc(client, alice_rw, "tools/call", {"name": "list_tasks", "arguments": {}}).json()["result"]["structuredContent"]["tasks"]) == 1
    assert _rpc(client, alice_rw, "tools/call", {"name": "list_task_lists", "arguments": {}}).json()["result"]["isError"] is False
    assert _rpc(client, alice_rw, "tools/call", {"name": "get_daily_brief", "arguments": {"date": "2026-12-28"}}).json()["result"]["isError"] is False
    assert _rpc(client, alice_rw, "tools/call", {"name": "get_upcoming_reminders", "arguments": {"window_minutes": 180}}).json()["result"]["isError"] is False

    # Update, complete, uncomplete
    upd_res = _rpc(
        client,
        alice_rw,
        "tools/call",
        {"name": "update_task", "arguments": {"task_id": task_id, "title": "Plan Q1 sprint"}},
    )
    assert upd_res.json()["result"]["structuredContent"]["title"] == "Plan Q1 sprint"

    comp_res = _rpc(
        client,
        alice_rw,
        "tools/call",
        {"name": "complete_task", "arguments": {"task_id": task_id}},
    )
    assert comp_res.json()["result"]["structuredContent"]["completed"] is True

    uncomp_res = _rpc(
        client,
        alice_rw,
        "tools/call",
        {"name": "uncomplete_task", "arguments": {"task_id": task_id}},
    )
    assert uncomp_res.json()["result"]["structuredContent"]["completed"] is False

    # Scope check: rw token cannot delete_task
    denied_del = _rpc(
        client,
        alice_rw,
        "tools/call",
        {"name": "delete_task", "arguments": {"task_id": task_id}},
    )
    assert denied_del.json()["result"]["isError"] is True
    assert "tasks:delete" in denied_del.json()["result"]["content"][0]["text"]

    # User isolation: bob cannot see or delete alice's task
    bob_tasks = _rpc(client, bob_rwd, "tools/call", {"name": "list_tasks", "arguments": {}}).json()["result"]["structuredContent"]["tasks"]
    assert bob_tasks == []
    bob_del = _rpc(
        client,
        bob_rwd,
        "tools/call",
        {"name": "delete_task", "arguments": {"task_id": task_id}},
    )
    assert bob_del.json()["result"]["isError"] is True

    # alice with tasks:delete can delete
    ok_del = _rpc(
        client,
        alice_rwd,
        "tools/call",
        {"name": "delete_task", "arguments": {"task_id": task_id}},
    )
    assert ok_del.json()["result"]["isError"] is False
    assert ok_del.json()["result"]["structuredContent"]["ok"] is True


def test_mcp_create_task_schedule_invariants(mcp_env) -> None:
    client = mcp_env["client"]
    alice_rw = mcp_env["alice_oauth_rw"]

    auto_end_res = _rpc(
        client,
        alice_rw,
        "tools/call",
        {
            "name": "create_task",
            "arguments": {
                "title": "Register",
                "scheduled_start": "2027-01-03T00:00:00+08:00",
            },
        },
    ).json()["result"]
    assert auto_end_res["isError"] is False
    created = auto_end_res["structuredContent"]
    from datetime import datetime
    start_dt = datetime.fromisoformat(created["scheduled_start"])
    end_dt = datetime.fromisoformat(created["scheduled_end"])
    assert (end_dt - start_dt).total_seconds() == 300

    short_res = _rpc(
        client,
        alice_rw,
        "tools/call",
        {
            "name": "create_task",
            "arguments": {
                "title": "Too short",
                "scheduled_start": "2027-01-03T01:00:00+08:00",
                "scheduled_end": "2027-01-03T01:03:00+08:00",
            },
        },
    ).json()["result"]
    assert short_res["isError"] is True

    end_only_res = _rpc(
        client,
        alice_rw,
        "tools/call",
        {
            "name": "create_task",
            "arguments": {
                "title": "End only",
                "scheduled_end": "2027-01-03T01:10:00+08:00",
            },
        },
    ).json()["result"]
    assert end_only_res["isError"] is True
