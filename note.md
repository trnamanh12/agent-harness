# Project 1: Core Agent Harness — Implementation Notes

This document records the step-by-step evolutionary build of `agent-harness` at `/home284/284-home/project/agent-harness/`, aligned with [AGENTS.md](AGENTS.md) and [guide.md](guide.md).

---

## Step 1: Repository Init, Contracts & JSONL Walking Skeleton
**Commit:** `8c0455f` — `feat: init agent-harness repo, contracts, and JSONL telemetry`

### Actions Taken
1. **Repository & Python Environment:**
   - Initialized Git (`git init`).
   - Created [.gitignore](.gitignore) ignoring `.venv/`, `logs/`, `__pycache__/`, `.pytest_cache/`, `.ruff_cache/`, `*.pyc`, `.coverage`, `dist/`, `build/`, and `*.egg-info/`.
   - Created [pyproject.toml](pyproject.toml) targeting Python `>=3.12` (`name = "agent-harness"`) with:
     - Runtime dependencies: `pydantic>=2.7`, `mcp>=1.0`, `httpx>=0.27`.
     - Dev dependencies (`[dependency-groups]`): `pytest>=8.0`, `pytest-asyncio>=0.24`, `ruff>=0.6`.
     - `pytest` config: `testpaths = ["src", "tests"]`, `asyncio_mode = "auto"`, `asyncio_default_fixture_loop_scope = "function"`.
     - Wheel exclusion of colocated tests (`exclude = ["**/*_test.py"]`) and script entrypoint `harness = "harness.cli.main:main"`.
2. **Pure Domain Contracts (`src/harness/contracts/`):**
   - Created 4 `@runtime_checkable` `Protocol` sockets, each strictly `<= 30` lines:
     - [runtime.py](src/harness/contracts/runtime.py) (`CommandRunner`)
     - [context.py](src/harness/contracts/context.py) (`ContextProvider`)
     - [telemetry.py](src/harness/contracts/telemetry.py) (`EventSink`)
     - [agent.py](src/harness/contracts/agent.py) (`AgentExecutor`)
3. **Core Telemetry & Context Adapters (`src/harness/core/`):**
   - [telemetry.py](src/harness/core/telemetry.py): `JsonlEventSink` writing line-flushed JSONL records (`run_id`, `ts`, `event_type`, `payload`) with `os.fsync` on `flush()` and boundary validation for `event_type` and `payload`.
   - [context.py](src/harness/core/context.py): `SimpleContextProvider` maintaining a bounded message list (preserving system prompt on trim) with recorded token tracking and character-based fallback estimation.
4. **Verification:**
   - Added colocated tests: [contracts_test.py](src/harness/contracts/contracts_test.py), [telemetry_test.py](src/harness/core/telemetry_test.py), and [context_test.py](src/harness/core/context_test.py).
   - Ran `uv sync`, `uv run ruff format --check src`, `uv run ruff check src`, and `uv run pytest src/ -v` (**8 passed in 0.04s**).

---

## Step 2: Bounded Execution Loop, OpenAI Client & Concurrent Tool Dispatch
**Commit:** `bae2b88` — `feat: add bounded execution loop, OpenAI client, and concurrent tool dispatch`

### Actions Taken
1. **Bounded Schemas:**
   - [schemas.py](src/harness/core/schemas.py): Defined Pydantic v2 models `ToolCall`, `ToolObservation`, `LLMResponse`, `LoopConfig(max_steps=15, max_tokens=100_000)`, and `RunOutcome`.
2. **OpenAI-Compatible Async Client & Mock:**
   - [openai_client.py](src/harness/core/openai_client.py): Implemented `LLMClient` protocol, `OpenAIChatClient` (using `httpx.AsyncClient` against `/v1/chat/completions`, with optional `transport` and `request_executor` hooks), and `MockLLMClient` for deterministic offline testing.
   - Malformed tool-call JSON arguments are captured in `ToolCall.parse_error` rather than crashing the client.
