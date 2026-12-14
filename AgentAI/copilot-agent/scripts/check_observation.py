"""Print what the tools actually return. No model, no tokens."""

import asyncio
import json

import httpx

from app.config import load_settings
from app.tools import ClientIdResolver, HttpToolLayer, SpringBackend, ToolCall


async def main() -> None:
    settings = load_settings()
    async with httpx.AsyncClient(base_url=settings.backend_base_url,
                                 timeout=settings.backend_timeout_seconds) as http:
        resolver = ClientIdResolver(http, settings)

        def backend(rm: str):
            return SpringBackend(http, rm, resolver, settings)

        tools = HttpToolLayer(http, backend, settings)
        for name in ("get_client_profile", "get_holdings"):
            try:
                result = await tools.call(ToolCall(name, {"client_code": "CD901234"}),
                                          rm_id="1001")
            except Exception as exc:                     # noqa: BLE001
                result = {"error": str(exc)}
            print(name, "->")
            print(json.dumps(result, indent=2, default=str)[:2000])


asyncio.run(main())
