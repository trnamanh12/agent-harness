"""Stdio MCP client wrapper and ToolExecutor adapter."""

from __future__ import annotations

import os
import sys
from contextlib import AsyncExitStack
from pathlib import Path
from typing import Any

from mcp import ClientSession
from mcp.client.stdio import StdioServerParameters, stdio_client

from harness.core.schemas import ToolObservation


def mcp_tool_to_openai_schema(tool: Any) -> dict[str, Any]:
    """Convert an MCP Tool descriptor into an OpenAI function-calling schema."""
    parameters = getattr(tool, "inputSchema", None) or {"type": "object", "properties": {}}
    return {
        "type": "function",
        "function": {
            "name": tool.name,
            "description": getattr(tool, "description", "") or "",
            "parameters": parameters,
        },
    }


def _extract_result_text(result: Any) -> str:
    content = getattr(result, "content", None) or []
    parts: list[str] = []
    for item in content:
        text = getattr(item, "text", None)
        if text is not None:
            parts.append(text)
        else:
            parts.append(str(item))
    return "\n".join(parts)


class McpStdioClient:
    """Manages a stdio connection to an MCP server subprocess."""

    def __init__(
        self,
        command: str = sys.executable,
        args: list[str] | None = None,
        *,
        env: dict[str, str] | None = None,
        cwd: Path | None = None,
    ) -> None:
        self.command = command
        self.args = args if args is not None else ["-m", "harness.tools.mcp_server"]
        self.env = env
        self.cwd = cwd
        self._stack = AsyncExitStack()
        self._session: ClientSession | None = None
        self._tools: list[Any] = []

    async def __aenter__(self) -> McpStdioClient:
        await self.connect()
        return self

    async def __aexit__(self, *exc_info: object) -> None:
        await self.close()

    async def connect(self) -> list[Any]:
        """Spawn the MCP server over stdio, initialize session, and cache tools."""
        merged_env = dict(os.environ)
        if self.env:
            merged_env.update(self.env)
        if self.cwd is not None:
            merged_env["HARNESS_CWD"] = str(self.cwd)

        params = StdioServerParameters(
            command=self.command,
            args=self.args,
            env=merged_env,
            cwd=str(self.cwd) if self.cwd else None,
        )
        read_stream, write_stream = await self._stack.enter_async_context(stdio_client(params))
        self._session = await self._stack.enter_async_context(
            ClientSession(read_stream, write_stream)
        )
        await self._session.initialize()
        listed = await self._session.list_tools()
        self._tools = list(getattr(listed, "tools", []) or [])
        return self._tools

    async def close(self) -> None:
        """Close the MCP session and stdio subprocess."""
        await self._stack.aclose()
        self._session = None

    def list_tools(self) -> list[Any]:
        """Return cached MCP tool descriptors."""
        return list(self._tools)

    async def call_tool(self, name: str, arguments: dict[str, Any]) -> ToolObservation:
        """Invoke a tool on the connected MCP server."""
        if self._session is None:
            raise RuntimeError("McpStdioClient is not connected")
        result = await self._session.call_tool(name, arguments)
        text = _extract_result_text(result)
        is_error = bool(getattr(result, "isError", False))
        return ToolObservation(
            tool_call_id="mcp",
            name=name,
            ok=not is_error,
            output="" if is_error else text,
            error=text if is_error else None,
        )


class McpToolExecutor:
    """Adapts McpStdioClient to BoundedAgentLoop's ToolExecutor protocol."""

    def __init__(self, client: McpStdioClient) -> None:
        self.client = client

    def list_tool_schemas(self) -> list[dict[str, Any]]:
        return [mcp_tool_to_openai_schema(t) for t in self.client.list_tools()]

    async def execute(
        self,
        name: str,
        arguments: dict[str, Any],
        *,
        cwd: Path | None = None,
    ) -> ToolObservation:
        args = dict(arguments)
        if cwd is not None and "cwd" not in args:
            args["cwd"] = str(cwd)
        return await self.client.call_tool(name, args)
