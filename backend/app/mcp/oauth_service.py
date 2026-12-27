from __future__ import annotations

import base64
import hashlib
import hmac
import logging
import secrets
import time
import uuid
from dataclasses import dataclass
from datetime import UTC, datetime, timedelta
from urllib.parse import urlparse

from fastapi import Request
from sqlalchemy import select
from sqlalchemy.orm import Session

from app.core.config import settings
from app.models.mcp_oauth import (
    McpOAuthAuthorizationCode,
    McpOAuthClient,
    McpOAuthToken,
)
from app.models.user import User

logger = logging.getLogger(__name__)

OAUTH_CODE_PREFIX = "tca_"
OAUTH_ACCESS_TOKEN_PREFIX = "tco_"
OAUTH_REFRESH_TOKEN_PREFIX = "tcr_"
TOKEN_DISPLAY_PREFIX_LENGTH = 11
LAST_USED_UPDATE_INTERVAL = timedelta(seconds=60)
CSRF_TTL_SECONDS = 900

SUPPORTED_SCOPES: tuple[str, ...] = ("tasks:read", "tasks:write", "tasks:delete")
DEFAULT_SCOPES: tuple[str, ...] = ("tasks:read", "tasks:write")
LOCALHOST_HOSTS = frozenset({"localhost", "127.0.0.1"})


class OAuthError(Exception):
    def __init__(self, error: str, description: str, status_code: int = 400) -> None:
        super().__init__(description)
        self.error = error
        self.description = description
        self.status_code = status_code


@dataclass(frozen=True)
class ResolvedOAuthClient:
    client_id: str
    client_name: str
    client_secret: str | None
    client_secret_hash: str | None
    redirect_uris: list[str] | None
    is_dynamic: bool


@dataclass(frozen=True)
class IssuedTokenPair:
    access_token: str
    refresh_token: str
    expires_in: int
    scopes: list[str]


def hash_secret(value: str) -> str:
    return hashlib.sha256(value.encode("utf-8")).hexdigest()


def is_oauth_access_token(token: str) -> bool:
    return token.startswith(OAUTH_ACCESS_TOKEN_PREFIX)


def resolve_public_base_url(request: Request) -> str:
    if settings.app_base_url and settings.app_base_url.strip():
        return settings.app_base_url.strip().rstrip("/")

    forwarded_proto = request.headers.get("x-forwarded-proto", "").split(",")[0].strip()
    forwarded_host = request.headers.get("x-forwarded-host", "").split(",")[0].strip()
    if forwarded_proto and forwarded_host:
        return f"{forwarded_proto}://{forwarded_host}".rstrip("/")

    return str(request.base_url).rstrip("/")


def _ensure_utc(value: datetime) -> datetime:
    return value.replace(tzinfo=UTC) if value.tzinfo is None else value.astimezone(UTC)


def normalize_scopes(raw_scopes: list[str] | str | None, *, default_if_empty: bool = True) -> list[str]:
    if raw_scopes is None:
        return list(DEFAULT_SCOPES) if default_if_empty else []

    if isinstance(raw_scopes, str):
        parts = raw_scopes.split()
    else:
        parts = []
        for item in raw_scopes:
            parts.extend(str(item).split())

    seen: set[str] = set()
    normalized: list[str] = []
    for part in parts:
        cleaned = part.strip()
        if cleaned in SUPPORTED_SCOPES and cleaned not in seen:
            seen.add(cleaned)
            normalized.append(cleaned)

    if not normalized and default_if_empty:
        return list(DEFAULT_SCOPES)
    return normalized


def is_redirect_host_allowed(redirect_uri: str) -> bool:
    parsed = urlparse(redirect_uri)
    if not parsed.hostname:
        return False
    hostname = parsed.hostname.lower()
    allowed_hosts = settings.allowed_mcp_redirect_hosts

    if parsed.scheme == "http":
        return hostname in LOCALHOST_HOSTS and hostname in allowed_hosts
    if parsed.scheme != "https":
        return False
    return hostname in allowed_hosts


