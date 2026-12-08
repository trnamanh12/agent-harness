"""Unit tests for SimpleContextProvider."""

import pytest

from harness.core.context import SimpleContextProvider


def test_context_stores_and_estimates_tokens() -> None:
    ctx = SimpleContextProvider(system_prompt="You are helpful.")
    ctx.add_message({"role": "user", "content": "Fix the bug"})
    msgs = ctx.get_messages()
    assert len(msgs) == 2
    assert msgs[0]["role"] == "system"
    assert msgs[1]["content"] == "Fix the bug"
    assert ctx.token_count() > 0


def test_context_prefers_recorded_tokens_and_bounds_messages() -> None:
    ctx = SimpleContextProvider(system_prompt="sys", max_messages=3)
    ctx.add_message({"role": "user", "content": "1"})
    ctx.add_message({"role": "assistant", "content": "2"})
    ctx.add_message({"role": "user", "content": "3"})
    msgs = ctx.get_messages()
    assert len(msgs) == 3
    assert msgs[0]["role"] == "system"
    assert msgs[-1]["content"] == "3"

    ctx.record_tokens(420)
    assert ctx.token_count() == 420


def test_context_rejects_invalid_messages() -> None:
    ctx = SimpleContextProvider()
    with pytest.raises(ValueError, match="role"):
        ctx.add_message({"content": "no role"})


async def test_simple_context_lifecycle_hooks_are_safe_noops() -> None:
    ctx = SimpleContextProvider(system_prompt="sys")
    await ctx.before_llm_call({"step": 1})
    await ctx.after_step({"step": 1, "status": "completed"})
    assert len(ctx.get_messages()) == 1
