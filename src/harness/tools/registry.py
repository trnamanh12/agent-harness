"""Dynamic MCP tool registry with on-demand search_tools discovery."""

from __future__ import annotations

import json
import sys
from contextlib import AsyncExitStack
from pathlib import Path
from typing import Any

from pydantic import BaseModel, Field

from harness.core.schemas import ToolObservation
from harness.tools.mcp_client import McpStdioClient, mcp_tool_to_openai_schema


class McpServerConfig(BaseModel):
    """Configuration for a stdio MCP server."""

    command: str = Field(min_length=1)
    args: list[str] = Field(default_factory=list)
    env: dict[str, str] = Field(default_factory=dict)


class HarnessConfig(BaseModel):
    """Top-level configuration loaded from harness.config.json."""

    mcp_servers: dict[str, McpServerConfig] = Field(default_factory=dict)
    command_allowlist: list[str] = Field(default_factory=list)
    hooks: dict[str, Any] = Field(default_factory=dict)

    @classmethod
    def from_file(cls, path: Path | str) -> HarnessConfig:
        raw = json.loads(Path(path).read_text(encoding="utf-8"))
        return cls.model_validate(raw)


SEARCH_TOOLS_SCHEMA: dict[str, Any] = {
    "type": "function",
    "function": {
        "name": "search_tools",
        "description": (
            "Search and activate MCP tool schemas by keyword (use '' to list all tools)."
        ),
        "parameters": {
            "type": "object",
            "properties": {
                "query": {
                    "type": "string",
                    "description": (
                        "Case-insensitive keyword matching tool names/descriptions "
                        "(e.g. 'read', 'edit', 'shell', 'git', or '' for all)."
                    ),
                }
            },
            "required": ["query"],
        },
    },
}


class DynamicToolRegistry:
    """Connects to configured MCP servers and discovers/routes tools on demand."""

    def __init__(self, config: HarnessConfig, *, cwd: Path | None = None) -> None:
        self.config = config
        self.cwd = cwd
        self._stack = AsyncExitStack()
        self._clients: dict[str, McpStdioClient] = {}
        self._tool_to_server: dict[str, str] = {}
        self._tool_descriptors: dict[str, Any] = {}
        self._active_tools: set[str] = set()

    async def __aenter__(self) -> DynamicToolRegistry:
        await self.connect_all()
        return self

    async def __aexit__(self, *exc_info: object) -> None:
        await self.close()

    async def connect_all(self) -> None:
        """Connect to every MCP server in config and index their tools lazily."""
        for server_name, srv_cfg in self.config.mcp_servers.items():
            cmd = sys.executable if srv_cfg.command in {"python", "python3"} else srv_cfg.command
            client = McpStdioClient(
                command=cmd,
                args=srv_cfg.args,
                env=srv_cfg.env or None,
                cwd=self.cwd,
            )
            await self._stack.enter_async_context(client)
            self._clients[server_name] = client
            for tool in client.list_tools():
                self._tool_to_server[tool.name] = server_name
                self._tool_descriptors[tool.name] = tool

    async def close(self) -> None:
        """Close all connected MCP server sessions."""
        await self._stack.aclose()
        self._clients.clear()

    def search_tools(self, query: str) -> list[dict[str, Any]]:
        """Find tools matching query, activate their schemas, and return descriptors."""
        q = query.strip().lower()
        matches: list[dict[str, Any]] = []
        for name, tool in sorted(self._tool_descriptors.items()):
            desc = (getattr(tool, "description", "") or "").lower()
            if not q or q in name.lower() or q in desc:
                self._active_tools.add(name)
                matches.append(
                    {
                        "name": name,
                        "server": self._tool_to_server[name],
                        "description": getattr(tool, "description", "") or "",
                    }
                )
        return matches

    def list_tool_schemas(self) -> list[dict[str, Any]]:
        """Return search_tools plus any tools activated via search_tools."""
        schemas = [SEARCH_TOOLS_SCHEMA]
        for name in sorted(self._active_tools):
            tool = self._tool_descriptors.get(name)
            if tool is not None:
                schemas.append(mcp_tool_to_openai_schema(tool))
        return schemas

    async def execute(
        self,
        name: str,
        arguments: dict[str, Any],
        *,
        cwd: Path | None = None,
    ) -> ToolObservation:
        """Execute search_tools or route a tool call to its owning MCP server."""
        if name == "search_tools":
            query = str(arguments.get("query") or "")
            matches = self.search_tools(query)
            return ToolObservation(
                tool_call_id="search_tools",
                name="search_tools",
                ok=True,
                output=json.dumps({"matches": matches}),
            )

        server_name = self._tool_to_server.get(name)
        if server_name is None:
            return ToolObservation(
                tool_call_id="registry",
                name=name,
                ok=False,
                error=f"Unknown tool '{name}'. Use search_tools to discover available tools.",
            )

        args = dict(arguments)
        effective_cwd = cwd or self.cwd
        if effective_cwd is not None and "cwd" not in args:
            args["cwd"] = str(effective_cwd)
        return await self._clients[server_name].call_tool(name, args)
