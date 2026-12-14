"""Who an OAuth client is and where it may be redirected.

Three kinds, as the MCP authorization specification names them: pre-registered
(an id and redirect URIs the admin allowed in settings), a Client ID Metadata
Document (the id is an https URL describing the client), and Dynamic Client
Registration (deprecated in 2026-07-28, expected by older revisions).
"""

import asyncio
import ipaddress
import json
import logging
import secrets
import socket
import time
from dataclasses import dataclass, field
from typing import Any, Dict, List, Optional, Tuple
from urllib.parse import urlparse, urlunparse

import httpx
from sqlalchemy import delete, select
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.system_settings import SystemSettingsManager
from app.mcp.urls import is_loopback_host
from app.models.database import MCPOAuthClient
from app.utils.time import utcnow

logger = logging.getLogger(__name__)

MAX_CLIENT_ID_LENGTH = 512
MAX_REDIRECT_URIS = 10
MAX_REDIRECT_URI_LENGTH = 2048
MAX_REGISTERED_CLIENTS = 500
MAX_METADATA_BYTES = 10_000
MAX_METADATA_CACHE_SECONDS = 3600


class ClientError(ValueError):
    """The client or its redirect URI cannot be accepted. The message is shown to the user."""


@dataclass
class OAuthClient:
    client_id: str
    name: Optional[str] = None
    redirect_uris: List[str] = field(default_factory=list)


def parse_list_setting(raw: Optional[str]) -> List[str]:
    value = (raw or "").strip()
    if not value:
        return []
    if value.startswith("["):
        try:
            return [str(item).strip() for item in json.loads(value) if str(item).strip()]
        except Exception as exc:
            logger.warning("Malformed JSON list setting, returning empty: %s", exc)
            return []
    return [item.strip() for item in value.split(",") if item.strip()]


async def open_registration_enabled(db: AsyncSession) -> bool:
    """Whether clients unknown to the admin may identify themselves (CIMD, DCR)."""
    raw = await SystemSettingsManager.get_setting(db, "mcp_oauth_open_registration")
    return str(raw if raw is not None else "true").strip().lower() in {"1", "true", "yes", "on"}


def check_redirect_uri_format(redirect_uri: str) -> None:
    if len(redirect_uri) > MAX_REDIRECT_URI_LENGTH:
        raise ClientError("redirect_uri is too long")
    parsed = urlparse(redirect_uri)
    if parsed.scheme not in {"https", "http"} or not parsed.netloc:
        raise ClientError("Invalid redirect_uri")
    if parsed.fragment:
        raise ClientError("redirect_uri must not contain a fragment")
    if parsed.scheme == "http" and not is_loopback_host(parsed.hostname):
        raise ClientError("HTTP redirect_uri is allowed only for localhost")


def redirect_uri_matches(requested: str, registered: List[str]) -> bool:
    """Exact match; on a loopback address the port may differ (OAuth 2.1)."""
    if requested in registered:
        return True
    wanted = urlparse(requested)
    if wanted.scheme != "http" or not is_loopback_host(wanted.hostname):
        return False

    def without_port(uri: str) -> Tuple[str, Optional[str], str, str]:
        parsed = urlparse(uri)
        return parsed.scheme, parsed.hostname, parsed.path, parsed.query

    return any(without_port(requested) == without_port(uri) for uri in registered)


def _valid_redirect_uris(value: Any) -> List[str]:
    if not isinstance(value, list) or not value or len(value) > MAX_REDIRECT_URIS:
        raise ClientError(f"redirect_uris must list 1 to {MAX_REDIRECT_URIS} addresses")
    for uri in value:
        if not isinstance(uri, str):
            raise ClientError("redirect_uris must be strings")
        check_redirect_uri_format(uri)
    return value


def is_metadata_client_id(client_id: str) -> bool:
    parsed = urlparse(client_id)
    return (
        parsed.scheme == "https"
        and bool(parsed.hostname)
        and parsed.path not in ("", "/")
        and not parsed.fragment
        and not parsed.username
        and not parsed.password
    )


async def _public_address(host: str, port: int) -> str:
    """Resolve a host, refusing anything that is not a public address (SSRF)."""
    try:
        found = await asyncio.get_running_loop().getaddrinfo(host, port, type=socket.SOCK_STREAM)
    except OSError as exc:
        raise ClientError("The client's metadata host cannot be resolved") from exc
    addresses = [str(item[4][0]) for item in found]
    if not addresses or not all(ipaddress.ip_address(a).is_global for a in addresses):
        raise ClientError("The client's metadata host is not a public address")
    return addresses[0]


