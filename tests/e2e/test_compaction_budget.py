"""E2E verification: 25-step noisy run stays under token cap with invariant prefix hash."""

from __future__ import annotations

from pathlib import Path
from typing import Any

from harness.context.compactor import ContextCompactor
from harness.context.session_context import SessionContextProvider
from harness.context.session_store import SessionStore
from harness.context.token_budget import TokenBudgetGuard
from harness.core.agent_loop import BoundedAgentLoop
from harness.core.openai_client import MockLLMClient
from harness.core.schemas import LLMResponse, LoopConfig, ToolCall, ToolObservation
from harness.core.telemetry import JsonlEventSink


class NoisyToolExecutor:
    """Stub tool executor returning ~500 tokens of output per call."""

    def list_tool_schemas(self) -> list[dict[str, Any]]:
        return [
            {
                "type": "function",
                "function": {
                    "name": "read_file",
                    "description": "Read bounded lines.",
                    "parameters": {"type": "object", "properties": {"path": {"type": "string"}}},
                },
            }
        ]

    async def execute(
        self, name: str, arguments: dict[str, Any], *, cwd: Path | None = None
    ) -> ToolObservation:
        noisy_lines = "\n".join(
            f"{i}: def noisy_worker_fn_{i}(x: int) -> int: return x + {i}" for i in range(1, 35)
        )
        return ToolObservation(tool_call_id="noisy", name=name, ok=True, output=noisy_lines)


async def test_e2e_25_step_noisy_run_compacts_and_preserves_prefix_and_goal(
    tmp_path: Path,
) -> None:
    (tmp_path / "worker.py").write_text("x = 1\n", encoding="utf-8")
    agent_dir = tmp_path / ".agent"
    agent_dir.mkdir()
    (agent_dir / "memory.md").write_text("- Always inspect `worker.py`.\n", encoding="utf-8")

    context_limit = 4_500
    guard = TokenBudgetGuard(compaction_ratio=0.70)

    async def fake_summarizer(msgs: list[dict[str, Any]]) -> str:
        return f"Compacted {len(msgs)} older messages while keeping worker.py context."

    compactor = ContextCompactor(
        budget_guard=guard, keep_recent_steps=4, summarizer=fake_summarizer
    )
    store = SessionStore(agent_dir / "sessions.db")
    sink = JsonlEventSink(tmp_path / "run.jsonl")
    goal = "Fix the noisy memory leak in worker.py"

    try:
        ctx = SessionContextProvider.start(
            store=store,
            goal=goal,
            cwd=tmp_path,
            system_prompt=LoopConfig().system_prompt,
            session_id="noisy_25",
            memory_loader=None,
        )
        ctx.budget_guard = guard
        ctx.compactor = compactor
        ctx._context_token_limit = context_limit

        observed_prompt_tokens: list[int] = []
        turn_counter = 0

        def responder(
            messages: list[dict[str, Any]], tools: list[dict[str, Any]] | None
        ) -> LLMResponse:
            nonlocal turn_counter
            turn_counter += 1
            prompt_toks = guard.count_messages(messages) + guard.count_tools(tools)
            observed_prompt_tokens.append(prompt_toks)

            if turn_counter < 25:
                return LLMResponse(
                    tool_calls=[
                        ToolCall(
                            id=f"tc_{turn_counter}",
                            name="read_file",
                            arguments={"path": "worker.py"},
                        )
                    ],
                    prompt_tokens=prompt_toks,
                    completion_tokens=15,
                    total_tokens=prompt_toks + 15,
                )
            return LLMResponse(
                content="Completed 25-step investigation.",
                prompt_tokens=prompt_toks,
                completion_tokens=10,
                total_tokens=prompt_toks + 10,
            )

        llm = MockLLMClient(responder)
        loop = BoundedAgentLoop(
            llm=llm,
            tools=NoisyToolExecutor(),
            sink=sink,
            context=ctx,
            config=LoopConfig(max_steps=30, max_tokens=500_000),
        )
        outcome = await loop.run(goal, cwd=tmp_path)

        assert outcome["status"] == "completed"
        assert outcome["steps_used"] == 25
        assert len(ctx.compaction_events) >= 1
        assert max(observed_prompt_tokens) < context_limit
        assert len(set(ctx.prefix_hashes)) == 1

        last_messages = llm.recorded_calls[-1]["messages"]
        assert any(m.get("role") == "user" and m.get("content") == goal for m in last_messages)
    finally:
        sink.close()
        store.close()
