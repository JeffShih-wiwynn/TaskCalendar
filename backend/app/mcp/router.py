from __future__ import annotations

import json
from dataclasses import dataclass
from typing import Annotated, Any

from fastapi import APIRouter, Depends, Request
from fastapi.responses import JSONResponse, Response
from sqlalchemy.orm import Session

from app.api_tokens.service import authenticate_api_token, is_api_token
from app.core.database import get_db
from app.mcp import oauth_service
from app.mcp.tools import call_tool, list_tools_for_scopes
from app.models.user import User

router = APIRouter(tags=["mcp"])

DbSession = Annotated[Session, Depends(get_db)]

SUPPORTED_PROTOCOL_VERSIONS = ("2025-06-18", "2025-03-26", "2024-11-05")
DEFAULT_PROTOCOL_VERSION = "2025-03-26"
SERVER_INFO = {"name": "taskcalendar", "version": "0.1.0"}


@dataclass(frozen=True)
class McpAuthContext:
    user: User
    scopes: frozenset[str]


def _unauthorized_response(request: Request) -> JSONResponse:
    base_url = oauth_service.resolve_public_base_url(request)
    metadata_url = f"{base_url}/.well-known/oauth-protected-resource"
    return JSONResponse(
        status_code=401,
        content={"error": "unauthorized", "error_description": "Authentication required."},
        headers={
            "WWW-Authenticate": (
                f'Bearer resource_metadata="{metadata_url}", scope="tasks:read tasks:write"'
            ),
            "Cache-Control": "no-store",
        },
    )


def _authenticate_mcp_request(request: Request, db: Session) -> McpAuthContext | None:
    auth_header = request.headers.get("authorization", "")
    if not auth_header.lower().startswith("bearer "):
        return None
    raw_token = auth_header[7:].strip()
    if not raw_token:
        return None

    if oauth_service.is_oauth_access_token(raw_token):
        authenticated = oauth_service.authenticate_oauth_access_token(db, raw_token)
        if authenticated is None:
            return None
        user, token_record = authenticated
        return McpAuthContext(user=user, scopes=frozenset(token_record.scopes or ()))

    if is_api_token(raw_token):
        authenticated = authenticate_api_token(db, raw_token)
        if authenticated is None:
            return None
        user, api_token = authenticated
        return McpAuthContext(user=user, scopes=frozenset(api_token.scopes or ()))

    return None


def _jsonrpc_result(msg_id: Any, result: dict[str, Any]) -> dict[str, Any]:
    return {"jsonrpc": "2.0", "id": msg_id, "result": result}


def _jsonrpc_error(msg_id: Any, code: int, message: str) -> dict[str, Any]:
    return {"jsonrpc": "2.0", "id": msg_id, "error": {"code": code, "message": message}}


def _handle_jsonrpc_message(
    db: Session,
    auth: McpAuthContext,
    message: Any,
) -> dict[str, Any] | None:
    if not isinstance(message, dict) or message.get("jsonrpc") != "2.0":
        msg_id = message.get("id") if isinstance(message, dict) else None
        return _jsonrpc_error(msg_id, -32600, "Invalid Request")

    method = message.get("method")
    msg_id = message.get("id")
    is_notification = "id" not in message

    if not isinstance(method, str):
        return None if is_notification else _jsonrpc_error(msg_id, -32600, "Invalid Request")

    if method.startswith("notifications/"):
        return None

    if is_notification:
        return None

    params = message.get("params")
    if params is not None and not isinstance(params, dict):
        return _jsonrpc_error(msg_id, -32602, "Invalid params")

    if method == "initialize":
        requested_version = (params or {}).get("protocolVersion")
        negotiated = (
            requested_version
            if isinstance(requested_version, str)
            and requested_version in SUPPORTED_PROTOCOL_VERSIONS
            else DEFAULT_PROTOCOL_VERSION
        )
        return _jsonrpc_result(
            msg_id,
            {
                "protocolVersion": negotiated,
                "capabilities": {"tools": {"listChanged": False}},
                "serverInfo": SERVER_INFO,
            },
        )

    if method == "ping":
        return _jsonrpc_result(msg_id, {})

    if method == "tools/list":
        return _jsonrpc_result(msg_id, {"tools": list_tools_for_scopes(auth.scopes)})

    if method == "tools/call":
        tool_name = (params or {}).get("name")
        if not isinstance(tool_name, str) or not tool_name:
            return _jsonrpc_error(msg_id, -32602, "Missing tool name")
        arguments = (params or {}).get("arguments")
        if arguments is not None and not isinstance(arguments, dict):
            return _jsonrpc_error(msg_id, -32602, "Tool arguments must be an object")

        is_error, payload = call_tool(
            db,
            user=auth.user,
            scopes=auth.scopes,
            name=tool_name,
            arguments=arguments,
        )
        if is_error:
            return _jsonrpc_result(
                msg_id,
                {
                    "content": [{"type": "text", "text": str(payload)}],
                    "isError": True,
                },
            )
        text = json.dumps(payload, ensure_ascii=False)
        return _jsonrpc_result(
            msg_id,
            {
                "content": [{"type": "text", "text": text}],
                "structuredContent": payload,
                "isError": False,
            },
        )

    return _jsonrpc_error(msg_id, -32601, f"Method not found: {method}")


@router.post("/mcp")
async def mcp_post(request: Request, db: DbSession) -> Response:
    auth = _authenticate_mcp_request(request, db)
    if auth is None:
        return _unauthorized_response(request)

    try:
        body = await request.json()
    except ValueError:
        return JSONResponse(
            status_code=400,
            content=_jsonrpc_error(None, -32700, "Parse error"),
        )

    if isinstance(body, list):
        if not body:
            return JSONResponse(
                status_code=400,
                content=_jsonrpc_error(None, -32600, "Invalid Request"),
            )
        responses = [
            result
            for item in body
            if (result := _handle_jsonrpc_message(db, auth, item)) is not None
        ]
        if not responses:
            return Response(status_code=202)
        return JSONResponse(status_code=200, content=responses)

    response = _handle_jsonrpc_message(db, auth, body)
    if response is None:
        return Response(status_code=202)
    return JSONResponse(status_code=200, content=response)


@router.get("/mcp")
def mcp_get() -> Response:
    return Response(status_code=405, headers={"Allow": "POST, DELETE"})


@router.delete("/mcp")
def mcp_delete() -> Response:
    return Response(status_code=204)
