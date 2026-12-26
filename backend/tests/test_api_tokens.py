from collections.abc import Generator
from datetime import UTC, datetime, timedelta
import uuid

import pytest
from fastapi.testclient import TestClient
from sqlalchemy import create_engine
from sqlalchemy.orm import Session, sessionmaker
from sqlalchemy.pool import StaticPool

from app.api_tokens.schemas import ApiTokenCreate
from app.api_tokens.service import create_api_token, hash_api_token
from app.auth.security import create_access_token
from app.core.database import Base, get_db
from app.main import create_app
from app.models.api_token import ApiToken
from app.models.user import User


@pytest.fixture()
def db_session() -> Generator[Session, None, None]:
    engine = create_engine(
        "sqlite://",
        connect_args={"check_same_thread": False},
        poolclass=StaticPool,
    )
    Base.metadata.create_all(bind=engine)
    TestingSessionLocal = sessionmaker(bind=engine, autoflush=False, autocommit=False)

    with TestingSessionLocal() as session:
        yield session

    Base.metadata.drop_all(bind=engine)


@pytest.fixture()
def client(db_session: Session) -> Generator[TestClient, None, None]:
    app = create_app(start_worker=False)

    def override_get_db() -> Generator[Session, None, None]:
        yield db_session

    app.dependency_overrides[get_db] = override_get_db
    with TestClient(app) as test_client:
        yield test_client


def create_user(db: Session, username: str = "alice", timezone: str = "Asia/Taipei") -> User:
    user = User(username=username, password_hash="", timezone=timezone)
    db.add(user)
    db.commit()
    db.refresh(user)
    return user


def test_api_token_lifecycle_via_jwt_session(client: TestClient, db_session: Session) -> None:
    user = create_user(db_session)
    jwt_headers = {"Authorization": f"Bearer {create_access_token(str(user.id))}"}

    create_resp = client.post(
        "/api/api-tokens",
        json={"name": "Codex CLI", "scopes": ["tasks:read", "tasks:write"], "expires_in_days": 30},
        headers=jwt_headers,
    )
    assert create_resp.status_code == 201
    created = create_resp.json()
    raw_token = created["token"]
    assert raw_token.startswith("tc_")
    assert created["token_prefix"] == raw_token[:11]
    assert created["scopes"] == ["tasks:read", "tasks:write"]

    stored = db_session.get(ApiToken, uuid.UUID(created["id"]))
    assert stored is not None
    assert stored.token_hash == hash_api_token(raw_token)
    assert stored.token_hash != raw_token

    list_resp = client.get("/api/api-tokens", headers=jwt_headers)
    assert list_resp.status_code == 200
    items = list_resp.json()
    assert len(items) == 1
    assert "token" not in items[0]
    assert "token_hash" not in items[0]

    revoke_resp = client.delete(f"/api/api-tokens/{created['id']}", headers=jwt_headers)
    assert revoke_resp.status_code == 204

    after_revoke = client.get("/api/tasks", headers={"Authorization": f"Bearer {raw_token}"})
    assert after_revoke.status_code == 401


def test_api_token_scope_enforcement_and_session_only_routes(
    client: TestClient,
    db_session: Session,
) -> None:
    user = create_user(db_session)
    read_only = create_api_token(
        db_session,
        user_id=user.id,
        data=ApiTokenCreate(name="Reader", scopes=["tasks:read"]),
    )
    read_write = create_api_token(
        db_session,
        user_id=user.id,
        data=ApiTokenCreate(name="Writer", scopes=["tasks:read", "tasks:write"]),
    )
    full = create_api_token(
        db_session,
        user_id=user.id,
        data=ApiTokenCreate(name="Full", scopes=["tasks:read", "tasks:write", "tasks:delete"]),
    )

    ro_headers = {"Authorization": f"Bearer {read_only.token}"}
    rw_headers = {"Authorization": f"Bearer {read_write.token}"}
    full_headers = {"Authorization": f"Bearer {full.token}"}

    # Read-only token can read tasks and AI endpoints, cannot create
    assert client.get("/api/tasks", headers=ro_headers).status_code == 200
    assert client.get("/api/ai/daily-brief", headers=ro_headers).status_code == 200
    assert client.post("/api/tasks", json={"title": "Nope"}, headers=ro_headers).status_code == 403

    # Read-write token can create & complete, cannot delete
    created = client.post("/api/tasks", json={"title": "Draft spec"}, headers=rw_headers)
    assert created.status_code == 201
    task_id = created.json()["id"]
    assert client.post(f"/api/tasks/{task_id}/complete", headers=rw_headers).status_code == 200
    assert client.delete(f"/api/tasks/{task_id}", headers=rw_headers).status_code == 403

    # Full token can delete
    assert client.delete(f"/api/tasks/{task_id}", headers=full_headers).status_code == 204

    # Even a full-scope API token is blocked from sensitive JWT-only endpoints
    assert client.get("/api/api-tokens", headers=full_headers).status_code == 403
    assert client.get("/api/settings", headers=full_headers).status_code == 403
    assert client.get("/auth/me", headers=full_headers).status_code == 403
    assert client.get("/backup/export", headers=full_headers).status_code == 403


def test_expired_api_token_is_rejected(client: TestClient, db_session: Session) -> None:
    user = create_user(db_session)
    created = create_api_token(
        db_session,
        user_id=user.id,
        data=ApiTokenCreate(name="Expired", scopes=["tasks:read"], expires_in_days=1),
    )
    record = db_session.get(ApiToken, created.id)
    assert record is not None
    record.expires_at = datetime.now(UTC) - timedelta(minutes=5)
    db_session.add(record)
    db_session.commit()

    resp = client.get("/api/tasks", headers={"Authorization": f"Bearer {created.token}"})
    assert resp.status_code == 401
