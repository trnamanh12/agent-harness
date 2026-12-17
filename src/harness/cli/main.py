"""CLI entrypoint for running agent-harness and viewing KPI reports."""

from __future__ import annotations

import argparse
import asyncio
import os
import sys
from collections.abc import Sequence
from pathlib import Path
from typing import Any, Literal

from dotenv import find_dotenv, load_dotenv

from harness.cli.kpi import compute_kpi_report, format_kpi_report
from harness.cli.repl import ReplInputCoordinator, run_repl_loop
from harness.context.session_context import SessionContextProvider
from harness.context.session_store import SessionStore
from harness.context.transcript import (
    DEFAULT_MAX_OUTPUT_CHARS,
    load_trajectory_from_jsonl,
    project_session_transcript,
    render_transcript_markdown,
    write_transcript_artifact,
)
from harness.core.agent_loop import BoundedAgentLoop
from harness.core.gemini_client import GeminiChatClient, ThinkingLevelOption
from harness.core.openai_client import LLMClient, OpenAIChatClient
from harness.core.schemas import LoopConfig
from harness.core.skills import SkillLoader
from harness.core.telemetry import JsonlEventSink
from harness.hooks.pipeline import HookedToolExecutor
from harness.hooks.policy import DEFAULT_ALLOWLIST, SecurityPolicy
from harness.resilience.edit_fallback import TieredEditExecutor
from harness.resilience.process_runner import ProcessGroupRunner
from harness.resilience.retry import retry_with_jitter
from harness.tools.registry import DynamicToolRegistry, HarnessConfig


def stdin_approval_callback(tool_name: str, arguments: dict[str, Any], reason: str) -> bool:
    """Interactive [Y/N] prompt for 'ask'-tier tool invocations."""
    sys.stdout.write(
        f"[APPROVAL REQUIRED] {tool_name} ({reason})\nArgs: {arguments}\nAllow? [y/N]: "
    )
    sys.stdout.flush()
    answer = sys.stdin.readline().strip().lower()
    return answer in {"y", "yes"}


def _load_config(config_path: Path) -> HarnessConfig:
    if config_path.is_file():
        return HarnessConfig.from_file(config_path)
    return HarnessConfig.model_validate(
        {
            "mcp_servers": {
                "core": {"command": sys.executable, "args": ["-m", "harness.tools.mcp_server"]}
            },
            "command_allowlist": list(DEFAULT_ALLOWLIST),
        }
    )


def resolve_provider(provider: str, model: str) -> Literal["openai", "gemini"]:
    """Resolve LLM provider from explicit flag or model prefix."""
    normalized = provider.strip().lower()
    if normalized == "auto":
        return "gemini" if model.strip().lower().startswith("gemini") else "openai"
    if normalized in {"openai", "gemini"}:
        return normalized  # type: ignore[return-value]
    raise ValueError(f"Unsupported provider '{provider}' (expected 'auto', 'openai', or 'gemini').")


def build_llm_client(
    *,
    model: str,
    provider: str = "auto",
    base_url: str | None = None,
    thinking_level: ThinkingLevelOption | None = None,
) -> LLMClient:
    """Construct OpenAIChatClient or GeminiChatClient from validated CLI and env inputs."""
    selected = resolve_provider(provider, model)
    if selected == "gemini":
        if base_url is not None:
            raise ValueError("--base-url is only supported with --provider openai.")
        api_key = os.environ.get("GEMINI_API_KEY", "")
        if not api_key:
            raise RuntimeError("GEMINI_API_KEY environment variable is required.")
        return GeminiChatClient(
            api_key=api_key,
            model=model,
            thinking_level=thinking_level,
            request_executor=retry_with_jitter,
        )

    if thinking_level is not None:
        raise ValueError("--thinking-level is only supported with --provider gemini.")
    api_key = os.environ.get("OPENAI_API_KEY", "")
    if not api_key:
        raise RuntimeError("OPENAI_API_KEY environment variable is required.")
    return OpenAIChatClient(
        api_key=api_key,
        model=model,
        base_url=base_url or os.environ.get("OPENAI_BASE_URL", "https://api.openai.com/v1"),
        request_executor=retry_with_jitter,
    )


