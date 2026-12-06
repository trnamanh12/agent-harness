"""End-to-end test: real stdio MCP server + scripted agent fixes a Python bug."""

import json
import sys
from pathlib import Path

from harness.core.agent_loop import BoundedAgentLoop
from harness.core.openai_client import MockLLMClient
from harness.core.schemas import LLMResponse, ToolCall
from harness.core.telemetry import JsonlEventSink
from harness.tools.mcp_client import McpStdioClient, McpToolExecutor


async def test_e2e_mcp_stdio_agent_fixes_bug_and_passes_pytest(tmp_path: Path) -> None:
    (tmp_path / "math_utils.py").write_text(
        "def add(a: int, b: int) -> int:\n    return a - b\n",
        encoding="utf-8",
    )
    (tmp_path / "test_math_utils.py").write_text(
        "from math_utils import add\n\ndef test_add():\n    assert add(2, 3) == 5\n",
        encoding="utf-8",
    )

    llm = MockLLMClient(
        [
            LLMResponse(
                tool_calls=[
                    ToolCall(
                        id="call_read",
                        name="read_file",
                        arguments={"path": "math_utils.py", "start_line": 1, "end_line": 2},
                    )
                ],
                total_tokens=20,
            ),
            LLMResponse(
                tool_calls=[
                    ToolCall(
                        id="call_edit",
                        name="edit_file",
                        arguments={
                            "path": "math_utils.py",
                            "start_line": 2,
                            "end_line": 2,
                            "expected_text": "    return a - b",
                            "new_text": "    return a + b",
                        },
                    )
                ],
                total_tokens=25,
            ),
            LLMResponse(
                tool_calls=[
                    ToolCall(
                        id="call_test",
                        name="run_shell",
                        arguments={"command": f"{sys.executable} -m pytest -q"},
                    )
                ],
                total_tokens=20,
            ),
            LLMResponse(content="Fixed add() and verified tests pass.", total_tokens=15),
        ]
    )

    sink = JsonlEventSink(tmp_path / "logs" / "run.jsonl")
    try:
        async with McpStdioClient(cwd=tmp_path) as mcp_client:
            executor = McpToolExecutor(mcp_client)
            loop = BoundedAgentLoop(llm=llm, tools=executor, sink=sink)
            outcome = await loop.run("Fix the bug in math_utils.py", cwd=tmp_path)

        assert outcome["status"] == "completed"
        assert outcome["steps_used"] == 4
        assert "return a + b" in (tmp_path / "math_utils.py").read_text(encoding="utf-8")

        events = [
            json.loads(line)
            for line in (tmp_path / "logs" / "run.jsonl").read_text(encoding="utf-8").splitlines()
        ]
        tool_results = [e for e in events if e["event_type"] == "tool_result"]
        assert len(tool_results) == 3
        assert all(e["payload"]["ok"] for e in tool_results)
    finally:
        sink.close()
