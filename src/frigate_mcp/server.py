"""
Main FastMCP server implementation for Frigate NVR.

This module contains the MCP server setup and tool definitions.
All tools are read-only wrappers around the Frigate HTTP API.
"""

import hmac
import logging
import warnings
from datetime import datetime, timezone
from typing import Annotated, Any

import httpx
from fastmcp import FastMCP
from fastmcp.exceptions import ToolError
from fastmcp.server.auth import AccessToken, TokenVerifier
from fastmcp.utilities.types import Image
from mcp.types import ToolAnnotations
from pydantic import Field
from starlette.requests import Request
from starlette.responses import JSONResponse

from .config import FrigateConfig

logger = logging.getLogger("frigate_mcp")

# Initialize configuration
config = FrigateConfig()

# Create FastMCP server instance
mcp = FastMCP("frigate_mcp")

# Every tool only reads from Frigate.
READ_ONLY = ToolAnnotations(
    readOnlyHint=True,
    destructiveHint=False,
    idempotentHint=True,
    openWorldHint=True,
)

NAME_PATTERN = r"^[A-Za-z0-9_.-]+$"
DATE_PATTERN = r"^\d{4}-\d{2}-\d{2}$"

CameraName = Annotated[
    str,
    Field(
        pattern=NAME_PATTERN,
        max_length=128,
        description="Camera name as returned by frigate_list_cameras (e.g. 'front_door')",
    ),
]


# ---------------------------------------------------------------------------
# Shared HTTP client and error handling
# ---------------------------------------------------------------------------

_client: httpx.AsyncClient | None = None


def get_frigate_client() -> httpx.AsyncClient:
    """Return the shared async HTTP client for the Frigate API (created lazily)."""
    global _client
    if _client is None or _client.is_closed:
        headers = {}
        if config.api_key:
            headers["Authorization"] = f"Bearer {config.api_key}"
        _client = httpx.AsyncClient(
            base_url=config.api_base_url,
            headers=headers,
            timeout=config.timeout,
        )
    return _client


def _to_tool_error(exc: Exception, not_found: str | None = None) -> ToolError:
    """Map an httpx exception to an actionable ToolError."""
    if isinstance(exc, httpx.HTTPStatusError):
        status = exc.response.status_code
        if status == 404:
            return ToolError(not_found or "Resource not found in Frigate (HTTP 404).")
        if status in (401, 403):
            return ToolError(
                f"Frigate rejected the request (HTTP {status}). "
                "Check FRIGATE_API_KEY and the permissions of that key."
            )
        if status == 429:
            return ToolError("Frigate rate limit reached (HTTP 429). Retry later.")
        if status >= 500:
            return ToolError(f"Frigate server error (HTTP {status}). Retry later.")
        return ToolError(f"Frigate request failed (HTTP {status}).")
    if isinstance(exc, httpx.TimeoutException):
        return ToolError(
            f"Frigate did not answer within {config.timeout}s. "
            "Retry, narrow the query, or raise FRIGATE_TIMEOUT."
        )
    if isinstance(exc, httpx.ConnectError):
        return ToolError(
            f"Cannot connect to Frigate at {config.base_url}. Check FRIGATE_URL and the network."
        )
    return ToolError(f"Unexpected error talking to Frigate: {type(exc).__name__}.")


async def _get(path: str, params: dict[str, Any] | None = None, *, not_found: str | None = None):
    """GET a Frigate API path and return the response, raising ToolError on failure."""
    try:
        response = await get_frigate_client().get(path, params=params)
        response.raise_for_status()
    except (httpx.HTTPError, httpx.InvalidURL) as exc:
        raise _to_tool_error(exc, not_found) from exc
    return response


async def _get_json(path: str, params: dict[str, Any] | None = None, **kwargs) -> Any:
    response = await _get(path, params, **kwargs)
    try:
        return response.json()
    except ValueError as exc:
        raise ToolError(f"Frigate returned a non-JSON response for {path}.") from exc


