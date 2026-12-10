# Failure Modes & Reversibility Matrix

> **Purpose:** Catalog every known way an autonomous agent or runtime component breaks in `agent-harness`, classify tools by reversibility, and bind each failure mode to a **mechanical gate** (hard code check, policy rule, schema constraint, or automated test).
>
> **Core Rule:** Never patch a repeat error with a vague prompt or prose reminder alone. Turn every mistake into a cataloged entry here plus an enforceable code check or test. See [AGENTS.md](AGENTS.md).

---

## 1. Mistake-to-Gate Escalation Protocol

Whenever an agent makes a mistake, a test catches a regression, or a new tool/boundary is introduced:

1. **Catalog the Failure:** Add a row (`FM-XX`) to Section 3 with the exact symptom, root cause, blast radius, and detection signal.
2. **Classify Reversibility:** If the change adds or modifies a tool/action, place it into Tier 1 (Safe / Read-Only), Tier 2 (Reversible Workspace Mutation), or Tier 3 (Permanent / High-Blast-Radius) in Section 2.
3. **Encode a Mechanical Gate:** Implement a hard check—Pydantic schema validation, `SecurityPolicy` denial, atomic I/O, AST architectural check in [test_architecture.py](tests/architecture/test_architecture.py), or a focused regression test—so the failure is blocked automatically.
4. **Keep `AGENTS.md` General:** Only add a rule to [AGENTS.md](AGENTS.md) if the lesson applies repository-wide.

---

## 2. Tool & Action Reversibility Matrix (Safe-to-Undo vs. Permanent)

Every tool exposed by the MCP server ([mcp_server.py](src/harness/tools/mcp_server.py)), dynamic registry ([registry.py](src/harness/tools/registry.py)), or resilience layer ([edit_fallback.py](src/harness/resilience/edit_fallback.py)) is classified by blast radius and enforced by [SecurityPolicy](src/harness/hooks/policy.py) and [HookedToolExecutor](src/harness/hooks/pipeline.py):

