from __future__ import annotations

import base64
import re
from collections.abc import Generator
from urllib.parse import parse_qs, urlencode, urlparse

import app.models  # noqa: F401
import pytest
from fastapi.testclient import TestClient
from sqlalchemy import create_engine
from sqlalchemy.orm import Session, sessionmaker
from sqlalchemy.pool import StaticPool

from app.auth.router import register
from app.auth.schemas import AuthCredentials
from app.core.config import settings
from app.core.database import Base, get_db
from app.main import create_app
from app.mcp.oauth_service import compute_pkce_s256


@pytest.fixture()
def test_env(monkeypatch) -> Generator[tuple[TestClient, Session], None, None]:
    monkeypatch.setattr(settings, "app_base_url", "https://calendar.example.com")
    monkeypatch.setattr(settings, "mcp_enabled", True)
    monkeypatch.setattr(settings, "mcp_oauth_client_id", "gemini-client")
    monkeypatch.setattr(settings, "mcp_oauth_client_secret", "gemini-secret")
    monkeypatch.setattr(settings, "mcp_oauth_enable_dcr", False)

    engine = create_engine(
        "sqlite://",
        connect_args={"check_same_thread": False},
        poolclass=StaticPool,
    )
    Base.metadata.create_all(bind=engine)
    TestingSessionLocal = sessionmaker(bind=engine, autoflush=False, autocommit=False)
    session = TestingSessionLocal()

    register(AuthCredentials(username="alice", password="alice-password"), session)

    app = create_app(start_worker=False)

    def override_get_db() -> Generator[Session, None, None]:
        yield session

    app.dependency_overrides[get_db] = override_get_db

    with TestClient(app) as client:
        yield client, session

    app.dependency_overrides.clear()
    session.close()
    Base.metadata.drop_all(bind=engine)


def _extract_csrf_token(html_text: str) -> str:
    match = re.search(r'name="csrf_token" value="([^"]+)"', html_text)
    assert match is not None
    return match.group(1)


def _authorize_and_get_code(
    client: TestClient,
    *,
    client_id: str = "gemini-client",
    redirect_uri: str = "https://oauth-redirect.googleusercontent.com/r/taskcalendar",
    code_verifier: str = "verifier-1234567890-abcdef",
    state: str = "xyz-state",
    scopes: list[str] | None = None,
    password: str = "alice-password",
) -> tuple[str, str]:
    code_challenge = compute_pkce_s256(code_verifier)
    get_res = client.get(
        "/oauth/authorize",
        params={
            "response_type": "code",
            "client_id": client_id,
            "redirect_uri": redirect_uri,
            "state": state,
            "code_challenge": code_challenge,
            "code_challenge_method": "S256",
            "scope": "tasks:read tasks:write tasks:delete",
        },
    )
    assert get_res.status_code == 200
    assert 'name="scopes" value="tasks:read" checked' in get_res.text
    assert 'name="scopes" value="tasks:write" checked' in get_res.text
    assert 'name="scopes" value="tasks:delete" checked' not in get_res.text

    csrf_token = _extract_csrf_token(get_res.text)
    selected_scopes = scopes if scopes is not None else ["tasks:read", "tasks:write"]
    post_data: list[tuple[str, str]] = [
        ("client_id", client_id),
        ("redirect_uri", redirect_uri),
        ("state", state),
        ("code_challenge", code_challenge),
        ("code_challenge_method", "S256"),
        ("resource", "https://calendar.example.com/mcp"),
        ("csrf_token", csrf_token),
        ("username", "alice"),
        ("password", password),
        ("decision", "approve"),
    ]
    for scope in selected_scopes:
        post_data.append(("scopes", scope))

    post_res = client.post(
        "/oauth/authorize",
        content=urlencode(post_data),
        headers={"Content-Type": "application/x-www-form-urlencoded"},
        follow_redirects=False,
    )
    assert post_res.status_code == 302
    parsed = urlparse(post_res.headers["location"])
    params = parse_qs(parsed.query)
    assert params["state"] == [state]
    return params["code"][0], code_verifier


