from __future__ import annotations

import base64
import html
from typing import Annotated
from urllib.parse import parse_qs, unquote, urlencode

from fastapi import APIRouter, Depends, Request
from fastapi.responses import HTMLResponse, JSONResponse, RedirectResponse, Response
from sqlalchemy import select
from sqlalchemy.orm import Session

from app.auth.security import verify_password
from app.core.config import settings
from app.core.database import get_db
from app.mcp import oauth_service
from app.mcp.oauth_service import OAuthError
from app.models.user import User

router = APIRouter(tags=["mcp-oauth"])

DbSession = Annotated[Session, Depends(get_db)]


def _oauth_error_response(exc: OAuthError) -> JSONResponse:
    return JSONResponse(
        status_code=exc.status_code,
        content={"error": exc.error, "error_description": exc.description},
        headers={"Cache-Control": "no-store", "Pragma": "no-cache"},
    )


def _protected_resource_metadata(request: Request) -> dict[str, object]:
    base_url = oauth_service.resolve_public_base_url(request)
    return {
        "resource": f"{base_url}/mcp",
        "authorization_servers": [base_url],
        "scopes_supported": list(oauth_service.SUPPORTED_SCOPES),
        "bearer_methods_supported": ["header"],
    }


@router.get("/.well-known/oauth-protected-resource")
def oauth_protected_resource_root(request: Request) -> dict[str, object]:
    return _protected_resource_metadata(request)


@router.get("/.well-known/oauth-protected-resource/mcp")
def oauth_protected_resource_mcp(request: Request) -> dict[str, object]:
    return _protected_resource_metadata(request)


@router.get("/.well-known/oauth-authorization-server")
def oauth_authorization_server_metadata(request: Request) -> dict[str, object]:
    base_url = oauth_service.resolve_public_base_url(request)
    auth_methods = ["client_secret_post", "client_secret_basic"]
    if settings.mcp_oauth_enable_dcr:
        auth_methods.append("none")
    metadata: dict[str, object] = {
        "issuer": base_url,
        "authorization_endpoint": f"{base_url}/oauth/authorize",
        "token_endpoint": f"{base_url}/oauth/token",
        "revocation_endpoint": f"{base_url}/oauth/revoke",
        "response_types_supported": ["code"],
        "grant_types_supported": ["authorization_code", "refresh_token"],
        "code_challenge_methods_supported": ["S256"],
        "token_endpoint_auth_methods_supported": auth_methods,
        "scopes_supported": list(oauth_service.SUPPORTED_SCOPES),
    }
    if settings.mcp_oauth_enable_dcr:
        metadata["registration_endpoint"] = f"{base_url}/oauth/register"
    return metadata


@router.post("/oauth/register")
async def oauth_register_client(request: Request, db: DbSession) -> JSONResponse:
    if not settings.mcp_oauth_enable_dcr:
        return JSONResponse(
            status_code=403,
            content={
                "error": "invalid_client_metadata",
                "error_description": "Dynamic client registration is disabled.",
            },
        )
    try:
        payload = await request.json()
    except ValueError:
        return _oauth_error_response(OAuthError("invalid_client_metadata", "Invalid JSON body."))

    if not isinstance(payload, dict):
        return _oauth_error_response(OAuthError("invalid_client_metadata", "Expected JSON object."))

    try:
        created = oauth_service.register_dynamic_client(
            db,
            client_name=payload.get("client_name"),
            redirect_uris=payload.get("redirect_uris") or [],
            token_endpoint_auth_method=payload.get("token_endpoint_auth_method"),
        )
    except OAuthError as exc:
        return _oauth_error_response(exc)

    return JSONResponse(status_code=201, content=created)


