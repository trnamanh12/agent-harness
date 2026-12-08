"""Conversation context contract."""

from typing import Any, Protocol, runtime_checkable


@runtime_checkable
class ContextProvider(Protocol):
    """Manages conversation messages, lifecycle hooks, and token accounting."""

    def add_message(self, message: dict[str, Any]) -> None:
        """Append a message to the context."""
        ...

    def get_messages(self) -> list[dict[str, Any]]:
        """Return a snapshot of conversation messages."""
        ...

    def token_count(self) -> int:
        """Return total accounted tokens."""
        ...

    async def before_llm_call(self, state: dict[str, Any]) -> None:
        """Prepare context prior to an LLM request."""
        ...

    async def after_step(self, step_record: dict[str, Any]) -> None:
        """Persist or update state after a completed loop step."""
        ...
