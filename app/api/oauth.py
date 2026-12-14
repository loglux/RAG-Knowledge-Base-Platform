"""OAuth 2.1 authorization server for the MCP endpoint.

Active only when the MCP auth mode is "oauth2". Authorization code with PKCE
and resource indicators, rotating refresh tokens, server and protected resource
metadata, and client registration.
"""

import base64
import hashlib
import html
import json
import logging
import re
import secrets
from datetime import timedelta
from typing import Dict, Optional
from urllib.parse import parse_qsl, urlencode, urlparse, urlunparse
from uuid import uuid4

import bcrypt
from fastapi import APIRouter, Depends, HTTPException, Request, status
from fastapi.responses import HTMLResponse, JSONResponse, RedirectResponse, Response
from sqlalchemy import select, update
from sqlalchemy.ext.asyncio import AsyncSession

from app.config import settings
from app.core.client_address import client_address
from app.core.rate_limit import limiter
from app.core.system_settings import SystemSettingsManager
from app.db.session import get_db
from app.mcp.urls import (
    is_loopback_host,
    mcp_path,
    public_base_url,
    resource_url,
    same_resource,
)
from app.models.database import AdminUser, MCPAuthCode, MCPRefreshToken
from app.services.mcp_clients import (
    ClientError,
    OAuthClient,
    open_registration_enabled,
    register_client,
    resolve_client,
)
from app.services.mcp_oauth_events import record_mcp_oauth_event
from app.services.mcp_tokens import (
    create_mcp_access_token,
    create_mcp_refresh_token,
    find_mcp_refresh_token,
    is_active_admin,
    revoke_mcp_token_family,
    store_mcp_refresh_token,
)
from app.utils.time import utcnow

logger = logging.getLogger(__name__)

router = APIRouter(prefix="/oauth", tags=["oauth"])
public_router = APIRouter(tags=["oauth"])

AUTH_CODE_TTL_MINUTES = 10
DEFAULT_ACCESS_TTL_MINUTES = 60
DEFAULT_REFRESH_TTL_DAYS = 30
NO_STORE = {"Cache-Control": "no-store", "Pragma": "no-cache"}
# RFC 7636: 43-128 unreserved characters.
PKCE_VALUE = re.compile(r"^[A-Za-z0-9._~-]{43,128}$")


def _s256_challenge(verifier: str) -> str:
    digest = hashlib.sha256(verifier.encode("utf-8")).digest()
    return base64.urlsafe_b64encode(digest).decode("utf-8").rstrip("=")


def _hash_code(code: str) -> str:
    return hashlib.sha256(code.encode("utf-8")).hexdigest()


def _error(error: str, description: str, status_code: int = 400) -> JSONResponse:
    """Error response of the token and registration endpoints (RFC 6749 §5.2)."""
    return JSONResponse(
        {"error": error, "error_description": description},
        status_code=status_code,
        headers=NO_STORE,
    )


async def _require_oauth(db: AsyncSession, request: Request) -> str:
    """The public base URL, if the authorization server is switched on."""
    enabled = await SystemSettingsManager.get_setting(db, "mcp_enabled")
    if enabled is None:
        enabled = str(settings.MCP_ENABLED)
    mode = await SystemSettingsManager.get_setting(db, "mcp_auth_mode") or settings.MCP_AUTH_MODE
    if str(enabled).strip().lower() not in {"1", "true", "yes", "on"} or str(mode).lower() != (
        "oauth2"
    ):
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="OAuth2 is disabled")
    base_url = await public_base_url(db, request)
    if not base_url:
        raise HTTPException(
            status_code=status.HTTP_503_SERVICE_UNAVAILABLE,
            detail="Set the MCP public base URL in Settings to use OAuth2",
        )
    return base_url


# ---------------------------------------------------------------------------
# Authorization endpoint
# ---------------------------------------------------------------------------