def _render_authorize_page(
    *,
    client_name: str,
    client_id: str,
    redirect_uri: str,
    state: str,
    code_challenge: str,
    code_challenge_method: str,
    resource: str,
    csrf_token: str,
    requested_scopes: list[str],
    error_message: str | None = None,
    username: str = "",
) -> HTMLResponse:
    read_checked = "checked" if "tasks:read" in requested_scopes else ""
    write_checked = "checked" if "tasks:write" in requested_scopes else ""
    # Default tasks:delete to unchecked for safety unless user explicitly checks it.
    error_html = (
        f'<div class="error" role="alert">{html.escape(error_message)}</div>'
        if error_message
        else ""
    )

    body = f"""<!doctype html>
<html lang="zh-Hant">
<head>
  <meta charset="utf-8">
  <meta name="viewport" content="width=device-width, initial-scale=1">
  <title>授權 TaskCalendar MCP</title>
  <style>
    :root {{ color-scheme: light; }}
    * {{ box-sizing: border-box; }}
    body {{
      margin: 0;
      min-height: 100vh;
      display: grid;
      place-items: center;
      padding: 24px 16px;
      background: #f6fbf8;
      color: #16302a;
      font-family: system-ui, -apple-system, "Segoe UI", sans-serif;
    }}
    .card {{
      width: 100%;
      max-width: 420px;
      background: #ffffff;
      border: 1px solid #d7e5df;
      border-radius: 16px;
      padding: 28px 24px;
      box-shadow: 0 10px 30px rgba(23, 107, 88, 0.08);
    }}
    h1 {{ margin: 0 0 8px; font-size: 20px; color: #176b58; }}
    p.sub {{ margin: 0 0 20px; font-size: 14px; line-height: 1.5; color: #47625b; }}
    .error {{
      margin-bottom: 16px;
      padding: 10px 12px;
      border-radius: 10px;
      background: #fef2f2;
      border: 1px solid #fecaca;
      color: #991b1b;
      font-size: 13px;
    }}
    label.field {{ display: block; margin-bottom: 14px; font-size: 13px; font-weight: 600; }}
    input[type="text"], input[type="password"] {{
      display: block;
      width: 100%;
      margin-top: 6px;
      padding: 10px 12px;
      border: 1px solid #c3d6ce;
      border-radius: 10px;
      font-size: 15px;
    }}
    fieldset {{
      margin: 18px 0 20px;
      padding: 12px 14px;
      border: 1px solid #d7e5df;
      border-radius: 10px;
    }}
    legend {{ padding: 0 6px; font-size: 12px; font-weight: 600; color: #47625b; }}
    label.scope {{
      display: flex;
      align-items: flex-start;
      gap: 8px;
      margin: 8px 0;
      font-size: 13px;
      line-height: 1.4;
    }}
    .actions {{ display: flex; gap: 10px; }}
    button {{
      flex: 1;
      padding: 11px 14px;
      border-radius: 10px;
      border: 1px solid #c3d6ce;
      font-size: 14px;
      font-weight: 600;
      cursor: pointer;
      background: #ffffff;
      color: #16302a;
    }}
    button.primary {{
      background: #176b58;
      border-color: #176b58;
      color: #ffffff;
    }}
    button.primary:hover {{ background: #125646; }}
  </style>
</head>
<body>
  <main class="card">
    <h1>授權 TaskCalendar</h1>
    <p class="sub">應用程式「<strong>{html.escape(client_name)}</strong>」要求透過 MCP 存取你的任務與行事曆。</p>
    {error_html}
    <form method="post" action="/oauth/authorize">
      <input type="hidden" name="client_id" value="{html.escape(client_id)}">
      <input type="hidden" name="redirect_uri" value="{html.escape(redirect_uri)}">
      <input type="hidden" name="state" value="{html.escape(state)}">
      <input type="hidden" name="code_challenge" value="{html.escape(code_challenge)}">
      <input type="hidden" name="code_challenge_method" value="{html.escape(code_challenge_method)}">
      <input type="hidden" name="resource" value="{html.escape(resource)}">
      <input type="hidden" name="csrf_token" value="{html.escape(csrf_token)}">

      <label class="field">
        帳號
        <input type="text" name="username" value="{html.escape(username)}" autocomplete="username" required>
      </label>
      <label class="field">
        密碼
        <input type="password" name="password" autocomplete="current-password" required>
      </label>

      <fieldset>
        <legend>授權權限</legend>
        <label class="scope">
          <input type="checkbox" name="scopes" value="tasks:read" {read_checked}>
          <span><strong>tasks:read</strong> — 讀取每日簡報、提醒、任務與分類</span>
        </label>
        <label class="scope">
          <input type="checkbox" name="scopes" value="tasks:write" {write_checked}>
          <span><strong>tasks:write</strong> — 新增、修改、完成／取消完成任務</span>
        </label>
        <label class="scope">
          <input type="checkbox" name="scopes" value="tasks:delete">
          <span><strong>tasks:delete</strong> — 刪除任務（預設關閉）</span>
        </label>
      </fieldset>

      <div class="actions">
        <button type="submit" name="decision" value="deny" formnovalidate>拒絕</button>
        <button type="submit" name="decision" value="approve" class="primary">登入並授權</button>
      </div>
    </form>
  </main>
</body>
</html>"""
    return HTMLResponse(
        content=body,
        headers={
            "Cache-Control": "no-store",
            "X-Frame-Options": "DENY",
            "Referrer-Policy": "no-referrer",
        },
    )


