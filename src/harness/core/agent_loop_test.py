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


async def test_run_turn_uses_per_turn_max_steps_and_streams_events(tmp_path: Path) -> None:
    responses = [
        LLMResponse(tool_calls=[ToolCall(id="c1", name="ping", arguments={})], total_tokens=10),
        LLMResponse(content="Turn 1 done", total_tokens=10),
        LLMResponse(tool_calls=[ToolCall(id="c2", name="ping", arguments={})], total_tokens=10),
        LLMResponse(content="Turn 2 done", total_tokens=10),
    ]
    streamed: list[dict[str, Any]] = []
    sink = JsonlEventSink(tmp_path / "run.jsonl")
    try:
        loop = BoundedAgentLoop(
            llm=MockLLMClient(responses),
            tools=StubToolExecutor(),
            sink=sink,
            config=LoopConfig(max_steps=2, max_tokens=1000),
            event_listener=streamed.append,
        )
        out1 = await loop.run_turn("first question")
        out2 = await loop.run_turn("second question")

        assert out1["status"] == "completed"
        assert out1["turn"] == 1
        assert out1["turn_steps"] == 2
        assert out1["steps_used"] == 2

        assert out2["status"] == "completed"
        assert out2["turn"] == 2
        assert out2["turn_steps"] == 2
        assert out2["steps_used"] == 4

        event_types = [e["event_type"] for e in streamed]
        assert event_types.count("turn_started") == 2
        assert event_types.count("turn_idle") == 2
        assert "tool_call" in event_types
        assert "tool_result" in event_types
    finally:
        sink.close()


async def test_follow_up_queue_and_mid_turn_steering(tmp_path: Path) -> None:
    class SteeringAwareTools(StubToolExecutor):
        def __init__(self, loop_ref: list[BoundedAgentLoop]) -> None:
            super().__init__()
            self.loop_ref = loop_ref

        async def execute(
            self, name: str, arguments: dict[str, Any], *, cwd: Path | None = None
        ) -> ToolObservation:
            obs = await super().execute(name, arguments, cwd=cwd)
            if name == "ping" and self.loop_ref:
                self.loop_ref[0].enqueue_steering("Focus on edge cases")
            return obs

    llm = MockLLMClient(
        [
            LLMResponse(tool_calls=[ToolCall(id="c1", name="ping", arguments={})], total_tokens=10),
            LLMResponse(content="Turn 1 steered", total_tokens=10),
            LLMResponse(content="Follow-up answered", total_tokens=10),
        ]
    )
    loop_holder: list[BoundedAgentLoop] = []
    streamed: list[dict[str, Any]] = []
    sink = JsonlEventSink(tmp_path / "run.jsonl")
    try:
        loop = BoundedAgentLoop(
            llm=llm,
            tools=SteeringAwareTools(loop_holder),
            sink=sink,
            event_listener=streamed.append,
        )
        loop_holder.append(loop)
        loop.enqueue_follow_up("follow up task")
        outcomes = await loop.run_conversation("initial task")

        assert len(outcomes) == 2
        assert outcomes[0]["final_message"] == "Turn 1 steered"
        assert outcomes[1]["final_message"] == "Follow-up answered"

        second_call_msgs = llm.recorded_calls[1]["messages"]
        assert any(
            m["role"] == "user" and m["content"] == "Focus on edge cases" for m in second_call_msgs
        )
        assert any(e["event_type"] == "steering_injected" for e in streamed)
    finally:
        sink.close()
