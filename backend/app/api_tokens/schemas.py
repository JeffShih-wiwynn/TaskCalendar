import uuid
from datetime import datetime
from typing import Literal

from pydantic import BaseModel, ConfigDict, Field, field_serializer, field_validator

from app.core.timezone import to_app_timezone

ApiTokenScope = Literal["tasks:read", "tasks:write", "tasks:delete"]
VALID_API_TOKEN_SCOPES: tuple[ApiTokenScope, ...] = (
    "tasks:read",
    "tasks:write",
    "tasks:delete",
)


class ApiTokenCreate(BaseModel):
    name: str = Field(min_length=1, max_length=120)
    scopes: list[ApiTokenScope] = Field(
        default_factory=lambda: ["tasks:read", "tasks:write"],
        min_length=1,
    )
    expires_in_days: int | None = Field(default=None, ge=1, le=3650)

    @field_validator("name")
    @classmethod
    def strip_name(cls, value: str) -> str:
        cleaned = value.strip()
        if not cleaned:
            raise ValueError("name must not be blank")
        return cleaned

    @field_validator("scopes")
    @classmethod
    def deduplicate_scopes(cls, value: list[ApiTokenScope]) -> list[ApiTokenScope]:
        seen: set[str] = set()
        result: list[ApiTokenScope] = []
        for scope in value:
            if scope not in seen:
                seen.add(scope)
                result.append(scope)
        if not result:
            raise ValueError("At least one scope is required")
        return result


class ApiTokenRead(BaseModel):
    id: uuid.UUID
    name: str
    token_prefix: str
    scopes: list[str]
    expires_at: datetime | None
    last_used_at: datetime | None
    revoked_at: datetime | None
    created_at: datetime

    model_config = ConfigDict(from_attributes=True)

    @field_serializer("expires_at", "last_used_at", "revoked_at", "created_at")
    def serialize_app_datetime(self, value: datetime | None) -> str | None:
        if value is None:
            return None
        return to_app_timezone(value).isoformat()


class ApiTokenCreated(ApiTokenRead):
    token: str
