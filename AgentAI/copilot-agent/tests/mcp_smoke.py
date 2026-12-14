"""Throwaway: prove the agent's venv can reach the MCP server and read a client.

Delete once the live run passes, or keep it as the fastest way to tell "MCP is
down" from "the agent is broken".
"""

import asyncio
import os

from fastmcp import Client


async def main() -> None:
    url = os.environ["COPILOT_MCP_URL"]
    async with Client(url) as client:
        tools = await client.list_tools()
        print("tools:", ", ".join(sorted(tool.name for tool in tools)))

        result = await client.call_tool("get_client_profile", {"client_id": "AB345678"})
        for block in result.content:
            print(getattr(block, "text", "")[:400])


asyncio.run(main())
