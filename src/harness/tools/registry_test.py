"""Unit tests for HarnessConfig and DynamicToolRegistry."""

import json
from pathlib import Path

from harness.tools.registry import DynamicToolRegistry, HarnessConfig


async def test_registry_connects_searches_and_executes(tmp_path: Path) -> None:
    sample = tmp_path / "hello.txt"
    sample.write_text("world\n", encoding="utf-8")

    cfg_path = tmp_path / "harness.config.json"
    cfg_path.write_text(
        json.dumps(
            {
                "mcp_servers": {
                    "core": {"command": "python3", "args": ["-m", "harness.tools.mcp_server"]}
                }
            }
        ),
        encoding="utf-8",
    )
    cfg = HarnessConfig.from_file(cfg_path)

    async with DynamicToolRegistry(cfg, cwd=tmp_path) as registry:
        # Initially only search_tools is exposed
        initial_names = [s["function"]["name"] for s in registry.list_tool_schemas()]
        assert initial_names == ["search_tools"]

        search_obs = await registry.execute("search_tools", {"query": "read"})
        assert search_obs.ok
        assert "read_file" in search_obs.output

        # read_file is now activated in schemas
        active_names = [s["function"]["name"] for s in registry.list_tool_schemas()]
        assert "read_file" in active_names

        read_obs = await registry.execute("read_file", {"path": "hello.txt"}, cwd=tmp_path)
        assert read_obs.ok
        assert "1: world" in read_obs.output
