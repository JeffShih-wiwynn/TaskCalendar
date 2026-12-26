from collections.abc import Generator

import pytest
from fastapi import HTTPException
from sqlalchemy import create_engine
from sqlalchemy.orm import Session, sessionmaker
from sqlalchemy.pool import StaticPool

from app.auth.dependencies import get_auth_context, get_current_user
from app.auth.registration import RegistrationUpdate, update_registration, get_registration_status
from app.auth.router import (
    change_password,
    delete_account,
    login,
    read_current_user,
    register,
    update_current_user_timezone,
)
from app.auth.schemas import (
    AuthCredentials,
    ChangePasswordRequest,
    DeleteAccountRequest,
    UpdateTimezoneRequest,
)
from app.core.database import Base
from app.models.google_calendar import GoogleCalendarConnection, GoogleSyncOutbox
from app.models.user import User
from app.task_lists import service as task_list_service
from app.task_lists.schemas import TaskListCreate
from app.tasks import service as task_service
from app.tasks.schemas import ScheduledTaskCreate


def _resolve_user(token: str, db_session: Session):
    return get_current_user(get_auth_context(token, db_session))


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
        update_registration(session, RegistrationUpdate(duration_minutes=5))
        yield session

    Base.metadata.drop_all(bind=engine)


def test_register_creates_user_with_password_hash(db_session: Session) -> None:
    response = register(
        AuthCredentials(username="alice", password="secret-password"),
        db_session,
    )

    assert response.username == "alice"
    assert response.is_admin is True

    user = db_session.query(User).filter_by(username="alice").one()
    assert user.password_hash
    assert user.password_hash != "secret-password"
    assert user.is_admin is True


def test_register_only_promotes_first_user_to_admin(db_session: Session) -> None:
    first = register(
        AuthCredentials(username="alice", password="secret-password"),
        db_session,
    )
    second = register(
        AuthCredentials(username="bob", password="secret-password"),
        db_session,
    )

    assert first.is_admin is True
    assert second.is_admin is False


def test_registration_closed_after_setup_and_expiry(db_session: Session) -> None:
    from datetime import UTC, datetime, timedelta
    from app.models.registration import RegistrationSettings

    update_registration(db_session, RegistrationUpdate(duration_minutes=0))
    assert get_registration_status(db_session).setup_required
    register(AuthCredentials(username="owner", password="secret"), db_session)
    assert not get_registration_status(db_session).registration_open
    with pytest.raises(HTTPException) as exc:
        register(AuthCredentials(username="blocked", password="secret"), db_session)
    assert exc.value.status_code == 403
    update_registration(db_session, RegistrationUpdate(duration_minutes=5))
    register(AuthCredentials(username="invited", password="secret"), db_session)
    config = db_session.get(RegistrationSettings, 1)
    config.open_until = datetime.now(UTC) - timedelta(seconds=1)
    db_session.commit()
    with pytest.raises(HTTPException) as exc:
        register(AuthCredentials(username="late", password="secret"), db_session)
    assert exc.value.status_code == 403


def test_registration_window_admin_authorization(db_session: Session) -> None:
    from fastapi.testclient import TestClient
    from app.core.database import get_db
    from app.main import create_app
    from app.auth.security import create_access_token

    admin = register(AuthCredentials(username="admin", password="secret"), db_session)
    regular = register(AuthCredentials(username="regular", password="secret"), db_session)
    app = create_app(start_worker=False)
    app.dependency_overrides[get_db] = lambda: db_session
    with TestClient(app) as client:
        assert client.put("/admin/registration", json={"duration_minutes": 5}).status_code == 401
        headers = {"Authorization": f"Bearer {create_access_token(str(regular.id))}"}
        assert client.put("/admin/registration", headers=headers, json={"duration_minutes": 5}).status_code == 403
        headers = {"Authorization": f"Bearer {create_access_token(str(admin.id))}"}
        assert client.put("/admin/registration", headers=headers, json={"duration_minutes": 0}).status_code == 200
        assert not client.get("/auth/registration-status").json()["registration_open"]
        assert client.post("/auth/register", json={"username": "blocked", "password": "secret"}).status_code == 403
        assert client.put("/admin/registration", headers=headers, json={"duration_minutes": 5}).json()["registration_open"]
        assert client.put("/admin/registration", headers=headers, json={"duration_minutes": -1}).status_code == 422
        assert client.put("/admin/registration", headers=headers, json={"duration_minutes": 15}).status_code == 422


def test_register_rejects_duplicate_username(db_session: Session) -> None:
    credentials = AuthCredentials(username="alice", password="secret-password")
    register(credentials, db_session)

    with pytest.raises(HTTPException) as exc_info:
        register(credentials, db_session)

    assert exc_info.value.status_code == 409
    assert exc_info.value.detail == "Username already registered"


