from __future__ import annotations

import uuid
from datetime import UTC, date, datetime, timedelta
from zoneinfo import ZoneInfo, ZoneInfoNotFoundError

from sqlalchemy import or_, select
from sqlalchemy.orm import Session

from app.ai.schemas import (
    DailyBriefCounts,
    DailyBriefResponse,
    ReminderReason,
    UpcomingReminderItem,
    UpcomingRemindersResponse,
)
from app.app_settings.service import get_app_settings
from app.core.config import settings
from app.core.timezone import ensure_aware_datetime
from app.models.scheduled_task import ScheduledTask
from app.models.user import User
from app.tasks.daily_todo_digest import (
    build_daily_todo_digest,
    classify_overdue_task,
    select_daily_todo_tasks,
)
from app.tasks.notifications import get_notify_at
from app.tasks.schemas import ScheduledTaskRead


def resolve_user_timezone_name(user: User) -> str:
    if user.timezone and user.timezone.strip():
        candidate = user.timezone.strip()
        try:
            ZoneInfo(candidate)
            return candidate
        except ZoneInfoNotFoundError:
            pass
    return settings.app_timezone


def get_daily_brief(
    db: Session,
    *,
    user: User,
    target_date: date | None = None,
    include_unscheduled: bool = True,
    include_text: bool = True,
    now: datetime | None = None,
) -> DailyBriefResponse:
    timezone_name = resolve_user_timezone_name(user)
    user_tz = ZoneInfo(timezone_name)
    snapshot_now = ensure_aware_datetime(now or datetime.now(UTC)).astimezone(UTC)
    resolved_date = target_date or snapshot_now.astimezone(user_tz).date()

    selection = select_daily_todo_tasks(
        db,
        user_id=user.id,
        local_date=resolved_date,
        timezone=timezone_name,
        snapshot_time=snapshot_now,
    )

    today_ids = [item.task_id for item in selection.today]
    overdue_ids = [item.task_id for item in selection.overdue]
    all_ids = list(dict.fromkeys([*today_ids, *overdue_ids]))

    tasks_by_id: dict[uuid.UUID, ScheduledTask] = {}
    if all_ids:
        loaded_tasks = list(
            db.scalars(
                select(ScheduledTask).where(
                    ScheduledTask.user_id == user.id,
                    ScheduledTask.id.in_(all_ids),
                )
            ).all()
        )
        tasks_by_id = {task.id: task for task in loaded_tasks}

    today_tasks = [
        ScheduledTaskRead.model_validate(tasks_by_id[task_id])
        for task_id in today_ids
        if task_id in tasks_by_id
    ]
    overdue_tasks = [
        ScheduledTaskRead.model_validate(tasks_by_id[task_id])
        for task_id in overdue_ids
        if task_id in tasks_by_id
    ]

    unscheduled_tasks: list[ScheduledTaskRead] = []
    if include_unscheduled:
        raw_unscheduled = list(
            db.scalars(
                select(ScheduledTask)
                .where(
                    ScheduledTask.user_id == user.id,
                    ScheduledTask.completed.is_(False),
                    ScheduledTask.scheduled_start.is_(None),
                    ScheduledTask.due_at.is_(None),
                )
                .order_by(
                    ScheduledTask.unscheduled_order.asc().nulls_last(),
                    ScheduledTask.created_at.asc(),
                    ScheduledTask.id.asc(),
                )
            ).all()
        )
        unscheduled_tasks = [ScheduledTaskRead.model_validate(task) for task in raw_unscheduled]

    digest_text: str | None = None
    if include_text:
        digest = build_daily_todo_digest(
            selection,
            local_date=resolved_date,
            timezone=timezone_name,
            app_url=settings.app_base_url,
            max_length=10_000,
        )
        digest_text = digest.message if digest.has_content else "No scheduled or overdue tasks."

    return DailyBriefResponse(
        date=resolved_date,
        timezone=timezone_name,
        generated_at=snapshot_now,
        counts=DailyBriefCounts(
            today=len(today_tasks),
            overdue=len(overdue_tasks),
            unscheduled=len(unscheduled_tasks),
        ),
        today=today_tasks,
        overdue=overdue_tasks,
        unscheduled=unscheduled_tasks,
        text=digest_text,
    )


def get_upcoming_reminders(
    db: Session,
    *,
    user: User,
    window_minutes: int = 120,
    include_overdue: bool = True,
    now: datetime | None = None,
) -> UpcomingRemindersResponse:
    timezone_name = resolve_user_timezone_name(user)
    user_tz = ZoneInfo(timezone_name)
    snapshot_now = ensure_aware_datetime(now or datetime.now(UTC)).astimezone(UTC)
    window_end = snapshot_now + timedelta(minutes=window_minutes)
    local_date = snapshot_now.astimezone(user_tz).date()

    app_settings = get_app_settings(db, user.id)
    tasks = list(
        db.scalars(
            select(ScheduledTask)
            .where(
                ScheduledTask.user_id == user.id,
                ScheduledTask.completed.is_(False),
                or_(
                    ScheduledTask.scheduled_start.is_not(None),
                    ScheduledTask.due_at.is_not(None),
                ),
            )
            .order_by(ScheduledTask.scheduled_start.asc().nulls_last(), ScheduledTask.id.asc())
        ).all()
    )

    items_with_sort: list[tuple[datetime, UpcomingReminderItem]] = []

    for task in tasks:
        reason: ReminderReason | None = None
        notify_at: datetime | None = None
        sort_at: datetime | None = None

        if task.scheduled_start is not None:
            if task.notification_enabled:
                candidate_notify_at = get_notify_at(
                    task,
                    working_hours_start=app_settings.working_hours_start,
                )
                if candidate_notify_at is not None:
                    notify_at = candidate_notify_at.astimezone(UTC)
                    if snapshot_now <= notify_at <= window_end:
                        reason = "upcoming_notification"
                        sort_at = notify_at

            if reason is None and not task.all_day:
                start_utc = ensure_aware_datetime(task.scheduled_start).astimezone(UTC)
                if snapshot_now <= start_utc <= window_end:
                    reason = "upcoming_start"
                    sort_at = start_utc

        if reason is None and task.due_at is not None:
            due_utc = ensure_aware_datetime(task.due_at).astimezone(UTC)
            if snapshot_now <= due_utc <= window_end:
                reason = "upcoming_due"
                sort_at = due_utc

        if reason is None and include_overdue:
            overdue_item = classify_overdue_task(
                task,
                local_date=local_date,
                timezone=user_tz,
                snapshot_time=snapshot_now,
            )
            if overdue_item is not None:
                reason = "overdue"
                sort_at = overdue_item.sort_at

        if reason is not None and sort_at is not None:
            items_with_sort.append(
                (
                    sort_at,
                    UpcomingReminderItem(
                        task=ScheduledTaskRead.model_validate(task),
                        notify_at=notify_at,
                        reason=reason,
                    ),
                )
            )

    items_with_sort.sort(key=lambda entry: (entry[0], entry[1].task.title.casefold()))

    return UpcomingRemindersResponse(
        timezone=timezone_name,
        window_minutes=window_minutes,
        generated_at=snapshot_now,
        items=[item for _, item in items_with_sort],
    )