def validate_redirect_uri(client: ResolvedOAuthClient, redirect_uri: str) -> None:
    if not redirect_uri:
        raise OAuthError("invalid_request", "redirect_uri is required.")

    parsed = urlparse(redirect_uri)
    if parsed.fragment:
        raise OAuthError("invalid_request", "redirect_uri must not contain a fragment.")

    if client.is_dynamic:
        registered = client.redirect_uris or []
        if redirect_uri not in registered:
            logger.warning(
                "Rejected unregistered MCP OAuth redirect_uri host=%s client_id=%s",
                parsed.hostname or "<invalid>",
                client.client_id,
            )
            raise OAuthError("invalid_request", "redirect_uri does not match registered URIs.")
        return

    if not is_redirect_host_allowed(redirect_uri):
        logger.warning(
            "Rejected disallowed MCP OAuth redirect_uri host=%s client_id=%s",
            parsed.hostname or "<invalid>",
            client.client_id,
        )
        raise OAuthError("invalid_request", "redirect_uri host is not allowed.")


def get_oauth_client(db: Session, client_id: str) -> ResolvedOAuthClient | None:
    if not client_id:
        return None

    env_client_id = (settings.mcp_oauth_client_id or "").strip()
    env_client_secret = (settings.mcp_oauth_client_secret or "").strip()
    if env_client_id and env_client_secret and hmac.compare_digest(client_id, env_client_id):
        return ResolvedOAuthClient(
            client_id=env_client_id,
            client_name="TaskCalendar MCP Client",
            client_secret=env_client_secret,
            client_secret_hash=None,
            redirect_uris=None,
            is_dynamic=False,
        )

    if settings.mcp_oauth_enable_dcr:
        record = db.scalar(
            select(McpOAuthClient).where(McpOAuthClient.client_id == client_id)
        )
        if record is not None:
            return ResolvedOAuthClient(
                client_id=record.client_id,
                client_name=record.client_name,
                client_secret=None,
                client_secret_hash=record.client_secret_hash,
                redirect_uris=list(record.redirect_uris or []),
                is_dynamic=True,
            )

    return None


def verify_client_secret(client: ResolvedOAuthClient, provided_secret: str | None) -> bool:
    if client.client_secret is not None:
        if not provided_secret:
            return False
        return hmac.compare_digest(provided_secret, client.client_secret)

    if client.client_secret_hash is not None:
        if not provided_secret:
            return False
        return hmac.compare_digest(hash_secret(provided_secret), client.client_secret_hash)

    # Public client (no secret stored, e.g., DCR with token_endpoint_auth_method=none)
    return True


def register_dynamic_client(
    db: Session,
    *,
    client_name: str | None,
    redirect_uris: list[str],
    token_endpoint_auth_method: str | None = None,
) -> dict[str, object]:
    if not settings.mcp_oauth_enable_dcr:
        raise OAuthError("invalid_client_metadata", "Dynamic client registration is disabled.", 403)

    if not redirect_uris or not isinstance(redirect_uris, list):
        raise OAuthError("invalid_redirect_uri", "At least one redirect_uri is required.")

    cleaned_uris: list[str] = []
    for uri in redirect_uris:
        if not isinstance(uri, str) or not uri.strip():
            raise OAuthError("invalid_redirect_uri", "Each redirect_uri must be a non-empty string.")
        stripped = uri.strip()
        if urlparse(stripped).fragment or not is_redirect_host_allowed(stripped):
            logger.warning(
                "Rejected DCR redirect_uri host=%s",
                urlparse(stripped).hostname or "<invalid>",
            )
            raise OAuthError("invalid_redirect_uri", "redirect_uri host is not allowed.")
        cleaned_uris.append(stripped)

    auth_method = (token_endpoint_auth_method or "client_secret_post").strip()
    if auth_method not in {"none", "client_secret_post", "client_secret_basic"}:
        raise OAuthError("invalid_client_metadata", "Unsupported token_endpoint_auth_method.")

    client_id = f"tc_dyn_{secrets.token_urlsafe(18)}"
    raw_secret: str | None = None
    secret_hash: str | None = None
    if auth_method != "none":
        raw_secret = secrets.token_urlsafe(32)
        secret_hash = hash_secret(raw_secret)

    record = McpOAuthClient(
        client_id=client_id,
        client_secret_hash=secret_hash,
        client_name=(client_name or "MCP Client").strip()[:160] or "MCP Client",
        redirect_uris=cleaned_uris,
        is_dynamic=True,
    )
    db.add(record)
    db.commit()

    response: dict[str, object] = {
        "client_id": client_id,
        "client_id_issued_at": int(time.time()),
        "client_name": record.client_name,
        "redirect_uris": cleaned_uris,
        "grant_types": ["authorization_code", "refresh_token"],
        "response_types": ["code"],
        "token_endpoint_auth_method": auth_method,
    }
    if raw_secret is not None:
        response["client_secret"] = raw_secret
        response["client_secret_expires_at"] = 0
    return response


