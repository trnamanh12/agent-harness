"""Bounded agent execution loop with concurrent tool dispatch."""

from __future__ import annotations

import asyncio
import json
import time
from collections.abc import Awaitable, Callable
from pathlib import Path
from typing import Any, Protocol, runtime_checkable

from harness.contracts.context import ContextProvider
from harness.contracts.telemetry import EventSink
from harness.core.context import SimpleContextProvider
from harness.core.openai_client import LLMClient
from harness.core.schemas import LLMResponse, LoopConfig, RunOutcome, ToolCall, ToolObservation


@runtime_checkable
class ToolExecutor(Protocol):
    """Protocol for dispatching tool calls by name."""

    def list_tool_schemas(self) -> list[dict[str, Any]]:
        """Return OpenAI-format tool definitions."""
        ...

    async def execute(
        self,
        name: str,
        arguments: dict[str, Any],
        *,
        cwd: Path | None = None,
    ) -> ToolObservation:
        """Execute a tool call and return an observation."""
        ...


EventCallback = Callable[[dict[str, Any]], None]


class BoundedAgentLoop:
    """Executes an LLM-tool loop bounded by max_steps and max_tokens."""

    def __init__(
        self,
        *,
        llm: LLMClient,
        tools: ToolExecutor,
        sink: EventSink,
        context: ContextProvider | None = None,
        config: LoopConfig | None = None,
        skill_loader: Any | None = None,
        event_listener: EventCallback | None = None,
    ) -> None:
        self.llm = llm
        self.tools = tools
        self.sink = sink
        self.config = config or LoopConfig()
        self.context = context or SimpleContextProvider(system_prompt=self.config.system_prompt)
        self.skill_loader = skill_loader
        self.event_listener = event_listener
        self.follow_up_queue: asyncio.Queue[str] = asyncio.Queue()
        self.steering_queue: asyncio.Queue[str] = asyncio.Queue()

        self._steps_used = 0
        self._total_tokens = 0
        self._turn_count = 0
        self._hydrated_from_resume = False
        if hasattr(self.context, "resumed_state"):
            rstate = self.context.resumed_state()
            if isinstance(rstate, dict):
                self._hydrated_from_resume = True
                self._steps_used = int(rstate.get("steps_used") or 0)
                self._total_tokens = int(rstate.get("total_tokens") or 0)
                self._turn_count = int(rstate.get("turn_count") or 0)

    def enqueue_follow_up(self, prompt: str) -> None:
        """Queue a follow-up user prompt to execute after the current turn reaches idle."""
        if not isinstance(prompt, str) or not prompt.strip():
            raise ValueError("follow-up prompt must be a non-empty string")
        self.follow_up_queue.put_nowait(prompt.strip())

    def enqueue_steering(self, message: str) -> None:
        """Queue a mid-turn steering message injected before the next LLM step."""
        if not isinstance(message, str) or not message.strip():
            raise ValueError("steering message must be a non-empty string")
        self.steering_queue.put_nowait(message.strip())

    def _emit(
        self,
        event_type: str,
        payload: dict[str, Any],
        *,
        on_event: EventCallback | None = None,
    ) -> None:
        self.sink.emit(event_type, payload)
        event = {"event_type": event_type, "payload": payload}
        if self.event_listener is not None:
            self.event_listener(event)
        if on_event is not None and on_event is not self.event_listener:
            on_event(event)

    def _drain_steering(
        self,
        *,
        turn_num: int,
        on_event: EventCallback | None = None,
    ) -> None:
        while not self.steering_queue.empty():
            msg = self.steering_queue.get_nowait()
            self.context.add_message({"role": "user", "content": msg})
            self._emit(
                "steering_injected",
                {"step": self._steps_used + 1, "turn": turn_num, "message": msg},
                on_event=on_event,
            )

    def _append_user_prompt(self, prompt: str) -> None:
        if self.skill_loader is not None:
            skill_text = self.skill_loader.match_and_load(prompt)
            if skill_text:
                self.context.add_message({"role": "system", "content": skill_text})
        self.context.add_message({"role": "user", "content": prompt})

    async def run(self, goal: str, *, cwd: Path | None = None) -> dict[str, Any]:
        """Run the bounded loop until completion, budget limit, or error."""
        if not isinstance(goal, str) or not goal.strip():
            raise ValueError("goal must be a non-empty string")

        is_resumed = self._hydrated_from_resume
        self._hydrated_from_resume = False
        session_id = getattr(self.context, "session_id", None)
        self._emit(
            "run_started",
            {
                "session_id": session_id,
                "goal": goal,
                "cwd": str(cwd) if cwd else None,
                "resumed": is_resumed,
            },
        )
        if not is_resumed:
            self._turn_count = max(1, self._turn_count + 1)
            self._append_user_prompt(goal)
        else:
            self._turn_count = max(1, self._turn_count)

        remaining_steps = max(0, self.config.max_steps - self._steps_used)
        outcome, _ = await self._execute_steps(
            goal=goal,
            cwd=cwd,
            max_turn_steps=remaining_steps,
            turn_num=self._turn_count,
        )
        return self._finish(outcome)

    async def run_turn(
        self,
        prompt: str,
        *,
        cwd: Path | None = None,
        on_event: EventCallback | None = None,
    ) -> dict[str, Any]:
        """Append a new user turn and run up to per-turn max_steps until idle."""
        if not isinstance(prompt, str) or not prompt.strip():
            raise ValueError("prompt must be a non-empty string")

        self._hydrated_from_resume = False
        self._turn_count += 1
        turn_num = self._turn_count
        session_id = getattr(self.context, "session_id", None)
        self._emit(
            "turn_started",
            {
                "session_id": session_id,
                "turn": turn_num,
                "prompt": prompt,
                "cwd": str(cwd) if cwd else None,
            },
            on_event=on_event,
        )
        self._append_user_prompt(prompt)

        outcome, turn_steps = await self._execute_steps(
            goal=prompt,
            cwd=cwd,
            max_turn_steps=self.config.max_steps,
            turn_num=turn_num,
            on_event=on_event,
        )
        result = outcome.model_dump()
        result["turn"] = turn_num
        result["turn_steps"] = turn_steps
        self._emit(
            "turn_idle",
            {
                **result,
                "session_id": session_id,
                "pending_follow_ups": self.follow_up_queue.qsize(),
            },
            on_event=on_event,
        )
        self.sink.flush()
        return result

    async def run_conversation(
        self,
        initial_prompt: str | None = None,
        *,
        prompt_provider: Callable[[], Awaitable[str | None]] | None = None,
        cwd: Path | None = None,
        on_event: EventCallback | None = None,
    ) -> list[dict[str, Any]]:
        """Execute sequential turns from initial prompt, follow-up queue, and prompt_provider."""
        outcomes: list[dict[str, Any]] = []
        if initial_prompt and initial_prompt.strip():
            self.enqueue_follow_up(initial_prompt)

        while True:
            if not self.follow_up_queue.empty():
                next_prompt = self.follow_up_queue.get_nowait()
            elif prompt_provider is not None:
                next_prompt = await prompt_provider()
            else:
                break

            if next_prompt is None:
                break
            if not next_prompt.strip():
                continue

            outcome = await self.run_turn(next_prompt, cwd=cwd, on_event=on_event)
            outcomes.append(outcome)
            if outcome.get("status") == "token_budget_exceeded":
                break
        return outcomes

    async def _execute_steps(
        self,
        *,
        goal: str,
        cwd: Path | None,
        max_turn_steps: int,
        turn_num: int,
        on_event: EventCallback | None = None,
    ) -> tuple[RunOutcome, int]:
        turn_steps = 0
        try:
            for _ in range(max_turn_steps):
                if self._total_tokens >= self.config.max_tokens:
                    return (
                        RunOutcome(
                            status="token_budget_exceeded",
                            steps_used=self._steps_used,
                            total_tokens=self._total_tokens,
                            error=f"Token budget {self.config.max_tokens} reached.",
                        ),
                        turn_steps,
                    )

                self._drain_steering(turn_num=turn_num, on_event=on_event)
                self._steps_used += 1
                turn_steps += 1
                tool_schemas = self.tools.list_tool_schemas()
                await self.context.before_llm_call(
                    {
                        "step": self._steps_used,
                        "turn": turn_num,
                        "turn_step": turn_steps,
                        "goal": goal,
                        "cwd": str(cwd) if cwd else None,
                        "tool_schemas": tool_schemas,
                        "max_tokens": self.config.max_tokens,
                        "total_tokens": self._total_tokens,
                    }
                )
                t0 = time.monotonic()
                response: LLMResponse = await self.llm.chat(
                    self.context.get_messages(),
                    tools=tool_schemas or None,
                )
                turn_ms = (time.monotonic() - t0) * 1000.0
                turn_tokens = response.total_tokens or (
                    response.prompt_tokens + response.completion_tokens
                )
                self._total_tokens += turn_tokens
                if hasattr(self.context, "record_tokens") and turn_tokens > 0:
                    self.context.record_tokens(turn_tokens)

                self._emit(
                    "llm_turn",
                    {
                        "step": self._steps_used,
                        "turn": turn_num,
                        "turn_step": turn_steps,
                        "content": response.content,
                        "prompt_tokens": response.prompt_tokens,
                        "completion_tokens": response.completion_tokens,
                        "tokens": turn_tokens,
                        "total_tokens": self._total_tokens,
                        "tool_calls": len(response.tool_calls),
                        "duration_ms": round(turn_ms, 2),
                    },
                    on_event=on_event,
                )

                assistant_msg = _serialize_assistant_message(response)
                self.context.add_message(assistant_msg)

                if not response.tool_calls:
                    await self.context.after_step(
                        _build_step_record(
                            step=self._steps_used,
                            turn=turn_num,
                            goal=goal,
                            cwd=cwd,
                            assistant_message=assistant_msg,
                            tool_calls=[],
                            tool_observations=[],
                            tool_messages=[],
                            response=response,
                            turn_tokens=turn_tokens,
                            total_tokens=self._total_tokens,
                            turn_ms=turn_ms,
                            status="completed",
                        )
                    )
                    return (
                        RunOutcome(
                            status="completed",
                            steps_used=self._steps_used,
                            total_tokens=self._total_tokens,
                            final_message=response.content,
                        ),
                        turn_steps,
                    )

                observations = await asyncio.gather(
                    *(
                        self._execute_one(
                            tc,
                            cwd=cwd,
                            step=self._steps_used,
                            turn=turn_num,
                            on_event=on_event,
                        )
                        for tc in response.tool_calls
                    )
                )
                tool_messages: list[dict[str, Any]] = []
                for tc, obs in zip(response.tool_calls, observations, strict=True):
                    content = (
                        obs.output
                        if obs.ok
                        else json.dumps({"error": obs.error or "Tool failed", "output": obs.output})
                    )
                    tool_msg = {
                        "role": "tool",
                        "tool_call_id": tc.id,
                        "name": tc.name,
                        "content": content,
                    }
                    self.context.add_message(tool_msg)
                    tool_messages.append(tool_msg)

                step_status = (
                    "token_budget_exceeded"
                    if self._total_tokens >= self.config.max_tokens
                    else "in_progress"
                )
                await self.context.after_step(
                    _build_step_record(
                        step=self._steps_used,
                        turn=turn_num,
                        goal=goal,
                        cwd=cwd,
                        assistant_message=assistant_msg,
                        tool_calls=[tc.model_dump() for tc in response.tool_calls],
                        tool_observations=[obs.model_dump() for obs in observations],
                        tool_messages=tool_messages,
                        response=response,
                        turn_tokens=turn_tokens,
                        total_tokens=self._total_tokens,
                        turn_ms=turn_ms,
                        status=step_status,
                    )
                )

                if self._total_tokens >= self.config.max_tokens:
                    return (
                        RunOutcome(
                            status="token_budget_exceeded",
                            steps_used=self._steps_used,
                            total_tokens=self._total_tokens,
                            error=f"Token budget {self.config.max_tokens} reached.",
                        ),
                        turn_steps,
                    )

            return (
                RunOutcome(
                    status="max_steps_exceeded",
                    steps_used=self._steps_used,
                    total_tokens=self._total_tokens,
                    error=f"Step budget {self.config.max_steps} reached.",
                ),
                turn_steps,
            )
        except Exception as exc:
            return (
                RunOutcome(
                    status="error",
                    steps_used=self._steps_used,
                    total_tokens=self._total_tokens,
                    error=str(exc),
                ),
                turn_steps,
            )

    async def _execute_one(
        self,
        tc: ToolCall,
        *,
        cwd: Path | None,
        step: int | None = None,
        turn: int | None = None,
        on_event: EventCallback | None = None,
    ) -> ToolObservation:
        self._emit(
            "tool_call",
            {
                "step": step,
                "turn": turn,
                "tool_call_id": tc.id,
                "name": tc.name,
                "arguments": tc.arguments,
            },
            on_event=on_event,
        )
        if tc.parse_error:
            obs = ToolObservation(
                tool_call_id=tc.id,
                name=tc.name,
                ok=False,
                output="",
                error=f"Invalid tool arguments: {tc.parse_error}",
            )
            self._emit(
                "tool_result",
                {
                    "step": step,
                    "turn": turn,
                    "tool_call_id": tc.id,
                    "name": tc.name,
                    "ok": False,
                    "output": obs.output,
                    "error": obs.error,
                    "duration_ms": 0.0,
                },
                on_event=on_event,
            )
            return obs

        t0 = time.monotonic()
        try:
            obs = await self.tools.execute(tc.name, tc.arguments, cwd=cwd)
            if not obs.tool_call_id:
                obs = obs.model_copy(update={"tool_call_id": tc.id})
        except Exception as exc:
            obs = ToolObservation(
                tool_call_id=tc.id,
                name=tc.name,
                ok=False,
                output="",
                error=str(exc),
                duration_ms=(time.monotonic() - t0) * 1000.0,
            )
        if obs.duration_ms == 0.0:
            obs = obs.model_copy(update={"duration_ms": round((time.monotonic() - t0) * 1000.0, 2)})

        self._emit(
            "tool_result",
            {
                "step": step,
                "turn": turn,
                "tool_call_id": tc.id,
                "name": tc.name,
                "ok": obs.ok,
                "output": obs.output,
                "error": obs.error,
                "duration_ms": obs.duration_ms,
            },
            on_event=on_event,
        )
        return obs

    def _finish(self, outcome: RunOutcome) -> dict[str, Any]:
        result = outcome.model_dump()
        self._emit("run_finished", result)
        self.sink.flush()
        return result


