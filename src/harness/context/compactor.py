"""Two-tier prompt-cache-safe context compactor."""

from __future__ import annotations

import json
from collections.abc import Awaitable, Callable
from dataclasses import dataclass
from typing import Any

from harness.context.token_budget import TokenBudgetGuard

SummarizerFn = Callable[[list[dict[str, Any]]], Awaitable[str]]


@dataclass(frozen=True)
class CompactionResult:
    """Outcome of a compaction pass over dynamic conversation history."""

    history: list[dict[str, Any]]
    tier1_applied: int
    tier2_applied: bool
    before_tokens: int
    after_tokens: int


def _split_pinned_goal_and_steps(
    history: list[dict[str, Any]],
) -> tuple[list[dict[str, Any]], list[list[dict[str, Any]]]]:
    """Separate pinned initial goal prefix from grouped assistant+tool steps."""
    pinned_head: list[dict[str, Any]] = []
    idx = 0
    while idx < len(history):
        msg = history[idx]
        pinned_head.append(msg)
        idx += 1
        if msg.get("role") == "user":
            break

    steps: list[list[dict[str, Any]]] = []
    current: list[dict[str, Any]] = []
    for msg in history[idx:]:
        role = msg.get("role")
        if role == "assistant":
            if current:
                steps.append(current)
            current = [msg]
        elif role == "tool" and current:
            current.append(msg)
        else:
            if current:
                steps.append(current)
                current = []
            steps.append([msg])
    if current:
        steps.append(current)
    return pinned_head, steps


def _extract_tool_call_meta(step_msgs: list[dict[str, Any]]) -> dict[str, dict[str, Any]]:
    meta: dict[str, dict[str, Any]] = {}
    for msg in step_msgs:
        if msg.get("role") != "assistant":
            continue
        for tc in msg.get("tool_calls") or []:
            tc_id = str(tc.get("id") or "")
            fn = tc.get("function") or {}
            raw_args = fn.get("arguments") or "{}"
            try:
                args = json.loads(raw_args) if isinstance(raw_args, str) else dict(raw_args)
            except json.JSONDecodeError:
                args = {}
            if tc_id:
                meta[tc_id] = {"name": str(fn.get("name") or ""), "args": args}
    return meta


def _build_three_line_stub(
    msg: dict[str, Any],
    call_meta: dict[str, Any] | None,
) -> str:
    """Format a compact 3-line stub preserving path/command and error codes."""
    raw = str(msg.get("content") or "")
    tool_name = str(msg.get("name") or (call_meta or {}).get("name") or "tool")
    args = (call_meta or {}).get("args") or {}
    target = str(
        args.get("path")
        or args.get("file_path")
        or args.get("command")
        or args.get("query")
        or "unknown"
    ).replace("\n", " ")[:80]

    status = "ok"
    exit_code = "none"
    err_summary = "none"
    try:
        parsed = json.loads(raw)
        if isinstance(parsed, dict):
            if "exit_code" in parsed:
                exit_code = str(parsed["exit_code"])
                if parsed["exit_code"] != 0:
                    status = "error"
            if parsed.get("error"):
                status = "error"
                err_summary = str(parsed["error"]).splitlines()[0][:60]
    except json.JSONDecodeError:
        if "error" in raw.lower()[:120] or "[ruff check]" in raw:
            status = "error"
            err_summary = raw.splitlines()[0][:60] if raw.splitlines() else "error"

    lines = raw.splitlines()
    first_line = next((ln.strip() for ln in lines if ln.strip()), "")[:80]
    return "\n".join(
        [
            f"[compacted:{tool_name}] target={target} status={status}",
            f"exit_code={exit_code} error={err_summary}",
            f"lines={len(lines)} summary={first_line}",
        ]
    )


def _deterministic_summary(older_steps: list[list[dict[str, Any]]]) -> str:
    bullets: list[str] = []
    turn_num = 1
    for step_idx, step in enumerate(older_steps, 1):
        if len(step) == 1 and step[0].get("role") == "user":
            turn_num += 1
            text = str(step[0].get("content") or "").strip().replace("\n", " ")
            bullets.append(f"- Turn {turn_num} User: {text[:100]}")
            continue
        tools_used = [str(m.get("name") or "tool") for m in step if m.get("role") == "tool"]
        if tools_used:
            bullets.append(f"- Turn {turn_num} Step {step_idx}: tools={','.join(tools_used)}")
        else:
            text = next(
                (str(m.get("content") or "").strip() for m in step if m.get("content")),
                "",
            )
            bullets.append(f"- Turn {turn_num} Step {step_idx}: {text[:80]}")
    return "\n".join(bullets[:20])