async def run_agent_session(
    *,
    goal: str | None = None,
    cwd: Path,
    non_interactive: bool = False,
    max_steps: int = 15,
    max_tokens: int = 100_000,
    config_path: Path = Path("harness.config.json"),
    log_path: Path = Path("logs/run.jsonl"),
    model: str = "gpt-4o-mini",
    provider: str = "auto",
    base_url: str | None = None,
    thinking_level: ThinkingLevelOption | None = None,
    llm_client: LLMClient | None = None,
    resume_session_id: str | None = None,
    fork: bool = False,
    session_id: str | None = None,
    session_db_path: Path | None = None,
    auto_transcript: bool = True,
    transcript_dir: Path | None = None,
) -> dict[str, Any]:
    """Wire runtime adapters, connect MCP registry, and execute BoundedAgentLoop."""
    cfg = _load_config(config_path)
    allowlist = tuple(cfg.command_allowlist) if cfg.command_allowlist else DEFAULT_ALLOWLIST
    policy = SecurityPolicy(non_interactive=non_interactive, command_allowlist=allowlist)

    active_llm = llm_client
    if active_llm is None:
        active_llm = build_llm_client(
            model=model,
            provider=provider,
            base_url=base_url,
            thinking_level=thinking_level,
        )

    loop_config = LoopConfig(max_steps=max_steps, max_tokens=max_tokens)
    db_path = session_db_path or (cwd / ".agent" / "sessions.db")
    store = SessionStore(db_path)
    try:
        has_new_prompt = bool(goal and goal.strip())
        if resume_session_id:
            if fork:
                context_provider, snap = SessionContextProvider.fork(
                    store=store,
                    source_session_id=resume_session_id,
                    system_prompt=loop_config.system_prompt,
                    new_session_id=session_id,
                )
            else:
                context_provider, snap = SessionContextProvider.resume(
                    store=store,
                    session_id=resume_session_id,
                    system_prompt=loop_config.system_prompt,
                )
            effective_goal = goal if has_new_prompt else snap.goal
            effective_cwd = Path(snap.cwd)
        else:
            if not has_new_prompt or goal is None:
                raise ValueError("goal is required unless --resume is provided")
            effective_goal = goal
            effective_cwd = cwd
            context_provider = SessionContextProvider.start(
                store=store,
                goal=effective_goal,
                cwd=effective_cwd,
                system_prompt=loop_config.system_prompt,
                session_id=session_id,
            )

        skills_dir = (
            effective_cwd / "skills" if (effective_cwd / "skills").is_dir() else Path("skills")
        )
        sink = JsonlEventSink(log_path)
        try:
            async with DynamicToolRegistry(cfg, cwd=effective_cwd) as registry:
                tiered = TieredEditExecutor(registry)
                hooked = HookedToolExecutor(
                    tiered,
                    policy=policy,
                    approval_callback=None if non_interactive else stdin_approval_callback,
                    runner=ProcessGroupRunner(),
                )
                loop = BoundedAgentLoop(
                    llm=active_llm,
                    tools=hooked,
                    sink=sink,
                    context=context_provider,
                    config=loop_config,
                    skill_loader=SkillLoader(skills_dir),
                )
                if resume_session_id and has_new_prompt:
                    outcome = await loop.run_turn(effective_goal, cwd=effective_cwd)
                else:
                    outcome = await loop.run(effective_goal, cwd=effective_cwd)
                store.mark_status(
                    context_provider.session_id,
                    str(outcome.get("status", "error")),
                    final_message=str(outcome.get("final_message") or ""),
                    error=str(outcome.get("error") or ""),
                )
                return outcome
        except Exception as exc:
            store.mark_status(context_provider.session_id, "error", error=str(exc))
            raise
        finally:
            sink.close()
            if auto_transcript:
                out_dir = transcript_dir or (effective_cwd / "logs" / "transcripts")
                md = project_session_transcript(store, context_provider.session_id)
                write_transcript_artifact(md, out_dir / f"{context_provider.session_id}.md")
    finally:
        store.close()