def _serialize_assistant_message(response: LLMResponse) -> dict[str, Any]:
    assistant_msg: dict[str, Any] = {
        "role": "assistant",
        "content": response.content,
    }
    if response.tool_calls:
        serialized_calls: list[dict[str, Any]] = []
        for tc in response.tool_calls:
            tc_entry: dict[str, Any] = {
                "id": tc.id,
                "type": "function",
                "function": {
                    "name": tc.name,
                    "arguments": tc.raw_arguments
                    if tc.raw_arguments is not None
                    else json.dumps(tc.arguments),
                },
            }
            if tc.extra_content is not None:
                tc_entry["extra_content"] = tc.extra_content
            serialized_calls.append(tc_entry)
        assistant_msg["tool_calls"] = serialized_calls
    return assistant_msg


def _build_step_record(
    *,
    step: int,
    goal: str,
    cwd: Path | None,
    assistant_message: dict[str, Any],
    tool_calls: list[dict[str, Any]],
    tool_observations: list[dict[str, Any]],
    tool_messages: list[dict[str, Any]],
    response: LLMResponse,
    turn_tokens: int,
    total_tokens: int,
    turn_ms: float,
    status: str,
    turn: int = 1,
) -> dict[str, Any]:
    """Assemble a normalized step record passed to ContextProvider.after_step."""
    return {
        "step": step,
        "turn": turn,
        "goal": goal,
        "cwd": str(cwd) if cwd else None,
        "assistant_message": assistant_message,
        "tool_calls": tool_calls,
        "tool_observations": tool_observations,
        "tool_messages": tool_messages,
        "prompt_tokens": response.prompt_tokens,
        "completion_tokens": response.completion_tokens,
        "turn_tokens": turn_tokens,
        "total_tokens": total_tokens,
        "duration_ms": round(turn_ms, 2),
        "status": status,
    }