async def _fetch_metadata(url: str) -> Tuple[Dict[str, Any], int]:
    """Fetch a client metadata document; return it and how long it may be cached."""
    parsed = urlparse(url)
    host, port = str(parsed.hostname), parsed.port or 443
    address = await _public_address(host, port)
    # Connect to the address that was checked, so a second DNS answer cannot redirect us.
    netloc = f"[{address}]:{port}" if ":" in address else f"{address}:{port}"
    pinned = urlunparse(parsed._replace(netloc=netloc))
    try:
        async with httpx.AsyncClient(timeout=5.0, follow_redirects=False, trust_env=False) as http:
            async with http.stream(
                "GET",
                pinned,
                headers={"Host": parsed.netloc, "Accept": "application/json"},
                extensions={"sni_hostname": host},
            ) as response:
                if response.status_code != 200:
                    raise ClientError("The client's metadata document could not be fetched")
                body = b""
                async for chunk in response.aiter_bytes():
                    body += chunk
                    if len(body) > MAX_METADATA_BYTES:
                        raise ClientError("The client's metadata document is too large")
                cache_control = response.headers.get("cache-control", "").lower()
        document = json.loads(body)
    except httpx.HTTPError as exc:
        raise ClientError("The client's metadata document could not be fetched") from exc
    except json.JSONDecodeError as exc:
        raise ClientError("The client's metadata document is not valid JSON") from exc
    if not isinstance(document, dict):
        raise ClientError("The client's metadata document is not a JSON object")

    ttl = 300
    if "no-store" in cache_control or "no-cache" in cache_control:
        ttl = 0
    else:
        for part in cache_control.split(","):
            name, _, value = part.strip().partition("=")
            if name == "max-age" and value.isdigit():
                ttl = min(int(value), MAX_METADATA_CACHE_SECONDS)
    return document, ttl


_metadata_cache: Dict[str, Tuple[float, OAuthClient]] = {}


async def load_metadata_client(client_id: str) -> OAuthClient:
    cached = _metadata_cache.get(client_id)
    if cached and cached[0] > time.monotonic():
        return cached[1]
    document, ttl = await _fetch_metadata(client_id)
    if document.get("client_id") != client_id:
        raise ClientError("The metadata document names a different client_id")
    name = document.get("client_name")
    if not isinstance(name, str) or not name.strip():
        raise ClientError("The metadata document has no client_name")
    if document.get("token_endpoint_auth_method", "none") != "none":
        raise ClientError("Only public clients (token_endpoint_auth_method: none) are supported")
    client = OAuthClient(
        client_id, name.strip()[:200], _valid_redirect_uris(document.get("redirect_uris"))
    )
    if ttl:
        if len(_metadata_cache) >= MAX_REGISTERED_CLIENTS:
            _metadata_cache.clear()
        _metadata_cache[client_id] = (time.monotonic() + ttl, client)
    return client


async def register_client(db: AsyncSession, metadata: Dict[str, Any]) -> OAuthClient:
    redirect_uris = _valid_redirect_uris(metadata.get("redirect_uris"))
    if metadata.get("token_endpoint_auth_method", "none") != "none":
        raise ClientError("Only public clients (token_endpoint_auth_method: none) are supported")
    name = metadata.get("client_name")
    client = OAuthClient(
        client_id="mcp-" + secrets.token_urlsafe(24),
        name=str(name).strip()[:200] if name else None,
        redirect_uris=redirect_uris,
    )
    db.add(
        MCPOAuthClient(
            client_id=client.client_id,
            client_name=client.name,
            redirect_uris=json.dumps(redirect_uris),
            created_at=utcnow(),
        )
    )
    await db.flush()
    # Anyone may register, so the table is capped: the oldest registrations go.
    surplus = (
        select(MCPOAuthClient.client_id)
        .order_by(MCPOAuthClient.created_at.desc())
        .offset(MAX_REGISTERED_CLIENTS)
    )
    await db.execute(delete(MCPOAuthClient).where(MCPOAuthClient.client_id.in_(surplus)))
    await db.commit()
    return client


async def resolve_client(db: AsyncSession, client_id: str, redirect_uri: str) -> OAuthClient:
    """The client behind an authorization request, with its redirect URI verified."""
    if not client_id or len(client_id) < 3 or len(client_id) > MAX_CLIENT_ID_LENGTH:
        raise ClientError("Invalid client_id")
    check_redirect_uri_format(redirect_uri)

    allowed_ids = parse_list_setting(
        await SystemSettingsManager.get_setting(db, "mcp_oauth_allowed_client_ids")
    )
    if allowed_ids and client_id not in allowed_ids:
        raise ClientError("OAuth client is not allowed")

    client: Optional[OAuthClient] = None
    if await open_registration_enabled(db):
        if is_metadata_client_id(client_id):
            client = await load_metadata_client(client_id)
        else:
            row = await db.get(MCPOAuthClient, client_id)
            if row is not None:
                client = OAuthClient(client_id, row.client_name, json.loads(row.redirect_uris))

    if client is None:
        allowed_uris = parse_list_setting(
            await SystemSettingsManager.get_setting(db, "mcp_oauth_allowed_redirect_uris")
        )
        if not allowed_uris:
            raise ClientError("Unknown client, and no redirect addresses are allowed in settings")
        client = OAuthClient(client_id, None, allowed_uris)

    if not redirect_uri_matches(redirect_uri, client.redirect_uris):
        raise ClientError("redirect_uri is not allowed")
    return client