def _camera_not_found(camera: str) -> str:
    return f"Camera '{camera}' not found. Use frigate_list_cameras to get valid names."


# ---------------------------------------------------------------------------
# Tools
# ---------------------------------------------------------------------------


@mcp.tool(name="frigate_list_cameras", annotations=READ_ONLY)
async def frigate_list_cameras() -> list[dict[str, Any]]:
    """
    List all cameras configured in Frigate.

    Returns:
        List of cameras with name, enabled flag and detect resolution/fps.
    """
    data = await _get_json("/config")
    cameras = []
    for camera_name, camera_config in data.get("cameras", {}).items():
        detect = camera_config.get("detect", {})
        cameras.append(
            {
                "name": camera_name,
                "enabled": camera_config.get("enabled", True),
                "width": detect.get("width"),
                "height": detect.get("height"),
                "fps": detect.get("fps"),
            }
        )
    return cameras


@mcp.tool(name="frigate_get_events", annotations=READ_ONLY)
async def frigate_get_events(
    camera: Annotated[
        str | None,
        Field(pattern=NAME_PATTERN, max_length=128, description="Filter by camera name"),
    ] = None,
    label: Annotated[
        str | None,
        Field(
            pattern=NAME_PATTERN,
            max_length=64,
            description="Filter by object label, e.g. 'person', 'car', 'dog'",
        ),
    ] = None,
    limit: Annotated[int, Field(ge=1, le=100, description="Max events to return")] = 10,
) -> list[dict[str, Any]]:
    """
    List recent detection events, newest first.

    Returns:
        List of events with id, camera, label, score, start/end time, zones and
        thumbnail URL.
        Use frigate_get_event with an id for full details.
    """
    params: dict[str, Any] = {"limit": limit}
    if camera:
        params["camera"] = camera
    if label:
        params["label"] = label

    events = await _get_json("/events", params=params)
    return [
        {
            "id": event.get("id"),
            "camera": event.get("camera"),
            "label": event.get("label"),
            "score": (event.get("data") or {}).get("top_score", event.get("top_score")),
            "start_time": event.get("start_time"),
            "end_time": event.get("end_time"),
            "has_clip": event.get("has_clip", False),
            "has_snapshot": event.get("has_snapshot", False),
            "zones": event.get("zones", []),
            "thumbnail": f"{config.base_url}/api/events/{event.get('id')}/thumbnail.jpg"
            if event.get("has_snapshot")
            else None,
        }
        for event in events
    ]


@mcp.tool(name="frigate_get_stats", annotations=READ_ONLY)
async def frigate_get_stats() -> dict[str, Any]:
    """
    Get Frigate system statistics.

    Returns:
        Service info (uptime, version, storage), detector inference speed and
        per-camera FPS metrics.
    """
    stats = await _get_json("/stats")
    service = stats.get("service", {})
    return {
        "service": {
            "uptime": service.get("uptime"),
            "version": service.get("version"),
            "storage": service.get("storage"),
        },
        "detectors": {
            name: {
                "inference_speed": s.get("inference_speed"),
                "detection_start": s.get("detection_start"),
            }
            for name, s in stats.get("detectors", {}).items()
        },
        "cameras": {
            name: {
                "camera_fps": s.get("camera_fps"),
                "process_fps": s.get("process_fps"),
                "detection_fps": s.get("detection_fps"),
            }
            for name, s in stats.get("cameras", {}).items()
        },
    }


