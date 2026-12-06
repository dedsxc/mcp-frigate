import pytest

from frigate_mcp import server


@pytest.fixture(autouse=True)
async def fresh_client():
    """Recreate the shared httpx client per test so respx can intercept it."""
    server._client = None
    yield
    if server._client is not None:
        await server._client.aclose()
    server._client = None


@pytest.fixture(autouse=True)
def isolated_auth(monkeypatch):
    """Start every test without HTTP auth; monkeypatch restores the originals on teardown."""
    monkeypatch.setattr(server.config, "mcp_auth_token", None)
    monkeypatch.setattr(server.mcp, "auth", None)
