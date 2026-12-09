"""Unit tests for TokenBudgetGuard."""

from __future__ import annotations

from harness.context.token_budget import TokenBudgetGuard


def test_token_budget_counts_messages_tools_and_prefix_hash() -> None:
    guard = TokenBudgetGuard(compaction_ratio=0.70)
    prefix = [
        {"role": "system", "content": "Base instructions."},
        {"role": "system", "content": "Repo memory."},
    ]
    history = [
        {"role": "user", "content": "Fix bug in app.py"},
        {"role": "assistant", "content": "Reading file..."},
    ]
    tools = [
        {"type": "function", "function": {"name": "read_file", "parameters": {}}},
        {"type": "function", "function": {"name": "edit_file", "parameters": {}}},
    ]

    b1 = guard.measure(static_prefix=prefix, history=history, tool_schemas=tools)
    assert b1.prefix_tokens > 0
    assert b1.history_tokens > 0
    assert b1.tool_tokens > 0
    assert b1.total_tokens == b1.prefix_tokens + b1.history_tokens + b1.tool_tokens

    # Mutating history does not change static prefix_hash
    b2 = guard.measure(
        static_prefix=prefix,
        history=[{"role": "user", "content": "Compacted"}],
        tool_schemas=list(reversed(tools)),
    )
    assert b1.prefix_hash == b2.prefix_hash


def test_should_compact_at_70_percent() -> None:
    guard = TokenBudgetGuard(compaction_ratio=0.70)
    assert not guard.should_compact(699, 1000)
    assert guard.should_compact(700, 1000)
    assert guard.should_compact(850, 1000)