PAGE_HEADERS = {
    **NO_STORE,
    # No form-action: browsers apply it to the redirect back to the client too.
    "Content-Security-Policy": (
        "default-src 'none'; style-src 'unsafe-inline'; frame-ancestors 'none'; base-uri 'none'"
    ),
    "X-Frame-Options": "DENY",
    "X-Content-Type-Options": "nosniff",
    "Referrer-Policy": "no-referrer",
}


def _page(body: str, status_code: int = 200) -> HTMLResponse:
    return HTMLResponse(
        "<!doctype html><html><head><meta charset='utf-8'><title>MCP Authorization</title></head>"
        "<body style='font-family: sans-serif; max-width: 520px; margin: 40px auto;'>"
        f"<h2>MCP Authorization</h2>{body}</body></html>",
        status_code=status_code,
        headers=PAGE_HEADERS,
    )


def _login_form(
    params: Dict[str, str], client: OAuthClient, message: Optional[str] = None
) -> HTMLResponse:
    target = urlparse(params["redirect_uri"])
    name = client.name or client.client_id
    warning = (
        "<p><strong>This is an address on your own computer.</strong> Continue only if you "
        "started the connection yourself just now.</p>"
        if is_loopback_host(target.hostname)
        else ""
    )
    hidden = "".join(
        f"<input type='hidden' name='{html.escape(k)}' value='{html.escape(v)}'>"
        for k, v in params.items()
    )
    field = "style='width: 100%; padding: 8px; margin: 6px 0;'"
    return _page(
        f"<p>The application <strong>{html.escape(name)}</strong> asks for access to your "
        "knowledge bases.</p>"
        f"<p>After sign-in you will be sent to <strong>{html.escape(target.netloc)}</strong>.</p>"
        f"{warning}"
        + (f"<p style='color:#b00'>{html.escape(message)}</p>" if message else "")
        + f"<form method='post' action='/authorize'>{hidden}"
        f"<label>Username</label><br><input type='text' name='username' {field}><br>"
        f"<label>Password</label><br><input type='password' name='password' {field}><br>"
        "<button type='submit' style='padding: 10px 16px;'>Authorize</button></form>",
        status_code=401 if message else 200,
    )


def _redirect(redirect_uri: str, params: Dict[str, str]) -> RedirectResponse:
    parsed = urlparse(redirect_uri)
    query = parse_qsl(parsed.query, keep_blank_values=True) + list(params.items())
    return RedirectResponse(
        url=urlunparse(parsed._replace(query=urlencode(query))),
        status_code=status.HTTP_302_FOUND,
        headers=NO_STORE,
    )


async def _check_authorization_request(
    db: AsyncSession, base_url: str, values: Dict[str, Optional[str]]
):
    """Validate an authorization request.

    Returns (client, params) or a response: an error page while the redirect
    address is not trusted, an error redirect once it is.
    """
    client_id = values.get("client_id") or ""
    redirect_uri = values.get("redirect_uri") or ""
    try:
        client = await resolve_client(db, client_id, redirect_uri)
    except ClientError as exc:
        return _page(f"<p>{html.escape(str(exc))}</p>", status_code=400)

    state = values.get("state")

    def fail(error: str, description: str) -> RedirectResponse:
        params = {"error": error, "error_description": description, "iss": base_url}
        if state:
            params["state"] = state
        return _redirect(redirect_uri, params)

    if values.get("response_type") != "code":
        return fail("unsupported_response_type", "Only response_type=code is supported")
    challenge = values.get("code_challenge") or ""
    if values.get("code_challenge_method") != "S256" or not PKCE_VALUE.match(challenge):
        return fail("invalid_request", "PKCE with code_challenge_method=S256 is required")
    resource = values.get("resource")
    if resource and not same_resource(resource, resource_url(base_url)):
        return fail("invalid_target", "Unknown resource")

    params = {
        "response_type": "code",
        "client_id": client_id,
        "redirect_uri": redirect_uri,
        "code_challenge": challenge,
        "code_challenge_method": "S256",
    }
    if state:
        params["state"] = state
    if resource:
        params["resource"] = resource
    return client, params


