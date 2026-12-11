"""End-to-end verification of the topic-research skill, MCP tools, SSRF guard, and report write."""

from __future__ import annotations

import json
import sys
from pathlib import Path

from harness.context.session_context import SessionContextProvider
from harness.context.session_store import SessionStore
from harness.core.agent_loop import BoundedAgentLoop
from harness.core.openai_client import MockLLMClient
from harness.core.schemas import LLMResponse, LoopConfig, ToolCall
from harness.core.skills import SkillLoader
from harness.core.telemetry import JsonlEventSink
from harness.hooks.pipeline import HookedToolExecutor
from harness.hooks.policy import DEFAULT_ALLOWLIST, SecurityPolicy
from harness.resilience.edit_fallback import TieredEditExecutor
from harness.resilience.process_runner import ProcessGroupRunner
from harness.tools.registry import DynamicToolRegistry, HarnessConfig, McpServerConfig


async def test_e2e_topic_research_workflow_discovers_tools_blocks_ssrf_and_writes_report(
    tmp_path: Path,
) -> None:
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
    llm = MockLLMClient(
        [
            LLMResponse(
                tool_calls=[ToolCall(id="r1", name="search_tools", arguments={"query": ""})],
                total_tokens=20,
            ),
            LLMResponse(
                tool_calls=[
                    ToolCall(
                        id="r2",
                        name="fetch_url",
                        arguments={"url": "http://127.0.0.1:8080/internal"},
                    )
                ],
                total_tokens=25,
            ),
            LLMResponse(
                tool_calls=[
                    ToolCall(
                        id="r3",
                        name="write_file",
                        arguments={
                            "path": "research_report.md",
                            "content": "# Free-Threading Report\n\nSummary with citations.\n",
                        },
                    )
                ],
                total_tokens=30,
            ),
            LLMResponse(
                content="Saved research_report.md in workspace.",
                total_tokens=15,
            ),
        ]
    )

    loop_cfg = LoopConfig(max_steps=10, max_tokens=50_000)
    store = SessionStore(tmp_path / ".agent" / "sessions.db")
    sink = JsonlEventSink(tmp_path / "logs" / "research.jsonl")
    try:
        ctx = SessionContextProvider.start(
            store=store,
            goal="Research Python 3.13 free-threading and write research_report.md",
            cwd=tmp_path,
            system_prompt=loop_cfg.system_prompt,
        )
        async with DynamicToolRegistry(cfg, cwd=tmp_path) as registry:
            hooked = HookedToolExecutor(
                TieredEditExecutor(registry),
                policy=policy,
                runner=ProcessGroupRunner(),
            )
            loop = BoundedAgentLoop(
                llm=llm,
                tools=hooked,
                sink=sink,
                context=ctx,
                config=loop_cfg,
                skill_loader=SkillLoader(Path("skills")),
            )
            outcome = await loop.run(
                "Research Python 3.13 free-threading and write research_report.md",
                cwd=tmp_path,
            )

        assert outcome["status"] == "completed"
        first_call_msgs = llm.recorded_calls[0]["messages"]
        assert any("Topic Research Workflow" in str(m.get("content")) for m in first_call_msgs)

        # Turn 2 must expose web_search, fetch_url, and write_file schemas after search_tools.
        turn2_tool_names = {t["function"]["name"] for t in llm.recorded_calls[1]["tools"]}
        assert {"web_search", "fetch_url", "write_file"} <= turn2_tool_names

        # SSRF fetch_url call must be blocked by SecurityPolicy and returned cleanly as error JSON.
        turn3_msgs = llm.recorded_calls[2]["messages"]
        ssrf_tool_msg = next(m for m in turn3_msgs if m.get("tool_call_id") == "r2")
        assert "Blocked SSRF" in json.loads(ssrf_tool_msg["content"])["error"]

        report_file = tmp_path / "research_report.md"
        assert report_file.is_file()
        assert "Free-Threading Report" in report_file.read_text(encoding="utf-8")
    finally:
        sink.close()
        store.close()