@mcp.tool(name="frigate_get_event", annotations=READ_ONLY)
async def frigate_get_event(
    event_id: Annotated[
        str,
        Field(
            pattern=NAME_PATTERN,
            max_length=128,
            description="Event id from frigate_get_events, e.g. '1700000000.123456-abc123'",
        ),
    ],
) -> dict[str, Any]:
    """
    Get full details of one detection event.

    Returns:
        Event details (label, score, zones, duration) and media URLs
        (thumbnail, snapshot, clip).
    """
    event = await _get_json(
        f"/events/{event_id}",
        not_found=f"Event '{event_id}' not found. Use frigate_get_events to list valid ids.",
    )
    start, end = event.get("start_time"), event.get("end_time")
    return {
        "id": event.get("id"),
        "camera": event.get("camera"),
        "label": event.get("label"),
        "sub_label": event.get("sub_label"),
        "start_time": start,
        "end_time": end,
        "duration": (end - start) if end and start else None,
        "score": (event.get("data") or {}).get("top_score", event.get("top_score")),
        "zones": event.get("zones", []),
        "has_clip": event.get("has_clip", False),
        "has_snapshot": event.get("has_snapshot", False),
        "retain_indefinitely": event.get("retain_indefinitely", False),
        "media": {
            "thumbnail": f"{config.base_url}/api/events/{event_id}/thumbnail.jpg",
            "snapshot": f"{config.base_url}/api/events/{event_id}/snapshot.jpg"
            if event.get("has_snapshot")
            else None,
            "clip": f"{config.base_url}/api/events/{event_id}/clip.mp4"
            if event.get("has_clip")
            else None,
        },
    }


@mcp.tool(name="frigate_get_snapshot", annotations=READ_ONLY)
async def frigate_get_snapshot(
    camera: CameraName,
    timestamp: Annotated[
        int | None,
        Field(ge=0, description="Unix timestamp for a frame from recordings; omit for latest"),
    ] = None,
    height: Annotated[
        int,
        Field(ge=90, le=2160, description="Height in pixels of the latest frame (resized)"),
    ] = 720,
) -> Image:
    """
    Get a JPEG snapshot from a camera, returned as an image.

    Without timestamp: the latest frame, resized to `height`.
    With timestamp: the recorded frame at that time (requires recordings enabled).
    """
    if timestamp is not None:
        path = f"/{camera}/recordings/{timestamp}/snapshot.jpg"
        params = None
        not_found = (
            f"No snapshot for camera '{camera}' at {timestamp}. Check the camera name "
            "(frigate_list_cameras) and that recordings exist (frigate_get_recordings)."
        )
    else:
        path = f"/{camera}/latest.jpg"
        params = {"h": height}
        not_found = _camera_not_found(camera)

    response = await _get(path, params, not_found=not_found)
    return Image(data=response.content, format="jpeg")


@mcp.tool(name="frigate_get_recordings", annotations=READ_ONLY)
async def frigate_get_recordings(
    camera: CameraName,
    date: Annotated[
        str | None,
        Field(
            pattern=DATE_PATTERN, description="Day in YYYY-MM-DD format; defaults to today (UTC)"
        ),
    ] = None,
) -> dict[str, Any]:
    """
    Get the recording summary of a camera for one day.

    Returns:
        Hourly recording segments (hour, duration, events) and the total duration.
    """
    if not date:
        date = datetime.now(timezone.utc).strftime("%Y-%m-%d")

    summary = await _get_json(f"/{camera}/recordings/summary", not_found=_camera_not_found(camera))

    recordings = []
    for item in summary:
        if item.get("day") != date:
            continue
        # Frigate returns one entry per day with an "hours" list; older versions
        # returned flat hourly entries.
        for hour in item.get("hours", [item]):
            recordings.append(
                {
                    "day": date,
                    "hour": hour.get("hour"),
                    "duration": hour.get("duration") or 0,
                    "events": hour.get("events", 0),
                }
            )

    return {
        "camera": camera,
        "date": date,
        "recordings_count": len(recordings),
        "recordings": recordings,
        "total_duration": sum(r["duration"] for r in recordings),
    }


@mcp.tool(name="frigate_get_config", annotations=READ_ONLY)
async def frigate_get_config() -> dict[str, Any]:
    """
    Get a summary of the Frigate configuration (not the full config, which is very large).

    Returns:
        Camera names, detector names, MQTT status/host, model path and version.
    """
    config_data = await _get_json("/config")
    mqtt = config_data.get("mqtt") or {}
    return {
        "cameras": list(config_data.get("cameras", {}).keys()),
        "detectors": list(config_data.get("detectors", {}).keys()),
        "mqtt": {
            # Frigate enables MQTT by default when the section exists.
            "enabled": bool(mqtt.get("enabled", bool(mqtt))),
            "host": mqtt.get("host"),
        },
        "model": (config_data.get("model") or {}).get("path"),
        "version": config_data.get("version"),
    }


