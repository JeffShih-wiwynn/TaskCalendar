import io
import uuid
from collections.abc import Generator
from datetime import datetime
from urllib import error

import pytest
from fastapi import HTTPException
from pydantic import ValidationError
from sqlalchemy import create_engine
from sqlalchemy.orm import Session, sessionmaker
from sqlalchemy.pool import StaticPool

from app.core.database import Base
from app.models import AppSettings, User
from app.models.scheduled_task import ScheduledTask
from app.core.config import settings
from app.tasks.notifications import (
    DISCORD_WEBHOOK_USER_AGENT,
    apply_message_template,
    format_discord_webhook_error,
    get_notify_at,
    read_discord_error_detail,
    send_discord_notification,
    send_due_notifications,
)
from app.tasks import service
from app.tasks.schemas import ScheduledTaskCreate
from app.tasks.schemas import ScheduledTaskRead
from app.tasks.schemas import ScheduledTaskUpdate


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
def user_id(db_session: Session) -> uuid.UUID:
    user = User(username="test-user")
    db_session.add(user)
    db_session.commit()
    db_session.refresh(user)
    return user.id


@pytest.fixture(autouse=True)
def default_app_timezone(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(settings, "app_timezone", "UTC")


def test_create_task(db_session: Session, user_id: uuid.UUID) -> None:
    task = service.create_task(
        db_session,
        ScheduledTaskCreate(
            user_id=user_id,
            title="Plan calendar MVP",
            scheduled_start=parse_dt("2026-05-07T07:00:00+08:00"),
            scheduled_end=parse_dt("2026-05-07T09:00:00+08:00"),
        ),
    )

    assert task.id is not None
    assert task.title == "Plan calendar MVP"
    assert task.completed is False
    assert task.timezone == "UTC"
    assert task.completed_at is None


def test_create_task_uses_configured_default_timezone(
    db_session: Session,
    user_id: uuid.UUID,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setattr(settings, "app_timezone", "America/New_York")

    task = service.create_task(
        db_session,
        ScheduledTaskCreate(user_id=user_id, title="Configured timezone"),
    )

    assert task.timezone == "America/New_York"


def test_task_read_serializes_datetimes_in_configured_timezone(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setattr(settings, "app_timezone", "America/New_York")
    task = ScheduledTask(
        id=uuid.uuid4(),
        user_id=uuid.uuid4(),
        title="Serialized task",
        completed=False,
        scheduled_start=parse_dt("2026-05-08T14:00:00+00:00"),
        scheduled_end=parse_dt("2026-05-08T15:00:00+00:00"),
        all_day=False,
        timezone="UTC",
        notification_enabled=False,
        notification_offset_minutes=0,
        created_at=parse_dt("2026-05-08T00:00:00+00:00"),
        updated_at=parse_dt("2026-05-08T00:00:00+00:00"),
    )

    payload = ScheduledTaskRead.model_validate(task).model_dump(mode="json")

    assert payload["scheduled_start"] == "2026-05-08T10:00:00-04:00"
    assert payload["scheduled_end"] == "2026-05-08T11:00:00-04:00"


def test_create_task_without_user_uses_default_user(db_session: Session) -> None:
    task = service.create_task(
        db_session,
        ScheduledTaskCreate(title="No auth task"),
    )

    assert task.user_id == service.DEFAULT_USER_ID


def test_reject_invalid_time_range(user_id: uuid.UUID) -> None:
    with pytest.raises(ValidationError):
        ScheduledTaskCreate(
            user_id=user_id,
            title="Invalid range",
            scheduled_start=parse_dt("2026-05-07T09:00:00+08:00"),
            scheduled_end=parse_dt("2026-05-07T07:00:00+08:00"),
        )


def test_create_task_rejects_end_without_start(user_id: uuid.UUID) -> None:
    with pytest.raises(ValidationError, match="scheduled_end requires scheduled_start"):
        ScheduledTaskCreate(
            user_id=user_id,
            title="End without start",
            scheduled_end=parse_dt("2026-05-07T09:00:00+08:00"),
        )


def test_create_timed_task_rejects_duration_under_five_minutes(
    user_id: uuid.UUID,
) -> None:
    with pytest.raises(ValidationError, match="at least 5 minutes"):
        ScheduledTaskCreate(
            user_id=user_id,
            title="Too short",
            scheduled_start=parse_dt("2026-05-07T09:00:00+08:00"),
            scheduled_end=parse_dt("2026-05-07T09:04:00+08:00"),
        )


def test_create_timed_task_without_end_defaults_to_five_minutes(
    db_session: Session,
    user_id: uuid.UUID,
) -> None:
    task = create_task(
        db_session,
        user_id,
        title="Register appointment",
        scheduled_start=parse_dt("2027-01-03T00:00:00+08:00"),
        scheduled_end=None,
        all_day=False,
    )

    assert task.scheduled_start == parse_dt("2027-01-03T00:00:00")
    assert task.scheduled_end == parse_dt("2027-01-03T00:05:00")
    assert (task.scheduled_end - task.scheduled_start).total_seconds() == 300
    assert task.all_day is False

    in_range = service.list_tasks(
        db_session,
        user_id=user_id,
        range_start=parse_dt("2027-01-03T00:00:00"),
        range_end=parse_dt("2027-01-04T00:00:00"),
    )
    assert [item.id for item in in_range] == [task.id]


def test_create_timed_task_accepts_five_minute_duration(
    db_session: Session,
    user_id: uuid.UUID,
) -> None:
    task = create_task(
        db_session,
        user_id,
        title="Five minute task",
        scheduled_start=parse_dt("2027-01-03T00:00:00+08:00"),
        scheduled_end=parse_dt("2027-01-03T00:05:00+08:00"),
        all_day=False,
    )

    assert task.scheduled_end is not None
    assert (task.scheduled_end - task.scheduled_start).total_seconds() == 300


def test_update_task_timed_schedule_invariants(
    db_session: Session,
    user_id: uuid.UUID,
) -> None:
    unscheduled = create_task(db_session, user_id, title="Inbox")
    with pytest.raises(HTTPException, match="scheduled_end requires scheduled_start"):
        service.update_task(
            db_session,
            unscheduled.id,
            ScheduledTaskUpdate(scheduled_end=parse_dt("2027-01-03T00:10:00+00:00")),
            user_id=user_id,
        )

    timed = create_task(
        db_session,
        user_id,
        title="Timed",
        scheduled_start=parse_dt("2027-01-03T00:00:00+00:00"),
        scheduled_end=parse_dt("2027-01-03T01:00:00+00:00"),
    )
    with pytest.raises(HTTPException, match="scheduled_end requires scheduled_start"):
        service.update_task(
            db_session,
            timed.id,
            ScheduledTaskUpdate(scheduled_start=None),
            user_id=user_id,
        )
    with pytest.raises(HTTPException, match="at least 5 minutes"):
        service.update_task(
            db_session,
            timed.id,
            ScheduledTaskUpdate(scheduled_end=parse_dt("2027-01-03T00:03:00+00:00")),
            user_id=user_id,
        )

    shortened = service.update_task(
        db_session,
        timed.id,
        ScheduledTaskUpdate(scheduled_end=None),
        user_id=user_id,
    )
    assert shortened.scheduled_end is not None
    assert (shortened.scheduled_end - shortened.scheduled_start).total_seconds() == 300

    all_day = create_task(
        db_session,
        user_id,
        title="All day",
        scheduled_start=parse_dt("2027-01-04T00:00:00+00:00"),
        all_day=True,
    )
    converted = service.update_task(
        db_session,
        all_day.id,
        ScheduledTaskUpdate(all_day=False),
        user_id=user_id,
    )
    assert converted.all_day is False
    assert converted.scheduled_end is not None
    assert (converted.scheduled_end - converted.scheduled_start).total_seconds() == 300


def test_create_recurring_timed_task_without_end_defaults_series_to_five_minutes(
    db_session: Session,
    user_id: uuid.UUID,
) -> None:
    task = create_task(
        db_session,
        user_id,
        title="Daily ping",
        scheduled_start=parse_dt("2027-01-03T09:00:00+00:00"),
        recurrence_rule="FREQ=DAILY;UNTIL=2027-01-05T09:00:00+00:00",
    )

    series = service.list_tasks_in_series(
        db_session,
        task.recurrence_series_id,
        user_id=user_id,
    )
    assert len(series) == 3
    for item in series:
        assert item.scheduled_end is not None
        assert (item.scheduled_end - item.scheduled_start).total_seconds() == 300


def test_create_recurring_task_rejects_until_before_start(
    db_session: Session, user_id: uuid.UUID
) -> None:
    with pytest.raises(HTTPException, match="recurrence_rule UNTIL must not be earlier"):
        service.create_task(
            db_session,
            ScheduledTaskCreate(
                user_id=user_id,
                title="Invalid recurring task",
                scheduled_start=parse_dt("2026-05-08T09:00:00+00:00"),
                recurrence_rule="FREQ=DAILY;INTERVAL=1;UNTIL=2026-05-07T23:59:59+00:00",
            ),
        )


def test_recurring_until_uses_configured_timezone_for_naive_values(
    db_session: Session,
    user_id: uuid.UUID,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setattr(settings, "app_timezone", "America/New_York")

    task = service.create_task(
        db_session,
        ScheduledTaskCreate(
            user_id=user_id,
            title="Naive recurring",
            scheduled_start=parse_dt("2026-05-08T09:00:00"),
            scheduled_end=parse_dt("2026-05-08T10:00:00"),
            recurrence_rule="FREQ=DAILY;UNTIL=2026-05-09T09:00:00",
        ),
    )

    series = service.list_tasks_in_series(
        db_session,
        task.recurrence_series_id,
        user_id=user_id,
    )
    assert len(series) == 2


def test_complete_task(db_session: Session, user_id: uuid.UUID) -> None:
    task = create_task(db_session, user_id, title="Complete me")

    completed = service.complete_task(db_session, task.id)

    assert completed.completed is True
    assert completed.completed_at is not None


def test_uncomplete_task(db_session: Session, user_id: uuid.UUID) -> None:
    task = create_task(db_session, user_id, title="Uncomplete me")
    service.complete_task(db_session, task.id)

    uncompleted = service.uncomplete_task(db_session, task.id)

    assert uncompleted.completed is False
    assert uncompleted.completed_at is None


def test_range_filtering(db_session: Session, user_id: uuid.UUID) -> None:
    included = create_task(
        db_session,
        user_id,
        title="Overlaps range",
        scheduled_start=parse_dt("2026-05-07T08:00:00+08:00"),
        scheduled_end=parse_dt("2026-05-07T10:00:00+08:00"),
    )
    create_task(
        db_session,
        user_id,
        title="Outside range",
        scheduled_start=parse_dt("2026-05-07T12:00:00+08:00"),
        scheduled_end=parse_dt("2026-05-07T13:00:00+08:00"),
    )

    tasks = service.list_tasks(
        db_session,
        range_start=parse_dt("2026-05-07T09:00:00+08:00"),
        range_end=parse_dt("2026-05-07T11:00:00+08:00"),
    )

    assert [task.id for task in tasks] == [included.id]


def test_range_filtering_includes_date_only_all_day_tasks(
    db_session: Session,
    user_id: uuid.UUID,
) -> None:
    all_day = create_task(
        db_session,
        user_id,
        title="All-day task",
        scheduled_start=parse_dt("2026-05-07T00:00:00+00:00"),
        scheduled_end=None,
        all_day=True,
    )
    create_task(
        db_session,
        user_id,
        title="Timed midnight task",
        scheduled_start=parse_dt("2026-05-08T00:00:00+00:00"),
        scheduled_end=parse_dt("2026-05-08T01:00:00+00:00"),
        all_day=False,
    )

    tasks = service.list_tasks(
        db_session,
        range_start=parse_dt("2026-05-07T00:00:00+00:00"),
        range_end=parse_dt("2026-05-08T00:00:00+00:00"),
    )

    assert [task.id for task in tasks] == [all_day.id]


def test_all_day_create_preserves_date_without_end(
    db_session: Session,
    user_id: uuid.UUID,
) -> None:
    task = create_task(
        db_session,
        user_id,
        title="Date-only",
        scheduled_start=parse_dt("2026-05-07T00:00:00+00:00"),
        scheduled_end=None,
        all_day=True,
    )

    assert task.scheduled_start == parse_dt("2026-05-07T00:00:00+00:00").replace(tzinfo=None)
    assert task.scheduled_end is None
    assert task.all_day is True


def test_all_day_create_normalizes_to_app_calendar_date(
    db_session: Session,
    user_id: uuid.UUID,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setattr(settings, "app_timezone", "Asia/Taipei")

    task = create_task(
        db_session,
        user_id,
        title="Taipei all-day",
        scheduled_start=parse_dt("2026-05-17T16:00:00+00:00"),
        scheduled_end=parse_dt("2026-05-17T17:00:00+00:00"),
        all_day=True,
    )

    assert task.scheduled_start == parse_dt("2026-05-18T00:00:00")
    assert task.scheduled_end is None
    assert task.all_day is True


def test_unscheduled_task_cannot_remain_all_day(
    db_session: Session,
    user_id: uuid.UUID,
) -> None:
    task = create_task(
        db_session,
        user_id,
        title="Inbox",
        scheduled_start=None,
        scheduled_end=None,
        all_day=True,
    )

    assert task.scheduled_start is None
    assert task.scheduled_end is None
    assert task.all_day is False


def test_overdue_filtering(db_session: Session, user_id: uuid.UUID) -> None:
    overdue = create_task(
        db_session,
        user_id,
        title="Overdue scheduled task",
        scheduled_start=parse_dt("2026-05-07T08:00:00+00:00"),
        scheduled_end=parse_dt("2026-05-07T09:00:00+00:00"),
    )
    due_overdue = create_task(
        db_session,
        user_id,
        title="Overdue due task",
        due_at=parse_dt("2026-05-07T07:00:00+00:00"),
    )
    completed = create_task(
        db_session,
        user_id,
        title="Completed overdue task",
        scheduled_start=parse_dt("2026-05-07T10:00:00+00:00"),
        scheduled_end=parse_dt("2026-05-07T11:00:00+00:00"),
    )
    service.complete_task(db_session, completed.id)

    tasks = service.list_tasks(db_session, view="overdue")

    assert [task.id for task in tasks] == [due_overdue.id, overdue.id]


def test_unscheduled_tasks_sort_by_unscheduled_order_then_created_at(
    db_session: Session, user_id: uuid.UUID
) -> None:
    scheduled = create_task(
        db_session,
        user_id,
        title="Scheduled task",
        scheduled_start=parse_dt("2026-05-07T08:00:00+00:00"),
        scheduled_end=parse_dt("2026-05-07T09:00:00+00:00"),
    )
    first = create_task(db_session, user_id, title="First unscheduled")
    second = create_task(db_session, user_id, title="Second unscheduled")
    third = create_task(db_session, user_id, title="Third unscheduled")

    service.update_task(
        db_session,
        third.id,
        ScheduledTaskUpdate(unscheduled_order=0),
    )
    service.update_task(
        db_session,
        first.id,
        ScheduledTaskUpdate(unscheduled_order=1),
    )

    tasks = service.list_tasks(db_session)

    assert [task.id for task in tasks] == [
        scheduled.id,
        third.id,
        first.id,
        second.id,
    ]


def test_unscheduled_order_updates_are_persisted_to_the_database(
    db_session: Session, user_id: uuid.UUID
) -> None:
    task = create_task(db_session, user_id, title="Inbox task")

    service.update_task(
        db_session,
        task.id,
        ScheduledTaskUpdate(unscheduled_order=2),
    )

    verification_session = sessionmaker(
        bind=db_session.get_bind(),
        autoflush=False,
        autocommit=False,
    )()
    try:
        stored_task = verification_session.get(ScheduledTask, task.id)
        assert stored_task is not None
        assert stored_task.unscheduled_order == 2
    finally:
        verification_session.close()

    tasks = service.list_tasks(db_session)
    assert [item.id for item in tasks] == [task.id]


def test_scheduling_task_clears_unscheduled_order(
    db_session: Session, user_id: uuid.UUID
) -> None:
    task = create_task(db_session, user_id, title="Inbox task")
    updated = service.update_task(
        db_session,
        task.id,
        ScheduledTaskUpdate(unscheduled_order=4),
    )

    assert updated.unscheduled_order == 4

    scheduled = service.update_task(
        db_session,
        task.id,
        ScheduledTaskUpdate(
            scheduled_start=parse_dt("2026-05-07T08:00:00+00:00"),
            scheduled_end=parse_dt("2026-05-07T09:00:00+00:00"),
        ),
    )

    assert scheduled.unscheduled_order is None

    verification_session = sessionmaker(
        bind=db_session.get_bind(),
        autoflush=False,
        autocommit=False,
    )()
    try:
        stored_task = verification_session.get(ScheduledTask, task.id)
        assert stored_task is not None
        assert stored_task.unscheduled_order is None
    finally:
        verification_session.close()


def test_create_recurring_task_materializes_occurrences(
    db_session: Session, user_id: uuid.UUID
) -> None:
    task = service.create_task(
        db_session,
        ScheduledTaskCreate(
            user_id=user_id,
            title="Recurring task",
            scheduled_start=parse_dt("2026-05-08T09:00:00+00:00"),
            scheduled_end=parse_dt("2026-05-08T10:00:00+00:00"),
            recurrence_rule="FREQ=DAILY;INTERVAL=2;UNTIL=2026-05-12T09:00:00+00:00",
        ),
    )

    tasks = service.list_tasks(db_session)

    assert len(tasks) == 3
    assert [item.scheduled_start for item in tasks] == [
        parse_dt("2026-05-08T09:00:00+00:00").replace(tzinfo=None),
        parse_dt("2026-05-10T09:00:00+00:00").replace(tzinfo=None),
        parse_dt("2026-05-12T09:00:00+00:00").replace(tzinfo=None),
    ]
    assert {item.recurrence_series_id for item in tasks} == {task.recurrence_series_id}
    assert task.recurrence_rule == "FREQ=DAILY;INTERVAL=2;UNTIL=2026-05-12T09:00:00+00:00"


def test_create_recurring_task_keeps_local_time_across_dst(
    db_session: Session, user_id: uuid.UUID
) -> None:
    user = db_session.get(User, user_id)
    assert user is not None
    user.timezone = "America/Los_Angeles"
    db_session.add(user)
    db_session.commit()

    service.create_task(
        db_session,
        ScheduledTaskCreate(
            user_id=user_id,
            title="DST-safe recurring task",
            scheduled_start=parse_dt("2026-03-07T17:00:00+00:00"),
            recurrence_rule="FREQ=DAILY;INTERVAL=1;UNTIL=2026-03-09T16:00:00+00:00",
        ),
    )

    tasks = service.list_tasks(db_session)

    assert [item.scheduled_start for item in tasks] == [
        parse_dt("2026-03-07T17:00:00+00:00").replace(tzinfo=None),
        parse_dt("2026-03-08T16:00:00+00:00").replace(tzinfo=None),
        parse_dt("2026-03-09T16:00:00+00:00").replace(tzinfo=None),
    ]


def test_update_recurring_task_rejects_until_before_start(
    db_session: Session, user_id: uuid.UUID
) -> None:
    task = service.create_task(
        db_session,
        ScheduledTaskCreate(
            user_id=user_id,
            title="Recurring task",
            scheduled_start=parse_dt("2026-05-08T09:00:00+00:00"),
            scheduled_end=parse_dt("2026-05-08T10:00:00+00:00"),
            recurrence_rule="FREQ=DAILY;INTERVAL=1;UNTIL=2026-05-10T09:00:00+00:00",
        ),
    )

    with pytest.raises(HTTPException, match="recurrence_rule UNTIL must not be earlier"):
        service.update_task(
            db_session,
            task.id,
            ScheduledTaskUpdate(
                scheduled_start=parse_dt("2026-05-11T09:00:00+00:00"),
            ),
        )


def test_delete_recurring_task_only_removes_selected_occurrence(
    db_session: Session, user_id: uuid.UUID
) -> None:
    task = service.create_task(
        db_session,
        ScheduledTaskCreate(
            user_id=user_id,
            title="Recurring task",
            scheduled_start=parse_dt("2026-05-08T09:00:00+00:00"),
            scheduled_end=parse_dt("2026-05-08T10:00:00+00:00"),
            recurrence_rule="FREQ=DAILY;INTERVAL=1;UNTIL=2026-05-10T09:00:00+00:00",
        ),
    )

    tasks = service.list_tasks(db_session)

    service.delete_task(db_session, tasks[1].id)

    remaining = service.list_tasks(db_session)

    assert [item.id for item in remaining] == [task.id, tasks[2].id]


def test_delete_recurring_task_can_remove_following_occurrences(
    db_session: Session, user_id: uuid.UUID
) -> None:
    service.create_task(
        db_session,
        ScheduledTaskCreate(
            user_id=user_id,
            title="Recurring task",
            scheduled_start=parse_dt("2026-05-08T09:00:00+00:00"),
            scheduled_end=parse_dt("2026-05-08T10:00:00+00:00"),
            recurrence_rule="FREQ=DAILY;INTERVAL=1;UNTIL=2026-05-10T09:00:00+00:00",
        ),
    )

    tasks = service.list_tasks(db_session)

    service.delete_task(db_session, tasks[1].id, delete_scope="following")

    remaining = service.list_tasks(db_session)

    assert [item.id for item in remaining] == [tasks[0].id]


def test_update_recurring_task_can_update_whole_series(
    db_session: Session, user_id: uuid.UUID
) -> None:
    created = service.create_task(
        db_session,
        ScheduledTaskCreate(
            user_id=user_id,
            title="Recurring task",
            scheduled_start=parse_dt("2026-05-08T09:00:00+00:00"),
            scheduled_end=parse_dt("2026-05-08T10:00:00+00:00"),
            recurrence_rule="FREQ=DAILY;INTERVAL=1;UNTIL=2026-05-10T09:00:00+00:00",
            notification_enabled=True,
            notification_offset_minutes=15,
            notification_channel="discord",
        ),
    )

    tasks = service.list_tasks(db_session)

    updated = service.update_task(
        db_session,
        tasks[1].id,
        ScheduledTaskUpdate(
            title="Updated recurring task",
            scheduled_start=parse_dt("2026-05-09T08:30:00+00:00"),
            scheduled_end=parse_dt("2026-05-09T10:30:00+00:00"),
            notification_offset_minutes=30,
        ),
        update_scope="series",
    )

    refreshed = service.list_tasks(db_session)

    assert updated.title == "Updated recurring task"
    assert [task.title for task in refreshed] == [
        "Updated recurring task",
        "Updated recurring task",
        "Updated recurring task",
    ]
    assert [task.scheduled_start for task in refreshed] == [
        parse_dt("2026-05-08T08:30:00+00:00").replace(tzinfo=None),
        parse_dt("2026-05-09T08:30:00+00:00").replace(tzinfo=None),
        parse_dt("2026-05-10T08:30:00+00:00").replace(tzinfo=None),
    ]
    assert [task.scheduled_end for task in refreshed] == [
        parse_dt("2026-05-08T10:30:00+00:00").replace(tzinfo=None),
        parse_dt("2026-05-09T10:30:00+00:00").replace(tzinfo=None),
        parse_dt("2026-05-10T10:30:00+00:00").replace(tzinfo=None),
    ]
    assert all(task.notification_offset_minutes == 30 for task in refreshed)
    assert all(
        task.recurrence_rule == "FREQ=DAILY;INTERVAL=1;UNTIL=2026-05-10T08:30:00+00:00"
        for task in refreshed
    )
    assert created.recurrence_series_id == refreshed[0].recurrence_series_id


def test_update_recurring_task_series_accepts_naive_date_only_start(
    db_session: Session, user_id: uuid.UUID
) -> None:
    service.create_task(
        db_session,
        ScheduledTaskCreate(
            user_id=user_id,
            title="Recurring task",
            scheduled_start=parse_dt("2026-05-08T09:00:00+00:00"),
            scheduled_end=parse_dt("2026-05-08T10:00:00+00:00"),
            recurrence_rule="FREQ=DAILY;INTERVAL=1;UNTIL=2026-05-10T09:00:00+00:00",
        ),
    )

    tasks = service.list_tasks(db_session)

    updated = service.update_task(
        db_session,
        tasks[1].id,
        ScheduledTaskUpdate(
            title="Updated recurring task",
            scheduled_start=parse_dt("2026-05-09T00:00:00"),
            all_day=True,
        ),
        update_scope="series",
    )

    refreshed = service.list_tasks(db_session)

    assert updated.title == "Updated recurring task"
    assert updated.all_day is True
    assert [task.scheduled_start for task in refreshed] == [
        parse_dt("2026-05-08T00:00:00").replace(tzinfo=None),
        parse_dt("2026-05-09T00:00:00").replace(tzinfo=None),
        parse_dt("2026-05-10T00:00:00").replace(tzinfo=None),
    ]
    assert all(task.all_day for task in refreshed)


def test_update_recurring_task_rule_rebuilds_series(
    db_session: Session, user_id: uuid.UUID
) -> None:
    service.create_task(
        db_session,
        ScheduledTaskCreate(
            user_id=user_id,
            title="Recurring task",
            scheduled_start=parse_dt("2026-05-08T09:00:00+00:00"),
            scheduled_end=parse_dt("2026-05-08T10:00:00+00:00"),
            recurrence_rule="FREQ=WEEKLY;INTERVAL=1;UNTIL=2026-05-22T09:00:00+00:00",
        ),
    )

    tasks = service.list_tasks(db_session)

    service.update_task(
        db_session,
        tasks[0].id,
        ScheduledTaskUpdate(
            recurrence_rule="FREQ=YEARLY;INTERVAL=1;UNTIL=2028-05-08T09:00:00+00:00",
        ),
        update_scope="series",
    )

    refreshed = service.list_tasks(db_session)

    assert [task.scheduled_start for task in refreshed] == [
        parse_dt("2026-05-08T09:00:00+00:00").replace(tzinfo=None),
        parse_dt("2027-05-08T09:00:00+00:00").replace(tzinfo=None),
        parse_dt("2028-05-08T09:00:00+00:00").replace(tzinfo=None),
    ]
    assert all(
        task.recurrence_rule == "FREQ=YEARLY;INTERVAL=1;UNTIL=2028-05-08T09:00:00+00:00"
        for task in refreshed
    )


def test_update_non_recurring_task_to_recurring_creates_series(
    db_session: Session, user_id: uuid.UUID
) -> None:
    task = service.create_task(
        db_session,
        ScheduledTaskCreate(
            user_id=user_id,
            title="Standalone task",
            scheduled_start=parse_dt("2026-05-08T09:00:00+00:00"),
            scheduled_end=parse_dt("2026-05-08T10:00:00+00:00"),
        ),
    )

    updated = service.update_task(
        db_session,
        task.id,
        ScheduledTaskUpdate(
            recurrence_rule="FREQ=WEEKLY;INTERVAL=1;UNTIL=2026-05-22T09:00:00+00:00",
        ),
    )

    refreshed = service.list_tasks(db_session)

    assert updated.recurrence_series_id is not None
    assert [task.scheduled_start for task in refreshed] == [
        parse_dt("2026-05-08T09:00:00+00:00").replace(tzinfo=None),
        parse_dt("2026-05-15T09:00:00+00:00").replace(tzinfo=None),
        parse_dt("2026-05-22T09:00:00+00:00").replace(tzinfo=None),
    ]
    assert all(task.recurrence_series_id == updated.recurrence_series_id for task in refreshed)


def test_update_recurring_series_to_non_recurring_keeps_only_edited_occurrence(
    db_session: Session, user_id: uuid.UUID
) -> None:
    service.create_task(
        db_session,
        ScheduledTaskCreate(
            user_id=user_id,
            title="Recurring task",
            scheduled_start=parse_dt("2026-05-08T09:00:00+00:00"),
            scheduled_end=parse_dt("2026-05-08T10:00:00+00:00"),
            recurrence_rule="FREQ=WEEKLY;INTERVAL=1;UNTIL=2026-05-22T09:00:00+00:00",
        ),
    )

    tasks = service.list_tasks(db_session)
    edited_task = tasks[1]

    updated = service.update_task(
        db_session,
        edited_task.id,
        ScheduledTaskUpdate(
            title="Standalone task",
            recurrence_rule=None,
        ),
        update_scope="series",
    )

    refreshed = service.list_tasks(db_session)

    assert updated.id == edited_task.id
    assert updated.title == "Standalone task"
    assert updated.recurrence_rule is None
    assert updated.recurrence_series_id is None
    assert [task.id for task in refreshed] == [edited_task.id]


def test_update_single_recurring_occurrence_to_new_rule_creates_new_series(
    db_session: Session, user_id: uuid.UUID
) -> None:
    created = service.create_task(
        db_session,
        ScheduledTaskCreate(
            user_id=user_id,
            title="Recurring task",
            scheduled_start=parse_dt("2026-05-08T09:00:00+00:00"),
            scheduled_end=parse_dt("2026-05-08T10:00:00+00:00"),
            recurrence_rule="FREQ=WEEKLY;INTERVAL=1;UNTIL=2026-05-22T09:00:00+00:00",
        ),
    )

    tasks = service.list_tasks(db_session)

    updated = service.update_task(
        db_session,
        tasks[1].id,
        ScheduledTaskUpdate(
            recurrence_rule="FREQ=YEARLY;INTERVAL=1;UNTIL=2028-05-15T09:00:00+00:00",
        ),
        update_scope="single",
    )

    refreshed = service.list_tasks(db_session)
    old_series_tasks = [
        task for task in refreshed if task.recurrence_series_id == created.recurrence_series_id
    ]
    new_series_tasks = [
        task
        for task in refreshed
        if task.recurrence_series_id == updated.recurrence_series_id
        and task.recurrence_series_id != created.recurrence_series_id
    ]

    assert updated.recurrence_series_id != created.recurrence_series_id
    assert [task.scheduled_start for task in old_series_tasks] == [
        parse_dt("2026-05-08T09:00:00+00:00").replace(tzinfo=None),
        parse_dt("2026-05-22T09:00:00+00:00").replace(tzinfo=None),
    ]
    assert [task.scheduled_start for task in new_series_tasks] == [
        parse_dt("2026-05-15T09:00:00+00:00").replace(tzinfo=None),
        parse_dt("2027-05-15T09:00:00+00:00").replace(tzinfo=None),
        parse_dt("2028-05-15T09:00:00+00:00").replace(tzinfo=None),
    ]


def test_update_single_recurring_occurrence_becomes_independent_task(
    db_session: Session, user_id: uuid.UUID
) -> None:
    created = service.create_task(
        db_session,
        ScheduledTaskCreate(
            user_id=user_id,
            title="Recurring task",
            scheduled_start=parse_dt("2026-05-08T09:00:00+00:00"),
            scheduled_end=parse_dt("2026-05-08T10:00:00+00:00"),
            recurrence_rule="FREQ=DAILY;INTERVAL=1;UNTIL=2026-05-10T09:00:00+00:00",
        ),
    )

    tasks = service.list_tasks(db_session)

    updated = service.update_task(
        db_session,
        tasks[1].id,
        ScheduledTaskUpdate(title="Edited once"),
        update_scope="single",
    )

    refreshed = service.list_tasks(db_session)
    recurring_tasks = [
        task for task in refreshed if task.recurrence_series_id == created.recurrence_series_id
    ]
    independent_tasks = [task for task in refreshed if task.recurrence_series_id is None]

    assert updated.title == "Edited once"
    assert updated.recurrence_series_id is None
    assert updated.recurrence_rule is None
    assert [task.title for task in recurring_tasks] == ["Recurring task", "Recurring task"]
    assert [task.title for task in independent_tasks] == ["Edited once"]


def test_send_due_notifications_marks_tasks_as_sent(
    db_session: Session, user_id: uuid.UUID
) -> None:
    user = db_session.get(User, user_id)
    assert user is not None
    user.timezone = "Asia/Taipei"
    db_session.add(user)
    db_session.commit()

    task = create_task(
        db_session,
        user_id,
        title="Notify me",
        due_at=parse_dt("2026-05-08T09:00:00+00:00"),
        scheduled_start=parse_dt("2026-05-08T10:00:00+00:00"),
        scheduled_end=parse_dt("2026-05-08T11:00:00+00:00"),
        timezone="Asia/Taipei",
    )
    task.notes = "Bring agenda"
    task.notification_enabled = True
    task.notification_offset_minutes = 15
    task.notification_channel = "discord"
    db_session.add(task)
    db_session.commit()

    sent_messages: list[str] = []

    sent_count = send_due_notifications(
        db_session,
        now=parse_dt("2026-05-08T10:00:00+00:00"),
        webhook_url="https://discord.example/webhook",
        app_base_url="https://calendar.example",
        sender=lambda _url, message: sent_messages.append(message),
    )

    refreshed = service.get_task_or_404(db_session, task.id)

    assert sent_count == 1
    assert refreshed.notification_sent_at is not None
    assert sent_messages == [
        "Task due: Notify me\n"
        "When: 2026-05-08 18:00 - 2026-05-08 19:00\n"
        "Notes: Bring agenda\n"
        "Open app: https://calendar.example"
    ]


def test_rescheduled_notified_task_can_notify_again(
    db_session: Session, user_id: uuid.UUID
) -> None:
    task = create_task(
        db_session,
        user_id,
        title="Notify again",
        scheduled_start=parse_dt("2026-05-08T10:00:00+00:00"),
        scheduled_end=parse_dt("2026-05-08T11:00:00+00:00"),
        notification_enabled=True,
        notification_channel="discord",
    )
    task.notification_sent_at = parse_dt("2026-05-08T10:00:00+00:00")
    db_session.add(task)
    db_session.commit()

    updated = service.update_task(
        db_session,
        task.id,
        ScheduledTaskUpdate(
            scheduled_start=parse_dt("2099-05-08T10:00:00+00:00"),
            scheduled_end=parse_dt("2099-05-08T11:00:00+00:00"),
        ),
    )

    assert updated.notification_sent_at is None

    sent_messages: list[str] = []
    sent_count = send_due_notifications(
        db_session,
        now=parse_dt("2099-05-08T10:00:00+00:00"),
        webhook_url="https://discord.example/webhook",
        app_base_url=None,
        sender=lambda _url, message: sent_messages.append(message),
    )

    assert sent_count == 1
    assert sent_messages == [
        "Task due: Notify again\nWhen: 2099-05-08 10:00 - 2099-05-08 11:00"
    ]


def test_title_or_notes_update_keeps_notification_sent_at(
    db_session: Session, user_id: uuid.UUID
) -> None:
    sent_at = parse_dt("2026-05-08T10:00:00+00:00")
    task = create_task(
        db_session,
        user_id,
        title="Already notified",
        scheduled_start=parse_dt("2099-05-08T10:00:00+00:00"),
        notification_enabled=True,
        notification_channel="discord",
    )
    task.notification_sent_at = sent_at
    db_session.add(task)
    db_session.commit()

    updated = service.update_task(
        db_session,
        task.id,
        ScheduledTaskUpdate(title="Renamed", notes="Keep notification state"),
    )

    assert updated.notification_sent_at == sent_at.replace(tzinfo=None)


def test_rescheduled_notified_task_to_past_does_not_notify_again(
    db_session: Session, user_id: uuid.UUID
) -> None:
    sent_at = parse_dt("2026-05-08T10:00:00+00:00")
    task = create_task(
        db_session,
        user_id,
        title="Do not catch up",
        scheduled_start=parse_dt("2026-05-08T10:00:00+00:00"),
        notification_enabled=True,
        notification_channel="discord",
    )
    task.notification_sent_at = sent_at
    db_session.add(task)
    db_session.commit()

    updated = service.update_task(
        db_session,
        task.id,
        ScheduledTaskUpdate(scheduled_start=parse_dt("2026-05-01T10:00:00+00:00")),
    )

    assert updated.notification_sent_at == sent_at.replace(tzinfo=None)

    sent_messages: list[str] = []
    sent_count = send_due_notifications(
        db_session,
        now=parse_dt("2026-05-01T10:00:00+00:00"),
        webhook_url="https://discord.example/webhook",
        app_base_url=None,
        sender=lambda _url, message: sent_messages.append(message),
    )

    assert sent_count == 0
    assert sent_messages == []


def test_completed_rescheduled_notified_task_does_not_notify_again(
    db_session: Session, user_id: uuid.UUID
) -> None:
    sent_at = parse_dt("2026-05-08T10:00:00+00:00")
    task = create_task(
        db_session,
        user_id,
        title="Completed notify",
        scheduled_start=parse_dt("2026-05-08T10:00:00+00:00"),
        notification_enabled=True,
        notification_channel="discord",
    )
    task.notification_sent_at = sent_at
    task.completed = True
    db_session.add(task)
    db_session.commit()

    updated = service.update_task(
        db_session,
        task.id,
        ScheduledTaskUpdate(
            scheduled_start=parse_dt("2099-05-08T10:00:00+00:00"),
            scheduled_end=parse_dt("2099-05-08T10:05:00+00:00"),
        ),
    )

    assert updated.notification_sent_at == sent_at.replace(tzinfo=None)

    sent_count = send_due_notifications(
        db_session,
        now=parse_dt("2099-05-08T10:00:00+00:00"),
        webhook_url="https://discord.example/webhook",
        app_base_url=None,
        sender=lambda _url, _message: None,
    )

    assert sent_count == 0


def test_rescheduled_notified_recurring_occurrence_can_notify_again(
    db_session: Session, user_id: uuid.UUID
) -> None:
    service.create_task(
        db_session,
        ScheduledTaskCreate(
            user_id=user_id,
            title="Recurring notify",
            scheduled_start=parse_dt("2099-05-08T10:00:00+00:00"),
            recurrence_rule="FREQ=DAILY;INTERVAL=1;UNTIL=2099-05-09T10:00:00+00:00",
            notification_enabled=True,
            notification_channel="discord",
        ),
    )
    tasks = service.list_tasks(db_session)
    for task in tasks:
        task.notification_sent_at = parse_dt("2099-05-09T10:00:00+00:00")
    occurrence = tasks[1]
    db_session.add_all(tasks)
    db_session.commit()

    updated = service.update_task(
        db_session,
        occurrence.id,
        ScheduledTaskUpdate(
            scheduled_start=parse_dt("2099-05-09T12:00:00+00:00"),
            scheduled_end=parse_dt("2099-05-09T12:05:00+00:00"),
        ),
        update_scope="single",
    )

    assert updated.notification_sent_at is None
    assert updated.recurrence_series_id is None

    sent_count = send_due_notifications(
        db_session,
        now=parse_dt("2099-05-09T12:00:00+00:00"),
        webhook_url="https://discord.example/webhook",
        app_base_url=None,
        sender=lambda _url, _message: None,
    )

    assert sent_count == 1


def test_recurring_occurrence_title_update_keeps_notification_sent_at(
    db_session: Session, user_id: uuid.UUID
) -> None:
    sent_at = parse_dt("2099-05-09T10:00:00+00:00")
    service.create_task(
        db_session,
        ScheduledTaskCreate(
            user_id=user_id,
            title="Recurring notify",
            scheduled_start=parse_dt("2099-05-08T10:00:00+00:00"),
            recurrence_rule="FREQ=DAILY;INTERVAL=1;UNTIL=2099-05-09T10:00:00+00:00",
            notification_enabled=True,
            notification_channel="discord",
        ),
    )
    occurrence = service.list_tasks(db_session)[1]
    occurrence.notification_sent_at = sent_at
    db_session.add(occurrence)
    db_session.commit()

    updated = service.update_task(
        db_session,
        occurrence.id,
        ScheduledTaskUpdate(title="Renamed occurrence", notes="No schedule change"),
        update_scope="single",
    )

    assert updated.notification_sent_at == sent_at.replace(tzinfo=None)
    assert updated.recurrence_series_id is None


def test_recurring_series_schedule_update_resets_only_changed_future_occurrences(
    db_session: Session,
    user_id: uuid.UUID,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setattr(
        service,
        "now_in_app_timezone",
        lambda: parse_dt("2026-05-09T12:00:00+00:00"),
    )
    sent_at = parse_dt("2026-05-08T10:00:00+00:00")
    service.create_task(
        db_session,
        ScheduledTaskCreate(
            user_id=user_id,
            title="Recurring notify",
            scheduled_start=parse_dt("2026-05-08T09:00:00+00:00"),
            scheduled_end=parse_dt("2026-05-08T10:00:00+00:00"),
            recurrence_rule="FREQ=DAILY;INTERVAL=1;UNTIL=2026-05-11T09:00:00+00:00",
            notification_enabled=True,
            notification_channel="discord",
        ),
    )
    tasks = service.list_tasks(db_session)
    for task in tasks:
        task.notification_sent_at = sent_at
    tasks[3].completed = True
    db_session.add_all(tasks)
    db_session.commit()

    service.update_task(
        db_session,
        tasks[1].id,
        ScheduledTaskUpdate(
            scheduled_start=parse_dt("2026-05-09T10:00:00+00:00"),
            scheduled_end=parse_dt("2026-05-09T11:00:00+00:00"),
        ),
        update_scope="series",
    )

    refreshed = service.list_tasks(db_session)

    assert [task.scheduled_start for task in refreshed] == [
        parse_dt("2026-05-08T10:00:00+00:00").replace(tzinfo=None),
        parse_dt("2026-05-09T10:00:00+00:00").replace(tzinfo=None),
        parse_dt("2026-05-10T10:00:00+00:00").replace(tzinfo=None),
        parse_dt("2026-05-11T10:00:00+00:00").replace(tzinfo=None),
    ]
    assert refreshed[0].notification_sent_at == sent_at.replace(tzinfo=None)
    assert refreshed[1].notification_sent_at == sent_at.replace(tzinfo=None)
    assert refreshed[2].notification_sent_at is None
    assert refreshed[3].notification_sent_at == sent_at.replace(tzinfo=None)
    assert refreshed[3].completed is True


def test_recurring_series_title_update_keeps_notification_sent_at(
    db_session: Session, user_id: uuid.UUID
) -> None:
    sent_at = parse_dt("2099-05-08T10:00:00+00:00")
    service.create_task(
        db_session,
        ScheduledTaskCreate(
            user_id=user_id,
            title="Recurring notify",
            scheduled_start=parse_dt("2099-05-08T10:00:00+00:00"),
            recurrence_rule="FREQ=DAILY;INTERVAL=1;UNTIL=2099-05-09T10:00:00+00:00",
            notification_enabled=True,
            notification_channel="discord",
        ),
    )
    tasks = service.list_tasks(db_session)
    for task in tasks:
        task.notification_sent_at = sent_at
    db_session.add_all(tasks)
    db_session.commit()

    service.update_task(
        db_session,
        tasks[0].id,
        ScheduledTaskUpdate(title="Renamed series"),
        update_scope="series",
    )

    assert [
        task.notification_sent_at
        for task in service.list_tasks(db_session)
    ] == [sent_at.replace(tzinfo=None), sent_at.replace(tzinfo=None)]


def test_recurring_rule_rebuild_resets_changed_future_notification(
    db_session: Session,
    user_id: uuid.UUID,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setattr(
        service,
        "now_in_app_timezone",
        lambda: parse_dt("2026-05-09T12:00:00+00:00"),
    )
    sent_at = parse_dt("2026-05-08T09:00:00+00:00")
    service.create_task(
        db_session,
        ScheduledTaskCreate(
            user_id=user_id,
            title="Recurring notify rebuild",
            scheduled_start=parse_dt("2026-05-08T09:00:00+00:00"),
            recurrence_rule="FREQ=DAILY;INTERVAL=1;UNTIL=2026-05-10T09:00:00+00:00",
            notification_enabled=True,
            notification_channel="discord",
        ),
    )
    tasks = service.list_tasks(db_session)
    for task in tasks:
        task.notification_sent_at = sent_at
    db_session.add_all(tasks)
    db_session.commit()

    service.update_task(
        db_session,
        tasks[0].id,
        ScheduledTaskUpdate(
            recurrence_rule="FREQ=DAILY;INTERVAL=2;UNTIL=2026-05-12T09:00:00+00:00",
        ),
        update_scope="series",
    )

    refreshed = service.list_tasks(db_session)

    assert [task.scheduled_start for task in refreshed] == [
        parse_dt("2026-05-08T09:00:00+00:00").replace(tzinfo=None),
        parse_dt("2026-05-10T09:00:00+00:00").replace(tzinfo=None),
        parse_dt("2026-05-12T09:00:00+00:00").replace(tzinfo=None),
    ]
    assert refreshed[0].notification_sent_at == sent_at.replace(tzinfo=None)
    assert refreshed[1].notification_sent_at is None
    assert refreshed[2].notification_sent_at is None

    sent_count = send_due_notifications(
        db_session,
        now=parse_dt("2026-05-10T09:00:00+00:00"),
        webhook_url="https://discord.example/webhook",
        app_base_url=None,
        sender=lambda _url, _message: None,
    )

    assert sent_count == 1


def test_recurring_rule_rebuild_keeps_unchanged_notification_sent_at(
    db_session: Session,
    user_id: uuid.UUID,
) -> None:
    sent_at = parse_dt("2026-05-08T09:00:00+00:00")
    service.create_task(
        db_session,
        ScheduledTaskCreate(
            user_id=user_id,
            title="Recurring notify extend",
            scheduled_start=parse_dt("2026-05-08T09:00:00+00:00"),
            recurrence_rule="FREQ=DAILY;INTERVAL=1;UNTIL=2026-05-09T09:00:00+00:00",
            notification_enabled=True,
            notification_channel="discord",
        ),
    )
    tasks = service.list_tasks(db_session)
    for task in tasks:
        task.notification_sent_at = sent_at
    db_session.add_all(tasks)
    db_session.commit()

    service.update_task(
        db_session,
        tasks[0].id,
        ScheduledTaskUpdate(
            recurrence_rule="FREQ=DAILY;INTERVAL=1;UNTIL=2026-05-10T09:00:00+00:00",
        ),
        update_scope="series",
    )

    refreshed = service.list_tasks(db_session)

    assert refreshed[0].notification_sent_at == sent_at.replace(tzinfo=None)
    assert refreshed[1].notification_sent_at == sent_at.replace(tzinfo=None)
    assert refreshed[2].notification_sent_at is None

    sent_count = send_due_notifications(
        db_session,
        now=parse_dt("2026-05-10T09:00:00+00:00"),
        webhook_url="https://discord.example/webhook",
        app_base_url=None,
        sender=lambda _url, _message: None,
    )

    assert sent_count == 1


def test_recurring_rule_rebuild_keeps_completed_notification_sent_at(
    db_session: Session,
    user_id: uuid.UUID,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setattr(
        service,
        "now_in_app_timezone",
        lambda: parse_dt("2026-05-09T12:00:00+00:00"),
    )
    sent_at = parse_dt("2026-05-08T09:00:00+00:00")
    service.create_task(
        db_session,
        ScheduledTaskCreate(
            user_id=user_id,
            title="Completed recurring notify",
            scheduled_start=parse_dt("2026-05-08T09:00:00+00:00"),
            recurrence_rule="FREQ=DAILY;INTERVAL=1;UNTIL=2026-05-10T09:00:00+00:00",
            notification_enabled=True,
            notification_channel="discord",
        ),
    )
    tasks = service.list_tasks(db_session)
    for task in tasks:
        task.notification_sent_at = sent_at
    tasks[1].completed = True
    db_session.add_all(tasks)
    db_session.commit()

    service.update_task(
        db_session,
        tasks[0].id,
        ScheduledTaskUpdate(
            recurrence_rule="FREQ=DAILY;INTERVAL=2;UNTIL=2026-05-12T09:00:00+00:00",
        ),
        update_scope="series",
    )

    refreshed = service.list_tasks(db_session)

    assert refreshed[1].scheduled_start == parse_dt(
        "2026-05-10T09:00:00+00:00"
    ).replace(tzinfo=None)
    assert refreshed[1].completed is True
    assert refreshed[1].notification_sent_at == sent_at.replace(tzinfo=None)


def test_recurring_rule_rebuild_keeps_past_or_due_now_notification_sent_at(
    db_session: Session,
    user_id: uuid.UUID,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setattr(
        service,
        "now_in_app_timezone",
        lambda: parse_dt("2026-05-10T09:00:00+00:00"),
    )
    sent_at = parse_dt("2026-05-08T09:00:00+00:00")
    service.create_task(
        db_session,
        ScheduledTaskCreate(
            user_id=user_id,
            title="Past recurring notify",
            scheduled_start=parse_dt("2026-05-08T09:00:00+00:00"),
            recurrence_rule="FREQ=WEEKLY;INTERVAL=1;UNTIL=2026-05-22T09:00:00+00:00",
            notification_enabled=True,
            notification_channel="discord",
        ),
    )
    tasks = service.list_tasks(db_session)
    for task in tasks:
        task.notification_sent_at = sent_at
    db_session.add_all(tasks)
    db_session.commit()

    service.update_task(
        db_session,
        tasks[0].id,
        ScheduledTaskUpdate(
            recurrence_rule="FREQ=DAILY;INTERVAL=1;UNTIL=2026-05-10T09:00:00+00:00",
        ),
        update_scope="series",
    )

    refreshed = service.list_tasks(db_session)

    assert [task.scheduled_start for task in refreshed] == [
        parse_dt("2026-05-08T09:00:00+00:00").replace(tzinfo=None),
        parse_dt("2026-05-09T09:00:00+00:00").replace(tzinfo=None),
        parse_dt("2026-05-10T09:00:00+00:00").replace(tzinfo=None),
    ]
    assert [
        task.notification_sent_at for task in refreshed
    ] == [
        sent_at.replace(tzinfo=None),
        sent_at.replace(tzinfo=None),
        sent_at.replace(tzinfo=None),
    ]

    sent_count = send_due_notifications(
        db_session,
        now=parse_dt("2026-05-10T09:00:00+00:00"),
        webhook_url="https://discord.example/webhook",
        app_base_url=None,
        sender=lambda _url, _message: None,
    )

    assert sent_count == 0


def test_send_due_notifications_uses_owner_timezone_for_discord_message(
    db_session: Session, user_id: uuid.UUID
) -> None:
    user = db_session.get(User, user_id)
    assert user is not None
    user.timezone = "Asia/Taipei"
    db_session.add(user)
    db_session.commit()

    task = create_task(
        db_session,
        user_id,
        title="Taipei notify",
        scheduled_start=parse_dt("2026-05-27T06:00:00+00:00"),
        scheduled_end=parse_dt("2026-05-27T07:00:00+00:00"),
        notification_enabled=True,
        notification_channel="discord",
        timezone="UTC",
    )

    sent_messages: list[str] = []

    sent_count = send_due_notifications(
        db_session,
        now=parse_dt("2026-05-27T06:00:00+00:00"),
        webhook_url="https://discord.example/webhook",
        app_base_url=None,
        sender=lambda _url, message: sent_messages.append(message),
    )

    assert sent_count == 1
    assert task.notification_sent_at is not None
    assert sent_messages == [
        "Task due: Taipei notify\nWhen: 2026-05-27 14:00 - 2026-05-27 15:00"
    ]


def test_send_due_notifications_uses_owner_europe_timezone_for_discord_message(
    db_session: Session, user_id: uuid.UUID
) -> None:
    user = db_session.get(User, user_id)
    assert user is not None
    user.timezone = "Europe/Berlin"
    db_session.add(user)
    db_session.commit()

    create_task(
        db_session,
        user_id,
        title="Berlin notify",
        scheduled_start=parse_dt("2026-05-27T12:00:00+00:00"),
        scheduled_end=parse_dt("2026-05-27T13:00:00+00:00"),
        notification_enabled=True,
        notification_channel="discord",
        timezone="UTC",
    )

    sent_messages: list[str] = []

    sent_count = send_due_notifications(
        db_session,
        now=parse_dt("2026-05-27T12:00:00+00:00"),
        webhook_url="https://discord.example/webhook",
        app_base_url=None,
        sender=lambda _url, message: sent_messages.append(message),
    )

    assert sent_count == 1
    assert sent_messages == [
        "Task due: Berlin notify\nWhen: 2026-05-27 14:00 - 2026-05-27 15:00"
    ]


def test_send_due_notifications_uses_custom_message_template(
    db_session: Session, user_id: uuid.UUID
) -> None:
    user = db_session.get(User, user_id)
    assert user is not None
    user.timezone = "Asia/Taipei"
    db_session.add(user)
    db_session.commit()

    task = create_task(
        db_session,
        user_id,
        title="Notify me",
        scheduled_start=parse_dt("2026-05-08T10:00:00+00:00"),
        timezone="Asia/Taipei",
    )
    task.notes = "Bring agenda"
    task.notification_enabled = True
    task.notification_channel = "discord"
    db_session.add(task)
    db_session.commit()

    sent_messages: list[str] = []

    send_due_notifications(
        db_session,
        now=parse_dt("2026-05-08T10:00:00+00:00"),
        webhook_url="https://discord.example/webhook",
        app_base_url="https://calendar.example",
        message_template="Task {title}\nWhen {when}\nLink {app_url}\nNotes {notes}",
        sender=lambda _url, message: sent_messages.append(message),
    )

    assert sent_messages == [
        "Task Notify me\n"
        "When 2026-05-08 18:00 - 2026-05-08 18:05\n"
        "Link https://calendar.example\n"
        "Notes Bring agenda"
    ]


def test_send_due_notifications_uses_configured_timezone_for_naive_datetimes(
    db_session: Session,
    user_id: uuid.UUID,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setattr(settings, "app_timezone", "America/New_York")
    task = create_task(
        db_session,
        user_id,
        title="Naive notify",
        scheduled_start=parse_dt("2026-05-08T10:00:00"),
        notification_enabled=True,
        notification_channel="discord",
        timezone="America/New_York",
    )

    sent_messages: list[str] = []
    sent_count = send_due_notifications(
        db_session,
        now=parse_dt("2026-05-08T09:59:00"),
        webhook_url="https://discord.example/webhook",
        app_base_url=None,
        sender=lambda _url, message: sent_messages.append(message),
    )
    assert sent_count == 0

    sent_count = send_due_notifications(
        db_session,
        now=parse_dt("2026-05-08T10:00:00"),
        webhook_url="https://discord.example/webhook",
        app_base_url=None,
        sender=lambda _url, message: sent_messages.append(message),
    )

    assert sent_count == 1
    assert sent_messages == ["Task due: Naive notify\nWhen: 2026-05-08 10:00 - 2026-05-08 10:05"]
    assert service.get_task_or_404(db_session, task.id).notification_sent_at is not None


def test_send_due_notifications_falls_back_to_app_timezone_without_user_timezone(
    db_session: Session,
    user_id: uuid.UUID,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setattr(settings, "app_timezone", "Europe/Berlin")
    user = db_session.get(User, user_id)
    assert user is not None
    user.timezone = None
    db_session.add(user)
    db_session.commit()

    create_task(
        db_session,
        user_id,
        title="Fallback notify",
        scheduled_start=parse_dt("2026-05-27T14:00:00"),
        scheduled_end=parse_dt("2026-05-27T15:00:00"),
        notification_enabled=True,
        notification_channel="discord",
        timezone="UTC",
    )

    sent_messages: list[str] = []

    sent_count = send_due_notifications(
        db_session,
        now=parse_dt("2026-05-27T14:00:00"),
        webhook_url="https://discord.example/webhook",
        app_base_url=None,
        sender=lambda _url, message: sent_messages.append(message),
    )

    assert sent_count == 1
    assert sent_messages == [
        "Task due: Fallback notify\nWhen: 2026-05-27 14:00 - 2026-05-27 15:00"
    ]


def test_send_due_notifications_preserves_all_day_notification_format(
    db_session: Session, user_id: uuid.UUID, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(settings, "app_timezone", "Asia/Taipei")
    user = db_session.get(User, user_id)
    assert user is not None
    user.timezone = "Asia/Taipei"
    db_session.add(user)
    db_session.commit()

    create_task(
        db_session,
        user_id,
        title="All-day notify",
        scheduled_start=parse_dt("2026-05-27T00:00:00"),
        all_day=True,
        notification_enabled=True,
        notification_channel="discord",
        timezone="Asia/Taipei",
    )

    sent_messages: list[str] = []

    sent_count = send_due_notifications(
        db_session,
        now=parse_dt("2026-05-27T08:00:00"),
        webhook_url="https://discord.example/webhook",
        app_base_url=None,
        sender=lambda _url, message: sent_messages.append(message),
    )

    assert sent_count == 1
    assert sent_messages == ["Task due: All-day notify\nWhen: 2026-05-27 00:00"]


def test_timed_task_on_time_reminder_uses_start_time(
    db_session: Session,
    user_id: uuid.UUID,
) -> None:
    task = create_task(
        db_session,
        user_id,
        title="Timed on time",
        scheduled_start=parse_dt("2026-05-08T10:00:00+00:00"),
        scheduled_end=parse_dt("2026-05-08T11:00:00+00:00"),
        notification_enabled=True,
        notification_offset_minutes=0,
        notification_channel="discord",
    )

    assert get_notify_at(task) == parse_dt("2026-05-08T10:00:00+00:00")


@pytest.mark.parametrize(
    ("offset_minutes", "expected"),
    [
        (15, "2026-05-08T09:45:00+00:00"),
        (120, "2026-05-08T08:00:00+00:00"),
        (2_880, "2026-05-06T10:00:00+00:00"),
    ],
)
def test_timed_task_before_reminder_offsets_from_start_time(
    db_session: Session,
    user_id: uuid.UUID,
    offset_minutes: int,
    expected: str,
) -> None:
    task = create_task(
        db_session,
        user_id,
        title="Timed before",
        scheduled_start=parse_dt("2026-05-08T10:00:00+00:00"),
        scheduled_end=parse_dt("2026-05-08T11:00:00+00:00"),
        notification_enabled=True,
        notification_offset_minutes=offset_minutes,
        notification_channel="discord",
    )

    assert get_notify_at(task) == parse_dt(expected)


def test_all_day_on_time_reminder_uses_working_hours_start(
    db_session: Session,
    user_id: uuid.UUID,
) -> None:
    db_session.add(AppSettings(user_id=user_id, working_hours_start="09:00"))
    db_session.commit()
    task = create_task(
        db_session,
        user_id,
        title="All-day on time",
        scheduled_start=parse_dt("2026-05-08T00:00:00+00:00"),
        all_day=True,
        notification_enabled=True,
        notification_offset_minutes=0,
        notification_channel="discord",
    )

    sent_messages: list[str] = []
    sent_count = send_due_notifications(
        db_session,
        now=parse_dt("2026-05-08T09:00:00+00:00"),
        webhook_url="https://discord.example/webhook",
        app_base_url=None,
        sender=lambda _url, message: sent_messages.append(message),
    )

    assert get_notify_at(task, working_hours_start="09:00") == parse_dt(
        "2026-05-08T09:00:00+00:00",
    )
    assert sent_count == 1
    assert sent_messages == ["Task due: All-day on time\nWhen: 2026-05-08 00:00"]


def test_all_day_reminder_uses_user_timezone_for_working_hours(
    db_session: Session,
    user_id: uuid.UUID,
) -> None:
    user = db_session.get(User, user_id)
    assert user is not None
    user.timezone = "America/Los_Angeles"
    db_session.add(user)
    db_session.add(AppSettings(user_id=user_id, working_hours_start="09:00"))
    db_session.commit()

    task = create_task(
        db_session,
        user_id,
        title="All-day timezone reminder",
        scheduled_start=parse_dt("2026-05-08T07:00:00+00:00"),
        all_day=True,
        notification_enabled=True,
        notification_offset_minutes=0,
        notification_channel="discord",
    )

    assert get_notify_at(task, working_hours_start="09:00") == parse_dt(
        "2026-05-08T16:00:00+00:00",
    )


def test_updating_all_day_task_preserves_its_calendar_date(
    db_session: Session,
    user_id: uuid.UUID,
) -> None:
    user = db_session.get(User, user_id)
    assert user is not None
    user.timezone = "America/Los_Angeles"
    db_session.add(user)
    db_session.commit()

    task = create_task(
        db_session,
        user_id,
        title="All-day date",
        scheduled_start=parse_dt("2026-05-08T00:00:00"),
        all_day=True,
    )

    updated = service.update_task(
        db_session,
        task.id,
        ScheduledTaskUpdate(title="Renamed all-day date"),
    )

    assert updated.scheduled_start == parse_dt("2026-05-08T00:00:00")


def test_all_day_before_days_reminder_uses_working_hours_start(
    db_session: Session,
    user_id: uuid.UUID,
) -> None:
    db_session.add(AppSettings(user_id=user_id, working_hours_start="09:00"))
    db_session.commit()
    task = create_task(
        db_session,
        user_id,
        title="All-day before",
        scheduled_start=parse_dt("2026-05-08T00:00:00+00:00"),
        all_day=True,
        notification_enabled=True,
        notification_offset_minutes=2_880,
        notification_channel="discord",
    )

    assert get_notify_at(task, working_hours_start="09:00") == parse_dt(
        "2026-05-06T09:00:00+00:00",
    )


def test_all_day_before_minutes_or_hours_is_rejected(
    db_session: Session,
    user_id: uuid.UUID,
) -> None:
    with pytest.raises(HTTPException) as exc_info:
        create_task(
            db_session,
            user_id,
            title="Invalid all-day reminder",
            scheduled_start=parse_dt("2026-05-08T00:00:00+00:00"),
            all_day=True,
            notification_enabled=True,
            notification_offset_minutes=60,
            notification_channel="discord",
        )

    assert exc_info.value.status_code == 400
    assert exc_info.value.detail == "All-day reminders only support day offsets"


def test_recurring_timed_reminders_apply_per_occurrence(
    db_session: Session,
    user_id: uuid.UUID,
) -> None:
    first = create_task(
        db_session,
        user_id,
        title="Recurring timed notify",
        scheduled_start=parse_dt("2026-05-08T10:00:00+00:00"),
        scheduled_end=parse_dt("2026-05-08T11:00:00+00:00"),
        recurrence_rule="FREQ=DAILY;INTERVAL=1;UNTIL=2026-05-09T10:00:00+00:00",
        notification_enabled=True,
        notification_offset_minutes=60,
        notification_channel="discord",
    )
    occurrences = service.list_tasks(db_session, user_id=user_id)
    occurrences[0].notification_sent_at = parse_dt("2026-05-08T09:00:00+00:00")
    db_session.add(occurrences[0])
    db_session.commit()

    sent_titles: list[str] = []
    sent_count = send_due_notifications(
        db_session,
        now=parse_dt("2026-05-09T09:00:00+00:00"),
        webhook_url="https://discord.example/webhook",
        app_base_url=None,
        sender=lambda _url, message: sent_titles.append(message.splitlines()[0]),
    )

    assert first.recurrence_series_id is not None
    assert sent_count == 1
    assert sent_titles == ["Task due: Recurring timed notify"]


def test_recurring_all_day_reminders_use_occurrence_date_and_working_hours(
    db_session: Session,
    user_id: uuid.UUID,
) -> None:
    db_session.add(AppSettings(user_id=user_id, working_hours_start="09:00"))
    db_session.commit()
    create_task(
        db_session,
        user_id,
        title="Recurring all-day notify",
        scheduled_start=parse_dt("2026-05-08T00:00:00+00:00"),
        all_day=True,
        recurrence_rule="FREQ=DAILY;INTERVAL=1;UNTIL=2026-05-09T00:00:00+00:00",
        notification_enabled=True,
        notification_offset_minutes=1_440,
        notification_channel="discord",
    )
    occurrences = service.list_tasks(db_session, user_id=user_id)
    occurrences[0].notification_sent_at = parse_dt("2026-05-07T09:00:00+00:00")
    db_session.add(occurrences[0])
    db_session.commit()

    sent_count = send_due_notifications(
        db_session,
        now=parse_dt("2026-05-08T09:00:00+00:00"),
        webhook_url="https://discord.example/webhook",
        app_base_url=None,
        sender=lambda _url, _message: None,
    )

    assert sent_count == 1


def test_apply_message_template_preserves_unknown_placeholders() -> None:
    message = apply_message_template(
        "Task {title} {unknown}",
        {"title": "Notify me"},
    )

    assert message == "Task Notify me {unknown}"


def test_read_discord_error_detail_parses_json_message() -> None:
    http_error = error.HTTPError(
        url="https://discord.example/webhook",
        code=403,
        msg="Forbidden",
        hdrs=None,
        fp=io.BytesIO(b'{"message":"Unknown Webhook","code":10015}'),
    )

    assert read_discord_error_detail(http_error) == "Unknown Webhook (code 10015)"


def test_format_discord_webhook_error_includes_detail_for_403() -> None:
    assert format_discord_webhook_error(403, "Unknown Webhook (code 10015)") == (
        "Webhook rejected by Discord (403). "
        "Check whether the webhook URL is valid, still active, and allowed to post. "
        "Discord said: Unknown Webhook (code 10015)"
    )


def test_send_discord_notification_sets_explicit_headers(monkeypatch: pytest.MonkeyPatch) -> None:
    captured_headers: dict[str, str] = {}

    class DummyResponse:
        status = 204

        def __enter__(self) -> "DummyResponse":
            return self

        def __exit__(self, exc_type, exc, tb) -> None:
            return None

    def fake_urlopen(request_obj, timeout: int) -> DummyResponse:
        nonlocal captured_headers
        captured_headers = dict(request_obj.header_items())
        assert timeout == 10
        return DummyResponse()

    monkeypatch.setattr("app.tasks.notifications.request.urlopen", fake_urlopen)

    send_discord_notification("https://discord.example/webhook", "hello")

    lowered_headers = {key.lower(): value for key, value in captured_headers.items()}
    assert lowered_headers["content-type"] == "application/json"
    assert lowered_headers["accept"] == "application/json"
    assert lowered_headers["user-agent"] == DISCORD_WEBHOOK_USER_AGENT
def create_task(
    db_session: Session,
    user_id: uuid.UUID,
    *,
    title: str,
    scheduled_start: datetime | None = None,
    scheduled_end: datetime | None = None,
    all_day: bool | None = None,
    due_at: datetime | None = None,
    recurrence_rule: str | None = None,
    notification_enabled: bool | None = None,
    notification_offset_minutes: int | None = None,
    notification_channel: str | None = None,
    unscheduled_order: int | None = None,
    timezone: str | None = None,
):
    return service.create_task(
        db_session,
        ScheduledTaskCreate(
            user_id=user_id,
            title=title,
            scheduled_start=scheduled_start,
            scheduled_end=scheduled_end,
            all_day=all_day,
            due_at=due_at,
            recurrence_rule=recurrence_rule,
            notification_enabled=notification_enabled,
            notification_offset_minutes=notification_offset_minutes,
            notification_channel=notification_channel,
            unscheduled_order=unscheduled_order,
            timezone=timezone or "UTC",
        ),
    )


def parse_dt(value: str) -> datetime:
    return datetime.fromisoformat(value)
