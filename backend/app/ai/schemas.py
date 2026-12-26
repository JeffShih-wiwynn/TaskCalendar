from datetime import date, datetime
from typing import Literal

from pydantic import BaseModel, field_serializer

from app.core.timezone import to_app_timezone
from app.tasks.schemas import ScheduledTaskRead

ReminderReason = Literal[
    "upcoming_notification",
    "upcoming_start",
    "upcoming_due",
    "overdue",
]


class DailyBriefCounts(BaseModel):
    today: int
    overdue: int
    unscheduled: int


class DailyBriefResponse(BaseModel):
    date: date
    timezone: str
    generated_at: datetime
    counts: DailyBriefCounts
    today: list[ScheduledTaskRead]
    overdue: list[ScheduledTaskRead]
    unscheduled: list[ScheduledTaskRead]
    text: str | None = None

    @field_serializer("generated_at")
    def serialize_generated_at(self, value: datetime) -> str:
        return to_app_timezone(value).isoformat()


class UpcomingReminderItem(BaseModel):
    task: ScheduledTaskRead
    notify_at: datetime | None = None
    reason: ReminderReason

    @field_serializer("notify_at")
    def serialize_notify_at(self, value: datetime | None) -> str | None:
        if value is None:
            return None
        return to_app_timezone(value).isoformat()


class UpcomingRemindersResponse(BaseModel):
    timezone: str
    window_minutes: int
    generated_at: datetime
    items: list[UpcomingReminderItem]

    @field_serializer("generated_at")
    def serialize_generated_at(self, value: datetime) -> str:
        return to_app_timezone(value).isoformat()
