import httpx
import pytest
import respx
from fastmcp import Client
from fastmcp.exceptions import ToolError

from frigate_mcp.server import config, mcp

API = config.api_base_url

EXPECTED_TOOLS = {
    "frigate_list_cameras",
    "frigate_get_events",
    "frigate_get_event",
    "frigate_get_snapshot",
    "frigate_get_recordings",
    "frigate_get_stats",
    "frigate_get_config",
    "frigate_get_camera_config",
}


async def test_tool_names_and_annotations():
    async with Client(mcp) as client:
        tools = await client.list_tools()

    assert {t.name for t in tools} == EXPECTED_TOOLS
    for tool in tools:
        a = tool.annotations
        assert a is not None, tool.name
        assert a.readOnlyHint is True
        assert a.destructiveHint is False
        assert a.idempotentHint is True
        assert a.openWorldHint is True


async def test_input_schema_constraints():
    async with Client(mcp) as client:
        tools = {t.name: t for t in await client.list_tools()}

    limit = tools["frigate_get_events"].inputSchema["properties"]["limit"]
    assert limit["minimum"] == 1 and limit["maximum"] == 100
    camera = tools["frigate_get_recordings"].inputSchema["properties"]["camera"]
    assert camera["pattern"] == r"^[A-Za-z0-9_.-]+$"


@respx.mock
async def test_list_cameras_happy_path():
    respx.get(f"{API}/config").mock(
        return_value=httpx.Response(
            200,
            json={"cameras": {"front_door": {"detect": {"width": 1280, "height": 720, "fps": 5}}}},
        )
    )
    async with Client(mcp) as client:
        result = await client.call_tool("frigate_list_cameras", {})

    assert result.structured_content["result"] == [
        {"name": "front_door", "enabled": True, "width": 1280, "height": 720, "fps": 5}
    ]


@respx.mock
async def test_get_event_not_found_is_actionable():
    respx.get(f"{API}/events/missing-id").mock(return_value=httpx.Response(404))
    async with Client(mcp) as client:
        with pytest.raises(ToolError, match="not found.*frigate_get_events"):
            await client.call_tool("frigate_get_event", {"event_id": "missing-id"})


@respx.mock
async def test_auth_error_is_actionable():
    respx.get(f"{API}/stats").mock(return_value=httpx.Response(401))
    async with Client(mcp) as client:
        with pytest.raises(ToolError, match="FRIGATE_API_KEY"):
            await client.call_tool("frigate_get_stats", {})


async def test_invalid_camera_name_rejected():
    async with Client(mcp) as client:
        with pytest.raises(ToolError):
            await client.call_tool("frigate_get_recordings", {"camera": "../config"})


@respx.mock
async def test_snapshot_returns_image():
    respx.get(f"{API}/front_door/latest.jpg").mock(
        return_value=httpx.Response(200, content=b"\xff\xd8\xff\xe0fakejpeg")
    )
    async with Client(mcp) as client:
        result = await client.call_tool("frigate_get_snapshot", {"camera": "front_door"})

    assert result.content[0].type == "image"
    assert result.content[0].mimeType == "image/jpeg"


@respx.mock
async def test_get_camera_config_returns_allowlisted_sections_only():
    respx.get(f"{API}/config").mock(
        return_value=httpx.Response(
            200,
            json={
                "mqtt": {"password": "SECRET_MQTT"},
                "cameras": {
                    "driveway": {
                        "enabled": True,
                        "ffmpeg": {"inputs": [{"path": "rtsp://u:SECRET_RTSP@h/s"}]},
                        "zones": {"z": {"coordinates": "0,0,1,1"}},
                        "objects": {"filters": {"car": {"mask": {"parking": {}}}}},
                        "motion": {},
                    }
                },
            },
        )
    )
    async with Client(mcp) as client:
        result = await client.call_tool("frigate_get_camera_config", {"camera": "driveway"})

    data = result.data
    assert set(data) == {"camera", "enabled", "zones", "objects", "motion"}
    assert "SECRET" not in str(data)


@respx.mock
async def test_get_camera_config_unknown_camera():
    respx.get(f"{API}/config").mock(
        return_value=httpx.Response(200, json={"cameras": {"driveway": {}}})
    )
    async with Client(mcp) as client:
        with pytest.raises(ToolError, match="not found"):
            await client.call_tool("frigate_get_camera_config", {"camera": "nope"})


@respx.mock
async def test_get_event_score_comes_from_data():
    respx.get(f"{API}/events/abc").mock(
        return_value=httpx.Response(
            200,
            json={
                "id": "abc",
                "camera": "driveway",
                "label": "person",
                "start_time": 100.0,
                "end_time": 107.0,
                "zones": [],
                "has_clip": False,
                "has_snapshot": False,
                "data": {"score": 0.909, "top_score": 0.835},
            },
        )
    )
    async with Client(mcp) as client:
        result = await client.call_tool("frigate_get_event", {"event_id": "abc"})

    assert result.structured_content["score"] == 0.835
