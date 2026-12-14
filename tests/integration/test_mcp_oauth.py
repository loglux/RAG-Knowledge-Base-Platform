"""The MCP OAuth authorization server and the MCP endpoint's token checks."""

import base64
import hashlib
import secrets
from contextlib import asynccontextmanager
from urllib.parse import parse_qs, urlparse

import bcrypt
import httpx
import pytest
import pytest_asyncio
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker

import app.db.session as db_session_module
from app.config import settings
from app.core.rate_limit import limiter
from app.core.system_settings import SystemSettingsManager
from app.mcp.server import get_mcp_app
from app.models.database import AdminUser
from app.services import mcp_clients
from app.services.mcp_tokens import (
    create_mcp_token,
    list_mcp_refresh_tokens,
    verify_mcp_access_token,
)

BASE = "https://kb.example.com"
RESOURCE = f"{BASE}/mcp"
CALLBACK = "http://localhost:7777/callback"


async def _set(db, key: str, value: str) -> None:
    await SystemSettingsManager.save_setting(db, key, value, "mcp")
    await db.commit()


@pytest_asyncio.fixture
async def oauth(test_client, test_db, test_engine, monkeypatch):
    """OAuth2 switched on, one admin with a password, rate limits off."""
    factory = async_sessionmaker(test_engine, class_=AsyncSession, expire_on_commit=False)
    monkeypatch.setattr(db_session_module, "AsyncSessionLocal", factory)
    monkeypatch.setattr(db_session_module, "engine", test_engine)
    monkeypatch.setattr(limiter, "enabled", False)
    password = secrets.token_hex(12)
    admin = AdminUser(
        username="oauth-admin",
        password_hash=bcrypt.hashpw(password.encode(), bcrypt.gensalt()).decode(),
        is_active=True,
    )
    test_db.add(admin)
    await test_db.commit()
    for key, value in {
        "mcp_enabled": "true",
        "mcp_auth_mode": "oauth2",
        "mcp_public_base_url": BASE,
    }.items():
        await _set(test_db, key, value)
    return test_client, test_db, admin, password


def _pkce():
    verifier = secrets.token_urlsafe(48)
    digest = hashlib.sha256(verifier.encode()).digest()
    return verifier, base64.urlsafe_b64encode(digest).decode().rstrip("=")


async def _register(client, redirect_uri: str = CALLBACK) -> str:
    response = await client.post(
        "/register", json={"client_name": "Test client", "redirect_uris": [redirect_uri]}
    )
    assert response.status_code == 201, response.text
    return str(response.json()["client_id"])


def _request(client_id: str, challenge: str, **extra) -> dict:
    values = {
        "response_type": "code",
        "client_id": client_id,
        "redirect_uri": CALLBACK,
        "code_challenge": challenge,
        "code_challenge_method": "S256",
        "resource": RESOURCE,
        "state": "a b&code=x",
    }
    values.update(extra)
    return values


async def _sign_in(client, admin, password, client_id):
    verifier, challenge = _pkce()
    response = await client.post(
        "/authorize",
        data=dict(_request(client_id, challenge), username=admin.username, password=password),
    )
    assert response.status_code == 302, response.text
    query = parse_qs(urlparse(response.headers["location"]).query)
    assert query["iss"] == [BASE]
    assert query["state"] == ["a b&code=x"]
    return {
        "grant_type": "authorization_code",
        "code": query["code"][0],
        "code_verifier": verifier,
        "redirect_uri": CALLBACK,
        "client_id": client_id,
        "resource": RESOURCE,
    }


@pytest.mark.asyncio
async def test_metadata(oauth):
    client, db, _, _ = oauth
    server = (await client.get("/.well-known/oauth-authorization-server")).json()
    assert server["issuer"] == BASE
    assert server["code_challenge_methods_supported"] == ["S256"]
    assert server["authorization_response_iss_parameter_supported"] is True
    assert server["registration_endpoint"] == f"{BASE}/register"
    assert server["client_id_metadata_document_supported"] is True
    for path in ("", "/mcp"):
        resource = (await client.get(f"/.well-known/oauth-protected-resource{path}")).json()
        assert resource["resource"] == RESOURCE
        assert resource["authorization_servers"] == [BASE]
    other = await client.get("/.well-known/oauth-protected-resource/other")
    assert other.status_code == 404

    await _set(db, "mcp_auth_mode", "bearer")
    assert (await client.get("/.well-known/oauth-authorization-server")).status_code == 404


