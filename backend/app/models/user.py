from __future__ import annotations

import uuid
from datetime import UTC, datetime
from typing import TYPE_CHECKING

from sqlalchemy import Boolean, DateTime, String
from sqlalchemy.orm import Mapped, mapped_column, relationship

from app.core.database import Base

if TYPE_CHECKING:
    from app.models.api_token import ApiToken
    from app.models.app_settings import AppSettings
    from app.models.google_calendar import (
        GoogleCalendarConnection,
        GoogleCategoryCalendar,
        GoogleEventMirror,
        GoogleOAuthState,
        GoogleSyncOutbox,
    )
    from app.models.scheduled_task import ScheduledTask
    from app.models.task_list import TaskList


class User(Base):
    __tablename__ = "users"

    id: Mapped[uuid.UUID] = mapped_column(primary_key=True, default=uuid.uuid4)
    username: Mapped[str] = mapped_column(String(255), unique=True, index=True)
    password_hash: Mapped[str] = mapped_column(String(255), default="")
    is_admin: Mapped[bool] = mapped_column(Boolean, default=False)
    timezone: Mapped[str | None] = mapped_column(String(100), nullable=True)
    secondary_timezone: Mapped[str | None] = mapped_column(
        String(100),
        nullable=True,
    )
    created_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True),
        default=lambda: datetime.now(UTC),
    )
    updated_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True),
        default=lambda: datetime.now(UTC),
        onupdate=lambda: datetime.now(UTC),
    )

    task_lists: Mapped[list["TaskList"]] = relationship(back_populates="user")
    api_tokens: Mapped[list["ApiToken"]] = relationship(back_populates="user")
    scheduled_tasks: Mapped[list["ScheduledTask"]] = relationship(back_populates="user")
    app_settings: Mapped["AppSettings | None"] = relationship(back_populates="user")
    google_calendar_connection: Mapped["GoogleCalendarConnection | None"] = relationship(
        back_populates="user",
    )
    google_oauth_states: Mapped[list["GoogleOAuthState"]] = relationship(back_populates="user")
    google_event_mirrors: Mapped[list["GoogleEventMirror"]] = relationship(back_populates="user")
    google_category_calendars: Mapped[list["GoogleCategoryCalendar"]] = relationship(
        back_populates="user",
    )
    google_sync_outbox: Mapped[list["GoogleSyncOutbox"]] = relationship(back_populates="user")