@public_router.get("/authorize", response_class=HTMLResponse)
async def oauth_authorize_form(request: Request, db: AsyncSession = Depends(get_db)) -> Response:
    base_url = await _require_oauth(db, request)
    checked = await _check_authorization_request(db, base_url, dict(request.query_params))
    if isinstance(checked, Response):
        return checked
    client, params = checked
    return _login_form(params, client)


@public_router.post("/authorize")
@limiter.limit("10/minute")
async def oauth_authorize(request: Request, db: AsyncSession = Depends(get_db)) -> Response:
    base_url = await _require_oauth(db, request)
    form = {key: str(value) for key, value in (await request.form()).items()}
    checked = await _check_authorization_request(db, base_url, dict(form))
    if isinstance(checked, Response):
        return checked
    client, params = checked

    result = await db.execute(select(AdminUser).where(AdminUser.username == form.get("username")))
    admin = result.scalar_one_or_none()
    password = form.get("password") or ""
    if (
        not admin
        or not admin.is_active
        or not bcrypt.checkpw(password.encode("utf-8"), admin.password_hash.encode("utf-8"))
    ):
        return _login_form(params, client, message="Invalid username or password")

    code = secrets.token_urlsafe(32)
    db.add(
        MCPAuthCode(
            admin_user_id=admin.id,
            client_id=params["client_id"],
            redirect_uri=params["redirect_uri"],
            resource=resource_url(base_url),
            code_hash=_hash_code(code),
            code_challenge=params["code_challenge"],
            code_challenge_method="S256",
            expires_at=utcnow() + timedelta(minutes=AUTH_CODE_TTL_MINUTES),
        )
    )
    await db.commit()
    await _record(db, request, "authorize", admin.id, params["client_id"])

    answer = {"code": code, "iss": base_url}
    if "state" in params:
        answer["state"] = params["state"]
    return _redirect(params["redirect_uri"], answer)


# ---------------------------------------------------------------------------
# Token endpoint
# ---------------------------------------------------------------------------


async def _record(
    db: AsyncSession, request: Request, event_type: str, admin_id: Optional[int], client_id: str
) -> None:
    await record_mcp_oauth_event(
        db,
        event_type=event_type,
        admin_user_id=admin_id,
        client_id=client_id,
        ip_address=client_address(request),
        user_agent=request.headers.get("user-agent"),
    )


async def _ttl(db: AsyncSession, key: str, default: int) -> int:
    raw = await SystemSettingsManager.get_setting(db, key)
    try:
        value = int(raw) if raw else default
    except ValueError:
        logger.warning("Setting %s is not a number: %r", key, raw)
        return default
    return value if value > 0 else default


async def _issue_tokens(
    db: AsyncSession, admin_id: int, client_id: str, resource: str, family_id: str
) -> JSONResponse:
    access_ttl = await _ttl(db, "mcp_access_token_ttl_minutes", DEFAULT_ACCESS_TTL_MINUTES)
    refresh_ttl = await _ttl(db, "mcp_refresh_token_ttl_days", DEFAULT_REFRESH_TTL_DAYS)
    refresh_token, jti, expires_at = create_mcp_refresh_token(admin_id, refresh_ttl)
    await store_mcp_refresh_token(
        db,
        admin_id,
        jti,
        expires_at,
        client_id=client_id,
        resource=resource,
        family_id=family_id,
    )
    access_token, expires_in = create_mcp_access_token(
        admin_id, access_ttl, resource=resource, family_id=family_id
    )
    return JSONResponse(
        {
            "access_token": access_token,
            "token_type": "Bearer",
            "expires_in": expires_in,
            "refresh_token": refresh_token,
        },
        headers=NO_STORE,
    )