def create_csrf_token(*, client_id: str, redirect_uri: str, state: str) -> str:
    timestamp = str(int(time.time()))
    nonce = secrets.token_urlsafe(12)
    payload = f"{timestamp}:{nonce}:{client_id}:{redirect_uri}:{state}".encode("utf-8")
    key = f"mcp-oauth-csrf:{settings.jwt_secret_key}".encode("utf-8")
    sig = hmac.new(key, payload, hashlib.sha256).hexdigest()
    return f"{timestamp}.{nonce}.{sig}"


def verify_csrf_token(token: str, *, client_id: str, redirect_uri: str, state: str) -> bool:
    if not token or token.count(".") != 2:
        return False
    timestamp_str, nonce, provided_sig = token.split(".", 2)
    try:
        issued_at = int(timestamp_str)
    except ValueError:
        return False
    now = int(time.time())
    if issued_at > now + 30 or (now - issued_at) > CSRF_TTL_SECONDS:
        return False

    payload = f"{timestamp_str}:{nonce}:{client_id}:{redirect_uri}:{state}".encode("utf-8")
    key = f"mcp-oauth-csrf:{settings.jwt_secret_key}".encode("utf-8")
    expected_sig = hmac.new(key, payload, hashlib.sha256).hexdigest()
    return hmac.compare_digest(provided_sig, expected_sig)


def compute_pkce_s256(code_verifier: str) -> str:
    digest = hashlib.sha256(code_verifier.encode("ascii")).digest()
    return base64.urlsafe_b64encode(digest).rstrip(b"=").decode("ascii")


def issue_authorization_code(
    db: Session,
    *,
    user_id: uuid.UUID,
    client_id: str,
    redirect_uri: str,
    scopes: list[str],
    code_challenge: str | None,
    code_challenge_method: str | None,
    resource: str | None,
) -> str:
    if code_challenge and (code_challenge_method or "S256") != "S256":
        raise OAuthError("invalid_request", "Only S256 PKCE code_challenge_method is supported.")

    raw_code = f"{OAUTH_CODE_PREFIX}{secrets.token_urlsafe(32)}"
    now = datetime.now(UTC)
    record = McpOAuthAuthorizationCode(
        code_hash=hash_secret(raw_code),
        user_id=user_id,
        client_id=client_id,
        redirect_uri=redirect_uri,
        scopes=scopes,
        code_challenge=code_challenge or None,
        code_challenge_method="S256" if code_challenge else None,
        resource=resource or None,
        expires_at=now + timedelta(seconds=settings.mcp_oauth_auth_code_ttl_seconds),
        created_at=now,
    )
    db.add(record)
    db.commit()
    return raw_code


def _create_token_pair(
    db: Session,
    *,
    user_id: uuid.UUID,
    client_id: str,
    scopes: list[str],
    resource: str | None,
) -> IssuedTokenPair:
    now = datetime.now(UTC)
    access_token = f"{OAUTH_ACCESS_TOKEN_PREFIX}{secrets.token_urlsafe(32)}"
    refresh_token = f"{OAUTH_REFRESH_TOKEN_PREFIX}{secrets.token_urlsafe(32)}"
    access_ttl = settings.mcp_oauth_access_token_ttl_seconds
    refresh_ttl_days = settings.mcp_oauth_refresh_token_ttl_days

    record = McpOAuthToken(
        user_id=user_id,
        client_id=client_id,
        access_token_prefix=access_token[:TOKEN_DISPLAY_PREFIX_LENGTH],
        access_token_hash=hash_secret(access_token),
        refresh_token_hash=hash_secret(refresh_token),
        scopes=scopes,
        resource=resource,
        access_expires_at=now + timedelta(seconds=access_ttl),
        refresh_expires_at=now + timedelta(days=refresh_ttl_days),
        created_at=now,
    )
    db.add(record)
    db.commit()
    return IssuedTokenPair(
        access_token=access_token,
        refresh_token=refresh_token,
        expires_in=access_ttl,
        scopes=scopes,
    )


