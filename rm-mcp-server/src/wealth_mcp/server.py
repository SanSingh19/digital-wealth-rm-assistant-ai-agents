"""Wiring: settings, logging, backend client, tool registration, transport.

Nothing in here knows what a meeting is. That lives in tools/.
"""

from __future__ import annotations

import logging
import os
import sys

from fastmcp import FastMCP
from .tools import clients, meetings, portfolio, preferences, risk
from .config import Settings
from .http_client import BackendClient
from .tools import REGISTRARS


logger = logging.getLogger(__name__)


def configure_logging(level: str) -> None:
    """Log to stderr, always.

    On the stdio transport stdout carries the JSON-RPC frames. A stray print()
    there corrupts the protocol and the client sees a broken server with no
    obvious cause. Logging goes to stderr, and tools never print.

    Over streamable-http stdout is free, but stderr is still right: one rule in
    both transports means a debug print can never break the stdio path, which is
    the one VS Code uses.
    """
    handler = logging.StreamHandler(sys.stderr)
    handler.setFormatter(
        logging.Formatter("%(asctime)s %(levelname)-7s %(name)s %(message)s")
    )
    root = logging.getLogger()
    root.handlers.clear()
    root.addHandler(handler)
    root.setLevel(getattr(logging, level.upper(), logging.INFO))
    logging.getLogger("urllib3").setLevel(logging.WARNING)


def create_app(
    settings: Settings | None = None,
    client: BackendClient | None = None,
) -> FastMCP:
    """Build the server. Both arguments are injectable so tests need no env vars."""
    settings = settings or Settings.from_env()
    configure_logging(settings.log_level)

    backend = client or BackendClient(settings)
    app = FastMCP(
        settings.server_name,
        mask_error_details=settings.mask_error_details,
    )

    for register in REGISTRARS:
        register(app, backend, settings)

    logger.info(
        "server_ready name=%s backend=%s tools=%d",
        settings.server_name,
        settings.backend_base_url,
        len(REGISTRARS),
    )
    return app


def main() -> None:
    """Start the server on the transport the environment asks for.

    Default is stdio, deliberately: that is what VS Code and any MCP host that
    launches this as a child process expect, so an existing mcp.json keeps
    working untouched.

    Set MCP_TRANSPORT=http to run as a service instead, which is what the agent
    uses. The two cannot share one process: a stdio client waits for a JSON-RPC
    handshake on stdin and would hang against a server that is listening on a
    port.
    """
    transport = os.environ.get("MCP_TRANSPORT", "stdio").strip().lower()
    app = create_app()

    if transport in {"http", "streamable-http", "streamable_http"}:
        host = os.environ.get("MCP_HOST", "127.0.0.1")   # 0.0.0.0 only behind an ingress
        port = int(os.environ.get("MCP_PORT", "8093"))
        path = os.environ.get("MCP_PATH", "/mcp")
        logger.info("transport=streamable-http url=http://%s:%d%s", host, port, path)
        app.run(transport="streamable-http", host=host, port=port, path=path)
        return

    if transport != "stdio":
        raise SystemExit(
            f"MCP_TRANSPORT must be 'stdio' or 'http', got: {transport!r}")

    logger.info("transport=stdio")
    app.run()          # stdio, the SDK default


if __name__ == "__main__":
    main()
