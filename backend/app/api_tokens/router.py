import uuid
from typing import Annotated

from fastapi import APIRouter, Depends, Response, status
from sqlalchemy.orm import Session

from app.api_tokens import service
from app.api_tokens.schemas import ApiTokenCreate, ApiTokenCreated, ApiTokenRead
from app.auth.dependencies import get_current_session_user
from app.core.database import get_db
from app.models.user import User

router = APIRouter(prefix="/api/api-tokens", tags=["api-tokens"])

DbSession = Annotated[Session, Depends(get_db)]
SessionUser = Annotated[User, Depends(get_current_session_user)]


@router.get("", response_model=list[ApiTokenRead])
def list_api_tokens(db: DbSession, current_user: SessionUser) -> list[ApiTokenRead]:
    return service.list_api_tokens(db, user_id=current_user.id)


@router.post("", response_model=ApiTokenCreated, status_code=status.HTTP_201_CREATED)
def create_api_token(
    data: ApiTokenCreate,
    db: DbSession,
    current_user: SessionUser,
) -> ApiTokenCreated:
    return service.create_api_token(db, user_id=current_user.id, data=data)


@router.delete("/{token_id}", status_code=status.HTTP_204_NO_CONTENT)
def revoke_api_token(
    token_id: uuid.UUID,
    db: DbSession,
    current_user: SessionUser,
) -> Response:
    service.revoke_api_token(db, user_id=current_user.id, token_id=token_id)
    return Response(status_code=status.HTTP_204_NO_CONTENT)