@pytest.mark.asyncio
async def test_authorize_page_escapes_and_names_the_return_address(oauth):
    client, _, _, _ = oauth
    client_id = await _register(client)
    _, challenge = _pkce()
    marker = "\"'><script>alert(1)</script>"
    response = await client.get("/authorize", params=_request(client_id, challenge, state=marker))
    assert response.status_code == 200
    assert "<script>" not in response.text
    assert "localhost:7777" in response.text
    assert "frame-ancestors 'none'" in response.headers["content-security-policy"]
    assert response.headers["cache-control"] == "no-store"


@pytest.mark.asyncio
async def test_authorization_request_refusals(oauth):
    client, _, _, _ = oauth
    client_id = await _register(client)
    _, challenge = _pkce()

    stranger = _request(client_id, challenge, redirect_uri="https://evil.example/cb")
    response = await client.get("/authorize", params=stranger)
    assert response.status_code == 400 and "location" not in response.headers

    for extra, error in (
        ({"code_challenge_method": "plain"}, "invalid_request"),
        ({"code_challenge": ""}, "invalid_request"),
        ({"response_type": "token"}, "unsupported_response_type"),
        ({"resource": "https://other.example/mcp"}, "invalid_target"),
    ):
        response = await client.get("/authorize", params=_request(client_id, challenge, **extra))
        query = parse_qs(urlparse(response.headers["location"]).query)
        assert query["error"] == [error]
        assert query["iss"] == [BASE]


@pytest.mark.asyncio
async def test_loopback_redirect_port_may_differ(oauth):
    client, _, _, _ = oauth
    client_id = await _register(client)
    _, challenge = _pkce()
    other_port = _request(client_id, challenge, redirect_uri="http://localhost:9/callback")
    assert (await client.get("/authorize", params=other_port)).status_code == 200


@pytest.mark.asyncio
async def test_code_exchange_and_replay(oauth):
    client, db, admin, password = oauth
    client_id = await _register(client)
    exchange = await _sign_in(client, admin, password, client_id)

    for wrong, error in (
        ({"code_verifier": "x" * 50}, "invalid_grant"),
        ({"client_id": "someone-else"}, "invalid_grant"),
        ({"resource": "https://other.example/mcp"}, "invalid_target"),
    ):
        response = await client.post("/token", data=dict(exchange, **wrong))
        assert response.status_code == 400 and response.json()["error"] == error

    response = await client.post("/token", data=exchange)
    assert response.status_code == 200, response.text
    assert response.headers["cache-control"] == "no-store"
    access = response.json()["access_token"]
    assert await verify_mcp_access_token(db, access, RESOURCE) is not None
    assert await verify_mcp_access_token(db, access, "https://other.example/mcp") is None

    replay = await client.post("/token", data=exchange)
    assert replay.json()["error"] == "invalid_grant"
    assert await verify_mcp_access_token(db, access, RESOURCE) is None


@pytest.mark.asyncio
async def test_refresh_rotation_binding_and_reuse(oauth):
    client, db, admin, password = oauth
    client_id = await _register(client)
    tokens = (
        await client.post("/token", data=await _sign_in(client, admin, password, client_id))
    ).json()
    refresh = {
        "grant_type": "refresh_token",
        "refresh_token": tokens["refresh_token"],
        "client_id": client_id,
    }

    stranger = await client.post("/token", data=dict(refresh, client_id="someone-else"))
    assert stranger.json()["error"] == "invalid_grant"

    rotated = await client.post("/token", data=refresh)
    assert rotated.status_code == 200, rotated.text
    newer = rotated.json()
    assert newer["refresh_token"] != tokens["refresh_token"]

    reused = await client.post("/token", data=refresh)
    assert reused.json()["error"] == "invalid_grant"
    # The whole grant ends, the rotated token and the access tokens with it.
    after = await client.post("/token", data=dict(refresh, refresh_token=newer["refresh_token"]))
    assert after.json()["error"] == "invalid_grant"
    assert await verify_mcp_access_token(db, newer["access_token"], RESOURCE) is None


