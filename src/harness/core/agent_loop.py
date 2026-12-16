"""Bounded agent execution loop with concurrent tool dispatch."""

from __future__ import annotations

import asyncio
import json
import time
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
    ) -> None:
        self.llm = llm
        self.tools = tools
        self.sink = sink
        self.config = config or LoopConfig()
        self.context = context or SimpleContextProvider(system_prompt=self.config.system_prompt)
        self.skill_loader = skill_loader

    async def run(self, goal: str, *, cwd: Path | None = None) -> dict[str, Any]:
        """Run the bounded loop until completion, budget limit, or error."""
        if not isinstance(goal, str) or not goal.strip():
            raise ValueError("goal must be a non-empty string")

        resumed_steps = 0
        resumed_tokens = 0
        is_resumed = False
        if hasattr(self.context, "resumed_state"):
            rstate = self.context.resumed_state()
            if isinstance(rstate, dict):
                is_resumed = True
                resumed_steps = int(rstate.get("steps_used") or 0)
                resumed_tokens = int(rstate.get("total_tokens") or 0)

        session_id = getattr(self.context, "session_id", None)
        self.sink.emit(
            "run_started",
            {
                "session_id": session_id,
                "goal": goal,
                "cwd": str(cwd) if cwd else None,
                "resumed": is_resumed,
            },
        )
        if not is_resumed:
            if self.skill_loader is not None:
                skill_text = self.skill_loader.match_and_load(goal)
                if skill_text:
                    self.context.add_message({"role": "system", "content": skill_text})
            self.context.add_message({"role": "user", "content": goal})

        steps_used = resumed_steps
        total_tokens = resumed_tokens
        remaining_steps = max(0, self.config.max_steps - steps_used)

        try:
            for _ in range(remaining_steps):
                if total_tokens >= self.config.max_tokens:
                    return self._finish(
                        RunOutcome(
                            status="token_budget_exceeded",
                            steps_used=steps_used,
                            total_tokens=total_tokens,
                            error=f"Token budget {self.config.max_tokens} reached.",
                        )
                    )

                steps_used += 1
                tool_schemas = self.tools.list_tool_schemas()
                await self.context.before_llm_call(
                    {
                        "step": steps_used,
                        "goal": goal,
                        "cwd": str(cwd) if cwd else None,
                        "tool_schemas": tool_schemas,
                        "max_tokens": self.config.max_tokens,
                        "total_tokens": total_tokens,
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
                total_tokens += turn_tokens
                if hasattr(self.context, "record_tokens") and turn_tokens > 0:
                    self.context.record_tokens(turn_tokens)

                self.sink.emit(
                    "llm_turn",
                    {
                        "step": steps_used,
                        "content": response.content,
                        "prompt_tokens": response.prompt_tokens,
                        "completion_tokens": response.completion_tokens,
                        "tokens": turn_tokens,
                        "total_tokens": total_tokens,
                        "tool_calls": len(response.tool_calls),
                        "duration_ms": round(turn_ms, 2),
                    },
                )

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
                self.context.add_message(assistant_msg)

                if not response.tool_calls:
                    await self.context.after_step(
                        _build_step_record(
                            step=steps_used,
                            goal=goal,
                            cwd=cwd,
                            assistant_message=assistant_msg,
                            tool_calls=[],
                            tool_observations=[],
                            tool_messages=[],
                            response=response,
                            turn_tokens=turn_tokens,
                            total_tokens=total_tokens,
                            turn_ms=turn_ms,
                            status="completed",
                        )
                    )
                    return self._finish(
                        RunOutcome(
                            status="completed",
                            steps_used=steps_used,
                            total_tokens=total_tokens,
                            final_message=response.content,
                        )
                    )

                observations = await asyncio.gather(
                    *(self._execute_one(tc, cwd=cwd, step=steps_used) for tc in response.tool_calls)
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
                    if total_tokens >= self.config.max_tokens
                    else "in_progress"
                )
                await self.context.after_step(
                    _build_step_record(
                        step=steps_used,
                        goal=goal,
                        cwd=cwd,
                        assistant_message=assistant_msg,
                        tool_calls=[tc.model_dump() for tc in response.tool_calls],
                        tool_observations=[obs.model_dump() for obs in observations],
                        tool_messages=tool_messages,
                        response=response,
                        turn_tokens=turn_tokens,
                        total_tokens=total_tokens,
                        turn_ms=turn_ms,
                        status=step_status,
                    )
                )

                if total_tokens >= self.config.max_tokens:
                    return self._finish(
                        RunOutcome(
                            status="token_budget_exceeded",
                            steps_used=steps_used,
                            total_tokens=total_tokens,
                            error=f"Token budget {self.config.max_tokens} reached.",
                        )
                    )

            return self._finish(
                RunOutcome(
                    status="max_steps_exceeded",
                    steps_used=steps_used,
                    total_tokens=total_tokens,
                    error=f"Step budget {self.config.max_steps} reached.",
                )
            )
        except Exception as exc:
            return self._finish(
                RunOutcome(
                    status="error",
                    steps_used=steps_used,
                    total_tokens=total_tokens,
                    error=str(exc),
                )
            )

    async def _execute_one(
        self, tc: ToolCall, *, cwd: Path | None, step: int | None = None
    ) -> ToolObservation:
        self.sink.emit(
            "tool_call",
            {
                "step": step,
                "tool_call_id": tc.id,
                "name": tc.name,
                "arguments": tc.arguments,
            },
        )
        if tc.parse_error:
            obs = ToolObservation(
                tool_call_id=tc.id,
                name=tc.name,
                ok=False,
                output="",
                error=f"Invalid tool arguments: {tc.parse_error}",
            )
            self.sink.emit(
                "tool_result",
                {
                    "step": step,
                    "tool_call_id": tc.id,
                    "name": tc.name,
                    "ok": False,
                    "output": obs.output,
                    "error": obs.error,
                    "duration_ms": 0.0,
                },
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

        self.sink.emit(
            "tool_result",
            {
                "step": step,
                "tool_call_id": tc.id,
                "name": tc.name,
                "ok": obs.ok,
                "output": obs.output,
                "error": obs.error,
                "duration_ms": obs.duration_ms,
            },
        )
        return obs

    def _finish(self, outcome: RunOutcome) -> dict[str, Any]:
        result = outcome.model_dump()
        self.sink.emit("run_finished", result)
        self.sink.flush()
        return result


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
) -> dict[str, Any]:
    """Assemble a normalized step record passed to ContextProvider.after_step."""
    return {
        "step": step,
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
