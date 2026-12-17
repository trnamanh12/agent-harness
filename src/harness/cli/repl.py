"""Interactive CLI REPL with collision-free approval prompts and streamed turn events."""

from __future__ import annotations

import asyncio
import json
import select
import sys
import threading
from pathlib import Path
from typing import Any, TextIO

from harness.context.session_context import SessionContextProvider
from harness.context.session_store import SessionStore
from harness.core.agent_loop import BoundedAgentLoop


class ReplInputCoordinator:
    """Single-owner stdin/stdout coordinator preventing REPL vs approval-prompt races."""

    def __init__(
        self,
        *,
        stdin: TextIO | None = None,
        stdout: TextIO | None = None,
        enable_mid_turn_input: bool | None = None,
    ) -> None:
        self.stdin: TextIO = stdin or sys.stdin
        self.stdout: TextIO = stdout or sys.stdout
        self._stdin_lock = threading.Lock()
        self._output_lock = threading.Lock()
        self._stop_reader = threading.Event()
        self._reader_thread: threading.Thread | None = None

        if enable_mid_turn_input is None:
            self.enable_mid_turn_input = bool(hasattr(self.stdin, "isatty") and self.stdin.isatty())
        else:
            self.enable_mid_turn_input = enable_mid_turn_input

    def write_line(self, text: str) -> None:
        """Write a line to stdout synchronized with approval prompts."""
        with self._output_lock:
            self.stdout.write(text + "\n")
            self.stdout.flush()

    def approval_callback(self, tool_name: str, arguments: dict[str, Any], reason: str) -> bool:
        """Prompt user for [y/N] tool approval while holding exclusive stdin ownership."""
        with self._stdin_lock:
            with self._output_lock:
                self.stdout.write(
                    f"[APPROVAL REQUIRED] {tool_name} ({reason})\nArgs: {arguments}\nAllow? [y/N]: "
                )
                self.stdout.flush()
            answer = self.stdin.readline().strip().lower()
            return answer in {"y", "yes"}

    async def read_prompt(self, prompt_label: str = "you> ") -> str | None:
        """Read one user prompt line when the agent loop is idle."""

        def _read_blocking() -> str | None:
            with self._stdin_lock:
                with self._output_lock:
                    self.stdout.write(prompt_label)
                    self.stdout.flush()
                line = self.stdin.readline()
                if line == "":
                    return None
                return line.rstrip("\r\n")

        return await asyncio.to_thread(_read_blocking)

    def start_mid_turn_reader(
        self,
        loop: BoundedAgentLoop,
        *,
        event_loop: asyncio.AbstractEventLoop,
    ) -> None:
        """Start background stdin reader for follow-up/steering when stdin is a real TTY/fd."""
        if not self.enable_mid_turn_input:
            return
        try:
            fd = self.stdin.fileno()
        except (AttributeError, OSError, ValueError):
            return

        self._stop_reader.clear()

        def _pump() -> None:
            while not self._stop_reader.is_set():
                if not self._stdin_lock.acquire(blocking=False):
                    self._stop_reader.wait(0.05)
                    continue
                try:
                    ready, _, _ = select.select([fd], [], [], 0.05)
                    if not ready:
                        continue
                    line = self.stdin.readline()
                    if line == "":
                        return
                    text = line.strip()
                    if not text:
                        continue
                    if text.startswith("/steer "):
                        msg = text[len("/steer ") :].strip()
                        if msg:
                            event_loop.call_soon_threadsafe(loop.enqueue_steering, msg)
                    else:
                        event_loop.call_soon_threadsafe(loop.enqueue_follow_up, text)
                finally:
                    self._stdin_lock.release()

        self._reader_thread = threading.Thread(target=_pump, daemon=True)
        self._reader_thread.start()

    def stop_mid_turn_reader(self) -> None:
        """Stop background mid-turn stdin reader and join briefly."""
        self._stop_reader.set()
        if self._reader_thread is not None:
            self._reader_thread.join(timeout=0.5)
            self._reader_thread = None


