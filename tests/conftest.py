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