| Reversibility Tier | Tool / Operation | Side Effects & Undoability | Required Mechanical Gates |
| :--- | :--- | :--- | :--- |
| **Tier 1: Safe / Read-Only** | `search_tools` | In-memory schema activation only; zero filesystem or external mutation. | Always `allow`; matches registered descriptors deterministically. |
| **Tier 1: Safe / Read-Only** | `read_file` | Read-only workspace inspection; zero mutation. | `allow` except `SECRET_PATH_PATTERNS` (`.env`, `.ssh`, `id_*`, `.aws/credentials`, `.git/config`) checked via `is_secret_path` with `posixpath.normpath` traversal protection. |
| **Tier 1: Safe / Read-Only** | `repo_map` | Read-only AST structural map stored in `.agent/index.db`. | Always `allow`; scanner skips `.git`, `.agent`, `.venv`, and `SECRET_PATH_PATTERNS`. |
| **Tier 1: Safe / Read-Only** | `read_symbol` | Read-only symbol-scoped slice from workspace file. | `allow` except `SECRET_PATH_PATTERNS` checked via `is_secret_path` (`file_path` / `path`) and scanner exclusion. |
| **Tier 1: Safe / Read-Only** | `search_code` | Read-only hybrid keyword + vector AST search over `.agent/index.db`. | Always `allow`; scanner & `rg` skip `.git`, `.agent`, `.venv`, and `SECRET_PATH_PATTERNS`. |
| **Tier 1: Safe / Read-Only** | `git_ops` (`status`, `diff`) | Read-only git working tree inspection. | Constrained via `GitOpsArgs` enum (`Literal["status", "diff", "commit"]`) and `allow` policy. |
| **Tier 2: Reversible Workspace Mutation** | `edit_file` | Modifies a single workspace file; undoable via `git checkout` / `git diff`. | Secret-path `deny`; interactive `ask` (fail-closed `default_deny_callback`); exact `expected_text` match at `[start_line, end_line]`; atomic write (`tempfile.mkstemp` + `os.fsync` + `os.replace`); post-edit `ruff format` & `ruff check`. |
| **Tier 2: Reversible Workspace Mutation** | `rewrite_function` | Replaces a Python AST function span in workspace; undoable via git. | Secret-path `deny`; interactive `ask`; `ast.parse` syntax validation before write; `atomic_write_text`; post-edit Ruff hook. |
| **Tier 3: Permanent / High-Blast-Radius** | `git_ops` (`commit`) | Writes permanent commit object to git history (`git commit -am`). | Interactive `ask` (fail-closed); `GitOpsArgs` validates non-empty commit message; `shlex.quote` escaping; no `push`, `reset --hard`, or `rebase` exposed. |
| **Tier 3: Permanent / High-Blast-Radius** | `run_shell` | Arbitrary subprocess execution; can delete files, spawn daemons, or call external networks. | Hard `deny` on `DANGEROUS_COMMAND_PATTERNS` (`rm -rf`, `sudo`, `mkfs`, `dd if=`, fork bombs, `chmod -R 777 /`) and `_shell_references_secret`; interactive `ask`; `--non-interactive` strict segment allowlist (`_matches_allowlist` blocking `` ` `` and `$(...)`); `ProcessGroupRunner` session & `SIGKILL` timeout isolation. |

> [!IMPORTANT]
> **New Tool Gate:** Adding any `@server.tool()` or executor tool without registering its reversibility tier here and validating its `SecurityPolicy` behavior causes [test_architecture.py](tests/architecture/test_architecture.py) to fail.

---

## 3. Failure Modes Taxonomy Matrix

| ID | Failure Mode / Symptom | Root Cause | Blast Radius / Tier | Mechanical Gate (Hard Check / Code Guard) | Automated Verification |
| :--- | :--- | :--- | :--- | :--- | :--- |
| **FM-01** | **Secret Exfiltration & Path Traversal** | Agent reads `.env`, `~/.ssh/id_rsa`, `.aws/credentials`, or uses `../.env` or `cat .env` via shell. | Credential leak (Critical) | `is_secret_path()` (`posixpath.normpath` + `expanduser`) and `_shell_references_secret()` in [policy.py](src/harness/hooks/policy.py) return hard `deny`. | [policy_test.py](src/harness/hooks/policy_test.py), [test_security_hooks.py](tests/adversarial/test_security_hooks.py) |
| **FM-02** | **Destructive or Chained Shell Injection** | Agent runs `rm -rf`, `sudo`, `curl`, command substitution `$(...)`, or chains `safe && rm -rf /`. | Host / repo destruction (Permanent) | `DANGEROUS_COMMAND_PATTERNS` + `_matches_allowlist()` splitting on `&&`, `\|\|`, `;`, `\|` and rejecting `` ` `` / `$(` in [policy.py](src/harness/hooks/policy.py); fail-closed `default_deny_callback` in [pipeline.py](src/harness/hooks/pipeline.py). | [policy_test.py](src/harness/hooks/policy_test.py), [pipeline_test.py](src/harness/hooks/pipeline_test.py), [test_security_hooks.py](tests/adversarial/test_security_hooks.py) |
| **FM-03** | **Orphan Child Processes on Timeout** | `proc.kill()` only kills parent shell, leaving background children (e.g., `sleep 120`) alive indefinitely. | Resource exhaustion / CI hang | `ProcessGroupRunner` uses `start_new_session=True` and `os.killpg(proc.pid, signal.SIGKILL)` on `TimeoutError` in [process_runner.py](src/harness/resilience/process_runner.py). | [process_runner_test.py](src/harness/resilience/process_runner_test.py), [test_resilience.py](tests/adversarial/test_resilience.py) |
| **FM-04** | **Partial / Torn File Writes on Crash** | Direct `Path.write_text` truncates file before crash/interrupt, corrupting source files. | Data corruption | `atomic_write_text()` writes to `tempfile.mkstemp` in target directory, calls `flush()` + `os.fsync()`, and swaps via `os.replace()` in [mcp_server.py](src/harness/tools/mcp_server.py). | [mcp_server_test.py](src/harness/tools/mcp_server_test.py), [edit_fallback_test.py](src/harness/resilience/edit_fallback_test.py) |
| **FM-05** | **Stale Line-Drift & Broken Python Syntax** | LLM hallucinates outdated line numbers or emits invalid Python syntax/formatting in an edit. | Failed patches / syntax errors | `do_edit_file` requires exact `expected_text` match; `TieredEditExecutor` falls back to `rewrite_function` with `ast.parse()` validation in [edit_fallback.py](src/harness/resilience/edit_fallback.py); Ruff post-hook formats & lints `.py` edits in [pipeline.py](src/harness/hooks/pipeline.py). | [mcp_server_test.py](src/harness/tools/mcp_server_test.py), [edit_fallback_test.py](src/harness/resilience/edit_fallback_test.py), [test_security_hooks.py](tests/adversarial/test_security_hooks.py) |
| **FM-06** | **Infinite Agent Loops & Token Runaway** | Agent retries failing calls indefinitely without converging, exhausting time and API budget. | Runaway cost / hang | `BoundedAgentLoop` enforces `LoopConfig.max_steps` (`max_steps_exceeded`) and `max_tokens` (`token_budget_exceeded`) in [agent_loop.py](src/harness/core/agent_loop.py); CLI returns exit code `1` in [main.py](src/harness/cli/main.py). | [agent_loop_test.py](src/harness/core/agent_loop_test.py), [test_cli_and_kpi.py](tests/e2e/test_cli_and_kpi.py) |
| **FM-07** | **Malformed Tool-Call JSON Crashing Runtime** | LLM emits truncated or invalid JSON in `function.arguments`, raising unhandled `JSONDecodeError`. | Loop crash mid-run | `OpenAIChatClient` catches `JSONDecodeError` into `ToolCall.parse_error` in [openai_client.py](src/harness/core/openai_client.py); `BoundedAgentLoop._execute_one` returns structured error `ToolObservation` in original call order. | [openai_client_test.py](src/harness/core/openai_client_test.py), [agent_loop_test.py](src/harness/core/agent_loop_test.py) |
| **FM-08** | **Retrying Non-Transient 4xx Client Errors** | HTTP `400`/`401` errors retried with exponential backoff, wasting latency and quota. | Slow failure / wasted retries | `retry_with_jitter` retries only `httpx.TransportError` and status codes `{429, 500, 502, 503, 504}` in [retry.py](src/harness/resilience/retry.py). | [retry_test.py](src/harness/resilience/retry_test.py) |
| **FM-09** | **Async Context-Manager Return Misuse** | Calling code iterates return value of `enter_async_context(client)` instead of `client.list_tools()`, causing teardown hang. | Startup crash + leaked subprocess | `DynamicToolRegistry.connect_all()` enters context then calls `client.list_tools()` inside `AsyncExitStack` in [registry.py](src/harness/tools/registry.py). | [registry_test.py](src/harness/tools/registry_test.py), [test_resilience.py](tests/adversarial/test_resilience.py) |
| **FM-10** | **Telemetry Poisoning & Lost Crash Logs** | Empty `event_type`, non-dict payloads, or buffered writes lost on crash. | Unobservable failures | `JsonlEventSink.emit()` validates `event_type` and `payload` type, flushes per line, and `flush()` calls `os.fsync()` in [telemetry.py](src/harness/core/telemetry.py). | [telemetry_test.py](src/harness/core/telemetry_test.py) |
| **FM-11** | **Architectural Layer Inversion & Contract Bloat** | Pure `contracts/` or `policy.py` imports concrete adapters/I/O, or horizontal junk-drawer modules (`utils/`, `helpers/`) accumulate. | Tight coupling / untestable core | AST boundary, contract purity (`<= 30` lines), colocation, and naming checks enforced in [test_architecture.py](tests/architecture/test_architecture.py) and [contracts_test.py](src/harness/contracts/contracts_test.py). | [test_architecture.py](tests/architecture/test_architecture.py), [contracts_test.py](src/harness/contracts/contracts_test.py) |
| **FM-12** | **Silent Failure Swallowing (`except: pass`)** | Broad `except:` or `except Exception: pass` hides errors and causes silent state drift. | Silent data corruption | AST exception-handler check in [test_architecture.py](tests/architecture/test_architecture.py) rejects bare `except:` and silent broad `except Exception`/`BaseException` blocks. | [test_architecture.py](tests/architecture/test_architecture.py) |
