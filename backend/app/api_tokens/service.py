from __future__ import annotations

import hashlib
import hmac
import secrets
import uuid
from datetime import UTC, datetime, timedelta

from fastapi import HTTPException, status
from sqlalchemy import select
from sqlalchemy.orm import Session

from app.api_tokens.schemas import ApiTokenCreate, ApiTokenCreated
from app.models.api_token import ApiToken
from app.models.user import User

API_TOKEN_PREFIX = "tc_"
TOKEN_DISPLAY_PREFIX_LENGTH = 11
LAST_USED_UPDATE_INTERVAL = timedelta(seconds=60)


def generate_raw_token() -> str:
    return f"{API_TOKEN_PREFIX}{secrets.token_urlsafe(32)}"


def hash_api_token(raw_token: str) -> str:
    return hashlib.sha256(raw_token.encode("utf-8")).hexdigest()


def is_api_token(token: str) -> bool:
    return token.startswith(API_TOKEN_PREFIX)


def create_api_token(
    db: Session,
    *,
    user_id: uuid.UUID,
    data: ApiTokenCreate,
) -> ApiTokenCreated:
    raw_token = generate_raw_token()
    now = datetime.now(UTC)
    expires_at = (
        now + timedelta(days=data.expires_in_days)
        if data.expires_in_days is not None
        else None
    )

    api_token = ApiToken(
        user_id=user_id,
        name=data.name,
        token_prefix=raw_token[:TOKEN_DISPLAY_PREFIX_LENGTH],
        token_hash=hash_api_token(raw_token),
        scopes=list(data.scopes),
        expires_at=expires_at,
        created_at=now,
    )
    db.add(api_token)
    db.commit()
    db.refresh(api_token)

    return ApiTokenCreated(
        id=api_token.id,
        name=api_token.name,
        token_prefix=api_token.token_prefix,
        scopes=list(api_token.scopes),
        expires_at=api_token.expires_at,
        last_used_at=api_token.last_used_at,
        revoked_at=api_token.revoked_at,
        created_at=api_token.created_at,
        token=raw_token,
    )


def list_api_tokens(db: Session, *, user_id: uuid.UUID) -> list[ApiToken]:
    return list(
        db.scalars(
            select(ApiToken)
            .where(ApiToken.user_id == user_id)
            .order_by(ApiToken.created_at.desc(), ApiToken.id.desc())
        ).all()
    )


def revoke_api_token(db: Session, *, user_id: uuid.UUID, token_id: uuid.UUID) -> None:
    api_token = db.scalar(
        select(ApiToken).where(
            ApiToken.id == token_id,
            ApiToken.user_id == user_id,
        )
    )
    if api_token is None:
        raise HTTPException(
            status_code=status.HTTP_404_NOT_FOUND,
            detail="API token not found",
        )

    if api_token.revoked_at is None:
        api_token.revoked_at = datetime.now(UTC)
        db.add(api_token)
        db.commit()


def authenticate_api_token(db: Session, raw_token: str) -> tuple[User, ApiToken] | None:
    token_hash = hash_api_token(raw_token)
    api_token = db.scalar(select(ApiToken).where(ApiToken.token_hash == token_hash))
    if api_token is None or not hmac.compare_digest(api_token.token_hash, token_hash):
        return None

    if api_token.revoked_at is not None:
        return None

    now = datetime.now(UTC)
    if api_token.expires_at is not None:
        expires_at = (
            api_token.expires_at.replace(tzinfo=UTC)
            if api_token.expires_at.tzinfo is None
            else api_token.expires_at
        )
        if expires_at <= now:
            return None

    user = db.get(User, api_token.user_id)
    if user is None:
        return None

    last_used_at = api_token.last_used_at
    if last_used_at is not None and last_used_at.tzinfo is None:
        last_used_at = last_used_at.replace(tzinfo=UTC)
    if last_used_at is None or (now - last_used_at) >= LAST_USED_UPDATE_INTERVAL:
        api_token.last_used_at = now
        db.add(api_token)
        db.commit()

    return user, api_token
