import uuid
from dataclasses import dataclass
from typing import Annotated, Callable

from fastapi import Depends, HTTPException, status
from fastapi.security import OAuth2PasswordBearer
from sqlalchemy.orm import Session

from app.api_tokens.service import authenticate_api_token, is_api_token
from app.auth.security import decode_access_token
from app.core.database import get_db
from app.models.user import User

oauth2_scheme = OAuth2PasswordBearer(tokenUrl="/auth/login")


@dataclass(frozen=True)
class AuthContext:
    user: User
    is_api_token: bool = False
    scopes: frozenset[str] = frozenset()
    token_id: uuid.UUID | None = None


def get_auth_context(
    token: Annotated[str, Depends(oauth2_scheme)],
    db: Annotated[Session, Depends(get_db)],
) -> AuthContext:
    credentials_error = HTTPException(
        status_code=status.HTTP_401_UNAUTHORIZED,
        detail="Could not validate credentials",
        headers={"WWW-Authenticate": "Bearer"},
    )

    if is_api_token(token):
        authenticated = authenticate_api_token(db, token)
        if authenticated is None:
            raise credentials_error
        user, api_token = authenticated
        return AuthContext(
            user=user,
            is_api_token=True,
            scopes=frozenset(api_token.scopes or ()),
            token_id=api_token.id,
        )

    subject = decode_access_token(token)
    try:
        user_id = uuid.UUID(subject)
    except ValueError as exc:
        raise credentials_error from exc

    user = db.get(User, user_id)
    if user is None:
        raise credentials_error

    return AuthContext(user=user, is_api_token=False)


def get_current_user(
    auth_context: Annotated[AuthContext, Depends(get_auth_context)],
) -> User:
    return auth_context.user


def get_current_session_user(
    auth_context: Annotated[AuthContext, Depends(get_auth_context)],
) -> User:
    if auth_context.is_api_token:
        raise HTTPException(
            status_code=status.HTTP_403_FORBIDDEN,
            detail="API tokens are not allowed for this endpoint",
        )
    return auth_context.user


def require_scope(scope: str) -> Callable[[AuthContext], User]:
    def dependency(
        auth_context: Annotated[AuthContext, Depends(get_auth_context)],
    ) -> User:
        if auth_context.is_api_token and scope not in auth_context.scopes:
            raise HTTPException(
                status_code=status.HTTP_403_FORBIDDEN,
                detail=f"Missing required API token scope: {scope}",
            )
        return auth_context.user

    return dependency


def get_current_admin_user(
    current_user: Annotated[User, Depends(get_current_session_user)],
) -> User:
    if not current_user.is_admin:
        raise HTTPException(
            status_code=status.HTTP_403_FORBIDDEN,
            detail="Admin access required",
        )

    return current_user
