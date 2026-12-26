from collections.abc import Generator
from datetime import UTC, date, datetime

import pytest
from sqlalchemy import create_engine
from sqlalchemy.orm import Session, sessionmaker
from sqlalchemy.pool import StaticPool

from app.ai.service import get_daily_brief, get_upcoming_reminders
from app.core.config import settings
from app.core.database import Base
from app.models.scheduled_task import ScheduledTask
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


def create_user(db: Session, timezone: str = "Asia/Taipei") -> User:
    user = User(username="alice", password_hash="", timezone=timezone)
    db.add(user)
    db.commit()
    db.refresh(user)
    return user


def test_daily_brief_groups_today_overdue_and_unscheduled(db_session: Session) -> None:
    user = create_user(db_session)
    # 2026-12-26 10:00 Asia/Taipei == 2026-12-26 02:00 UTC
    now = datetime(2026, 12, 26, 2, 0, tzinfo=UTC)

    today_task = ScheduledTask(
        user_id=user.id,
        title="Morning standup",
        scheduled_start=datetime(2026, 12, 26, 2, 30, tzinfo=UTC),
        scheduled_end=datetime(2026, 12, 26, 3, 0, tzinfo=UTC),
        timezone="Asia/Taipei",
    )
    overdue_task = ScheduledTask(
        user_id=user.id,
        title="Yesterday report",
        scheduled_start=datetime(2026, 12, 25, 1, 0, tzinfo=UTC),
        scheduled_end=datetime(2026, 12, 25, 2, 0, tzinfo=UTC),
        timezone="Asia/Taipei",
    )
    unscheduled_task = ScheduledTask(
        user_id=user.id,
        title="Buy coffee beans",
        timezone="Asia/Taipei",
    )
    completed_task = ScheduledTask(
        user_id=user.id,
        title="Already done",
        completed=True,
        scheduled_start=datetime(2026, 12, 26, 1, 0, tzinfo=UTC),
        scheduled_end=datetime(2026, 12, 26, 1, 30, tzinfo=UTC),
        timezone="Asia/Taipei",
    )
    db_session.add_all([today_task, overdue_task, unscheduled_task, completed_task])
    db_session.commit()

    brief = get_daily_brief(
        db_session,
        user=user,
        target_date=date(2026, 12, 26),
        include_unscheduled=True,
        include_text=True,
        now=now,
    )

    assert brief.counts.today == 1
    assert brief.counts.overdue == 1
    assert brief.counts.unscheduled == 1
    assert [t.title for t in brief.today] == ["Morning standup"]
    assert [t.title for t in brief.overdue] == ["Yesterday report"]
    assert [t.title for t in brief.unscheduled] == ["Buy coffee beans"]
    assert brief.text is not None
    assert "Morning standup" in brief.text
    assert "Yesterday report" in brief.text


def test_upcoming_reminders_respects_window_and_notification_offset(
    db_session: Session,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setattr(settings, "app_timezone", "UTC")
    user = create_user(db_session)
    now = datetime(2026, 12, 26, 2, 0, tzinfo=UTC)

    soon_notification = ScheduledTask(
        user_id=user.id,
        title="Deep work block",
        scheduled_start=datetime(2026, 12, 26, 4, 30, tzinfo=UTC),  # +150 min
        scheduled_end=datetime(2026, 12, 26, 5, 30, tzinfo=UTC),
        notification_enabled=True,
        notification_offset_minutes=60,  # notify at +90 min (inside 120 min window)
        timezone="Asia/Taipei",
    )
    far_future = ScheduledTask(
        user_id=user.id,
        title="Evening review",
        scheduled_start=datetime(2026, 12, 26, 10, 0, tzinfo=UTC),
        scheduled_end=datetime(2026, 12, 26, 11, 0, tzinfo=UTC),
        timezone="Asia/Taipei",
    )
    overdue = ScheduledTask(
        user_id=user.id,
        title="Missed follow-up",
        due_at=datetime(2026, 12, 26, 1, 0, tzinfo=UTC),
        timezone="Asia/Taipei",
    )
    db_session.add_all([soon_notification, far_future, overdue])
    db_session.commit()

    reminders_with_overdue = get_upcoming_reminders(
        db_session,
        user=user,
        window_minutes=120,
        include_overdue=True,
        now=now,
    )
    assert [(item.task.title, item.reason) for item in reminders_with_overdue.items] == [
        ("Missed follow-up", "overdue"),
        ("Deep work block", "upcoming_notification"),
    ]

    reminders_without_overdue = get_upcoming_reminders(
        db_session,
        user=user,
        window_minutes=120,
        include_overdue=False,
        now=now,
    )
    assert [(item.task.title, item.reason) for item in reminders_without_overdue.items] == [
        ("Deep work block", "upcoming_notification"),
    ]