async def run_chat_session(
    *,
    initial_prompt: str | None = None,
    cwd: Path,
    non_interactive: bool = False,
    max_steps: int = 15,
    max_tokens: int = 100_000,
    config_path: Path = Path("harness.config.json"),
    log_path: Path = Path("logs/run.jsonl"),
    model: str = "gpt-4o-mini",
    provider: str = "auto",
    base_url: str | None = None,
    thinking_level: ThinkingLevelOption | None = None,
    llm_client: LLMClient | None = None,
    resume_session_id: str | None = None,
    fork: bool = False,
    session_id: str | None = None,
    session_db_path: Path | None = None,
    auto_transcript: bool = True,
    transcript_dir: Path | None = None,
    coordinator: ReplInputCoordinator | None = None,
) -> list[dict[str, Any]]:
    """Run an interactive multi-turn conversational REPL backed by SessionStore."""
    cfg = _load_config(config_path)
    allowlist = tuple(cfg.command_allowlist) if cfg.command_allowlist else DEFAULT_ALLOWLIST
    policy = SecurityPolicy(non_interactive=non_interactive, command_allowlist=allowlist)

    active_llm = llm_client
    if active_llm is None:
        active_llm = build_llm_client(
            model=model,
            provider=provider,
            base_url=base_url,
            thinking_level=thinking_level,
        )

    loop_config = LoopConfig(max_steps=max_steps, max_tokens=max_tokens)
    db_path = session_db_path or (cwd / ".agent" / "sessions.db")
    store = SessionStore(db_path)
    active_coordinator = coordinator or ReplInputCoordinator()
    try:
        if resume_session_id:
            if fork:
                context_provider, snap = SessionContextProvider.fork(
                    store=store,
                    source_session_id=resume_session_id,
                    system_prompt=loop_config.system_prompt,
                    new_session_id=session_id,
                )
            else:
                context_provider, snap = SessionContextProvider.resume(
                    store=store,
                    session_id=resume_session_id,
                    system_prompt=loop_config.system_prompt,
                )
            effective_cwd = Path(snap.cwd)
        else:
            effective_cwd = cwd
            seed_goal = (
                initial_prompt.strip()
                if initial_prompt and initial_prompt.strip()
                else "Interactive chat session"
            )
            context_provider = SessionContextProvider.start(
                store=store,
                goal=seed_goal,
                cwd=effective_cwd,
                system_prompt=loop_config.system_prompt,
                session_id=session_id,
            )

        skills_dir = (
            effective_cwd / "skills" if (effective_cwd / "skills").is_dir() else Path("skills")
        )
        sink = JsonlEventSink(log_path)
        try:
            async with DynamicToolRegistry(cfg, cwd=effective_cwd) as registry:
                tiered = TieredEditExecutor(registry)
                hooked = HookedToolExecutor(
                    tiered,
                    policy=policy,
                    approval_callback=(
                        None if non_interactive else active_coordinator.approval_callback
                    ),
                    runner=ProcessGroupRunner(),
                )
                loop = BoundedAgentLoop(
                    llm=active_llm,
                    tools=hooked,
                    sink=sink,
                    context=context_provider,
                    config=loop_config,
                    skill_loader=SkillLoader(skills_dir),
                )
                return await run_repl_loop(
                    loop=loop,
                    store=store,
                    context_provider=context_provider,
                    system_prompt=loop_config.system_prompt,
                    cwd=effective_cwd,
                    coordinator=active_coordinator,
                    initial_prompt=initial_prompt,
                )
        except Exception as exc:
            store.mark_status(context_provider.session_id, "error", error=str(exc))
            raise
        finally:
            sink.close()
            if auto_transcript:
                out_dir = transcript_dir or (effective_cwd / "logs" / "transcripts")
                md = project_session_transcript(store, context_provider.session_id)
                write_transcript_artifact(md, out_dir / f"{context_provider.session_id}.md")
    finally:
        store.close()


def load_harness_env(env_file: Path | None = None) -> Path | None:
    """Load .env variables without overriding already-exported shell environment vars."""
    if env_file is not None:
        if not env_file.is_file():
            raise FileNotFoundError(f".env file not found: {env_file}")
        load_dotenv(dotenv_path=env_file, override=False)
        return env_file
    found = find_dotenv(usecwd=True)
    if found:
        path = Path(found)
        load_dotenv(dotenv_path=path, override=False)
        return path
    return None


