"""Prompt, tool-schema, and history token accounting with prefix-cache hashing."""

from __future__ import annotations

import hashlib
import json
from dataclasses import dataclass
from typing import Any

import tiktoken


@dataclass(frozen=True)
class TokenBreakdown:
    """Exact token counts and static prefix hash for an LLM call."""

    prefix_tokens: int
    history_tokens: int
    tool_tokens: int
    total_tokens: int
    prefix_hash: str


class TokenBudgetGuard:
    """Counts prompt, tool, and history tokens and detects 70% compaction threshold."""

    def __init__(
        self,
        *,
        model: str = "gpt-4o-mini",
        compaction_ratio: float = 0.70,
    ) -> None:
        if not 0.1 <= compaction_ratio <= 0.95:
            raise ValueError("compaction_ratio must be between 0.1 and 0.95")
        self.model = model
        self.compaction_ratio = compaction_ratio
        self._encoding = self._load_encoding(model)

    @staticmethod
    def _load_encoding(model: str) -> tiktoken.Encoding | None:
        try:
            return tiktoken.encoding_for_model(model)
        except KeyError:
            try:
                return tiktoken.get_encoding("cl100k_base")
            except OSError:
                return None
        except OSError:
            return None

    def count_text(self, text: str) -> int:
        """Count tokens in text using tiktoken with deterministic char fallback."""
        if not text:
            return 0
        if self._encoding is not None:
            return len(self._encoding.encode(text, disallowed_special=()))
        return max(1, len(text) // 4)

    def count_messages(self, messages: list[dict[str, Any]]) -> int:
        """Count tokens across a list of OpenAI-format chat messages."""
        total = 2 if messages else 0
        for msg in messages:
            total += 4
            total += self.count_text(str(msg.get("role") or ""))
            content = msg.get("content")
            if content:
                total += self.count_text(str(content))
            if msg.get("name"):
                total += self.count_text(str(msg["name"]))
            if msg.get("tool_calls"):
                total += self.count_text(json.dumps(msg["tool_calls"], default=str))
        return total

    def count_tools(self, tool_schemas: list[dict[str, Any]] | None) -> int:
        """Count tokens consumed by OpenAI function tool definitions."""
        if not tool_schemas:
            return 0
        return self.count_text(json.dumps(tool_schemas, sort_keys=True, default=str))

    def compute_prefix_hash(
        self,
        static_prefix: list[dict[str, Any]],
        tool_schemas: list[dict[str, Any]] | None = None,
    ) -> str:
        """Return SHA-256 hash of the static top prefix + sorted tool schemas."""
        sorted_tools = sorted(
            tool_schemas or [],
            key=lambda t: str((t.get("function") or {}).get("name") or ""),
        )
        canonical = json.dumps(
            {"prefix": static_prefix, "tools": sorted_tools},
            sort_keys=True,
            separators=(",", ":"),
            default=str,
        )
        return hashlib.sha256(canonical.encode("utf-8")).hexdigest()

    def measure(
        self,
        *,
        static_prefix: list[dict[str, Any]],
        history: list[dict[str, Any]],
        tool_schemas: list[dict[str, Any]] | None = None,
    ) -> TokenBreakdown:
        """Measure token breakdown and prefix hash for the upcoming LLM request."""
        prefix_tokens = self.count_messages(static_prefix)
        history_tokens = self.count_messages(history)
        tool_tokens = self.count_tools(tool_schemas)
        return TokenBreakdown(
            prefix_tokens=prefix_tokens,
            history_tokens=history_tokens,
            tool_tokens=tool_tokens,
            total_tokens=prefix_tokens + history_tokens + tool_tokens,
            prefix_hash=self.compute_prefix_hash(static_prefix, tool_schemas),
        )

    def should_compact(self, total_tokens: int, context_limit: int) -> bool:
        """Return True when total_tokens reaches the compaction threshold of context_limit."""
        if context_limit < 1:
            raise ValueError("context_limit must be >= 1")
        return total_tokens >= int(context_limit * self.compaction_ratio)
