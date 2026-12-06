"""Telemetry event sink contract."""

from typing import Any, Protocol, runtime_checkable


@runtime_checkable
class EventSink(Protocol):
    """Emits structured telemetry events to a durable sink."""

    def emit(self, event_type: str, payload: dict[str, Any]) -> None:
        """Emit a single structured event."""
        ...

    def flush(self) -> None:
        """Flush buffered events to storage."""
        ...