3. **Bounded Agent Loop:**
   - [agent_loop.py](src/harness/core/agent_loop.py): Implemented `ToolExecutor` protocol and `BoundedAgentLoop` (conforming to `AgentExecutor`):
     - Enforces `max_steps` (`max_steps_exceeded`) and `max_tokens` (`token_budget_exceeded`).
     - Dispatches multi-tool turns concurrently via `asyncio.gather` while appending tool observations to context in exact original `tool_calls` order.
     - Returns structured error observations for `parse_error` or tool exceptions and emits `run_started`, `llm_turn`, `tool_call`, `tool_result`, and `run_finished` events.
4. **Verification:**
   - Added [openai_client_test.py](src/harness/core/openai_client_test.py) and [agent_loop_test.py](src/harness/core/agent_loop_test.py).
   - Ran `ruff` and `uv run pytest src/ -v` (**13 passed in 0.37s**).

---

## Step 3: Standard MCP Server & Client (`stdio`)
**Commit:** `ca6f61b` — `feat: add stdio MCP server, client, and E2E bug-fix test`

### Actions Taken
1. **SDK Compatibility Check:**
   - `uv sync` installed `mcp==2.3.0`, where `mcp.server.fastmcp.FastMCP` was renamed to `mcp.server.mcpserver.MCPServer`. Inspected `MCPServer.run` and `ClientSession.call_tool` signatures before implementing.
2. **Tool Schemas & Atomic MCP Server:**
   - [schemas.py](src/harness/tools/schemas.py): Added `ReadFileArgs`, `EditFileArgs`, `RunShellArgs`, and `GitOpsArgs` with Pydantic range and commit-message validators.
   - [mcp_server.py](src/harness/tools/mcp_server.py): Implemented `create_mcp_server()` exposing `read_file`, `edit_file` (requiring `expected_text` match and writing atomically via `tempfile.mkstemp` + `os.fsync` + `os.replace`), `run_shell`, and `git_ops` (`status`, `diff`, `commit`).
3. **Stdio MCP Client & Executor Adapter:**
   - [mcp_client.py](src/harness/tools/mcp_client.py): Implemented `McpStdioClient` (using `stdio_client` + `ClientSession` + `AsyncExitStack`) and `McpToolExecutor` converting MCP tool descriptors into OpenAI function schemas.
4. **Verification:**
   - Added unit tests in [mcp_server_test.py](src/harness/tools/mcp_server_test.py) and an isolated `tmp_path` E2E test in [test_mcp_fix.py](tests/e2e/test_mcp_fix.py) that spawns `mcp_server.py` over `stdio`, patches a buggy `add()` function, and verifies `pytest` passes.
   - Ran `ruff` and `uv run pytest -v` (**17 passed in 1.56s**).

---

## Step 4: On-Demand Skills Loader & Security Hooks
**Commit:** `a1bdb4e` — `feat: add on-demand SkillLoader and Python-enforced security hooks`

### Actions Taken
1. **On-Demand Skills:**
   - Created [skills/fix-and-pr.md](skills/fix-and-pr.md) with frontmatter triggers (`fix, bug, test, pr`).
   - [skills.py](src/harness/core/skills.py): Implemented `SkillLoader` to parse skill frontmatter lazily, match triggers on word boundaries, and inject matched skills idempotently (tracking `_loaded` names to avoid duplicates).
2. **Pure Domain Security Policy & Hook Pipeline:**
   - [policy.py](src/harness/hooks/policy.py): Implemented zero-I/O `SecurityPolicy` enforcing:
     - Hard denial of secret paths (`.env`, `.env.*`, `~/.ssh`, `id_rsa`, `id_ed25519`, `.aws/credentials`, `.git/config`), including `posixpath.normpath` traversal checks and shell token inspection.
     - Hard denial of dangerous commands (`rm -rf`, `sudo`, `mkfs`, `dd if=`, fork bombs, `chmod -R 777 /`).
     - Interactive 3-tier (`allow` / `ask` / `deny`) vs `--non-interactive` strict command allowlist (rejecting command substitution and un-allowlisted chained segments).
   - [pipeline.py](src/harness/hooks/pipeline.py): Implemented `HookedToolExecutor` running `SecurityPolicy` pre-hooks (with optional `approval_callback`) and automatic `ruff format` + `ruff check` post-hooks after `.py` edits.