def _redirect_with_params(redirect_uri: str, params: dict[str, str]) -> RedirectResponse:
    separator = "&" if "?" in redirect_uri else "?"
    return RedirectResponse(
        url=f"{redirect_uri}{separator}{urlencode(params)}",
        status_code=302,
    )


async def _parse_form_body(request: Request) -> dict[str, list[str]]:
    raw = (await request.body()).decode("utf-8", errors="replace")
    return parse_qs(raw, keep_blank_values=True)


def _first(form: dict[str, list[str]], key: str) -> str:
    values = form.get(key)
    return values[0] if values else ""


def _extract_client_credentials(
    request: Request,
    form: dict[str, list[str]],
) -> tuple[str, str | None]:
    auth_header = request.headers.get("authorization", "")
    if auth_header.lower().startswith("basic "):
        encoded = auth_header[6:].strip()
        try:
            decoded = base64.b64decode(encoded).decode("utf-8")
        except (ValueError, UnicodeDecodeError) as exc:
            raise OAuthError("invalid_client", "Invalid Basic authorization header.", 401) from exc
        if ":" in decoded:
            raw_id, raw_secret = decoded.split(":", 1)
            return unquote(raw_id), unquote(raw_secret)

    client_id = _first(form, "client_id").strip()
    client_secret = _first(form, "client_secret") or None
    return client_id, client_secret


@router.get("/oauth/authorize")
def oauth_authorize_get(
    db: DbSession,
    response_type: str = "",
    client_id: str = "",
    redirect_uri: str = "",
    scope: str = "",
    state: str = "",
    code_challenge: str = "",
    code_challenge_method: str = "",
    resource: str = "",
) -> Response:
    if response_type != "code":
        return _oauth_error_response(OAuthError("unsupported_response_type", "Only response_type=code is supported."))

    client = oauth_service.get_oauth_client(db, client_id)
    if client is None:
        return _oauth_error_response(OAuthError("invalid_client", "Unknown OAuth client_id."))

    try:
        oauth_service.validate_redirect_uri(client, redirect_uri)
    except OAuthError as exc:
        return _oauth_error_response(exc)

    if code_challenge and (code_challenge_method or "S256") != "S256":
        return _oauth_error_response(OAuthError("invalid_request", "Only S256 PKCE is supported."))

    if client.client_secret is None and client.client_secret_hash is None and not code_challenge:
        return _oauth_error_response(OAuthError("invalid_request", "code_challenge is required for public clients."))

    requested_scopes = oauth_service.normalize_scopes(scope)
    csrf_token = oauth_service.create_csrf_token(
        client_id=client.client_id,
        redirect_uri=redirect_uri,
        state=state,
    )
    return _render_authorize_page(
        client_name=client.client_name,
        client_id=client.client_id,
        redirect_uri=redirect_uri,
        state=state,
        code_challenge=code_challenge,
        code_challenge_method=code_challenge_method or ("S256" if code_challenge else ""),
        resource=resource,
        csrf_token=csrf_token,
        requested_scopes=requested_scopes,
    )