async def _exchange_code(
    db: AsyncSession, request: Request, form: Dict[str, str], resource: str
) -> JSONResponse:
    code, verifier = form.get("code"), form.get("code_verifier")
    client_id, redirect_uri = form.get("client_id"), form.get("redirect_uri")
    if not code or not verifier or not client_id or not redirect_uri:
        return _error("invalid_request", "code, code_verifier, client_id and redirect_uri required")

    result = await db.execute(select(MCPAuthCode).where(MCPAuthCode.code_hash == _hash_code(code)))
    record = result.scalar_one_or_none()
    if not record or record.client_id != client_id or record.redirect_uri != redirect_uri:
        return _error("invalid_grant", "Unknown authorization code")
    if not PKCE_VALUE.match(verifier) or not secrets.compare_digest(
        _s256_challenge(verifier), record.code_challenge
    ):
        return _error("invalid_grant", "code_verifier does not match")
    if record.used_at is not None:
        # A replayed code means it leaked: end what was issued from it.
        if record.family_id:
            await revoke_mcp_token_family(db, record.family_id)
        return _error("invalid_grant", "Authorization code already used")
    if record.expires_at < utcnow():
        return _error("invalid_grant", "Authorization code expired")
    if record.resource != resource:
        return _error("invalid_grant", "The code was issued for another resource")
    if not await is_active_admin(db, record.admin_user_id):
        return _error("invalid_grant", "The account is disabled")

    family_id = str(uuid4())
    claimed = await db.execute(
        update(MCPAuthCode)
        .where(MCPAuthCode.id == record.id, MCPAuthCode.used_at.is_(None))
        .values(used_at=utcnow(), family_id=family_id)
        .returning(MCPAuthCode.id)
    )
    if claimed.scalar_one_or_none() is None:
        return _error("invalid_grant", "Authorization code already used")
    admin_id = record.admin_user_id
    await db.commit()

    response = await _issue_tokens(db, admin_id, client_id, resource, family_id)
    await _record(db, request, "token", admin_id, client_id)
    return response


async def _refresh(
    db: AsyncSession, request: Request, form: Dict[str, str], resource: str
) -> JSONResponse:
    token, client_id = form.get("refresh_token"), form.get("client_id")
    if not token or not client_id:
        return _error("invalid_request", "refresh_token and client_id are required")
    record = await find_mcp_refresh_token(db, token)
    if not record or not record.family_id or record.client_id != client_id:
        return _error("invalid_grant", "Invalid refresh token")
    family_id, admin_id = record.family_id, record.admin_user_id
    if record.revoked_at is not None:
        # A rotated token used again: either side may be a thief, so both lose.
        await revoke_mcp_token_family(db, family_id)
        return _error("invalid_grant", "Refresh token already used")
    if record.resource != resource:
        return _error("invalid_grant", "The token was issued for another resource")
    if not await is_active_admin(db, admin_id):
        return _error("invalid_grant", "The account is disabled")

    # One rotation per token, even for two requests arriving together.
    claimed = await db.execute(
        update(MCPRefreshToken)
        .where(MCPRefreshToken.id == record.id, MCPRefreshToken.revoked_at.is_(None))
        .values(revoked_at=utcnow())
        .returning(MCPRefreshToken.id)
    )
    if claimed.scalar_one_or_none() is None:
        await revoke_mcp_token_family(db, family_id)
        return _error("invalid_grant", "Refresh token already used")
    response = await _issue_tokens(db, admin_id, client_id, resource, family_id)
    await _record(db, request, "refresh", admin_id, client_id)
    return response