3. **Verification:**
   - Added [skills_test.py](src/harness/core/skills_test.py), [policy_test.py](src/harness/hooks/policy_test.py), [pipeline_test.py](src/harness/hooks/pipeline_test.py), and [test_security_hooks.py](tests/adversarial/test_security_hooks.py).
   - Ran `ruff` and `uv run pytest -v` (**24 passed in 1.51s**).

---

## Step 5: Resilience Layer & Dynamic Tool Registry
**Commit:** `143dcbe` — `feat: add resilience layer and dynamic MCP tool registry`

### Actions Taken
1. **Resilience Primitives (`src/harness/resilience/`):**
   - [process_runner.py](src/harness/resilience/process_runner.py): Implemented `ProcessGroupRunner` (`CommandRunner`) using `start_new_session=True` and `os.killpg(proc.pid, signal.SIGKILL)` on timeout; wired as default runner in [mcp_server.py](src/harness/tools/mcp_server.py).
   - [retry.py](src/harness/resilience/retry.py): Implemented `retry_with_jitter` (PEP 695 generic `retry_with_jitter[T]`, updated after `ruff` `UP047` lint check) retrying only `httpx.TransportError` and HTTP `429`/`500`/`502`/`503`/`504` while failing fast on `4xx`.
   - [edit_fallback.py](src/harness/resilience/edit_fallback.py): Implemented `rewrite_function` (AST span lookup + `ast.parse` syntax validation + atomic write) and `TieredEditExecutor` falling back to AST rewrite when `edit_file` fails with line/text drift and `function_name` is supplied.
2. **Dynamic Tool Registry & Config:**
   - Created [harness.config.json](harness.config.json).
   - [registry.py](src/harness/tools/registry.py): Implemented `HarnessConfig` and `DynamicToolRegistry` exposing `search_tools(query)` for on-demand tool discovery/activation and routing tool calls across multiple configured MCP servers.
   - **Bug Fixed During Step 5 Testing:** `DynamicToolRegistry.connect_all()` initially iterated over the return value of `await self._stack.enter_async_context(client)` (which returns `McpStdioClient`, not `list[Tool]`), causing `test_registry_connects_searches_and_executes` to fail and hang during teardown. Fixed by calling `client.list_tools()` after entering the context.
3. **Verification:**
   - Added [process_runner_test.py](src/harness/resilience/process_runner_test.py), [retry_test.py](src/harness/resilience/retry_test.py), [edit_fallback_test.py](src/harness/resilience/edit_fallback_test.py), [registry_test.py](src/harness/tools/registry_test.py), and [test_resilience.py](tests/adversarial/test_resilience.py) (proving zero orphan `sleep 120` child processes and multi-server `search_tools` discovery).
   - Ran `ruff` and `uv run pytest -v` (**32 passed in 3.93s**).

---

## Step 6: Headless CLI, KPI Report & GitHub Actions CI/CD
**Commit:** `f115207` — `feat: add headless CLI, KPI telemetry report, and CI autofix workflow`

### Actions Taken
1. **KPI Telemetry Report:**
   - [kpi.py](src/harness/cli/kpi.py): Implemented `KpiReport`, `compute_kpi_report` (calculating task success rate, tool success rate, avg/p95 tool latency, total tokens, and estimated USD cost from `logs/run.jsonl`), and `format_kpi_report`.
