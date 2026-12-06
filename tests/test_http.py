from contextlib import asynccontextmanager

import httpx
import pytest
import respx

from frigate_mcp import server

API = server.config.api_base_url
TOKEN = "test-bearer-value"  # pragma: allowlist secret

MCP_HEADERS = {
    "Accept": "application/json, text/event-stream",
    "Content-Type": "application/json",
}

INITIALIZE = {
    "jsonrpc": "2.0",
    "id": 1,
    "method": "initialize",
    "params": {
        "protocolVersion": "2025-06-18",
        "capabilities": {},
        "clientInfo": {"name": "pytest", "version": "0"},
    },
}

LIST_CAMERAS = {
    "jsonrpc": "2.0",
    "id": 2,
    "method": "tools/call",
    "params": {"name": "frigate_list_cameras", "arguments": {}},
}

FRIGATE_CONFIG = {"cameras": {"front_door": {"detect": {"width": 1280, "height": 720, "fps": 5}}}}
EXPECTED_CAMERAS = [{"name": "front_door", "enabled": True, "width": 1280, "height": 720, "fps": 5}]


@asynccontextmanager
async def http_client():
    """Build the app like serve_http() and talk to it in-process over ASGI."""
    app = server.mcp.http_app(transport="http", stateless_http=True, json_response=True)
    async with app.lifespan(app):
        transport = httpx.ASGITransport(app=app)
        async with httpx.AsyncClient(transport=transport, base_url="http://test") as client:
            yield client


@pytest.fixture
def auth_token(monkeypatch):
    """Enable bearer auth the same way serve_http() does."""
    monkeypatch.setattr(server.config, "mcp_auth_token", TOKEN)
    server._configure_auth()
    return TOKEN


@pytest.fixture
def frigate():
    """Mock the Frigate API only; requests to the in-process ASGI app are left alone."""
    with respx.mock(base_url=API, assert_all_called=False) as mock:
        mock.get("/config").mock(return_value=httpx.Response(200, json=FRIGATE_CONFIG))
        yield mock


def bearer(token: str) -> dict[str, str]:
    return {**MCP_HEADERS, "Authorization": f"Bearer {token}"}


def assert_initialized(response: httpx.Response) -> None:
    assert response.status_code == 200
    assert response.headers["content-type"].startswith("application/json")
    body = response.json()
    assert body["id"] == 1
    assert isinstance(body["result"]["protocolVersion"], str)
    assert body["result"]["protocolVersion"]


def assert_cameras_listed(response: httpx.Response) -> None:
    assert response.status_code == 200
    body = response.json()
    assert body["id"] == 2
    result = body["result"]
    assert result["isError"] is False
    assert result["structuredContent"] == {"result": EXPECTED_CAMERAS}


# ---------------------------------------------------------------------------
# /health
# ---------------------------------------------------------------------------


async def test_health_without_auth():
    async with http_client() as client:
        response = await client.get("/health")

    assert response.status_code == 200
    assert response.json() == {"status": "ok"}


async def test_health_stays_public_with_auth(auth_token):
    async with http_client() as client:
        response = await client.get("/health")

    assert response.status_code == 200
    assert response.json() == {"status": "ok"}


# ---------------------------------------------------------------------------
# /mcp without auth
# ---------------------------------------------------------------------------


async def test_configure_auth_without_token_keeps_auth_disabled():
    server._configure_auth()
    assert server.mcp.auth is None


async def test_initialize_without_auth():
    async with http_client() as client:
        response = await client.post("/mcp", json=INITIALIZE, headers=MCP_HEADERS)

    assert_initialized(response)


async def test_tool_call_without_auth(frigate):
    async with http_client() as client:
        response = await client.post("/mcp", json=LIST_CAMERAS, headers=MCP_HEADERS)

    assert_cameras_listed(response)
    assert frigate.calls.call_count == 1


# ---------------------------------------------------------------------------
# /mcp with bearer auth
# ---------------------------------------------------------------------------


async def test_configure_auth_with_token_installs_verifier(auth_token):
    assert isinstance(server.mcp.auth, server.StaticBearerVerifier)


async def test_missing_bearer_is_rejected(auth_token):
    async with http_client() as client:
        response = await client.post("/mcp", json=INITIALIZE, headers=MCP_HEADERS)

    assert response.status_code == 401


async def test_wrong_bearer_is_rejected(auth_token, frigate):
    async with http_client() as client:
        init = await client.post("/mcp", json=INITIALIZE, headers=bearer("wrong"))
        call = await client.post("/mcp", json=LIST_CAMERAS, headers=bearer("wrong"))

    assert init.status_code == 401
    assert call.status_code == 401
    assert frigate.calls.call_count == 0


async def test_valid_bearer_is_accepted(auth_token, frigate):
    async with http_client() as client:
        init = await client.post("/mcp", json=INITIALIZE, headers=bearer(auth_token))
        call = await client.post("/mcp", json=LIST_CAMERAS, headers=bearer(auth_token))

    assert_initialized(init)
    assert_cameras_listed(call)
    assert frigate.calls.call_count == 1
