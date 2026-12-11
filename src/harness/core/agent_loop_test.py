"""Unit tests for BoundedAgentLoop."""

import asyncio
from pathlib import Path
from typing import Any

from harness.contracts.agent import AgentExecutor
from harness.core.agent_loop import BoundedAgentLoop
from harness.core.context import SimpleContextProvider
from harness.core.openai_client import MockLLMClient
from harness.core.schemas import LLMResponse, LoopConfig, ToolCall, ToolObservation
from harness.core.telemetry import JsonlEventSink


class StubToolExecutor:
    def __init__(self, delays: dict[str, float] | None = None) -> None:
        self.delays = delays or {}
        self.executed: list[str] = []

    def list_tool_schemas(self) -> list[dict[str, Any]]:
        return [{"type": "function", "function": {"name": "ping", "parameters": {}}}]

    async def execute(
        self, name: str, arguments: dict[str, Any], *, cwd: Path | None = None
    ) -> ToolObservation:
        if name in self.delays:
            await asyncio.sleep(self.delays[name])
        self.executed.append(name)
        return ToolObservation(tool_call_id="tmp", name=name, ok=True, output=f"ran:{name}")


async def test_loop_stops_cleanly_at_max_steps(tmp_path: Path) -> None:
    infinite_turns = [
        LLMResponse(
            tool_calls=[ToolCall(id=f"c_{i}", name="ping", arguments={})],
            total_tokens=10,
        )
        for i in range(20)
    ]
    sink = JsonlEventSink(tmp_path / "run.jsonl")
    try:
        loop = BoundedAgentLoop(
            llm=MockLLMClient(infinite_turns),
            tools=StubToolExecutor(),
            sink=sink,
            config=LoopConfig(max_steps=15, max_tokens=100_000),
        )
        assert isinstance(loop, AgentExecutor)
        result = await loop.run("loop forever")
        assert result["status"] == "max_steps_exceeded"
        assert result["steps_used"] == 15
    finally:
        sink.close()


async def test_loop_stops_at_token_budget(tmp_path: Path) -> None:
    turns = [
        LLMResponse(
            tool_calls=[ToolCall(id="c_1", name="ping", arguments={})],
            total_tokens=60,
        ),
        LLMResponse(content="should not reach"),
    ]
    sink = JsonlEventSink(tmp_path / "run.jsonl")
    try:
        loop = BoundedAgentLoop(
            llm=MockLLMClient(turns),
            tools=StubToolExecutor(),
            sink=sink,
            config=LoopConfig(max_steps=15, max_tokens=50),
        )
        result = await loop.run("spend tokens")
        assert result["status"] == "token_budget_exceeded"
        assert result["steps_used"] == 1
    finally:
        sink.close()


async def test_concurrent_tool_calls_preserve_order_and_handle_malformed_json(
    tmp_path: Path,
) -> None:
    turns = [
        LLMResponse(
            tool_calls=[
                ToolCall(id="call_slow", name="slow_tool", arguments={}),
                ToolCall(id="call_bad", name="bad_tool", parse_error="Invalid JSON: bad"),
                ToolCall(id="call_fast", name="fast_tool", arguments={}),
            ],
            total_tokens=20,
        ),
        LLMResponse(content="All done.", total_tokens=10),
    ]
    ctx = SimpleContextProvider()
    sink = JsonlEventSink(tmp_path / "run.jsonl")
    try:
        loop = BoundedAgentLoop(
            llm=MockLLMClient(turns),
            tools=StubToolExecutor(delays={"slow_tool": 0.03, "fast_tool": 0.0}),
            sink=sink,
            context=ctx,
        )
        result = await loop.run("run concurrently")
        assert result["status"] == "completed"
        assert result["final_message"] == "All done."

        tool_msgs = [m for m in ctx.get_messages() if m["role"] == "tool"]
        assert [m["tool_call_id"] for m in tool_msgs] == ["call_slow", "call_bad", "call_fast"]
        assert "Invalid JSON" in tool_msgs[1]["content"]
    finally:
        sink.close()


class RecordingContextProvider(SimpleContextProvider):
    """Test ContextProvider recording before_llm_call and after_step payloads."""

    def __init__(self) -> None:
        super().__init__(system_prompt="base")
        self.before_states: list[dict[str, Any]] = []
        self.after_records: list[dict[str, Any]] = []

    async def before_llm_call(self, state: dict[str, Any]) -> None:
        self.before_states.append(state)
        self.add_message({"role": "system", "content": f"hook-step-{state['step']}"})

    async def after_step(self, step_record: dict[str, Any]) -> None:
        self.after_records.append(step_record)


async def test_context_lifecycle_hooks_called_around_llm_and_tools(tmp_path: Path) -> None:
    turns = [
        LLMResponse(
            tool_calls=[ToolCall(id="c1", name="ping", arguments={})],
            prompt_tokens=12,
            completion_tokens=8,
            total_tokens=20,
        ),
        LLMResponse(
            content="Finished",
            prompt_tokens=15,
            completion_tokens=5,
            total_tokens=20,
        ),
    ]
    ctx = RecordingContextProvider()
    llm = MockLLMClient(turns)
    sink = JsonlEventSink(tmp_path / "run.jsonl")
    try:
        assert isinstance(ctx, SimpleContextProvider)
        loop = BoundedAgentLoop(
            llm=llm,
            tools=StubToolExecutor(),
            sink=sink,
            context=ctx,
        )
        outcome = await loop.run("check hooks", cwd=tmp_path)
        assert outcome["status"] == "completed"
        assert [s["step"] for s in ctx.before_states] == [1, 2]
        assert any(m.get("content") == "hook-step-1" for m in llm.recorded_calls[0]["messages"])
        assert len(ctx.after_records) == 2
        assert ctx.after_records[0]["status"] == "in_progress"
        assert ctx.after_records[0]["tool_calls"][0]["name"] == "ping"
        assert ctx.after_records[1]["status"] == "completed"
        assert ctx.after_records[1]["tool_calls"] == []
    finally:
        sink.close()


async def test_loop_preserves_extra_content_on_assistant_tool_calls(tmp_path: Path) -> None:
    meta = {"google": {"thought_signature": "YWJj"}}
    turns = [
        LLMResponse(
            tool_calls=[
                ToolCall(id="c1", name="ping", arguments={}, extra_content=meta),
            ],
            total_tokens=15,
        ),
        LLMResponse(content="Done", total_tokens=10),
    ]
    llm = MockLLMClient(turns)
    ctx = SimpleContextProvider()
    sink = JsonlEventSink(tmp_path / "run.jsonl")
    try:
        loop = BoundedAgentLoop(llm=llm, tools=StubToolExecutor(), sink=sink, context=ctx)
        outcome = await loop.run("preserve extra content")
        assert outcome["status"] == "completed"
        turn2_msgs = llm.recorded_calls[1]["messages"]
        assistant_msgs = [m for m in turn2_msgs if m["role"] == "assistant"]
        assert assistant_msgs[0]["tool_calls"][0]["extra_content"] == meta
    finally:
        sink.close()