def test_discovery_metadata_uses_app_base_url(test_env) -> None:
    client, _ = test_env

    for path in (
        "/.well-known/oauth-protected-resource",
        "/.well-known/oauth-protected-resource/mcp",
    ):
        res = client.get(path)
        assert res.status_code == 200
        body = res.json()
        assert body["resource"] == "https://calendar.example.com/mcp"
        assert body["authorization_servers"] == ["https://calendar.example.com"]
        assert body["bearer_methods_supported"] == ["header"]

    as_res = client.get("/.well-known/oauth-authorization-server")
    assert as_res.status_code == 200
    as_body = as_res.json()
    assert as_body["issuer"] == "https://calendar.example.com"
    assert as_body["authorization_endpoint"] == "https://calendar.example.com/oauth/authorize"
    assert as_body["token_endpoint"] == "https://calendar.example.com/oauth/token"
    assert as_body["code_challenge_methods_supported"] == ["S256"]
    assert "registration_endpoint" not in as_body


def test_static_oauth_flow_pkce_refresh_and_revoke(test_env) -> None:
    client, _ = test_env
    redirect_uri = "https://oauth-redirect.googleusercontent.com/r/taskcalendar"
    code, verifier = _authorize_and_get_code(client, redirect_uri=redirect_uri)

    # Bad PKCE verifier fails
    bad_pkce = client.post(
        "/oauth/token",
        data={
            "grant_type": "authorization_code",
            "code": code,
            "redirect_uri": redirect_uri,
            "code_verifier": "wrong-verifier",
            "client_id": "gemini-client",
            "client_secret": "gemini-secret",
        },
    )
    assert bad_pkce.status_code == 400
    assert bad_pkce.json()["error"] == "invalid_grant"

    # Valid exchange using HTTP Basic auth
    basic_creds = base64.b64encode(b"gemini-client:gemini-secret").decode("ascii")
    token_res = client.post(
        "/oauth/token",
        headers={"Authorization": f"Basic {basic_creds}"},
        data={
            "grant_type": "authorization_code",
            "code": code,
            "redirect_uri": redirect_uri,
            "code_verifier": verifier,
        },
    )
    assert token_res.status_code == 200
    tokens = token_res.json()
    assert tokens["access_token"].startswith("tco_")
    assert tokens["refresh_token"].startswith("tcr_")
    assert tokens["token_type"] == "Bearer"
    assert tokens["scope"] == "tasks:read tasks:write"

    # Authorization code replay is rejected
    replay_res = client.post(
        "/oauth/token",
        data={
            "grant_type": "authorization_code",
            "code": code,
            "redirect_uri": redirect_uri,
            "code_verifier": verifier,
            "client_id": "gemini-client",
            "client_secret": "gemini-secret",
        },
    )
    assert replay_res.status_code == 400
    assert replay_res.json()["error"] == "invalid_grant"

    # OAuth access token cannot be used on browser/admin REST endpoints
    for restricted in ("/api/api-tokens", "/admin/users", "/backup/export", "/api/tasks"):
        rest_res = client.get(
            restricted,
            headers={"Authorization": f"Bearer {tokens['access_token']}"},
        )
        assert rest_res.status_code == 401

    # Refresh token rotation invalidates previous refresh token
    refresh_res = client.post(
        "/oauth/token",
        data={
            "grant_type": "refresh_token",
            "refresh_token": tokens["refresh_token"],
            "client_id": "gemini-client",
            "client_secret": "gemini-secret",
        },
    )
    assert refresh_res.status_code == 200
    rotated = refresh_res.json()
    assert rotated["access_token"] != tokens["access_token"]
    assert rotated["refresh_token"] != tokens["refresh_token"]

    old_refresh = client.post(
        "/oauth/token",
        data={
            "grant_type": "refresh_token",
            "refresh_token": tokens["refresh_token"],
            "client_id": "gemini-client",
            "client_secret": "gemini-secret",
        },
    )
    assert old_refresh.status_code == 400

    # Revoking access token blocks /mcp
    revoke_res = client.post(
        "/oauth/revoke",
        data={
            "token": rotated["access_token"],
            "client_id": "gemini-client",
            "client_secret": "gemini-secret",
        },
    )
    assert revoke_res.status_code == 200
    mcp_res = client.post(
        "/mcp",
        headers={"Authorization": f"Bearer {rotated['access_token']}"},
        json={"jsonrpc": "2.0", "id": 1, "method": "ping"},
    )
    assert mcp_res.status_code == 401


