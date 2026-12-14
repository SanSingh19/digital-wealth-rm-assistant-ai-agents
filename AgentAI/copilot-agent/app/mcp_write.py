"""The write path: agent -> MCP server (HTTP) -> Spring Boot.

The agent never calls Spring Boot's write endpoints. It calls the MCP tool, and
the MCP server is the only component that knows those endpoints exist.

Transport is Streamable HTTP, so the MCP server is a service with its own logs
and its own lifecycle. No per-call Python startup, no sidecar in the agent's
container.
"""
from __future__ import annotations

import json
import logging
import os
from typing import Any

from fastmcp import Client

log = logging.getLogger("mcp")

# Only these may be executed through this module. A name that is not here is
# refused before any network call, so a crafted payload cannot reach a read tool
# by way of the write path.
EXECUTABLE = {"schedule_meeting", "update_preferences"}

CALL_TIMEOUT_SECONDS = 90


class McpUnavailable(RuntimeError):
    """The server could not be reached, or the tool refused the call."""


def _url() -> str:
    url = os.environ.get("COPILOT_MCP_URL", "").strip()
    if not url:
        raise McpUnavailable(
            "COPILOT_MCP_URL is not set, so the write path has no server")
    return url


def _payload_of(result: Any) -> dict[str, Any]:
    """Read the tool's dict out of whatever shape this FastMCP version returns.

    The SDK renamed fields between minors (inputSchema to input_schema,
    isError to is_error), so the result is probed rather than assumed. Guessing
    here is what produces "it worked in one place and not another".
    """
    failed = getattr(result, "is_error", None)
    if failed is None:
        failed = getattr(result, "isError", False)
    content = getattr(result, "content", None) or []

    if failed:
        detail = "; ".join(
            text for text in (getattr(block, "text", "") for block in content) if text)
        raise McpUnavailable(detail or "the MCP tool returned an error")

    for block in content:
        text = getattr(block, "text", None)
        if text:
            try:
                return json.loads(text)
            except json.JSONDecodeError:
                return {"status": "ok", "message": text}

    # Some versions expose a parsed payload directly.
    data = getattr(result, "data", None)
    if isinstance(data, dict):
        return data

    return {"status": "ok", "message": str(result)}

async def call_tool(name: str, arguments: dict[str, Any]) -> dict[str, Any]:
    """Call any registered MCP tool by name.

    No allowlist here, deliberately: this is the transport, not the policy. The
    write guard stays in call_write below, so a crafted payload cannot reach a
    read tool "by way of the write path" simply because this function is wider.
    """
    url = _url()
    log.info("mcp_call name=%s url=%s", name, url)
    try:
        async with Client(url) as client:
            result = await client.call_tool(name, arguments)
        return _payload_of(result)
    except McpUnavailable:
        raise
    except Exception as failed:                       # noqa: BLE001
        raise McpUnavailable(
            f"could not reach the MCP server at {url}: {failed}") from failed


async def call_write(name: str, arguments: dict[str, Any]) -> dict[str, Any]:
    """Execute one write tool through MCP. Raises McpUnavailable on failure."""
    if name not in EXECUTABLE:
        raise McpUnavailable(f"{name} is not an executable tool")
    return await call_tool(name, arguments)
