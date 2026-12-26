from datetime import date
from typing import Annotated

from fastapi import APIRouter, Depends, Query
from sqlalchemy.orm import Session

from app.ai import service
from app.ai.schemas import DailyBriefResponse, UpcomingRemindersResponse
from app.auth.dependencies import require_scope
from app.core.database import get_db
from app.models.user import User

router = APIRouter(prefix="/api/ai", tags=["ai"])

DbSession = Annotated[Session, Depends(get_db)]
ReadUser = Annotated[User, Depends(require_scope("tasks:read"))]


@router.get("/daily-brief", response_model=DailyBriefResponse)
def get_daily_brief(
    db: DbSession,
    current_user: ReadUser,
    target_date: Annotated[date | None, Query(alias="date")] = None,
    include_unscheduled: bool = True,
    include_text: bool = True,
) -> DailyBriefResponse:
    return service.get_daily_brief(
        db,
        user=current_user,
        target_date=target_date,
        include_unscheduled=include_unscheduled,
        include_text=include_text,
    )


@router.get("/upcoming-reminders", response_model=UpcomingRemindersResponse)
def get_upcoming_reminders(
    db: DbSession,
    current_user: ReadUser,
    window_minutes: Annotated[int, Query(ge=1, le=10_080)] = 120,
    include_overdue: bool = True,
) -> UpcomingRemindersResponse:
    return service.get_upcoming_reminders(
        db,
        user=current_user,
        window_minutes=window_minutes,
        include_overdue=include_overdue,
    )
