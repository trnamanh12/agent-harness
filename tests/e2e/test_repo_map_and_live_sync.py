"""Stage 4 Exit Gate E2E: live index sync and multi-file fix without full-file reads."""

from __future__ import annotations

import subprocess
import sys
from pathlib import Path
from typing import Any

from benchmarks.fixture_repo import build_fixture_repo
from benchmarks.tasks import BENCHMARK_TASKS
from harness.core.agent_loop import BoundedAgentLoop
from harness.core.openai_client import MockLLMClient
from harness.core.schemas import LLMResponse, LoopConfig, ToolCall
from harness.core.telemetry import JsonlEventSink
from harness.hooks.pipeline import HookedToolExecutor
from harness.hooks.policy import DEFAULT_ALLOWLIST, SecurityPolicy
from harness.resilience.edit_fallback import TieredEditExecutor
from harness.resilience.process_runner import ProcessGroupRunner
from harness.tools.registry import DynamicToolRegistry, HarnessConfig, McpServerConfig


async def test_e2e_live_index_sync_immediately_reflects_edit_file(tmp_path: Path) -> None:
    target = tmp_path / "calc.py"
    target.write_text(
        "\n".join(
            [
                "def alpha() -> int:",
                "    return 1",
                "",
                "def beta(x: int) -> int:",
                "    return x - 1",
                "",
            ]
        ),
        encoding="utf-8",
    )

    cfg = HarnessConfig(
        mcp_servers={
            "core": McpServerConfig(
                command=sys.executable,
                args=["-m", "harness.tools.mcp_server"],
            )
        },
        command_allowlist=list(DEFAULT_ALLOWLIST),
    )
    policy = SecurityPolicy(non_interactive=True, command_allowlist=DEFAULT_ALLOWLIST)

    async with DynamicToolRegistry(cfg, cwd=tmp_path) as registry:
        hooked = HookedToolExecutor(
            TieredEditExecutor(registry),
            policy=policy,
            runner=ProcessGroupRunner(),
        )
        # Prime the index
        await hooked.execute("search_tools", {"query": ""}, cwd=tmp_path)
        rmap_before = await hooked.execute("repo_map", {"max_tokens": 300}, cwd=tmp_path)
        assert rmap_before.ok
        assert "L4-5 def beta(x: int) -> int" in rmap_before.output

        # Edit alpha to insert 2 extra lines, shifting beta from L4-5 to L6-7
        edit_obs = await hooked.execute(
            "edit_file",
            {
                "path": "calc.py",
                "start_line": 1,
                "end_line": 2,
                "expected_text": "def alpha() -> int:\n    return 1",
                "new_text": "def alpha() -> int:\n    a = 1\n    b = 2\n    return a + b",
            },
            cwd=tmp_path,
        )
        assert edit_obs.ok, edit_obs.error

        # Immediately query read_symbol & repo_map without stale line ranges (post-Ruff lines 7-8)
        sym_after = await hooked.execute(
            "read_symbol",
            {"file_path": "calc.py", "symbol_name": "beta"},
            cwd=tmp_path,
        )
        assert sym_after.ok, sym_after.error
        assert sym_after.output == "7: def beta(x: int) -> int:\n8:     return x - 1"

        rmap_after = await hooked.execute("repo_map", {"max_tokens": 300}, cwd=tmp_path)
        assert rmap_after.ok
        assert "L7-8 def beta(x: int) -> int" in rmap_after.output


async def test_e2e_fixes_multifile_bug_using_repo_map_and_read_symbol_only(
    tmp_path: Path,
) -> None:
    repo_dir = tmp_path / "repo"
    build_fixture_repo(repo_dir)
    task = BENCHMARK_TASKS[0]  # pagination_off_by_one (pkg_core/paginator.py > 900 lines)
    assert (repo_dir / "pkg_core" / "paginator.py").read_text(encoding="utf-8").count("\n") > 900

    cfg = HarnessConfig(
        mcp_servers={
            "core": McpServerConfig(
                command=sys.executable,
                args=["-m", "harness.tools.mcp_server"],
            )
        },
        command_allowlist=list(DEFAULT_ALLOWLIST),
    )
    policy = SecurityPolicy(non_interactive=True, command_allowlist=DEFAULT_ALLOWLIST)
    sink = JsonlEventSink(tmp_path / "logs" / "stage4.jsonl")

    turns = [
        LLMResponse(tool_calls=[ToolCall(id="s1", name="search_tools", arguments={"query": ""})]),
        LLMResponse(tool_calls=[ToolCall(id="s2", name="repo_map", arguments={"max_tokens": 800})]),
        LLMResponse(
            tool_calls=[
                ToolCall(
                    id=f"s3_{idx}",
                    name="read_symbol",
                    arguments={"file_path": patch.path, "symbol_name": patch.symbol_name},
                )
                for idx, patch in enumerate(task.patches)
            ]
        ),
        LLMResponse(
            tool_calls=[
                ToolCall(
                    id=f"s4_{idx}",
                    name="edit_file",
                    arguments={
                        "path": patch.path,
                        "start_line": patch.start_line,
                        "end_line": patch.end_line,
                        "expected_text": patch.expected_text,
                        "new_text": patch.new_text,
                    },
                )
                for idx, patch in enumerate(task.patches)
            ]
        ),
        LLMResponse(
            tool_calls=[
                ToolCall(
                    id="s5",
                    name="run_shell",
                    arguments={"command": f"{sys.executable} -m pytest -q {task.test_file}"},
                )
            ]
        ),
        LLMResponse(content="Fixed multi-file pagination bug using repo_map and read_symbol."),
    ]
    llm = MockLLMClient(turns)

    class GuardedExecutor(HookedToolExecutor):
        def __init__(self, *args: Any, **kwargs: Any) -> None:
            super().__init__(*args, **kwargs)
            self.called_tools: list[str] = []

        async def execute(self, name: str, arguments: dict[str, Any], *, cwd: Path | None = None):
            self.called_tools.append(name)
            return await super().execute(name, arguments, cwd=cwd)

    try:
        async with DynamicToolRegistry(cfg, cwd=repo_dir) as registry:
            hooked = GuardedExecutor(
                TieredEditExecutor(registry),
                policy=policy,
                runner=ProcessGroupRunner(),
            )
            loop = BoundedAgentLoop(
                llm=llm,
                tools=hooked,
                sink=sink,
                config=LoopConfig(max_steps=10, max_tokens=200_000),
            )
            outcome = await loop.run(task.goal, cwd=repo_dir)

        assert outcome["status"] == "completed"
        assert "read_file" not in hooked.called_tools
        assert "repo_map" in hooked.called_tools
        assert "read_symbol" in hooked.called_tools

        res = subprocess.run(
            [sys.executable, "-m", "pytest", "-q", task.test_file],
            cwd=repo_dir,
            env={"PYTHONPATH": str(repo_dir), "PATH": "/usr/bin:/bin"},
            capture_output=True,
            text=True,
            check=False,
        )
        assert res.returncode == 0, res.stdout + res.stderr
    finally:
        sink.close()