# Only the detection-related sections of a camera's config are returned. This is an
# allowlist on purpose, as a precaution: the stream (ffmpeg) and MQTT settings are not
# needed here, so they are never passed along.
CAMERA_CONFIG_SECTIONS = (
    "enabled",
    "zones",
    "objects",
    "motion",
    "detect",
    "record",
    "snapshots",
    "review",
)


@mcp.tool(name="frigate_get_camera_config", annotations=READ_ONLY)
async def frigate_get_camera_config(camera: CameraName) -> dict[str, Any]:
    """
    Get the detection-related configuration of one camera.

    Args:
        camera: Camera name as returned by frigate_list_cameras.

    Returns:
        Zones (coordinates, distances, speed_threshold, inertia, objects), object
        filters and masks, motion masks, detect, record, snapshots and review
        settings. Credentials (stream URLs, MQTT password) are never included.
    """
    cameras = (await _get_json("/config")).get("cameras", {})
    if camera not in cameras:
        raise ToolError(_camera_not_found(camera))
    camera_config = cameras[camera]
    return {
        "camera": camera,
        **{k: camera_config[k] for k in CAMERA_CONFIG_SECTIONS if k in camera_config},
    }


# ---------------------------------------------------------------------------
# HTTP server: health check, optional bearer auth, entrypoints
# ---------------------------------------------------------------------------


@mcp.custom_route("/health", methods=["GET"])
async def health(_: Request) -> JSONResponse:
    """Unauthenticated liveness endpoint for Kubernetes probes."""
    return JSONResponse({"status": "ok"})


class StaticBearerVerifier(TokenVerifier):
    """Accept a single shared bearer token (MCP_AUTH_TOKEN)."""

    def __init__(self, token: str):
        super().__init__()
        self._token = token

    async def verify_token(self, token: str) -> AccessToken | None:
        if hmac.compare_digest(token.encode(), self._token.encode()):
            return AccessToken(token=token, client_id="frigate-mcp", scopes=[])
        return None


def _configure_auth() -> None:
    if config.mcp_auth_token:
        mcp.auth = StaticBearerVerifier(config.mcp_auth_token)
        logger.info("Bearer auth enabled (MCP_AUTH_TOKEN)")
    else:
        logger.warning("MCP_AUTH_TOKEN not set: HTTP endpoint is unauthenticated")


def main():
    """Start the server in stdio mode (local MCP clients like Claude Desktop)."""
    mcp.run()


def serve_http():
    """
    Start the server with the Streamable HTTP transport (stateless, JSON responses).

    Endpoint: http://{FRIGATE_SERVER_HOST}:{FRIGATE_SERVER_PORT}/mcp
    """
    logging.basicConfig(level=logging.INFO)
    _configure_auth()
    logger.info(
        "Starting Frigate MCP (streamable HTTP) on http://%s:%s/mcp, Frigate: %s",
        config.server_host,
        config.server_port,
        config.base_url,
    )
    mcp.run(
        transport="http",
        host=config.server_host,
        port=config.server_port,
        stateless_http=True,
        json_response=True,
    )


def serve_sse():
    """Deprecated: legacy SSE transport. Use serve_http (frigate-mcp-http) instead."""
    logging.basicConfig(level=logging.INFO)
    warnings.warn(
        "SSE transport is deprecated and will be removed; use frigate-mcp-http (/mcp).",
        DeprecationWarning,
        stacklevel=2,
    )
    logger.warning("SSE transport is deprecated; use frigate-mcp-http (/mcp)")
    _configure_auth()
    mcp.run(transport="sse", host=config.server_host, port=config.server_port)


if __name__ == "__main__":
    main()