2. **CLI Entrypoint:**
   - [main.py](src/harness/cli/main.py): Implemented `harness run` and `harness report` wiring `DynamicToolRegistry`, `TieredEditExecutor`, `HookedToolExecutor`, `ProcessGroupRunner`, `SkillLoader`, `OpenAIChatClient` (with `retry_with_jitter`), and `BoundedAgentLoop`. Supports interactive `[Y/N]` prompts and `--non-interactive` mode returning OS exit code `0` on completion or `1` on failure/budget exhaustion.
3. **CI/CD Workflow:**
   - Created [.github/workflows/agent-autofix.yml](.github/workflows/agent-autofix.yml) running `ruff format --check`, `ruff check`, and `pytest -v`, plus a `workflow_dispatch` `agent-autofix` job with `concurrency:` locking, scoped `permissions:`, and `HARNESS_GOAL` env-var indirection.
4. **Verification:**
   - Added [kpi_test.py](src/harness/cli/kpi_test.py), [main_test.py](src/harness/cli/main_test.py), and [test_cli_and_kpi.py](tests/e2e/test_cli_and_kpi.py).
   - Ran final checks:
     - `uv run ruff format src tests`
     - `uv run ruff check src tests` (`All checks passed!`)
     - `timeout 30 uv run pytest -v` (**36 passed in 6.23s**)

---

# Project 2: Repo Context & Memory Engine — Implementation Notes

## Stage 1: Plug-In Seam & Golden Baseline
**Commits:** `1eb6ada` (Plug-in seam), Stage 1 benchmark & baseline commit

### Actions Taken
1. **ContextProvider Lifecycle Seam (`1eb6ada`):**
   - [context.py](src/harness/contracts/context.py): Extended `ContextProvider` protocol (`<= 30` lines, stdlib-only) with `async def before_llm_call(state)` and `async def after_step(step_record)`.
   - [context.py](src/harness/core/context.py): Added no-op `before_llm_call` / `after_step` implementations on `SimpleContextProvider` to preserve 100% Project 1 compatibility.
   - [agent_loop.py](src/harness/core/agent_loop.py): Wired `before_llm_call` before `llm.chat()` and `after_step` (via shared `_build_step_record` helper) on both completion and tool-execution steps.
2. **210-File Benchmark Harness & Baseline:**
   - [fixture_repo.py](benchmarks/fixture_repo.py): Deterministic 210-file Python project generator featuring 4 modules over 1,000 lines and 5 real multi-file bugs (`pagination_off_by_one`, `config_override_precedence`, `cache_invalidation_key`, `validation_contract_drift`, `retry_backoff_cap`).
   - [tasks.py](benchmarks/tasks.py) & [run_benchmark.py](benchmarks/run_benchmark.py): Runs each bug-fix task in an isolated temp workspace through real `BoundedAgentLoop`, `McpStdioClient`, `HookedToolExecutor`, and pre/post `pytest` checks.
   - [p1_baseline.json](benchmarks/p1_baseline.json): Recorded Project 1 baseline (`pass_rate=1.0` [5/5], `total_tokens=213600`, `steps=30`, `latency_sec=7.04s`).
3. **Verification:**
   - Added [test_benchmark_baseline.py](tests/e2e/test_benchmark_baseline.py) and enabled `pythonpath = ["."]` in [pyproject.toml](pyproject.toml).
   - `uv run ruff format --check src tests benchmarks && uv run ruff check src tests benchmarks` passed (`53 files already formatted`, `All checks passed!`).
   - `uv run pytest -v` passed (**46 passed in 18.71s**).

---

## Stage 2: Crash-Safe Sessions & Persistent Repo Memory
**Commits:** SQLite WAL `SessionStore`, `RepoMemoryLoader`, `SessionContextProvider` + `--resume` CLI

