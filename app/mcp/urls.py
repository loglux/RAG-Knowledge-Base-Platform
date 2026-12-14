"""Public addresses of the MCP server: issuer, resource identifier, allowed origins."""

import ipaddress
from typing import Optional
from urllib.parse import urlparse

from sqlalchemy.ext.asyncio import AsyncSession
from starlette.requests import Request

from app.config import settings
from app.core.system_settings import SystemSettingsManager

PROTECTED_RESOURCE_PATH = "/.well-known/oauth-protected-resource"


def is_loopback_host(host: Optional[str]) -> bool:
    if not host:
        return False
    if host == "localhost" or host.endswith(".localhost"):
        return True
    try:
        return ipaddress.ip_address(host).is_loopback
    except ValueError:
        return False


def mcp_path() -> str:
    path = settings.MCP_PATH if settings.MCP_PATH.startswith("/") else f"/{settings.MCP_PATH}"
    return path.rstrip("/") or "/mcp"


def _origin(url: str) -> Optional[str]:
    parsed = urlparse(url)
    if not parsed.scheme or not parsed.netloc:
        return None
    return f"{parsed.scheme}://{parsed.netloc}".lower()


async def _configured_base_url(db: AsyncSession) -> Optional[str]:
    raw = await SystemSettingsManager.get_setting(db, "mcp_public_base_url")
    value = (raw or settings.MCP_PUBLIC_BASE_URL or "").strip().rstrip("/")
    if value.endswith(mcp_path()):
        value = value[: -len(mcp_path())].rstrip("/")
    return value or None


async def public_base_url(db: AsyncSession, request: Request) -> Optional[str]:
    """The server's public address.

    Without a configured one it is taken from the request only on a loopback
    address: elsewhere the Host header is chosen by whoever sends the request,
    and it must not end up as the issuer or the audience of a token.
    """
    configured = await _configured_base_url(db)
    if configured:
        return configured
    if is_loopback_host(request.url.hostname):
        return f"{request.url.scheme}://{request.url.netloc}"
    return None


def resource_url(base_url: str) -> str:
    """Canonical URI of the MCP server (RFC 8707 resource identifier)."""
    return f"{base_url}{mcp_path()}"


def resource_metadata_url(base_url: str) -> str:
    return f"{base_url}{PROTECTED_RESOURCE_PATH}{mcp_path()}"


def same_resource(requested: str, canonical: str) -> bool:
    def normalize(value: str) -> str:
        parsed = urlparse(value)
        path = parsed.path.rstrip("/")
        return f"{parsed.scheme.lower()}://{parsed.netloc.lower()}{path}"

    return not urlparse(requested).fragment and normalize(requested) == normalize(canonical)


async def origin_allowed(db: AsyncSession, origin: str) -> bool:
    """Whether a browser page from this origin may call the MCP endpoint.

    The Host header is deliberately not consulted: in a DNS rebinding attack it
    names the attacker's domain just like Origin does.
    """
    parsed = urlparse(origin)
    if is_loopback_host(parsed.hostname):
        return True
    base = await _configured_base_url(db)
    allowed = {_origin(item) for item in settings.cors_origins_list}
    if base:
        allowed.add(_origin(base))
    return origin.lower() in allowed
