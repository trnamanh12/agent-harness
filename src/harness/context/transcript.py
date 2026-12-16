"""Markdown transcript projection from SessionStore checkpoints and JSONL event history."""

from __future__ import annotations

import json
import os
import re
import tempfile
from pathlib import Path
from typing import Any

from harness.context.session_store import SessionStore, SessionTrajectory, TrajectoryStep

DEFAULT_MAX_OUTPUT_CHARS = 1200

_SECRET_PATTERNS: tuple[tuple[re.Pattern[str], str], ...] = (
    (
        re.compile(r"-----BEGIN [A-Z ]*PRIVATE KEY-----[\s\S]*?-----END [A-Z ]*PRIVATE KEY-----"),
        "[REDACTED PRIVATE KEY]",
    ),
    (re.compile(r"\bsk-(?:proj-)?[A-Za-z0-9_-]{16,}\b"), "[REDACTED]"),
    (re.compile(r"\bAIza[0-9A-Za-z_-]{20,}\b"), "[REDACTED]"),
    (re.compile(r"\bgh[pousr]_[A-Za-z0-9]{20,}\b"), "[REDACTED]"),
    (re.compile(r"\bAKIA[0-9A-Z]{16}\b"), "[REDACTED]"),
    (re.compile(r"\bxox[baprs]-[0-9A-Za-z-]{10,}\b"), "[REDACTED]"),
    (re.compile(r"(?i)(Bearer\s+)[A-Za-z0-9._~+/=-]{12,}"), r"\1[REDACTED]"),
    (re.compile(r"(?i)(https?://[^:\s/]+:)([^@\s/]+)(@)"), r"\1[REDACTED]\3"),
    (
        re.compile(
            r"(?i)((?:api[_-]?key|secret|token|password|passwd|pwd|access[_-]?key|"
            r"private[_-]?key|client[_-]?secret|auth[_-]?token)"
            r"\s*[=:]\s*[\"']?)([^\s\"'\n,;]{4,})([\"']?)"
        ),
        r"\1[REDACTED]\3",
    ),
)


def redact_secrets(text: str) -> str:
    """Mask common API keys, bearer tokens, private keys, and key=value secrets."""
    if not text:
        return ""
    masked = text
    for pattern, replacement in _SECRET_PATTERNS:
        masked = pattern.sub(replacement, masked)
    return masked


def truncate_text(text: str, max_chars: int = DEFAULT_MAX_OUTPUT_CHARS) -> str:
    """Truncate text to max_chars with an explicit omission marker."""
    if max_chars < 1:
        raise ValueError("max_chars must be >= 1")
    if len(text) <= max_chars:
        return text
    omitted = len(text) - max_chars
    return f"{text[:max_chars]}\n... [truncated {omitted} chars]"


def redact_and_truncate(text: str, max_chars: int = DEFAULT_MAX_OUTPUT_CHARS) -> str:
    """Redact secrets first, then truncate to max_chars."""
    return truncate_text(redact_secrets(text), max_chars=max_chars)


def _fence_block(text: str, lang: str = "") -> str:
    """Wrap text in a Markdown fenced code block safe against inner backticks."""
    longest = 2
    for match in re.finditer(r"`+", text):
        longest = max(longest, len(match.group(0)))
    fence = "`" * max(3, longest + 1)
    return f"{fence}{lang}\n{text}\n{fence}"


def _extract_assistant_content(step: TrajectoryStep) -> str:
    for msg in step.messages:
        if msg.get("role") == "assistant":
            return str(msg.get("content") or "")
    return ""


def _format_tool_args(tc: dict[str, Any], max_chars: int) -> str:
    args = tc.get("arguments")
    if args is None and isinstance(tc.get("function"), dict):
        args = tc["function"].get("arguments")
    if args is None:
        args = tc.get("raw_arguments")
    if isinstance(args, str):
        raw = args
    else:
        raw = json.dumps(args if args is not None else {}, indent=2, default=str)
    return redact_and_truncate(raw, max_chars=max_chars)


