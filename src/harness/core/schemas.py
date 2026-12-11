"""Bounded Pydantic v2 schemas for the agent execution loop."""

from __future__ import annotations

from typing import Any, Literal

from pydantic import BaseModel, Field


class ToolCall(BaseModel):
    """Parsed tool invocation from an LLM response."""

    id: str = Field(min_length=1)
    name: str = Field(min_length=1)
    arguments: dict[str, Any] = Field(default_factory=dict)
    raw_arguments: str | None = None
    parse_error: str | None = None
    extra_content: dict[str, Any] | None = None


class ToolObservation(BaseModel):
    """Structured result returned to the LLM for a single tool call."""

    tool_call_id: str = Field(min_length=1)
    name: str = Field(min_length=1)
    ok: bool
    output: str = ""
    error: str | None = None
    duration_ms: float = 0.0


class LLMResponse(BaseModel):
    """Normalized response from an OpenAI-compatible chat completion."""

    content: str = ""
    tool_calls: list[ToolCall] = Field(default_factory=list)
    prompt_tokens: int = Field(default=0, ge=0)
    completion_tokens: int = Field(default=0, ge=0)
    total_tokens: int = Field(default=0, ge=0)
    finish_reason: str = "stop"


class LoopConfig(BaseModel):
    """Hard operational bounds for BoundedAgentLoop."""

    max_steps: int = Field(default=15, ge=1)
    max_tokens: int = Field(default=100_000, ge=1)
    system_prompt: str = (
        "You are a precise coding assistant. Discover tools with search_tools before calling them. "
        "Read only bounded line ranges or symbols instead of full large files. "
        "For edit_file, pass 1-indexed inclusive start_line/end_line and exact expected_text "
        "without line-number prefixes. Verify fixes with targeted pytest and ruff checks."
    )


class RunOutcome(BaseModel):
    """Terminal state returned by AgentExecutor.run."""

    status: Literal["completed", "max_steps_exceeded", "token_budget_exceeded", "error"]
    steps_used: int = Field(ge=0)
    total_tokens: int = Field(ge=0)
    final_message: str = ""
    error: str | None = None
