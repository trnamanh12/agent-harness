"""Unit tests for Two-Tier ContextCompactor."""

from __future__ import annotations

import json
from typing import Any

from harness.context.compactor import ContextCompactor
from harness.context.token_budget import TokenBudgetGuard


def _make_step(idx: int, output_text: str) -> list[dict[str, Any]]:
    tc_id = f"tc_{idx}"
    return [
        {
            "role": "assistant",
            "content": "",
            "tool_calls": [
                {
                    "id": tc_id,
                    "type": "function",
                    "function": {
                        "name": "read_file",
                        "arguments": json.dumps({"path": f"src/mod_{idx}.py"}),
                    },
                }
            ],
        },
        {"role": "tool", "tool_call_id": tc_id, "name": "read_file", "content": output_text},
    ]


async def test_tier1_replaces_older_tool_outputs_with_3_line_stubs() -> None:
    guard = TokenBudgetGuard(compaction_ratio=0.70)
    compactor = ContextCompactor(budget_guard=guard, keep_recent_steps=4)
    prefix = [{"role": "system", "content": "Static system"}]
    history: list[dict[str, Any]] = [{"role": "user", "content": "Original goal"}]
    noisy = "\n".join(f"{i}: def f_{i}(): return {i}" for i in range(1, 80))
    for i in range(1, 8):
        history.extend(_make_step(i, noisy if i <= 3 else "short"))

    res = await compactor.compact(
        static_prefix=prefix,
        history=history,
        tool_schemas=None,
        context_limit=1500,
    )
    assert res.tier1_applied == 3
    assert res.tier2_applied is False
    assert res.after_tokens < res.before_tokens
    assert res.history[0]["content"] == "Original goal"

    compacted_tools = [
        m for m in res.history if m.get("role") == "tool" and m["content"].startswith("[compacted:")
    ]
    assert len(compacted_tools) == 3
    for stub in compacted_tools:
        assert len(stub["content"].splitlines()) == 3
        assert "target=src/mod_" in stub["content"]


async def test_tier2_summarizes_when_tier1_still_over_budget() -> None:
    guard = TokenBudgetGuard(compaction_ratio=0.70)
    called = 0

    async def fake_summarizer(msgs: list[dict[str, Any]]) -> str:
        nonlocal called
        called += 1
        return f"Summarized {len(msgs)} older messages."

    compactor = ContextCompactor(
        budget_guard=guard, keep_recent_steps=4, summarizer=fake_summarizer
    )
    prefix = [{"role": "system", "content": "Static system"}]
    history: list[dict[str, Any]] = [{"role": "user", "content": "Pinned original goal"}]
    for i in range(1, 15):
        history.extend(_make_step(i, "x" * 200))

    res = await compactor.compact(
        static_prefix=prefix,
        history=history,
        tool_schemas=None,
        context_limit=600,
    )
    assert called == 1
    assert res.tier2_applied is True
    assert res.history[0]["content"] == "Pinned original goal"
    assert "[Compacted History Summary]" in res.history[1]["content"]
    # Last 4 steps (8 messages) + goal (1) + summary (1) = 10 messages
    assert len(res.history) == 10


async def test_tier2_preserves_active_turn_user_prompt_across_multi_turn_boundary() -> None:
    guard = TokenBudgetGuard(compaction_ratio=0.70)
    compactor = ContextCompactor(budget_guard=guard, keep_recent_steps=2)
    prefix = [{"role": "system", "content": "Static system"}]
    history: list[dict[str, Any]] = [
        {"role": "user", "content": "Turn 1 initial goal"},
        *_make_step(1, "x" * 180),
        {"role": "user", "content": "Turn 2 active prompt"},
        *_make_step(2, "y" * 180),
        *_make_step(3, "z" * 180),
        *_make_step(4, "w" * 180),
    ]

    res = await compactor.compact(
        static_prefix=prefix,
        history=history,
        tool_schemas=None,
        context_limit=450,
    )
    assert res.tier2_applied is True
    assert res.history[0]["content"] == "Turn 1 initial goal"
    assert "[Compacted History Summary]" in res.history[1]["content"]
    assert res.history[2] == {"role": "user", "content": "Turn 2 active prompt"}
    # Recent 2 steps (steps 3 and 4 -> 4 messages) preserved after Turn 2 prompt
    assert len(res.history) == 7