def _match_tool_outputs(
    tool_calls: list[dict[str, Any]],
    tool_outputs: list[dict[str, Any]],
) -> list[tuple[dict[str, Any], dict[str, Any] | None]]:
    by_id: dict[str, dict[str, Any]] = {}
    for out in tool_outputs:
        tc_id = out.get("tool_call_id")
        if tc_id:
            by_id[str(tc_id)] = out

    paired: list[tuple[dict[str, Any], dict[str, Any] | None]] = []
    for idx, tc in enumerate(tool_calls):
        tc_id = str(tc.get("id") or "")
        matched = by_id.get(tc_id)
        if matched is None and idx < len(tool_outputs):
            matched = tool_outputs[idx]
        paired.append((tc, matched))
    return paired


def render_transcript_markdown(
    trajectory: SessionTrajectory,
    *,
    max_output_chars: int = DEFAULT_MAX_OUTPUT_CHARS,
) -> str:
    """Render a SessionTrajectory into a chronological Markdown Run Artifact."""
    lines: list[str] = [
        f"# Run Transcript: `{trajectory.session_id}`",
        "",
        "## Session Metadata",
        "",
        f"- **session_id:** `{trajectory.session_id}`",
        f"- **goal:** {redact_secrets(trajectory.goal)}",
        f"- **status:** `{trajectory.status}`",
        f"- **total_tokens:** {trajectory.total_tokens}",
        f"- **steps_used:** {trajectory.steps_used}",
        f"- **cwd:** `{trajectory.cwd}`",
    ]
    if trajectory.created_at:
        lines.append(f"- **created_at:** `{trajectory.created_at}`")
    if trajectory.updated_at:
        lines.append(f"- **updated_at:** `{trajectory.updated_at}`")
    if trajectory.error:
        lines.append(f"- **error:** {redact_and_truncate(trajectory.error, max_output_chars)}")

    lines.extend(["", "## Steps", ""])
    if not trajectory.steps:
        lines.append("_No steps recorded._")
        lines.append("")
    else:
        prev_total_tokens = 0
        for step in trajectory.steps:
            turn_tokens = step.turn_tokens
            if turn_tokens <= 0:
                if step.prompt_tokens or step.completion_tokens:
                    turn_tokens = step.prompt_tokens + step.completion_tokens
                elif step.total_tokens >= prev_total_tokens:
                    turn_tokens = step.total_tokens - prev_total_tokens
            prev_total_tokens = max(prev_total_tokens, step.total_tokens)

            lines.append(f"### Step {step.step_num}")
            if step.created_at:
                lines.append(f"- **timestamp:** `{step.created_at}`")
            lines.extend(
                [
                    "",
                    "#### Span: `llm_turn`",
                    "",
                    f"- **tokens:** {turn_tokens} "
                    f"(prompt={step.prompt_tokens}, completion={step.completion_tokens}, "
                    f"cumulative={step.total_tokens})",
                    f"- **duration_ms:** {step.duration_ms:.2f}",
                ]
            )
            assistant_text = _extract_assistant_content(step)
            if assistant_text:
                lines.extend(["", "**assistant:**", "", redact_secrets(assistant_text)])
            else:
                lines.extend(["", "**assistant:** _(empty)_"])

            paired_tools = _match_tool_outputs(step.tool_calls, step.tool_outputs)
            if paired_tools:
                lines.extend(["", "#### Tool Spans", ""])
                for tc, out in paired_tools:
                    tc_id = str(tc.get("id") or "unknown")
                    tc_name = str(tc.get("name") or "unknown")
                    ok_val = out.get("ok") if out is not None else None
                    ok_label = (
                        "true" if ok_val is True else ("false" if ok_val is False else "unknown")
                    )
                    tool_ms = float(out.get("duration_ms") or 0.0) if out is not None else 0.0

                    lines.append(f"- **`tool_call` `{tc_name}`** (`id={tc_id}`)")
                    lines.append("  - **arguments:**")
                    arg_block = _fence_block(_format_tool_args(tc, max_output_chars), "json")
                    lines.extend(f"    {ln}" for ln in arg_block.splitlines())

                    lines.append(
                        f"- **`tool_result` `{tc_name}`** "
                        f"(`ok={ok_label}`, `duration_ms={tool_ms:.2f}`)"
                    )
                    if out is not None:
                        if out.get("error"):
                            err_text = redact_and_truncate(
                                str(out["error"]), max_chars=max_output_chars
                            )
                            lines.append(f"  - **error:** `{err_text}`")
                        raw_output = str(out.get("output") or "")
                        if raw_output:
                            redacted_out = redact_and_truncate(
                                raw_output, max_chars=max_output_chars
                            )
                            lines.append("  - **output:**")
                            out_block = _fence_block(redacted_out, "text")
                            lines.extend(f"    {ln}" for ln in out_block.splitlines())
                        elif not out.get("error"):
                            lines.append("  - **output:** _(empty)_")
                    else:
                        lines.append("  - **output:** _(no result recorded)_")
            lines.append("")

    final_msg = trajectory.final_message
    if not final_msg and trajectory.status == "completed" and trajectory.steps:
        final_msg = _extract_assistant_content(trajectory.steps[-1])

    lines.extend(["## Final Message", ""])
    if final_msg:
        lines.append(redact_secrets(final_msg))
    elif trajectory.error:
        lines.append(f"_Run ended with `{trajectory.status}`: {redact_secrets(trajectory.error)}_")
    else:
        lines.append(f"_No final message (status=`{trajectory.status}`)._")
    lines.append("")
    return "\n".join(lines)