async def _handle_token(request: Request, db: AsyncSession) -> Response:
    base_url = await _require_oauth(db, request)
    form = {key: str(value) for key, value in (await request.form()).items()}
    resource = resource_url(base_url)
    requested = form.get("resource")
    if requested and not same_resource(requested, resource):
        return _error("invalid_target", "Unknown resource")

    grant_type = form.get("grant_type")
    if grant_type == "authorization_code":
        return await _exchange_code(db, request, form, resource)
    if grant_type == "refresh_token":
        return await _refresh(db, request, form, resource)
    if not grant_type:
        return _error("invalid_request", "grant_type is required")
    return _error("unsupported_grant_type", "Use authorization_code or refresh_token")


@public_router.post("/token")
@limiter.limit("60/minute")
async def oauth_token_root(request: Request, db: AsyncSession = Depends(get_db)) -> Response:
    return await _handle_token(request, db)


@router.post("/token")
@limiter.limit("60/minute")
async def oauth_token(request: Request, db: AsyncSession = Depends(get_db)) -> Response:
    return await _handle_token(request, db)


# ---------------------------------------------------------------------------
# Client registration (RFC 7591)
# ---------------------------------------------------------------------------


@public_router.post("/register")
@limiter.limit("10/minute")
async def oauth_register(request: Request, db: AsyncSession = Depends(get_db)) -> Response:
    await _require_oauth(db, request)
    if not await open_registration_enabled(db):
        raise HTTPException(status_code=404, detail="Client registration is disabled")
    try:
        metadata = json.loads(await request.body())
        if not isinstance(metadata, dict):
            raise ValueError
    except ValueError:
        return _error("invalid_client_metadata", "The body must be a JSON object")
    try:
        client = await register_client(db, metadata)
    except ClientError as exc:
        code = "invalid_redirect_uri" if "redirect" in str(exc) else "invalid_client_metadata"
        return _error(code, str(exc))
    await _record(db, request, "register", None, client.client_id)
    return JSONResponse(
        {
            "client_id": client.client_id,
            "client_name": client.name,
            "redirect_uris": client.redirect_uris,
            "grant_types": ["authorization_code", "refresh_token"],
            "response_types": ["code"],
            "token_endpoint_auth_method": "none",
        },
        status_code=201,
        headers=NO_STORE,
    )


# ---------------------------------------------------------------------------
# Metadata (RFC 8414, RFC 9728)
# ---------------------------------------------------------------------------


@public_router.get("/.well-known/oauth-authorization-server")
async def oauth_authorization_metadata(
    request: Request, db: AsyncSession = Depends(get_db)
) -> JSONResponse:
    base_url = await _require_oauth(db, request)
    open_registration = await open_registration_enabled(db)
    metadata = {
        "issuer": base_url,
        "authorization_endpoint": f"{base_url}/authorize",
        "token_endpoint": f"{base_url}/token",
        "response_types_supported": ["code"],
        "response_modes_supported": ["query"],
        "grant_types_supported": ["authorization_code", "refresh_token"],
        "code_challenge_methods_supported": ["S256"],
        "token_endpoint_auth_methods_supported": ["none"],
        "authorization_response_iss_parameter_supported": True,
        "client_id_metadata_document_supported": open_registration,
    }
    if open_registration:
        metadata["registration_endpoint"] = f"{base_url}/register"
    return JSONResponse(metadata)


@public_router.get("/.well-known/oauth-protected-resource")
async def oauth_protected_resource_metadata(
    request: Request, db: AsyncSession = Depends(get_db)
) -> JSONResponse:
    base_url = await _require_oauth(db, request)
    return JSONResponse(
        {
            "resource": resource_url(base_url),
            "authorization_servers": [base_url],
            "bearer_methods_supported": ["header"],
        }
    )


@public_router.get("/.well-known/oauth-protected-resource/{resource:path}")
async def oauth_protected_resource_metadata_path(
    request: Request, resource: str, db: AsyncSession = Depends(get_db)
) -> JSONResponse:
    if f"/{resource.rstrip('/')}" != mcp_path():
        raise HTTPException(status_code=404, detail="Unknown resource")
    return await oauth_protected_resource_metadata(request, db)
