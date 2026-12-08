"""Unit tests for SessionContextProvider persistence and resume hydration."""

from __future__ import annotations

from pathlib import Path

from harness.context.session_context import SessionContextProvider
from harness.context.session_store import SessionStore
from harness.contracts.context import ContextProvider
from harness.core.agent_loop import BoundedAgentLoop
from harness.core.agent_loop_test import StubToolExecutor
from harness.core.openai_client import MockLLMClient
from harness.core.schemas import LLMResponse, LoopConfig, ToolCall
from harness.core.telemetry import JsonlEventSink


async def test_session_context_persists_and_resumes_cleanly(tmp_path: Path) -> None:
    (tmp_path / "src_ok.py").write_text("x = 1\n", encoding="utf-8")
    agent_dir = tmp_path / ".agent"
    agent_dir.mkdir()
    (agent_dir / "memory.md").write_text(
        "- Always check `src_ok.py`.\n- Dead path `missing_old.py`.\n",
        encoding="utf-8",
    )

    store = SessionStore(agent_dir / "sessions.db")
    sink = JsonlEventSink(tmp_path / "run.jsonl")
    try:
        ctx = SessionContextProvider.start(
            store=store,
            goal="Fix the issue",
            cwd=tmp_path,
            system_prompt="Base system prompt.",
            session_id="s_test",
        )
        assert isinstance(ctx, ContextProvider)
        msgs = ctx.get_messages()
        assert len(msgs) == 2
        assert "src_ok.py" in msgs[1]["content"]
        assert "missing_old.py" not in msgs[1]["content"]

        # Simulate a partial run of 2 steps that stops via max_steps=2
        partial_llm = MockLLMClient(
            [
                LLMResponse(
                    tool_calls=[ToolCall(id="tc_1", name="ping", arguments={})],
                    total_tokens=15,
                ),
                LLMResponse(
                    tool_calls=[ToolCall(id="tc_2", name="ping", arguments={})],
                    total_tokens=15,
                ),
            ]
        )
        tools1 = StubToolExecutor()
        loop1 = BoundedAgentLoop(
            llm=partial_llm,
            tools=tools1,
            sink=sink,
            context=ctx,
            config=LoopConfig(max_steps=2, system_prompt="Base system prompt."),
        )
        out1 = await loop1.run("Fix the issue", cwd=tmp_path)
        assert out1["status"] == "max_steps_exceeded"
        assert tools1.executed == ["ping", "ping"]

        # Resume the same session with max_steps=4 -> executes only step 3 and finishes
        resumed_ctx, snap = SessionContextProvider.resume(
            store=store,
            session_id="s_test",
            system_prompt="Base system prompt.",
        )
        assert snap.steps_used == 2
        assert snap.total_tokens == 30

        resume_llm = MockLLMClient([LLMResponse(content="Resumed and finished.", total_tokens=10)])
        tools2 = StubToolExecutor()
        loop2 = BoundedAgentLoop(
            llm=resume_llm,
            tools=tools2,
            sink=sink,
            context=resumed_ctx,
            config=LoopConfig(max_steps=4, system_prompt="Base system prompt."),
        )
        out2 = await loop2.run(snap.goal, cwd=tmp_path)
        assert out2["status"] == "completed"
        assert out2["steps_used"] == 3
        assert out2["total_tokens"] == 40
        assert tools2.executed == []
        sent_roles = [m["role"] for m in resume_llm.recorded_calls[0]["messages"]]
        assert sent_roles == ["system", "system", "user", "assistant", "tool", "assistant", "tool"]
    finally:
        sink.close()
        store.close()