### Actions Taken
1. **SQLite WAL Session Store:**
   - [session_store.py](src/harness/context/session_store.py) & [session_store_test.py](src/harness/context/session_store_test.py): Implemented `SessionStore` with `PRAGMA journal_mode=WAL`, `PRAGMA synchronous=NORMAL`, `BEGIN IMMEDIATE` atomic transactions, and `INSERT OR IGNORE` idempotent step recording (`UNIQUE(session_id, step_num)`).
2. **Persistent Repo Memory & Stale Pruning:**
   - [repo_memory.py](src/harness/context/repo_memory.py) & [repo_memory_test.py](src/harness/context/repo_memory_test.py): Implemented `RepoMemoryLoader` loading `.agent/memory.md`, verifying referenced file paths and CLI commands against the live repo, pruning stale entries, and enforcing a hard `1,500`-token cap.
3. **SessionContextProvider & CLI `--resume`:**
   - [session_context.py](src/harness/context/session_context.py) & [session_context_test.py](src/harness/context/session_context_test.py): Implemented `SessionContextProvider` keeping static system prompt + `.agent/memory.md` at the top prefix, persisting each step in `after_step()`, and hydrating state on `resume()`.
   - [agent_loop.py](src/harness/core/agent_loop.py) & [main.py](src/harness/cli/main.py): Added `--resume <session_id>`, `--session-id`, and `--session-db` CLI flags; loop skips duplicate goal/skill injection and continues from restored step/token counts.
   - [test_architecture.py](tests/architecture/test_architecture.py): Added `context` layer boundary and colocation test enforcement.
4. **Verification:**
   - Added [test_resume_crash.py](tests/e2e/test_resume_crash.py) proving `SIGKILL` at step 4 followed by `--resume` completes with zero duplicate tool executions.
   - `uv run ruff format --check src tests benchmarks && uv run ruff check src tests benchmarks` passed (`61 files already formatted`, `All checks passed!`).
   - `uv run pytest -v` passed (**54 passed in 20.90s**).

---

## Stage 3: Token Budget Guard, Cache-Safe Compaction & Prompt Tuning
**Commits:** `TokenBudgetGuard`, Two-Tier `ContextCompactor`, and prompt/tool description tuning

### Actions Taken
1. **Token Budget Guard & Prefix-Cache Invariance:**
   - Added `tiktoken` dependency in [pyproject.toml](pyproject.toml).
   - [token_budget.py](src/harness/context/token_budget.py) & [token_budget_test.py](src/harness/context/token_budget_test.py): Implemented `TokenBudgetGuard` counting static prefix, dynamic history, and tool-schema tokens, computing a canonical `prefix_hash`, and triggering compaction at `70%` of context budget.
2. **Two-Tier Prompt-Cache-Safe Compactor:**
   - [compactor.py](src/harness/context/compactor.py) & [compactor_test.py](src/harness/context/compactor_test.py): Implemented `ContextCompactor` keeping static system prompt, `.agent/memory.md`, tool definitions, original user goal, and the last 4 steps untouched:
     - **Tier 1 (Zero LLM cost):** Replaces older tool outputs with compact 3-line stubs preserving file paths/commands and error codes.
     - **Tier 2 (LLM summary):** Summarizes older middle turns only if still >= 70% after Tier 1.
   - [session_context.py](src/harness/context/session_context.py): Wired `TokenBudgetGuard` and `ContextCompactor` into `before_llm_call()`.
3. **Prompt & Tool Description Tuning:**
   - [schemas.py](src/harness/core/schemas.py), [registry.py](src/harness/tools/registry.py), and [mcp_server.py](src/harness/tools/mcp_server.py): Tightened `LoopConfig.system_prompt` and MCP tool descriptions (`search_tools`, `read_file`, `edit_file`, `run_shell`, `git_ops`) to prevent 1-indexed range errors and `expected_text` prefix mistakes.
4. **Verification:**
   - Added [test_compaction_budget.py](tests/e2e/test_compaction_budget.py) verifying a noisy 25-step run stays flat under cap with an invariant `prefix_hash` and preserved original goal.
