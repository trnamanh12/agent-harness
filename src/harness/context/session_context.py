"""Session-backed ContextProvider combining static repo memory and WAL persistence."""

from __future__ import annotations

import json
from pathlib import Path
from typing import Any

from harness.context.compactor import ContextCompactor
from harness.context.repo_memory import RepoMemoryLoader, RepoMemoryResult
from harness.context.session_store import SessionSnapshot, SessionStore
from harness.context.token_budget import TokenBudgetGuard


class SessionContextProvider:
    """ContextProvider with static top prefix, SQLite WAL step persistence, and resume."""

    def __init__(
        self,
        *,
        store: SessionStore,
        session_id: str,
        system_prompt: str,
        repo_memory: RepoMemoryResult | None = None,
        resumed_steps: int = 0,
        resumed_tokens: int = 0,
        resumed_turns: int = 0,
        history_messages: list[dict[str, Any]] | None = None,
        max_messages: int = 200,
        budget_guard: TokenBudgetGuard | None = None,
        compactor: ContextCompactor | None = None,
        context_token_limit: int | None = None,
    ) -> None:
        if max_messages < 1:
            raise ValueError("max_messages must be >= 1")
        self.store = store
        self.session_id = session_id
        self.system_prompt = system_prompt
        self.repo_memory = repo_memory or RepoMemoryResult(
            content="", kept_entries=(), pruned_entries=(), token_count=0
        )
        self._resumed_steps = resumed_steps
        self._resumed_tokens = resumed_tokens
        self._turn_count = resumed_turns
        self._max_messages = max_messages
        self._recorded_tokens = resumed_tokens
        self.budget_guard = budget_guard or TokenBudgetGuard()
        self.compactor = compactor or ContextCompactor(budget_guard=self.budget_guard)
        self._context_token_limit = context_token_limit
        self.prefix_hashes: list[str] = []
        self.compaction_events: list[dict[str, Any]] = []
        self.last_prompt_tokens = 0

        self._static_prefix: list[dict[str, Any]] = []
        if system_prompt:
            self._static_prefix.append({"role": "system", "content": system_prompt})
        if self.repo_memory.content:
            self._static_prefix.append({"role": "system", "content": self.repo_memory.content})

        self._history: list[dict[str, Any]] = [dict(m) for m in (history_messages or [])]
        self._step_pending_messages: list[dict[str, Any]] = []

    @classmethod
    def start(
        cls,
        *,
        store: SessionStore,
        goal: str,
        cwd: Path,
        system_prompt: str,
        session_id: str | None = None,
        memory_loader: RepoMemoryLoader | None = None,
    ) -> SessionContextProvider:
        """Create a new persisted session and load validated .agent/memory.md."""
        loader = memory_loader or RepoMemoryLoader()
        repo_memory = loader.load(cwd)
        sid = store.create_session(goal=goal, cwd=cwd, session_id=session_id)
        return cls(
            store=store,
            session_id=sid,
            system_prompt=system_prompt,
            repo_memory=repo_memory,
        )

    @classmethod
    def resume(
        cls,
        *,
        store: SessionStore,
        session_id: str,
        system_prompt: str,
        memory_loader: RepoMemoryLoader | None = None,
    ) -> tuple[SessionContextProvider, SessionSnapshot]:
        """Restore an existing session from SQLite WAL without repeating completed steps."""
        snap = store.load_session(session_id)
        loader = memory_loader or RepoMemoryLoader()
        repo_memory = loader.load(Path(snap.cwd))
        history: list[dict[str, Any]] = []
        if snap.steps_used > 0:
            if snap.messages and snap.messages[0].get("role") == "user":
                history.extend(snap.messages)
            else:
                history.append({"role": "user", "content": snap.goal})
                history.extend(snap.messages)
        provider = cls(
            store=store,
            session_id=snap.session_id,
            system_prompt=system_prompt,
            repo_memory=repo_memory,
            resumed_steps=snap.steps_used,
            resumed_tokens=snap.total_tokens,
            resumed_turns=snap.turn_count,
            history_messages=history,
        )
        return provider, snap

    @classmethod
    def fork(
        cls,
        *,
        store: SessionStore,
        source_session_id: str,
        system_prompt: str,
        new_session_id: str | None = None,
        up_to_step: int | None = None,
        memory_loader: RepoMemoryLoader | None = None,
    ) -> tuple[SessionContextProvider, SessionSnapshot]:
        """Fork an existing session into a new branch and resume it."""
        fork_id = store.fork_session(
            source_session_id,
            new_session_id=new_session_id,
            up_to_step=up_to_step,
        )
        return cls.resume(
            store=store,
            session_id=fork_id,
            system_prompt=system_prompt,
            memory_loader=memory_loader,
        )

    def resumed_state(self) -> dict[str, int] | None:
        """Return restored step/token/turn counters if resuming after >= 1 completed step."""
        if self._resumed_steps > 0:
            return {
                "steps_used": self._resumed_steps,
                "total_tokens": self._resumed_tokens,
                "turn_count": self._turn_count,
            }
        return None

    def add_message(self, message: dict[str, Any]) -> None:
        """Append a dynamic conversation message."""
        if not isinstance(message, dict) or not message.get("role"):
            raise ValueError("message must be a dict with a non-empty 'role'")
        msg = dict(message)
        self._history.append(msg)
        self._step_pending_messages.append(msg)
        if len(self._history) > self._max_messages:
            self._history = [self._history[0], *self._history[-(self._max_messages - 1) :]]

    def get_messages(self) -> list[dict[str, Any]]:
        """Return static top prefix followed by dynamic conversation history."""
        return [dict(m) for m in (*self._static_prefix, *self._history)]

    def record_tokens(self, tokens: int) -> None:
        """Record actual token usage reported by the LLM."""
        if tokens < 0:
            raise ValueError("tokens must be non-negative")
        self._recorded_tokens += tokens

    def token_count(self) -> int:
        """Return recorded tokens if available, else character-based estimate."""
        if self._recorded_tokens > 0:
            return self._recorded_tokens
        msgs = self.get_messages()
        total_chars = sum(len(json.dumps(m, default=str)) for m in msgs)
        return max(1, total_chars // 4) if msgs else 0

    async def before_llm_call(self, state: dict[str, Any]) -> None:
        """Measure tokens and trigger compaction at 70% budget."""
        tool_schemas = state.get("tool_schemas")
        limit = self._context_token_limit or int(state.get("max_tokens") or 100_000)
        breakdown = self.budget_guard.measure(
            static_prefix=self._static_prefix,
            history=self._history,
            tool_schemas=tool_schemas,
        )
        self.prefix_hashes.append(breakdown.prefix_hash)
        self.last_prompt_tokens = breakdown.total_tokens

        if self.budget_guard.should_compact(breakdown.total_tokens, limit):
            result = await self.compactor.compact(
                static_prefix=self._static_prefix,
                history=self._history,
                tool_schemas=tool_schemas,
                context_limit=limit,
            )
            self._history = result.history
            self.last_prompt_tokens = result.after_tokens
            if result.tier1_applied > 0 or result.tier2_applied:
                self.compaction_events.append(
                    {
                        "step": state.get("step"),
                        "tier1_applied": result.tier1_applied,
                        "tier2_applied": result.tier2_applied,
                        "before_tokens": result.before_tokens,
                        "after_tokens": result.after_tokens,
                        "prefix_hash": breakdown.prefix_hash,
                    }
                )

    async def after_step(self, step_record: dict[str, Any]) -> None:
        """Persist completed step messages, tool calls, outputs, and tokens to SQLite WAL."""
        if self._step_pending_messages:
            step_messages = [dict(m) for m in self._step_pending_messages]
        else:
            step_messages = [dict(step_record["assistant_message"])]
            step_messages.extend(dict(m) for m in step_record.get("tool_messages") or [])
        turn_num = int(step_record.get("turn") or max(1, self._turn_count))
        self._turn_count = max(self._turn_count, turn_num)
        self.store.record_step(
            session_id=self.session_id,
            step_num=int(step_record["step"]),
            turn_num=turn_num,
            messages=step_messages,
            tool_calls=list(step_record.get("tool_calls") or []),
            tool_outputs=list(step_record.get("tool_observations") or []),
            prompt_tokens=int(step_record.get("prompt_tokens") or 0),
            completion_tokens=int(step_record.get("completion_tokens") or 0),
            turn_tokens=int(step_record.get("turn_tokens") or 0),
            total_tokens=int(step_record.get("total_tokens") or 0),
            duration_ms=float(step_record.get("duration_ms") or 0.0),
            status=str(step_record.get("status") or "in_progress"),
        )
        self._step_pending_messages.clear()