@pytest.mark.asyncio
async def test_disabled_admin_loses_access(oauth):
    client, db, admin, password = oauth
    client_id = await _register(client)
    tokens = (
        await client.post("/token", data=await _sign_in(client, admin, password, client_id))
    ).json()
    admin.is_active = False
    await db.commit()
    assert await verify_mcp_access_token(db, tokens["access_token"], RESOURCE) is None
    refreshed = await client.post(
        "/token",
        data={
            "grant_type": "refresh_token",
            "refresh_token": tokens["refresh_token"],
            "client_id": client_id,
        },
    )
    assert refreshed.json()["error"] == "invalid_grant"


@pytest.mark.asyncio
async def test_password_grant_is_gone(oauth):
    client, _, admin, password = oauth
    response = await client.post(
        "/token",
        data={"grant_type": "password", "username": admin.username, "password": password},
    )
    assert response.json()["error"] == "unsupported_grant_type"


@pytest.mark.asyncio
async def test_registration_rules(oauth):
    client, db, _, _ = oauth
    for uri in ("http://evil.example/cb", "javascript:alert(1)", "https://a.example/cb#x"):
        response = await client.post("/register", json={"redirect_uris": [uri]})
        assert response.status_code == 400, uri
    await _set(db, "mcp_oauth_open_registration", "false")
    response = await client.post("/register", json={"redirect_uris": [CALLBACK]})
    assert response.status_code == 404
    server = (await client.get("/.well-known/oauth-authorization-server")).json()
    assert "registration_endpoint" not in server


@pytest.mark.asyncio
async def test_client_id_metadata_document(oauth, monkeypatch):
    client, _, _, _ = oauth
    client_id = "https://app.example.com/client.json"

    async def fetch(url):
        return {"client_id": url, "client_name": "Doc app", "redirect_uris": [CALLBACK]}, 0

    monkeypatch.setattr(mcp_clients, "_fetch_metadata", fetch)
    _, challenge = _pkce()
    response = await client.get("/authorize", params=_request(client_id, challenge))
    assert response.status_code == 200 and "Doc app" in response.text


@pytest.mark.asyncio
@pytest.mark.parametrize("host", ["127.0.0.1", "10.0.0.5", "192.168.1.1", "169.254.169.254"])
async def test_metadata_fetch_refuses_private_addresses(host):
    with pytest.raises(mcp_clients.ClientError):
        await mcp_clients._fetch_metadata(f"https://{host}/client.json")


# ---------------------------------------------------------------------------
# The MCP endpoint itself
# ---------------------------------------------------------------------------

LIST_TOOLS = {"jsonrpc": "2.0", "id": 1, "method": "tools/list", "params": {}}
HEADERS = {"accept": "application/json, text/event-stream"}


@asynccontextmanager
async def mcp_client():
    """The mounted MCP app, started and stopped inside the test's own task."""
    mcp_app = get_mcp_app()
    async with mcp_app.router.lifespan_context(mcp_app):
        async with httpx.AsyncClient(
            transport=httpx.ASGITransport(app=mcp_app), base_url=BASE, headers=HEADERS
        ) as client:
            yield client


@pytest.mark.asyncio
async def test_challenge_tells_where_to_authorize(oauth):
    async with mcp_client() as client:
        response = await client.post("/", json=LIST_TOOLS)
        assert response.status_code == 401
        assert response.headers["www-authenticate"] == (
            f'Bearer resource_metadata="{BASE}/.well-known/oauth-protected-resource/mcp"'
        )
        junk = {"authorization": "Bearer junk"}
        response = await client.post("/", json=LIST_TOOLS, headers=junk)
        assert 'error="invalid_token"' in response.headers["www-authenticate"]


@pytest.mark.asyncio
async def test_foreign_origin_is_forbidden(oauth):
    async with mcp_client() as client:
        for origin, status in (
            ("http://evil.example", 403),
            (BASE, 401),
            ("http://localhost:6274", 401),
        ):
            response = await client.post("/", json=LIST_TOOLS, headers={"origin": origin})
            assert response.status_code == status, origin