def exchange_authorization_code(
    db: Session,
    *,
    client: ResolvedOAuthClient,
    code: str,
    redirect_uri: str,
    code_verifier: str | None,
    resource: str | None,
) -> IssuedTokenPair:
    if not code:
        raise OAuthError("invalid_request", "code is required.")

    code_hash = hash_secret(code)
    record = db.scalar(
        select(McpOAuthAuthorizationCode).where(McpOAuthAuthorizationCode.code_hash == code_hash)
    )
    if record is None or not hmac.compare_digest(record.code_hash, code_hash):
        raise OAuthError("invalid_grant", "Authorization code is invalid.")

    if record.used_at is not None:
        raise OAuthError("invalid_grant", "Authorization code has already been used.")

    now = datetime.now(UTC)
    if _ensure_utc(record.expires_at) <= now:
        raise OAuthError("invalid_grant", "Authorization code has expired.")

    if not hmac.compare_digest(record.client_id, client.client_id):
        raise OAuthError("invalid_grant", "Authorization code was issued to another client.")

    if record.redirect_uri != redirect_uri:
        raise OAuthError("invalid_grant", "redirect_uri does not match authorization request.")

    if record.code_challenge:
        if not code_verifier:
            raise OAuthError("invalid_grant", "code_verifier is required.")
        try:
            computed = compute_pkce_s256(code_verifier)
        except UnicodeEncodeError as exc:
            raise OAuthError("invalid_grant", "Invalid code_verifier encoding.") from exc
        if not hmac.compare_digest(computed, record.code_challenge):
            raise OAuthError("invalid_grant", "PKCE verification failed.")
    elif client.client_secret is None and client.client_secret_hash is None:
        raise OAuthError("invalid_grant", "PKCE code_challenge is required for public clients.")

    record.used_at = now
    db.add(record)
    db.commit()

    return _create_token_pair(
        db,
        user_id=record.user_id,
        client_id=client.client_id,
        scopes=list(record.scopes or DEFAULT_SCOPES),
        resource=resource or record.resource,
    )


def rotate_refresh_token(
    db: Session,
    *,
    client: ResolvedOAuthClient,
    refresh_token: str,
) -> IssuedTokenPair:
    if not refresh_token:
        raise OAuthError("invalid_request", "refresh_token is required.")

    token_hash = hash_secret(refresh_token)
    record = db.scalar(
        select(McpOAuthToken).where(McpOAuthToken.refresh_token_hash == token_hash)
    )
    if record is None or not record.refresh_token_hash or not hmac.compare_digest(
        record.refresh_token_hash, token_hash
    ):
        raise OAuthError("invalid_grant", "Refresh token is invalid.")

    if record.revoked_at is not None:
        raise OAuthError("invalid_grant", "Refresh token has been revoked.")

    now = datetime.now(UTC)
    if record.refresh_expires_at is not None and _ensure_utc(record.refresh_expires_at) <= now:
        raise OAuthError("invalid_grant", "Refresh token has expired.")

    if not hmac.compare_digest(record.client_id, client.client_id):
        raise OAuthError("invalid_grant", "Refresh token was issued to another client.")

    record.revoked_at = now
    db.add(record)
    db.commit()

    return _create_token_pair(
        db,
        user_id=record.user_id,
        client_id=client.client_id,
        scopes=list(record.scopes or DEFAULT_SCOPES),
        resource=record.resource,
    )


def revoke_oauth_token(db: Session, *, token: str, client: ResolvedOAuthClient | None = None) -> None:
    if not token:
        return
    token_hash = hash_secret(token)
    record = db.scalar(
        select(McpOAuthToken).where(
            (McpOAuthToken.access_token_hash == token_hash)
            | (McpOAuthToken.refresh_token_hash == token_hash)
        )
    )
    if record is None:
        return
    if client is not None and not hmac.compare_digest(record.client_id, client.client_id):
        return
    if record.revoked_at is None:
        record.revoked_at = datetime.now(UTC)
        db.add(record)
        db.commit()


def authenticate_oauth_access_token(
    db: Session,
    raw_token: str,
) -> tuple[User, McpOAuthToken] | None:
    token_hash = hash_secret(raw_token)
    record = db.scalar(
        select(McpOAuthToken).where(McpOAuthToken.access_token_hash == token_hash)
    )
    if record is None or not hmac.compare_digest(record.access_token_hash, token_hash):
        return None
    if record.revoked_at is not None:
        return None

    now = datetime.now(UTC)
    if _ensure_utc(record.access_expires_at) <= now:
        return None

    user = db.get(User, record.user_id)
    if user is None:
        return None

    last_used = _ensure_utc(record.last_used_at) if record.last_used_at is not None else None
    if last_used is None or (now - last_used) >= LAST_USED_UPDATE_INTERVAL:
        record.last_used_at = now
        db.add(record)
        db.commit()

    return user, record
