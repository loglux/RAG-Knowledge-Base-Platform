"""MCP authentication middleware."""

from typing import Optional

from starlette.middleware.base import BaseHTTPMiddleware
from starlette.requests import Request
from starlette.responses import JSONResponse, Response

from app.config import settings
from app.core.system_settings import SystemSettingsManager
from app.db.session import get_db_session
from app.mcp.urls import origin_allowed, public_base_url, resource_metadata_url, resource_url
from app.services.mcp_tokens import verify_mcp_access_token, verify_mcp_token


async def _get_mcp_enabled() -> bool:
    async with get_db_session() as db:
        raw = await SystemSettingsManager.get_setting(db, "mcp_enabled")
    if raw is None:
        return bool(settings.MCP_ENABLED)
    return str(raw).strip().lower() in {"1", "true", "yes", "on"}


async def _get_mcp_auth_mode() -> str:
    async with get_db_session() as db:
        raw = await SystemSettingsManager.get_setting(db, "mcp_auth_mode")
    if raw is None or not str(raw).strip():
        return (settings.MCP_AUTH_MODE or "bearer").strip().lower()
    return str(raw).strip().lower()


def _unauthorized(base_url: Optional[str], token_presented: bool) -> Response:
    """401 with the challenge that tells an OAuth client where to start."""
    params = []
    if token_presented:
        params.append('error="invalid_token"')
    if base_url:
        params.append(f'resource_metadata="{resource_metadata_url(base_url)}"')
    challenge = "Bearer " + ", ".join(params) if params else "Bearer"
    return JSONResponse(
        {"detail": "Unauthorized"}, status_code=401, headers={"WWW-Authenticate": challenge}
    )


class MCPAuthMiddleware(BaseHTTPMiddleware):
    async def dispatch(self, request: Request, call_next) -> Response:
        if not await _get_mcp_enabled():
            return JSONResponse({"detail": "MCP endpoint is disabled"}, status_code=404)

        origin = request.headers.get("origin")
        if origin:
            async with get_db_session() as db:
                if not await origin_allowed(db, origin):
                    return JSONResponse({"detail": "Forbidden origin"}, status_code=403)

        oauth = await _get_mcp_auth_mode() == "oauth2"
        base_url = None
        if oauth:
            async with get_db_session() as db:
                base_url = await public_base_url(db, request)

        auth_header = request.headers.get("authorization", "")
        scheme, _, token = auth_header.partition(" ")
        token = token.strip()
        if scheme.lower() != "bearer" or not token:
            return _unauthorized(base_url, token_presented=False)

        async with get_db_session() as db:
            if oauth:
                record = (
                    await verify_mcp_access_token(db, token, resource_url(base_url))
                    if base_url
                    else None
                )
            else:
                record = await verify_mcp_token(db, token)

        if record is None:
            return _unauthorized(base_url, token_presented=True)

        request.state.mcp_admin_id = record.admin_user_id
        return await call_next(request)


class MCPAcceptMiddleware(BaseHTTPMiddleware):
    async def dispatch(self, request: Request, call_next) -> Response:
        # Whitespace around a field value is not part of it (RFC 9110 §5.5); the
        # HTTP parser leaves it in, and the SDK compares MCP headers verbatim.
        request.scope["headers"] = [(k, v.strip(b" \t")) for k, v in request.scope["headers"]]
        accept = request.headers.get("accept")
        if accept is None:
            normalized = ""
        else:
            normalized = accept.lower()

        want_json = "application/json" in normalized
        want_sse = "text/event-stream" in normalized

        if not want_json or not want_sse:
            headers = [
                (k, v) for (k, v) in request.scope.get("headers", []) if k.lower() != b"accept"
            ]
            merged = []
            if accept:
                merged.append(accept)
            if not want_json:
                merged.append("application/json")
            if not want_sse:
                merged.append("text/event-stream")
            headers.append((b"accept", ", ".join(merged).encode("utf-8")))
            request.scope["headers"] = headers
        return await call_next(request)
