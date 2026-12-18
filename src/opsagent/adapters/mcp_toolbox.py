"""ToolBox over an MCP server: the agent discovers tools at runtime instead of
having them hard-coded, so any MCP server can be plugged in."""

import json
import os
import sys
from collections.abc import AsyncIterator
from contextlib import asynccontextmanager
from typing import Any

from mcp import Client, StdioServerParameters
from mcp.server.mcpserver import MCPServer

from opsagent.domain import ToolSpec


class McpToolBox:
    def __init__(self, client: Client) -> None:
        self._client = client

    async def list_tools(self) -> list[ToolSpec]:
        listing = await self._client.list_tools()
        return [
            ToolSpec(
                name=tool.name,
                description=tool.description or "",
                schema=tool.input_schema,
                # Absent annotation = not read-only: unknown tools are refused by default.
                read_only=bool(tool.annotations and tool.annotations.read_only_hint),
            )
            for tool in listing.tools
        ]

    async def call(self, name: str, args: dict[str, Any]) -> tuple[bool, str]:
        result = await self._client.call_tool(name, args)
        if result.structured_content is not None and not result.is_error:
            return True, json.dumps(result.structured_content, separators=(",", ":"), default=str)
        text = "\n".join(getattr(block, "text", "") for block in result.content)
        return not result.is_error, text


@asynccontextmanager
async def connect(server: MCPServer | StdioServerParameters) -> AsyncIterator[McpToolBox]:
    """In-process (tests) or a subprocess over stdio (real use)."""
    async with Client(server) as client:
        yield McpToolBox(client)


def stdio_server(env: dict[str, str]) -> StdioServerParameters:
    """Launch this project's aegis-ops server as a subprocess, speaking MCP over stdio."""
    return StdioServerParameters(
        command=sys.executable,
        args=["-m", "opsagent.tools.server"],
        env={**env, "PYTHONPATH": os.pathsep.join(sys.path)},
    )