@pytest.mark.asyncio
async def test_tools_over_http(oauth, monkeypatch):
    _, db, admin, _ = oauth
    await _set(db, "mcp_auth_mode", "bearer")
    monkeypatch.setattr(settings, "MCP_TOOLS_ENABLED", ["list_knowledge_bases", "list_documents"])
    _, token = await create_mcp_token(db, admin.id, name="t")
    auth = {"authorization": f"Bearer {token}"}

    async with mcp_client() as client:
        listed = (await client.post("/", json=LIST_TOOLS, headers=auth)).json()
        names = {tool["name"] for tool in listed["result"]["tools"]}
        assert names == {"list_knowledge_bases", "list_documents"}

        async def call(name, arguments):
            body = {
                "jsonrpc": "2.0",
                "id": 2,
                "method": "tools/call",
                "params": {"name": name, "arguments": arguments},
            }
            return (await client.post("/", json=body, headers=auth)).json()["result"]

        assert (await call("list_knowledge_bases", {}))["isError"] is False
        missing = await call("list_documents", {"knowledge_base_id": "nope"})
        assert missing["isError"] is True
        assert (await call("delete_document", {"document_id": "x"}))["isError"] is True
        assert (await call("list_knowledge_bases", {"page": 0}))["isError"] is True

        admin.is_active = False
        await db.commit()
        assert (await client.post("/", json=LIST_TOOLS, headers=auth)).status_code == 401


@pytest.mark.asyncio
async def test_whitespace_around_mcp_headers_is_ignored(oauth, monkeypatch):
    _, db, admin, _ = oauth
    await _set(db, "mcp_auth_mode", "bearer")
    monkeypatch.setattr(settings, "MCP_TOOLS_ENABLED", ["list_knowledge_bases"])
    _, token = await create_mcp_token(db, admin.id, name="t")
    revision = "2026-07-28"
    meta = {
        "io.modelcontextprotocol/protocolVersion": revision,
        "io.modelcontextprotocol/clientInfo": {"name": "t", "version": "0"},
        "io.modelcontextprotocol/clientCapabilities": {},
    }
    async with mcp_client() as client:
        response = await client.post(
            "/",
            json={
                "jsonrpc": "2.0",
                "id": 1,
                "method": "tools/call",
                "params": {"name": "list_knowledge_bases", "arguments": {}, "_meta": meta},
            },
            headers={
                "authorization": f"Bearer {token}",
                "mcp-protocol-version": revision,
                "mcp-method": "tools/call",
                "mcp-name": "  list_knowledge_bases  ",
            },
        )
        assert response.status_code == 200, response.text
        assert response.json()["result"]["isError"] is False


@pytest.mark.asyncio
@pytest.mark.parametrize("revision", ["2024-11-05", "2025-03-26", "2025-06-18", "2025-11-25"])
async def test_handshake_revisions(oauth, monkeypatch, revision):
    """Revisions before 2026-07-28: initialize, list the tools, call one."""
    _, db, admin, _ = oauth
    await _set(db, "mcp_auth_mode", "bearer")
    monkeypatch.setattr(settings, "MCP_TOOLS_ENABLED", ["list_knowledge_bases"])
    _, token = await create_mcp_token(db, admin.id, name="t")
    auth = {"authorization": f"Bearer {token}"}

    async with mcp_client() as client:

        async def rpc(method, params, headers):
            body = {"jsonrpc": "2.0", "id": 1, "method": method, "params": params}
            response = await client.post("/", json=body, headers=headers)
            assert response.status_code == 200, response.text
            return response.json()["result"]

        hello = await rpc(
            "initialize",
            {
                "protocolVersion": revision,
                "capabilities": {},
                "clientInfo": {"name": "t", "version": "0"},
            },
            auth,
        )
        assert hello["protocolVersion"] == revision
        headers = dict(auth, **{"mcp-protocol-version": revision})
        tools = await rpc("tools/list", {}, headers)
        assert [tool["name"] for tool in tools["tools"]] == ["list_knowledge_bases"]
        called = await rpc("tools/call", {"name": "list_knowledge_bases", "arguments": {}}, headers)
        assert called["isError"] is False


@pytest.mark.asyncio
async def test_client_list_shows_live_grants_only(oauth):
    client, db, admin, password = oauth
    client_id = await _register(client)
    tokens = (
        await client.post("/token", data=await _sign_in(client, admin, password, client_id))
    ).json()
    await client.post(
        "/token",
        data={
            "grant_type": "refresh_token",
            "refresh_token": tokens["refresh_token"],
            "client_id": client_id,
        },
    )
    live = await list_mcp_refresh_tokens(db, admin.id)
    assert [item.client_id for item in live] == [client_id]