def _env_int(name: str, default: int) -> int:
    raw = os.environ.get(name, "").strip()
    if not raw:
        return default
    try:
        return int(raw)
    except ValueError as exc:
        raise ValueError(f"{name} must be an integer, got '{raw}'.") from exc


def _env_bool(name: str, default: bool = False) -> bool:
    raw = os.environ.get(name, "").strip().lower()
    if not raw:
        return default
    if raw in {"1", "true", "yes", "on"}:
        return True
    if raw in {"0", "false", "no", "off"}:
        return False
    raise ValueError(f"{name} must be a boolean (true/false/1/0), got '{raw}'.")


def _env_choice(name: str, choices: tuple[str, ...], default: str | None) -> str | None:
    raw = os.environ.get(name, "").strip().lower()
    if not raw:
        return default
    if raw not in choices:
        raise ValueError(f"{name} must be one of {choices}, got '{raw}'.")
    return raw


def _extract_env_file_arg(argv: Sequence[str] | None) -> Path | None:
    pre = argparse.ArgumentParser(add_help=False)
    pre.add_argument("--env-file", type=Path, default=None)
    known, _ = pre.parse_known_args(list(argv) if argv is not None else None)
    return known.env_file


def build_parser() -> argparse.ArgumentParser:
    """Build the CLI argument parser using .env / environment defaults."""
    default_provider = _env_choice("HARNESS_PROVIDER", ("auto", "openai", "gemini"), "auto")
    default_model = os.environ.get("HARNESS_MODEL", "").strip() or "gpt-4o-mini"
    default_thinking = _env_choice("HARNESS_THINKING_LEVEL", ("low", "medium", "high"), None)
    default_steps = _env_int("HARNESS_MAX_STEPS", 15)
    default_tokens = _env_int("HARNESS_MAX_TOKENS", 100_000)
    default_non_interactive = _env_bool("HARNESS_NON_INTERACTIVE", False)
    default_config = Path(os.environ.get("HARNESS_CONFIG", "").strip() or "harness.config.json")
    default_log = Path(os.environ.get("HARNESS_LOG", "").strip() or "logs/run.jsonl")
    default_auto_transcript = _env_bool("HARNESS_AUTO_TRANSCRIPT", True)
    raw_transcript_dir = os.environ.get("HARNESS_TRANSCRIPT_DIR", "").strip()
    default_transcript_dir = Path(raw_transcript_dir) if raw_transcript_dir else None

    parser = argparse.ArgumentParser(prog="harness", description="Core Agent Harness CLI")
    parser.add_argument(
        "--env-file",
        type=Path,
        default=None,
        help="Optional path to a .env file (auto-discovers .env by default)",
    )
    sub = parser.add_subparsers(dest="command", required=True)

    run_p = sub.add_parser("run", help="Execute an agent goal")
    run_p.add_argument("goal", nargs="?", default=None, help="Goal description for the agent")
    run_p.add_argument(
        "--non-interactive",
        action="store_true",
        default=default_non_interactive,
        help="Disable approval prompts (or set HARNESS_NON_INTERACTIVE=true)",
    )
    run_p.add_argument("--cwd", type=Path, default=Path.cwd(), help="Target workspace directory")
    run_p.add_argument("--max-steps", type=int, default=default_steps)
    run_p.add_argument("--max-tokens", type=int, default=default_tokens)
    run_p.add_argument("--config", type=Path, default=default_config)
    run_p.add_argument("--log", type=Path, default=default_log)
    run_p.add_argument("--model", default=default_model)
    run_p.add_argument(
        "--provider",
        choices=["auto", "openai", "gemini"],
        default=default_provider,
    )
    run_p.add_argument("--base-url", default=None)
    run_p.add_argument(
        "--thinking-level",
        choices=["low", "medium", "high"],
        default=default_thinking,
        help="Gemini thinking depth (low, medium, high)",
    )
    run_p.add_argument("--resume", dest="resume_session_id", default=None, help="Resume session ID")
    run_p.add_argument(
        "--fork",
        action="store_true",
        default=False,
        help="Fork --resume session into a new branch before continuing",
    )
    run_p.add_argument("--session-id", default=None, help="Explicit session ID for persistence")
    run_p.add_argument("--session-db", type=Path, default=None, help="SQLite session DB path")
    run_p.add_argument(
        "--auto-transcript",
        action=argparse.BooleanOptionalAction,
        default=default_auto_transcript,
        help="Auto-export Markdown transcript artifact after run (HARNESS_AUTO_TRANSCRIPT)",
    )
    run_p.add_argument(
        "--transcript-dir",
        type=Path,
        default=default_transcript_dir,
        help="Directory for Markdown transcript artifacts (default: <cwd>/logs/transcripts)",
    )

    chat_p = sub.add_parser("chat", help="Start interactive multi-turn conversational REPL")
    chat_p.add_argument("prompt", nargs="?", default=None, help="Optional initial prompt")
    chat_p.add_argument(
        "--non-interactive",
        action="store_true",
        default=default_non_interactive,
        help="Disable approval prompts (or set HARNESS_NON_INTERACTIVE=true)",
    )
    chat_p.add_argument("--cwd", type=Path, default=Path.cwd(), help="Target workspace directory")
    chat_p.add_argument("--max-steps", type=int, default=default_steps)
    chat_p.add_argument("--max-tokens", type=int, default=default_tokens)
    chat_p.add_argument("--config", type=Path, default=default_config)
    chat_p.add_argument("--log", type=Path, default=default_log)
    chat_p.add_argument("--model", default=default_model)
    chat_p.add_argument(
        "--provider",
        choices=["auto", "openai", "gemini"],
        default=default_provider,
    )
    chat_p.add_argument("--base-url", default=None)
    chat_p.add_argument(
        "--thinking-level",
        choices=["low", "medium", "high"],
        default=default_thinking,
        help="Gemini thinking depth (low, medium, high)",
    )
    chat_p.add_argument(
        "--resume", dest="resume_session_id", default=None, help="Resume session ID"
    )
    chat_p.add_argument(
        "--fork",
        action="store_true",
        default=False,
        help="Fork --resume session into a new branch before chatting",
    )
    chat_p.add_argument("--session-id", default=None, help="Explicit session ID for persistence")
    chat_p.add_argument("--session-db", type=Path, default=None, help="SQLite session DB path")
    chat_p.add_argument(
        "--auto-transcript",
        action=argparse.BooleanOptionalAction,
        default=default_auto_transcript,
        help="Auto-export Markdown transcript artifact after chat (HARNESS_AUTO_TRANSCRIPT)",
    )
    chat_p.add_argument(
        "--transcript-dir",
        type=Path,
        default=default_transcript_dir,
        help="Directory for Markdown transcript artifacts (default: <cwd>/logs/transcripts)",
    )

    rep_p = sub.add_parser("report", help="Print KPI report from JSONL telemetry log")
    rep_p.add_argument("--log", type=Path, default=default_log)

    tr_p = sub.add_parser(
        "transcript",
        help="Render a Markdown transcript from SessionStore checkpoints or JSONL event history",
    )
    tr_p.add_argument("--session-id", default=None, help="Session ID in SessionStore")
    tr_p.add_argument("--session-db", type=Path, default=None, help="SQLite session DB path")
    tr_p.add_argument("--cwd", type=Path, default=Path.cwd(), help="Target workspace directory")
    tr_p.add_argument("--log", type=Path, default=default_log, help="JSONL event history path")
    tr_p.add_argument("--run-id", default=None, help="Run ID to select from JSONL event history")
    tr_p.add_argument("--out", "-o", type=Path, default=None, help="Explicit output Markdown path")
    tr_p.add_argument(
        "--transcript-dir",
        type=Path,
        default=default_transcript_dir,
        help="Directory for rendered transcript (default: <cwd>/logs/transcripts)",
    )
    tr_p.add_argument("--stdout", action="store_true", help="Print rendered Markdown to stdout")
    tr_p.add_argument(
        "--max-output-chars",
        type=int,
        default=DEFAULT_MAX_OUTPUT_CHARS,
        help="Maximum characters per tool argument/output block",
    )
    return parser