def render_stream_event(event: dict[str, Any], coordinator: ReplInputCoordinator) -> None:
    """Format and print streamed BoundedAgentLoop turn events."""
    etype = str(event.get("event_type") or "")
    payload = event.get("payload") or {}
    if etype == "steering_injected":
        coordinator.write_line(f"[steer] {payload.get('message', '')}")
    elif etype == "llm_turn":
        content = str(payload.get("content") or "").strip()
        if content:
            coordinator.write_line(content)
    elif etype == "tool_call":
        args_str = json.dumps(payload.get("arguments") or {}, default=str)
        if len(args_str) > 120:
            args_str = args_str[:117] + "..."
        coordinator.write_line(f"[tool] {payload.get('name')}({args_str})")
    elif etype == "tool_result":
        name = payload.get("name")
        if payload.get("ok"):
            coordinator.write_line(f"[result] {name} ok ({payload.get('duration_ms', 0)}ms)")
        else:
            coordinator.write_line(f"[result] {name} error={payload.get('error', 'failed')}")
    elif etype == "turn_idle":
        coordinator.write_line(
            f"[idle | turn={payload.get('turn')} status={payload.get('status')} "
            f"steps={payload.get('steps_used')} tokens={payload.get('total_tokens')}]"
        )


def _print_help(coordinator: ReplInputCoordinator) -> None:
    coordinator.write_line(
        "Commands:\n"
        "  /help              Show this help message\n"
        "  /status            Show current session ID, turn count, steps, and tokens\n"
        "  /fork [new_id]     Fork current session into a new branch\n"
        "  /steer <message>   Inject mid-turn steering while a turn is running\n"
        "  /exit | /quit      Exit the interactive session"
    )


async def run_repl_loop(
    *,
    loop: BoundedAgentLoop,
    store: SessionStore,
    context_provider: SessionContextProvider,
    system_prompt: str,
    cwd: Path,
    coordinator: ReplInputCoordinator,
    initial_prompt: str | None = None,
) -> list[dict[str, Any]]:
    """Run an interactive multi-turn REPL over a persistent SessionStore thread."""
    outcomes: list[dict[str, Any]] = []
    active_ctx = context_provider
    coordinator.write_line(
        f"[session={active_ctx.session_id} cwd={cwd}] Type /help for commands, /exit to quit."
    )

    if initial_prompt and initial_prompt.strip():
        loop.enqueue_follow_up(initial_prompt)

    ev_loop = asyncio.get_running_loop()

    def _on_event(event: dict[str, Any]) -> None:
        render_stream_event(event, coordinator)

    while True:
        if not loop.follow_up_queue.empty():
            raw_input: str | None = loop.follow_up_queue.get_nowait()
        else:
            raw_input = await coordinator.read_prompt()

        if raw_input is None:
            break
        text = raw_input.strip()
        if not text:
            continue

        if text in {"/exit", "/quit"}:
            break
        if text == "/help":
            _print_help(coordinator)
            continue
        if text == "/status":
            snap = store.load_session(active_ctx.session_id)
            parent_info = f" parent={snap.parent_session_id}" if snap.parent_session_id else ""
            coordinator.write_line(
                f"[status] session={snap.session_id} turns={snap.turn_count} "
                f"steps={snap.steps_used} tokens={snap.total_tokens} status={snap.status}"
                f"{parent_info}"
            )
            continue
        if text == "/fork" or text.startswith("/fork "):
            new_id = text[len("/fork") :].strip() or None
            forked_ctx, snap = SessionContextProvider.fork(
                store=store,
                source_session_id=active_ctx.session_id,
                system_prompt=system_prompt,
                new_session_id=new_id,
            )
            old_id = active_ctx.session_id
            active_ctx = forked_ctx
            loop.context = forked_ctx
            loop._steps_used = snap.steps_used
            loop._total_tokens = snap.total_tokens
            loop._turn_count = snap.turn_count
            coordinator.write_line(
                f"[forked] {old_id} -> {snap.session_id} "
                f"(steps={snap.steps_used}, turns={snap.turn_count})"
            )
            continue
        if text.startswith("/steer "):
            text = text[len("/steer ") :].strip()
            if not text:
                continue

        coordinator.start_mid_turn_reader(loop, event_loop=ev_loop)
        try:
            outcome = await loop.run_turn(text, cwd=cwd, on_event=_on_event)
        finally:
            coordinator.stop_mid_turn_reader()

        outcomes.append(outcome)
        status = str(outcome.get("status") or "error")
        store.mark_status(
            active_ctx.session_id,
            "idle" if status in {"completed", "max_steps_exceeded"} else status,
            final_message=str(outcome.get("final_message") or ""),
            error=str(outcome.get("error") or ""),
        )
        if status == "token_budget_exceeded":
            coordinator.write_line(f"[stopped] {outcome.get('error') or 'Token budget reached.'}")
            break

    return outcomes
