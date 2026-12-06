"""Agent executor contract."""

from pathlib import Path
from typing import Any, Protocol, runtime_checkable


@runtime_checkable
class AgentExecutor(Protocol):
    """Executes an autonomous coding goal in a bounded loop."""

    async def run(self, goal: str, *, cwd: Path | None = None) -> dict[str, Any]:
        """Run the agent until completion, failure, or budget exhaustion."""
        ...