def test_login_returns_token_for_valid_credentials(db_session: Session) -> None:
    credentials = AuthCredentials(username="alice", password="secret-password")
    register(credentials, db_session)

    response = login(credentials, db_session)

    assert response.token_type == "bearer"
    assert response.access_token


def test_login_rejects_invalid_credentials(db_session: Session) -> None:
    register(
        AuthCredentials(username="alice", password="secret-password"),
        db_session,
    )

    with pytest.raises(HTTPException) as exc_info:
        login(
            AuthCredentials(username="alice", password="wrong-password"),
            db_session,
        )

    assert exc_info.value.status_code == 401
    assert exc_info.value.detail == "Invalid username or password"


def test_current_user_dependency_returns_authenticated_user(db_session: Session) -> None:
    credentials = AuthCredentials(username="alice", password="secret-password")
    register(credentials, db_session)
    token = login(credentials, db_session).access_token

    current_user = _resolve_user(token, db_session)

    assert current_user.username == "alice"


def test_me_returns_authenticated_current_user(db_session: Session) -> None:
    credentials = AuthCredentials(username="alice", password="secret-password")
    register(credentials, db_session)
    token = login(credentials, db_session).access_token
    current_user = _resolve_user(token, db_session)

    response = read_current_user(current_user)

    assert response.username == "alice"


def test_update_current_user_timezone_persists_valid_timezone(
    db_session: Session,
) -> None:
    credentials = AuthCredentials(username="alice", password="secret-password")
    register(credentials, db_session)
    current_user = _resolve_user(login(credentials, db_session).access_token, db_session)

    response = update_current_user_timezone(
        UpdateTimezoneRequest(timezone="Asia/Taipei"),
        db_session,
        current_user=current_user,
    )

    assert response.timezone == "Asia/Taipei"
    assert db_session.query(User).filter_by(username="alice").one().timezone == "Asia/Taipei"


def test_update_secondary_timezone_without_changing_main_timezone(
    db_session: Session,
) -> None:
    credentials = AuthCredentials(username="alice", password="secret-password")
    register(credentials, db_session)
    current_user = _resolve_user(login(credentials, db_session).access_token, db_session)
    current_user.timezone = "Europe/Amsterdam"
    db_session.add(
        GoogleCalendarConnection(
            user_id=current_user.id,
            google_calendar_id="mirror-calendar-id",
            status="connected",
        )
    )
    db_session.commit()

    response = update_current_user_timezone(
        UpdateTimezoneRequest(secondary_timezone="Asia/Taipei"),
        db_session,
        current_user=current_user,
    )

    assert response.timezone == "Europe/Amsterdam"
    assert response.secondary_timezone == "Asia/Taipei"
    assert db_session.query(GoogleSyncOutbox).count() == 0


def test_update_secondary_timezone_can_disable_it(
    db_session: Session,
) -> None:
    credentials = AuthCredentials(username="alice", password="secret-password")
    register(credentials, db_session)
    current_user = _resolve_user(login(credentials, db_session).access_token, db_session)
    current_user.secondary_timezone = "Asia/Taipei"
    db_session.commit()

    response = update_current_user_timezone(
        UpdateTimezoneRequest(secondary_timezone=None),
        db_session,
        current_user=current_user,
    )

    assert response.secondary_timezone is None
    assert db_session.query(User).filter_by(username="alice").one().secondary_timezone is None


def test_update_secondary_timezone_rejects_invalid_timezone(
    db_session: Session,
) -> None:
    credentials = AuthCredentials(username="alice", password="secret-password")
    register(credentials, db_session)
    current_user = _resolve_user(login(credentials, db_session).access_token, db_session)

    with pytest.raises(HTTPException) as exc_info:
        update_current_user_timezone(
            UpdateTimezoneRequest(secondary_timezone="Not/A_Timezone"),
            db_session,
            current_user=current_user,
        )

    assert exc_info.value.status_code == 400
    assert exc_info.value.detail == "secondary_timezone must be a valid IANA timezone"


def test_update_current_user_timezone_queues_google_reconciliation(
    db_session: Session,
) -> None:
    credentials = AuthCredentials(username="alice", password="secret-password")
    register(credentials, db_session)
    current_user = _resolve_user(login(credentials, db_session).access_token, db_session)
    db_session.add(
        GoogleCalendarConnection(
            user_id=current_user.id,
            google_calendar_id="mirror-calendar-id",
            status="connected",
        )
    )
    db_session.commit()

    update_current_user_timezone(
        UpdateTimezoneRequest(timezone="Europe/Berlin"),
        db_session,
        current_user=current_user,
    )

    job = db_session.query(GoogleSyncOutbox).one()
    assert job.user_id == current_user.id
    assert job.operation == "reconcile_user"
    assert job.status == "pending"