@router.post("/oauth/authorize")
async def oauth_authorize_post(request: Request, db: DbSession) -> Response:
    form = await _parse_form_body(request)
    client_id = _first(form, "client_id").strip()
    redirect_uri = _first(form, "redirect_uri").strip()
    state = _first(form, "state")
    code_challenge = _first(form, "code_challenge").strip()
    code_challenge_method = _first(form, "code_challenge_method").strip()
    resource = _first(form, "resource").strip()
    csrf_token = _first(form, "csrf_token").strip()
    decision = _first(form, "decision").strip()
    username = _first(form, "username").strip()
    password = _first(form, "password")
    selected_scopes = oauth_service.normalize_scopes(form.get("scopes"), default_if_empty=False)

    client = oauth_service.get_oauth_client(db, client_id)
    if client is None:
        return _oauth_error_response(OAuthError("invalid_client", "Unknown OAuth client_id."))

    try:
        oauth_service.validate_redirect_uri(client, redirect_uri)
    except OAuthError as exc:
        return _oauth_error_response(exc)

    if not oauth_service.verify_csrf_token(
        csrf_token,
        client_id=client.client_id,
        redirect_uri=redirect_uri,
        state=state,
    ):
        fresh_csrf = oauth_service.create_csrf_token(
            client_id=client.client_id,
            redirect_uri=redirect_uri,
            state=state,
        )
        return _render_authorize_page(
            client_name=client.client_name,
            client_id=client.client_id,
            redirect_uri=redirect_uri,
            state=state,
            code_challenge=code_challenge,
            code_challenge_method=code_challenge_method,
            resource=resource,
            csrf_token=fresh_csrf,
            requested_scopes=selected_scopes or list(oauth_service.DEFAULT_SCOPES),
            error_message="表單驗證已過期，請重新送出。",
            username=username,
        )

    if decision == "deny":
        params = {"error": "access_denied"}
        if state:
            params["state"] = state
        return _redirect_with_params(redirect_uri, params)

    user = db.scalar(select(User).where(User.username == username))
    if user is None or not verify_password(password, user.password_hash):
        fresh_csrf = oauth_service.create_csrf_token(
            client_id=client.client_id,
            redirect_uri=redirect_uri,
            state=state,
        )
        return _render_authorize_page(
            client_name=client.client_name,
            client_id=client.client_id,
            redirect_uri=redirect_uri,
            state=state,
            code_challenge=code_challenge,
            code_challenge_method=code_challenge_method,
            resource=resource,
            csrf_token=fresh_csrf,
            requested_scopes=selected_scopes or list(oauth_service.DEFAULT_SCOPES),
            error_message="帳號或密碼錯誤。",
            username=username,
        )

    if not selected_scopes:
        fresh_csrf = oauth_service.create_csrf_token(
            client_id=client.client_id,
            redirect_uri=redirect_uri,
            state=state,
        )
        return _render_authorize_page(
            client_name=client.client_name,
            client_id=client.client_id,
            redirect_uri=redirect_uri,
            state=state,
            code_challenge=code_challenge,
            code_challenge_method=code_challenge_method,
            resource=resource,
            csrf_token=fresh_csrf,
            requested_scopes=list(oauth_service.DEFAULT_SCOPES),
            error_message="請至少選擇一項授權權限。",
            username=username,
        )

    try:
        code = oauth_service.issue_authorization_code(
            db,
            user_id=user.id,
            client_id=client.client_id,
            redirect_uri=redirect_uri,
            scopes=selected_scopes,
            code_challenge=code_challenge or None,
            code_challenge_method=code_challenge_method or None,
            resource=resource or None,
        )
    except OAuthError as exc:
        return _oauth_error_response(exc)

    params = {"code": code}
    if state:
        params["state"] = state
    return _redirect_with_params(redirect_uri, params)


@router.post("/oauth/token")
async def oauth_token(request: Request, db: DbSession) -> JSONResponse:
    form = await _parse_form_body(request)
    try:
        client_id, client_secret = _extract_client_credentials(request, form)
    except OAuthError as exc:
        return _oauth_error_response(exc)

    client = oauth_service.get_oauth_client(db, client_id)
    if client is None or not oauth_service.verify_client_secret(client, client_secret):
        return _oauth_error_response(OAuthError("invalid_client", "Invalid client credentials.", 401))

    grant_type = _first(form, "grant_type").strip()
    try:
        if grant_type == "authorization_code":
            pair = oauth_service.exchange_authorization_code(
                db,
                client=client,
                code=_first(form, "code").strip(),
                redirect_uri=_first(form, "redirect_uri").strip(),
                code_verifier=_first(form, "code_verifier").strip() or None,
                resource=_first(form, "resource").strip() or None,
            )
        elif grant_type == "refresh_token":
            pair = oauth_service.rotate_refresh_token(
                db,
                client=client,
                refresh_token=_first(form, "refresh_token").strip(),
            )
        else:
            raise OAuthError("unsupported_grant_type", "Unsupported grant_type.")
    except OAuthError as exc:
        return _oauth_error_response(exc)

    return JSONResponse(
        status_code=200,
        content={
            "access_token": pair.access_token,
            "token_type": "Bearer",
            "expires_in": pair.expires_in,
            "refresh_token": pair.refresh_token,
            "scope": " ".join(pair.scopes),
        },
        headers={"Cache-Control": "no-store", "Pragma": "no-cache"},
    )


@router.post("/oauth/revoke")
async def oauth_revoke(request: Request, db: DbSession) -> Response:
    form = await _parse_form_body(request)
    try:
        client_id, client_secret = _extract_client_credentials(request, form)
    except OAuthError as exc:
        return _oauth_error_response(exc)

    client = None
    if client_id:
        resolved = oauth_service.get_oauth_client(db, client_id)
        if resolved is None or not oauth_service.verify_client_secret(resolved, client_secret):
            return _oauth_error_response(OAuthError("invalid_client", "Invalid client credentials.", 401))
        client = resolved

    oauth_service.revoke_oauth_token(db, token=_first(form, "token").strip(), client=client)
    return JSONResponse(status_code=200, content={})
