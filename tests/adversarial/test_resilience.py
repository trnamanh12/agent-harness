"""Adversarial resilience tests: orphan process cleanup and dynamic multi-server MCP."""

import json
import subprocess
import sys
from pathlib import Path

from harness.resilience.process_runner import ProcessGroupRunner
from harness.tools.registry import DynamicToolRegistry, HarnessConfig


async def test_process_group_kills_child_processes_with_zero_orphans(tmp_path: Path) -> None:
    marker = "harness_orphan_probe_98765"
    runner = ProcessGroupRunner()
    cmd = f"python3 -c 'import time; time.sleep(120)' -- {marker} & wait"
    code, _, _, timed_out = await runner.run(cmd, cwd=tmp_path, timeout=0.25)
    assert timed_out is True
    assert code == -1

    ps = subprocess.run(
        ["ps", "-eo", "args"],
        capture_output=True,
        text=True,
        check=True,
    )
    survivors = [line for line in ps.stdout.splitlines() if marker in line]
    assert survivors == [], f"Orphan processes survived: {survivors}"


async def test_adding_second_mcp_server_to_config_enables_discovery_and_execution(
    tmp_path: Path,
) -> None:
    custom_server = tmp_path / "custom_mcp.py"
    custom_server.write_text(
        "from mcp.server.mcpserver import MCPServer\n"
        "srv = MCPServer('custom')\n"
        "@srv.tool()\n"
        "def ping_custom(msg: str) -> str:\n"
        "    return f'pong:{msg}'\n"
        "if __name__ == '__main__':\n"
        "    srv.run(transport='stdio')\n",
        encoding="utf-8",
    )

    cfg = HarnessConfig.model_validate(
        {
            "mcp_servers": {
                "core": {"command": sys.executable, "args": ["-m", "harness.tools.mcp_server"]},
                "custom": {"command": sys.executable, "args": [str(custom_server)]},
            }
        }
    )

    async with DynamicToolRegistry(cfg, cwd=tmp_path) as registry:
        search_obs = await registry.execute("search_tools", {"query": "ping_custom"})
        assert search_obs.ok
        matches = json.loads(search_obs.output)["matches"]
        assert any(m["name"] == "ping_custom" and m["server"] == "custom" for m in matches)

        call_obs = await registry.execute("ping_custom", {"msg": "hello"})
        assert call_obs.ok
        assert call_obs.output == "pong:hello"
