"""In-memory conversation context provider."""

from __future__ import annotations

import json
from typing import Any


class SimpleContextProvider:
    """Bounded message list with token accounting."""

    def __init__(self, system_prompt: str | None = None, max_messages: int = 200) -> None:
        if max_messages < 1:
            raise ValueError("max_messages must be >= 1")
        self._max_messages = max_messages
        self._messages: list[dict[str, Any]] = []
        self._recorded_tokens = 0
        if system_prompt:
            self.add_message({"role": "system", "content": system_prompt})

    def add_message(self, message: dict[str, Any]) -> None:
        """Validate and append a message, keeping system prompt if trimmed."""
        if not isinstance(message, dict) or not message.get("role"):
            raise ValueError("message must be a dict with a non-empty 'role'")
        self._messages.append(dict(message))
        if len(self._messages) > self._max_messages:
            if self._messages[0].get("role") == "system":
                self._messages = [self._messages[0], *self._messages[-(self._max_messages - 1) :]]
            else:
                self._messages = self._messages[-self._max_messages :]

    def get_messages(self) -> list[dict[str, Any]]:
        """Return a shallow copy of stored messages."""
        return [dict(m) for m in self._messages]

    def record_tokens(self, tokens: int) -> None:
        """Record actual token usage reported by the LLM."""
        if tokens < 0:
            raise ValueError("tokens must be non-negative")
        self._recorded_tokens += tokens

    def token_count(self) -> int:
        """Return recorded tokens if available, else a character-based estimate."""
        if self._recorded_tokens > 0:
            return self._recorded_tokens
        total_chars = sum(len(json.dumps(m, default=str)) for m in self._messages)
        return max(1, total_chars // 4) if self._messages else 0

    async def before_llm_call(self, state: dict[str, Any]) -> None:
        """No-op pre-LLM hook for in-memory context."""
        return None

    async def after_step(self, step_record: dict[str, Any]) -> None:
        """No-op post-step hook for in-memory context."""
        return None
