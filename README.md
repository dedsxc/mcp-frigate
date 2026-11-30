# Frigate MCP Server

A [Model Context Protocol (MCP)](https://modelcontextprotocol.io) server for [Frigate NVR](https://frigate.video/).

All tools are read-only.

## Requirements

- Python 3.10+
- A Frigate instance reachable over HTTP

## Install

```bash
git clone https://github.com/dedsxc/mcp-frigate.git
cd mcp-frigate
python -m venv .venv && source .venv/bin/activate
pip install .
```

## Configuration

Environment variables (or a `.env` file):

| Variable | Description | Default |
| --- | --- | --- |
| `FRIGATE_URL` | Frigate base URL (`FRIGATE_FRIGATE_URL` still accepted) | `http://localhost:5000` |
| `FRIGATE_API_KEY` | Bearer token sent to Frigate | none |
| `FRIGATE_TIMEOUT` | Frigate request timeout (seconds) | `30` |
| `FRIGATE_SERVER_HOST` | HTTP bind host | `0.0.0.0` |
| `FRIGATE_SERVER_PORT` | HTTP bind port | `8000` |
| `MCP_AUTH_TOKEN` | If set, clients must send `Authorization: Bearer <token>` | none (no auth) |

Set `MCP_AUTH_TOKEN` whenever the HTTP endpoint is reachable by others.

## Run

Stdio (Claude Desktop, local clients):

```bash
frigate-mcp
```

Streamable HTTP (stateless, endpoint `/mcp`, health check `/health`):

```bash
frigate-mcp-http
```

`frigate-mcp-sse` (legacy SSE, `/sse`) is deprecated and will be removed.

Docker:

```bash
docker build -t frigate-mcp -f containers/frigate-mcp/Dockerfile .
docker run -p 8000:8000 -e FRIGATE_URL=http://frigate:5000 -e MCP_AUTH_TOKEN=change-me frigate-mcp
```

## Clients

Claude Desktop (stdio):

```json
{
  "mcpServers": {
    "frigate": {
      "command": "/path/to/mcp-frigate/.venv/bin/frigate-mcp",
      "env": { "FRIGATE_URL": "http://localhost:5000" }
    }
  }
}
```

HTTP clients (e.g. LiteLLM): URL `http://<host>:8000/mcp`, transport `http`, header `Authorization: Bearer <MCP_AUTH_TOKEN>`.

## Tools

| Tool | Description |
| --- | --- |
| `frigate_list_cameras` | Cameras with enabled flag and detect resolution/fps |
| `frigate_get_events(camera?, label?, limit=10)` | Recent detection events (limit 1-100) |
| `frigate_get_event(event_id)` | Details and media URLs of one event |
| `frigate_get_snapshot(camera, timestamp?, height=720)` | JPEG image (latest frame or recorded frame) |
| `frigate_get_recordings(camera, date?)` | Hourly recording summary for a day (`YYYY-MM-DD`, default today UTC) |
| `frigate_get_stats` | Service, detector and camera stats |
| `frigate_get_config` | Config summary: cameras, detectors, MQTT, model, version |

Camera names, labels and event ids must match `^[A-Za-z0-9_.-]+$`.

## Development

```bash
pip install -e ".[dev]"
ruff check src tests
pytest
```