def write_transcript_artifact(content: str, output_path: Path | str) -> Path:
    """Atomically write Markdown transcript artifact to disk."""
    target = Path(output_path)
    target.parent.mkdir(parents=True, exist_ok=True)
    fd, tmp_name = tempfile.mkstemp(prefix=".transcript-", suffix=".tmp", dir=str(target.parent))
    tmp_path = Path(tmp_name)
    try:
        with os.fdopen(fd, "w", encoding="utf-8") as handle:
            handle.write(content)
            handle.flush()
            os.fsync(handle.fileno())
        os.replace(tmp_path, target)
    except BaseException:
        if tmp_path.exists():
            tmp_path.unlink()
        raise
    return target


def project_session_transcript(
    store: SessionStore,
    session_id: str,
    *,
    max_output_chars: int = DEFAULT_MAX_OUTPUT_CHARS,
) -> str:
    """Load a SessionTrajectory from SessionStore and render Markdown."""
    trajectory = store.load_trajectory(session_id)
    return render_transcript_markdown(trajectory, max_output_chars=max_output_chars)


def load_trajectory_from_jsonl(
    log_path: Path | str,
    *,
    run_id: str | None = None,
) -> SessionTrajectory:
    """Reconstruct a SessionTrajectory from JSONL telemetry Event History."""
    path = Path(log_path)
    if not path.is_file():
        raise FileNotFoundError(f"Telemetry log not found: {path}")

    events_by_run: dict[str, list[dict[str, Any]]] = {}
    run_order: list[str] = []
    for raw_line in path.read_text(encoding="utf-8").splitlines():
        line = raw_line.strip()
        if not line:
            continue
        record = json.loads(line)
        rid = str(record.get("run_id") or "")
        if not rid:
            continue
        if rid not in events_by_run:
            events_by_run[rid] = []
            run_order.append(rid)
        events_by_run[rid].append(record)

    if not run_order:
        raise ValueError(f"No telemetry events found in {path}")

    selected_run_id = run_id or run_order[-1]
    if selected_run_id not in events_by_run:
        raise KeyError(f"Run ID '{selected_run_id}' not found in {path}")

    records = events_by_run[selected_run_id]
    session_id = selected_run_id
    goal = ""
    cwd = ""
    status = "unknown"
    total_tokens = 0
    final_message = ""
    error = ""
    created_at = str(records[0].get("ts") or "")
    updated_at = str(records[-1].get("ts") or "")

    steps_map: dict[int, dict[str, Any]] = {}
    current_step_num = 0

    def _ensure_step(step_num: int, ts: str) -> dict[str, Any]:
        if step_num not in steps_map:
            steps_map[step_num] = {
                "step_num": step_num,
                "created_at": ts,
                "assistant_content": "",
                "prompt_tokens": 0,
                "completion_tokens": 0,
                "turn_tokens": 0,
                "total_tokens": 0,
                "duration_ms": 0.0,
                "tool_calls": [],
                "tool_outputs": [],
            }
        return steps_map[step_num]

    for rec in records:
        etype = str(rec.get("event_type") or "")
        payload = rec.get("payload") or {}
        ts = str(rec.get("ts") or "")

        if etype == "run_started":
            if payload.get("session_id"):
                session_id = str(payload["session_id"])
            goal = str(payload.get("goal") or goal)
            cwd = str(payload.get("cwd") or cwd)
        elif etype == "llm_turn":
            current_step_num = int(payload.get("step") or (current_step_num + 1))
            sdata = _ensure_step(current_step_num, ts)
            sdata["assistant_content"] = str(payload.get("content") or "")
            sdata["prompt_tokens"] = int(payload.get("prompt_tokens") or 0)
            sdata["completion_tokens"] = int(payload.get("completion_tokens") or 0)
            sdata["turn_tokens"] = int(payload.get("tokens") or 0)
            sdata["total_tokens"] = int(payload.get("total_tokens") or 0)
            sdata["duration_ms"] = float(payload.get("duration_ms") or 0.0)
            total_tokens = max(total_tokens, sdata["total_tokens"])
        elif etype == "tool_call":
            step_num = int(payload.get("step") or current_step_num or 1)
            sdata = _ensure_step(step_num, ts)
            sdata["tool_calls"].append(
                {
                    "id": payload.get("tool_call_id") or "",
                    "name": payload.get("name") or "",
                    "arguments": payload.get("arguments") or {},
                }
            )
        elif etype == "tool_result":
            step_num = int(payload.get("step") or current_step_num or 1)
            sdata = _ensure_step(step_num, ts)
            sdata["tool_outputs"].append(
                {
                    "tool_call_id": payload.get("tool_call_id") or "",
                    "name": payload.get("name") or "",
                    "ok": payload.get("ok"),
                    "output": payload.get("output") or "",
                    "error": payload.get("error"),
                    "duration_ms": float(payload.get("duration_ms") or 0.0),
                }
            )
        elif etype == "run_finished":
            status = str(payload.get("status") or status)
            total_tokens = int(payload.get("total_tokens") or total_tokens)
            final_message = str(payload.get("final_message") or "")
            error = str(payload.get("error") or "")

    ordered_steps: list[TrajectoryStep] = []
    for snum in sorted(steps_map):
        sdata = steps_map[snum]
        ordered_steps.append(
            TrajectoryStep(
                step_num=snum,
                created_at=sdata["created_at"],
                messages=[{"role": "assistant", "content": sdata["assistant_content"]}],
                tool_calls=sdata["tool_calls"],
                tool_outputs=sdata["tool_outputs"],
                prompt_tokens=sdata["prompt_tokens"],
                completion_tokens=sdata["completion_tokens"],
                turn_tokens=sdata["turn_tokens"],
                total_tokens=sdata["total_tokens"],
                duration_ms=sdata["duration_ms"],
            )
        )

    return SessionTrajectory(
        session_id=session_id,
        goal=goal,
        cwd=cwd,
        status=status,
        steps_used=len(ordered_steps),
        total_tokens=total_tokens,
        final_message=final_message,
        error=error,
        created_at=created_at,
        updated_at=updated_at,
        steps=tuple(ordered_steps),
    )