def test_authorize_rejects_disallowed_redirect_and_bad_password_or_csrf(test_env) -> None:
    client, _ = test_env

    bad_redirect = client.get(
        "/oauth/authorize",
        params={
            "response_type": "code",
            "client_id": "gemini-client",
            "redirect_uri": "https://evil.example.com/callback",
        },
    )
    assert bad_redirect.status_code == 400
    assert bad_redirect.json()["error"] == "invalid_request"

    get_res = client.get(
        "/oauth/authorize",
        params={
            "response_type": "code",
            "client_id": "gemini-client",
            "redirect_uri": "https://oauth-redirect.googleusercontent.com/cb",
            "state": "s1",
        },
    )
    csrf_token = _extract_csrf_token(get_res.text)

    wrong_pw = client.post(
        "/oauth/authorize",
        data={
            "client_id": "gemini-client",
            "redirect_uri": "https://oauth-redirect.googleusercontent.com/cb",
            "state": "s1",
            "csrf_token": csrf_token,
            "username": "alice",
            "password": "wrong",
            "scopes": "tasks:read",
            "decision": "approve",
        },
    )
    assert wrong_pw.status_code == 200
    assert "帳號或密碼錯誤" in wrong_pw.text

    bad_csrf = client.post(
        "/oauth/authorize",
        data={
            "client_id": "gemini-client",
            "redirect_uri": "https://oauth-redirect.googleusercontent.com/cb",
            "state": "s1",
            "csrf_token": "tampered.csrf.sig",
            "username": "alice",
            "password": "alice-password",
            "scopes": "tasks:read",
            "decision": "approve",
        },
    )
    assert bad_csrf.status_code == 200
    assert "表單驗證已過期" in bad_csrf.text

    deny_res = client.post(
        "/oauth/authorize",
        data={
            "client_id": "gemini-client",
            "redirect_uri": "https://oauth-redirect.googleusercontent.com/cb",
            "state": "s1",
            "csrf_token": csrf_token,
            "decision": "deny",
        },
        follow_redirects=False,
    )
    assert deny_res.status_code == 302
    assert "error=access_denied" in deny_res.headers["location"]


def test_dynamic_client_registration_respects_feature_flag(test_env, monkeypatch) -> None:
    client, _ = test_env

    disabled = client.post(
        "/oauth/register",
        json={"redirect_uris": ["https://oauth-redirect.googleusercontent.com/dcr"]},
    )
    assert disabled.status_code == 403

    monkeypatch.setattr(settings, "mcp_oauth_enable_dcr", True)
    as_res = client.get("/.well-known/oauth-authorization-server")
    assert as_res.json()["registration_endpoint"] == "https://calendar.example.com/oauth/register"

    bad_host = client.post(
        "/oauth/register",
        json={"redirect_uris": ["https://attacker.example.com/callback"]},
    )
    assert bad_host.status_code == 400

    created = client.post(
        "/oauth/register",
        json={
            "client_name": "Gemini DCR",
            "redirect_uris": ["https://oauth-redirect.googleusercontent.com/dcr"],
        },
    )
    assert created.status_code == 201
    dyn = created.json()
    assert dyn["client_id"].startswith("tc_dyn_")
    assert dyn["client_secret"]

    code, verifier = _authorize_and_get_code(
        client,
        client_id=dyn["client_id"],
        redirect_uri="https://oauth-redirect.googleusercontent.com/dcr",
    )
    token_res = client.post(
        "/oauth/token",
        data={
            "grant_type": "authorization_code",
            "code": code,
            "redirect_uri": "https://oauth-redirect.googleusercontent.com/dcr",
            "code_verifier": verifier,
            "client_id": dyn["client_id"],
            "client_secret": dyn["client_secret"],
        },
    )
    assert token_res.status_code == 200