def _split_at_latest_user_turn(
    older_steps: list[list[dict[str, Any]]],
    recent_steps: list[list[dict[str, Any]]],
) -> tuple[list[list[dict[str, Any]]], dict[str, Any] | None]:
    """Preserve the current active turn's user prompt if it fell into older_steps."""
    has_recent_user = any(msg.get("role") == "user" for step in recent_steps for msg in step)
    if has_recent_user:
        return older_steps, None

    last_user_idx: int | None = None
    for idx, step in enumerate(older_steps):
        if any(msg.get("role") == "user" for msg in step):
            last_user_idx = idx
    if last_user_idx is None:
        return older_steps, None

    latest_user_msg = next(
        dict(msg) for msg in older_steps[last_user_idx] if msg.get("role") == "user"
    )
    steps_to_summarize = [step for idx, step in enumerate(older_steps) if idx != last_user_idx]
    return steps_to_summarize, latest_user_msg


class ContextCompactor:
    """Two-tier prompt-cache-safe compactor pinning static prefix, goal, and last 4 steps."""

    def __init__(
        self,
        *,
        budget_guard: TokenBudgetGuard,
        keep_recent_steps: int = 4,
        summarizer: SummarizerFn | None = None,
    ) -> None:
        if keep_recent_steps < 1:
            raise ValueError("keep_recent_steps must be >= 1")
        self.budget_guard = budget_guard
        self.keep_recent_steps = keep_recent_steps
        self.summarizer = summarizer

    async def compact(
        self,
        *,
        static_prefix: list[dict[str, Any]],
        history: list[dict[str, Any]],
        tool_schemas: list[dict[str, Any]] | None,
        context_limit: int,
    ) -> CompactionResult:
        """Apply Tier 1 (3-line stubs) and, if still over budget, Tier 2 (LLM summary)."""
        before = self.budget_guard.measure(
            static_prefix=static_prefix, history=history, tool_schemas=tool_schemas
        ).total_tokens
        if not self.budget_guard.should_compact(before, context_limit):
            return CompactionResult(
                history=[dict(m) for m in history],
                tier1_applied=0,
                tier2_applied=False,
                before_tokens=before,
                after_tokens=before,
            )

        pinned_head, steps = _split_pinned_goal_and_steps(history)
        if len(steps) <= self.keep_recent_steps:
            return CompactionResult(
                history=[dict(m) for m in history],
                tier1_applied=0,
                tier2_applied=False,
                before_tokens=before,
                after_tokens=before,
            )

        older_steps = steps[: -self.keep_recent_steps]
        recent_steps = steps[-self.keep_recent_steps :]

        # Tier 1: Zero-LLM-cost 3-line stubs for older tool outputs
        tier1_count = 0
        compacted_older: list[list[dict[str, Any]]] = []
        for step in older_steps:
            tc_meta = _extract_tool_call_meta(step)
            new_step: list[dict[str, Any]] = []
            for msg in step:
                copy_msg = dict(msg)
                content = str(copy_msg.get("content") or "")
                if copy_msg.get("role") == "tool" and not content.startswith("[compacted:"):
                    tc_id = str(copy_msg.get("tool_call_id") or "")
                    copy_msg["content"] = _build_three_line_stub(copy_msg, tc_meta.get(tc_id))
                    tier1_count += 1
                new_step.append(copy_msg)
            compacted_older.append(new_step)

        tier1_history = [
            *pinned_head,
            *(m for s in compacted_older for m in s),
            *(m for s in recent_steps for m in s),
        ]
        after_t1 = self.budget_guard.measure(
            static_prefix=static_prefix, history=tier1_history, tool_schemas=tool_schemas
        ).total_tokens

        if not self.budget_guard.should_compact(after_t1, context_limit):
            return CompactionResult(
                history=tier1_history,
                tier1_applied=tier1_count,
                tier2_applied=False,
                before_tokens=before,
                after_tokens=after_t1,
            )

        # Tier 2: Summarize older turns, preserving goal, active turn prompt, and last N steps
        steps_to_summarize, active_turn_user = _split_at_latest_user_turn(
            compacted_older, recent_steps
        )
        older_flat = [m for s in steps_to_summarize for m in s]
        summary_text = (
            await self.summarizer(older_flat)
            if self.summarizer is not None
            else _deterministic_summary(steps_to_summarize)
        )
        summary_msg = {
            "role": "assistant",
            "content": f"[Compacted History Summary]\n{summary_text.strip()}",
        }
        preserved_turn = [active_turn_user] if active_turn_user is not None else []
        tier2_history = [
            *pinned_head,
            summary_msg,
            *preserved_turn,
            *(m for s in recent_steps for m in s),
        ]
        after_t2 = self.budget_guard.measure(
            static_prefix=static_prefix, history=tier2_history, tool_schemas=tool_schemas
        ).total_tokens

        return CompactionResult(
            history=tier2_history,
            tier1_applied=tier1_count,
            tier2_applied=True,
            before_tokens=before,
            after_tokens=after_t2,
        )
