"""JSONL telemetry event sink."""

from __future__ import annotations

import json
import os
import uuid
from datetime import UTC, datetime
from pathlib import Path
from typing import Any


class JsonlEventSink:
    """Appends structured telemetry events as line-flushed JSONL records."""

    def __init__(self, log_path: Path | str = Path("logs/run.jsonl"), run_id: str | None = None):
        self.log_path = Path(log_path)
        self.run_id = run_id or uuid.uuid4().hex[:12]
        self.log_path.parent.mkdir(parents=True, exist_ok=True)
        self._file = self.log_path.open("a", encoding="utf-8", buffering=1)

    def emit(self, event_type: str, payload: dict[str, Any]) -> None:
        """Write a single JSONL event record and flush immediately."""
        if not isinstance(event_type, str) or not event_type.strip():
            raise ValueError("event_type must be a non-empty string")
        if not isinstance(payload, dict):
            raise TypeError("payload must be a dict")
        record = {
            "run_id": self.run_id,
            "ts": datetime.now(UTC).isoformat(),
            "event_type": event_type,
            "payload": payload,
        }
        line = json.dumps(record, default=str) + "\n"
        self._file.write(line)
        self._file.flush()

    def flush(self) -> None:
        """Flush and fsync the underlying JSONL file."""
        if not self._file.closed:
            self._file.flush()
            os.fsync(self._file.fileno())

    def close(self) -> None:
        """Flush and close the underlying file handle."""
        if not self._file.closed:
            self.flush()
            self._file.close()
