"""Conversation context contract."""

from typing import Any, Protocol, runtime_checkable


@runtime_checkable
class ContextProvider(Protocol):
    """Manages conversation messages and token accounting."""

    def add_message(self, message: dict[str, Any]) -> None:
        """Append a message to the context."""
        ...

    def get_messages(self) -> list[dict[str, Any]]:
        """Return a snapshot of conversation messages."""
        ...

    def token_count(self) -> int:
        """Return total accounted tokens."""
        ...