def test_update_current_user_timezone_rejects_invalid_timezone(
    db_session: Session,
) -> None:
    credentials = AuthCredentials(username="alice", password="secret-password")
    register(credentials, db_session)
    current_user = _resolve_user(login(credentials, db_session).access_token, db_session)

    with pytest.raises(HTTPException) as exc_info:
        update_current_user_timezone(
            UpdateTimezoneRequest(timezone="Not/A_Timezone"),
            db_session,
            current_user=current_user,
        )

    assert exc_info.value.status_code == 400
    assert exc_info.value.detail == "timezone must be a valid IANA timezone"


def test_change_password_requires_current_password(db_session: Session) -> None:
    credentials = AuthCredentials(username="alice", password="secret-password")
    register(credentials, db_session)
    token = login(credentials, db_session).access_token
    current_user = _resolve_user(token, db_session)

    with pytest.raises(HTTPException) as exc_info:
        change_password(
            ChangePasswordRequest(
                current_password="wrong-password",
                new_password="new-secret",
                confirm_new_password="new-secret",
            ),
            db_session,
            current_user=current_user,
        )

    assert exc_info.value.status_code == 401
    assert exc_info.value.detail == "Current password is incorrect"


def test_change_password_updates_hash_and_requires_confirmation_match(
    db_session: Session,
) -> None:
    credentials = AuthCredentials(username="alice", password="secret-password")
    register(credentials, db_session)
    current_user = _resolve_user(login(credentials, db_session).access_token, db_session)

    with pytest.raises(HTTPException) as exc_info:
        change_password(
            ChangePasswordRequest(
                current_password="secret-password",
                new_password="new-secret",
                confirm_new_password="different-secret",
            ),
            db_session,
            current_user=current_user,
        )

    assert exc_info.value.status_code == 400
    assert exc_info.value.detail == "New passwords do not match"

    response = change_password(
        ChangePasswordRequest(
            current_password="secret-password",
            new_password="new-secret",
            confirm_new_password="new-secret",
        ),
        db_session,
        current_user=current_user,
    )

    assert response.message == "Password updated"
    with pytest.raises(HTTPException) as exc_info:
        login(credentials, db_session)

    assert exc_info.value.status_code == 401
    assert exc_info.value.detail == "Invalid username or password"
    assert login(AuthCredentials(username="alice", password="new-secret"), db_session)


def test_delete_account_removes_owned_tasks_and_categories(
    db_session: Session,
) -> None:
    register(
        AuthCredentials(username="admin", password="secret-password"),
        db_session,
    )
    credentials = AuthCredentials(username="alice", password="secret-password")
    register(credentials, db_session)
    token = login(credentials, db_session).access_token
    current_user = _resolve_user(token, db_session)
    task_list = task_list_service.create_task_list(
        db_session,
        TaskListCreate(name="Alice list", color="#2f80ed"),
        user_id=current_user.id,
    )
    task_service.create_task(
        db_session,
        ScheduledTaskCreate(title="Alice task", list_id=task_list.id),
        user_id=current_user.id,
    )

    with pytest.raises(HTTPException) as exc_info:
        delete_account(
            DeleteAccountRequest(confirmation="NOPE"),
            db_session,
            current_user=current_user,
        )

    assert exc_info.value.status_code == 400
    assert exc_info.value.detail == "Type DELETE to confirm account deletion"

    response = delete_account(
        DeleteAccountRequest(confirmation="DELETE"),
        db_session,
        current_user=current_user,
    )

    assert response.message == "Account deleted"
    with pytest.raises(HTTPException) as exc_info:
        _resolve_user(token, db_session)

    assert exc_info.value.status_code == 401
    assert db_session.query(User).filter_by(username="alice").count() == 0
    assert task_service.list_tasks(db_session, user_id=current_user.id) == []
    assert task_list_service.list_task_lists(db_session, user_id=current_user.id) == []


def test_delete_account_cannot_remove_last_admin(db_session: Session) -> None:
    credentials = AuthCredentials(username="admin", password="secret-password")
    register(credentials, db_session)
    current_user = _resolve_user(login(credentials, db_session).access_token, db_session)

    with pytest.raises(HTTPException) as exc_info:
        delete_account(
            DeleteAccountRequest(confirmation="DELETE"),
            db_session,
            current_user=current_user,
        )

    assert exc_info.value.status_code == 400
    assert exc_info.value.detail == "Cannot delete the last admin account"
    assert db_session.query(User).filter_by(username="admin").count() == 1