def main(argv: Sequence[str] | None = None, *, llm_client: LLMClient | None = None) -> int:
    """CLI entrypoint returning OS exit code (0 on success, 1 on failure)."""
    try:
        load_harness_env(_extract_env_file_arg(argv))
        parser = build_parser()
    except (FileNotFoundError, ValueError) as exc:
        sys.stderr.write(f"Error: {exc}\n")
        return 1
    args = parser.parse_args(list(argv) if argv is not None else None)

    if args.command == "report":
        try:
            report = compute_kpi_report(args.log)
        except FileNotFoundError as exc:
            sys.stderr.write(f"Error: {exc}\n")
            return 1
        sys.stdout.write(format_kpi_report(report) + "\n")
        return 0

    if args.command == "transcript":
        return _handle_transcript_command(args)

    if args.command == "chat":
        try:
            outcomes = asyncio.run(
                run_chat_session(
                    initial_prompt=args.prompt,
                    cwd=args.cwd.resolve(),
                    non_interactive=args.non_interactive,
                    max_steps=args.max_steps,
                    max_tokens=args.max_tokens,
                    config_path=args.config,
                    log_path=args.log,
                    model=args.model,
                    provider=args.provider,
                    base_url=args.base_url,
                    thinking_level=args.thinking_level,
                    llm_client=llm_client,
                    resume_session_id=args.resume_session_id,
                    fork=args.fork,
                    session_id=args.session_id,
                    session_db_path=args.session_db,
                    auto_transcript=args.auto_transcript,
                    transcript_dir=args.transcript_dir,
                )
            )
        except Exception as exc:
            sys.stderr.write(f"Error: {exc}\n")
            return 1
        if outcomes and outcomes[-1].get("status") == "token_budget_exceeded":
            return 1
        return 0

    try:
        outcome = asyncio.run(
            run_agent_session(
                goal=args.goal,
                cwd=args.cwd.resolve(),
                non_interactive=args.non_interactive,
                max_steps=args.max_steps,
                max_tokens=args.max_tokens,
                config_path=args.config,
                log_path=args.log,
                model=args.model,
                provider=args.provider,
                base_url=args.base_url,
                thinking_level=args.thinking_level,
                llm_client=llm_client,
                resume_session_id=args.resume_session_id,
                fork=args.fork,
                session_id=args.session_id,
                session_db_path=args.session_db,
                auto_transcript=args.auto_transcript,
                transcript_dir=args.transcript_dir,
            )
        )
    except Exception as exc:
        sys.stderr.write(f"Error: {exc}\n")
        return 1

    if outcome.get("status") == "completed":
        if outcome.get("final_message"):
            sys.stdout.write(f"{outcome['final_message']}\n")
        return 0

    sys.stderr.write(
        f"Run ended with status={outcome.get('status')}: {outcome.get('error') or ''}\n"
    )
    return 1


def _handle_transcript_command(args: argparse.Namespace) -> int:
    """Render a Markdown transcript from SessionStore or JSONL Event History."""
    try:
        if args.session_id:
            db_path = args.session_db or (args.cwd.resolve() / ".agent" / "sessions.db")
            if not db_path.is_file():
                raise FileNotFoundError(f"Session database not found: {db_path}")
            store = SessionStore(db_path)
            try:
                trajectory = store.load_trajectory(args.session_id)
            finally:
                store.close()
        else:
            trajectory = load_trajectory_from_jsonl(args.log, run_id=args.run_id)

        markdown = render_transcript_markdown(
            trajectory,
            max_output_chars=args.max_output_chars,
        )
    except (FileNotFoundError, KeyError, ValueError) as exc:
        sys.stderr.write(f"Error: {exc}\n")
        return 1

    if args.stdout:
        sys.stdout.write(markdown)
        return 0

    target_dir = args.transcript_dir or (args.cwd.resolve() / "logs" / "transcripts")
    out_path = args.out or (target_dir / f"{trajectory.session_id}.md")
    written = write_transcript_artifact(markdown, out_path)
    sys.stdout.write(f"{written}\n")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
