# agent-harness

A  coding-agent runtime built for predictable execution, crash recovery, and mechanical safety.

Instead of relying on prompt instructions alone to keep an autonomous coding agent safe, `agent-harness` enforces **hard mechanical gates** at every layer: bounded step and token budgets, three-tier tool reversibility policies, process-group timeout isolation, atomic file writes, AST-validated edit fallbacks, and strict architectural boundary checks.

---

## Why `agent-harness`?

- **Bounded & Resumable Execution:** Every run executes inside `BoundedAgentLoop` with explicit `--max-steps` and `--max-tokens` limits. Conversation state, tool calls, and provider metadata are persisted in SQLite (`.agent/sessions.db`), allowing interrupted runs to be resumed cleanly with `--resume`.
- **Defense-in-Depth Security:** Every tool is classified into a **Reversibility Tier** (Read-Only, Reversible Workspace Mutation, or Permanent / High-Blast-Radius) and gated by `SecurityPolicy` and `HookedToolExecutor`. Secret paths (`.env`, `.ssh`, `.aws/credentials`, `.git/config`) are denied, `fetch_url` blocks SSRF targets, `--non-interactive` mode enforces a strict command allowlist, and interactive runs fail closed on `[y/N]` prompts.
- **Crash-Resilient Tooling:** File edits use `atomic_write_text` (`tempfile` + `os.fsync` + `os.replace`), fall back to AST-validated `rewrite_function` when line-based edits drift, automatically run `ruff format` and `ruff check` on `.py` edits, and isolate shell commands in dedicated process groups (`SIGKILL` on timeout so no orphan child processes survive).
- **Hybrid Codebase Intelligence:** Uses `tree-sitter` to build a structural `repo_map` and symbol index in `.agent/index.db`, pairing `sqlite-vec` vector similarity with `ripgrep`/BM25 keyword search via Reciprocal Rank Fusion (`search_code`).
- **Multi-Provider LLM Support:** Ships with native `OpenAIChatClient` (including custom `--base-url` endpoints) and `GeminiChatClient` (with `--thinking-level` support and `thought_signature` round-tripping across turns and `--resume`), both backed by jittered exponential retry on transient errors.
- **Observable & Benchmarked:** Every run emits `fsync`-flushed JSONL telemetry (`logs/run.jsonl`) summarized by `harness report`, and auto-exports a secret-redacted Markdown Run Artifact (`logs/transcripts/<session_id>.md`) from SQLite checkpoints (re-renderable anytime via `harness transcript`). The repository also includes architecture tests, adversarial security/resilience suites, end-to-end tests, and a reproducible benchmark suite.

---

## Quick Start

### 1. Prerequisites

- **Python 3.12+**
- **[uv](https://docs.astral.sh/uv/)** (recommended for dependency management and running commands)
- **ripgrep (`rg`)** *(optional, recommended for fast keyword matching in `search_code`)*

### 2. Install

```bash
git clone <repository-url>
cd agent-harness
uv sync
```

### 3. Configure API Keys

Set your provider API key in the environment or in a `.env` file in the project root (auto-discovered via `--env-file` or `find_dotenv`, without overriding already-exported shell variables):

```bash
# For OpenAI (or OpenAI-compatible endpoints)
export OPENAI_API_KEY="sk-..."

# Or for Google Gemini
export GEMINI_API_KEY="AIza..."
```

### 4. Run Your First Task

```bash
# Run interactively with OpenAI (default: gpt-4o-mini)
uv run harness run "Inspect the repository and explain how SecurityPolicy works"

# Run with Google Gemini and medium thinking depth
uv run harness run "Add unit tests for token_budget.py" \
  --provider gemini \
  --model gemini-2.5-flash \
  --thinking-level medium

# Run unattended in CI/automation (strictly enforces command_allowlist)
uv run harness run "Run pytest and summarize any failures" --non-interactive

# Start an interactive multi-turn conversational REPL
uv run harness chat

# Resume an interrupted session, continue with a new prompt, or fork a branch
uv run harness run --resume <session-id>
uv run harness run --resume <session-id> "Now add unit tests for the fix"
uv run harness chat --resume <session-id> --fork

# View operational KPIs from telemetry logs
uv run harness report --log logs/run.jsonl

# Re-render a Markdown transcript from SessionStore checkpoints or JSONL event history
uv run harness transcript --session-id <session-id>
uv run harness transcript --log logs/run.jsonl --stdout
```

---

## Architecture

`agent-harness` is organized by **business capability** with strict one-way dependency flow, verified mechanically by `tests/architecture/test_architecture.py`:

```text
  [ CLI (harness) ]
         │
         ▼
  [ BoundedAgentLoop ] ◄──► [ SessionContextProvider / Compactor / SkillLoader ]
         │
         ├──► [ LLMClient ] (OpenAIChatClient | GeminiChatClient + retry_with_jitter)
         │
         └──► [ HookedToolExecutor ] (SecurityPolicy + ProcessGroupRunner + Ruff post-hook)
                     │
                     ▼
              [ TieredEditExecutor ] (edit_file -> AST rewrite_function fallback)
                     │
                     ▼
              [ DynamicToolRegistry ] ◄──► [ MCP Server (stdio) ]
                                                  │
                                                  ├──► Workspace & Git Tools
                                                  ├──► AST RepoMap & Hybrid Search (.agent/index.db)
                                                  └──► Web Search & SSRF-Safe Fetch
```

### Package Layout

| Package | Responsibility |
| :--- | :--- |
| `src/harness/contracts/` | Pure stdlib-only `Protocol` interfaces (`agent.py`, `context.py`, `runtime.py`, `telemetry.py`). |
| `src/harness/core/` | `BoundedAgentLoop`, `OpenAIChatClient`, `GeminiChatClient`, Pydantic schemas, `SkillLoader`, and JSONL telemetry. |
| `src/harness/context/` | SQLite `SessionStore`, `SessionContextProvider`, `TokenBudgetGuard`, two-tier prompt-cache-safe `Compactor`, `repo_memory`, and Markdown `transcript` projection. |
| `src/harness/hooks/` | `SecurityPolicy` (allow/ask/deny rules, secret-path & SSRF checks) and `HookedToolExecutor` pipeline. |
| `src/harness/indexing/` | `tree-sitter` Python AST parser, `RepoMapIndex`, and `HybridCodeSearch` (`sqlite-vec` + `ripgrep`/BM25 + RRF). |
| `src/harness/resilience/` | `TieredEditExecutor` (`rewrite_function` fallback), `ProcessGroupRunner`, and `retry_with_jitter`. |
| `src/harness/tools/` | MCP stdio server (`mcp_server.py`), `mcp_client.py`, and `DynamicToolRegistry` with on-demand `search_tools`. |
| `src/harness/cli/` | `harness` CLI entrypoint (`run`, `chat`, `report`, `transcript`), `ReplInputCoordinator`, and KPI report computation. |

Unit tests are colocated directly alongside the modules they verify (`*_test.py`).

---

## Built-in Tools & Reversibility Tiers

Every tool is classified by blast radius in [FAILURE_MODES.md](FAILURE_MODES.md) and gated before execution:

| Tier | Tools | Behavior & Mechanical Gates |
| :--- | :--- | :--- |
| **Tier 1: Safe / Read-Only** | `read_file`, `repo_map`, `read_symbol`, `search_code`, `search_tools`, `git_ops` (`status`, `diff`), `web_search`, `fetch_url` | Allowed by default. Blocks secret paths (`.env`, `.ssh`, `id_*`, `.aws/credentials`, `.git/config`) and SSRF targets (`localhost`, RFC1918, link-local metadata IPs). Caps web payloads. |
| **Tier 2: Reversible Mutation** | `edit_file`, `write_file`, `rewrite_function` | Denied on secret paths; requires interactive approval (`ask`); writes atomically via `os.fsync` + `os.replace`; validates `expected_text` or `ast.parse`; runs `ruff` and live index sync on `.py` files. |
| **Tier 3: Permanent / High-Blast** | `run_shell`, `git_ops` (`commit`) | Interactive `[y/N]` approval (fails closed). `run_shell` hard-denies destructive patterns (`rm -rf`, `sudo`, `mkfs`, etc.) and secret references, enforces segment allowlists in `--non-interactive` mode, and runs in isolated process groups. |

---

## Configuration

### `harness.config.json`

Controls MCP server connections, the `--non-interactive` shell command allowlist, and post-edit hooks:

```json
{
  "mcp_servers": {
    "core": {
      "command": "python3",
      "args": ["-m", "harness.tools.mcp_server"]
    }
  },
  "command_allowlist": [
    "pytest",
    "ruff",
    "python",
    "python3",
    "uv",
    "git status",
    "git diff",
    "echo"
  ],
  "hooks": {
    "ruff_on_edit": true
  }
}
```

### CLI Options & Environment Variables

All `harness run` options can be defaulted via environment variables (or `.env`):

| CLI Flag | Environment Variable | Default | Description |
| :--- | :--- | :--- | :--- |
| `--provider` | `HARNESS_PROVIDER` | `auto` | `auto`, `openai`, or `gemini` (`auto` picks `gemini` for `gemini*` models). |
| `--model` | `HARNESS_MODEL` | `gpt-4o-mini` | Model identifier passed to the active provider. |
| `--base-url` | `OPENAI_BASE_URL` | `https://api.openai.com/v1` | Custom base URL (OpenAI provider only). |
| `--thinking-level` | `HARNESS_THINKING_LEVEL` | `None` | Gemini thinking depth: `low`, `medium`, or `high`. |
| `--max-steps` | `HARNESS_MAX_STEPS` | `15` | Maximum agent loop iterations before stopping. |
| `--max-tokens` | `HARNESS_MAX_TOKENS` | `100000` | Cumulative token budget ceiling for the run. |
| `--non-interactive` | `HARNESS_NON_INTERACTIVE` | `false` | Disable interactive prompts; `ask`-tier tools fail closed except allowlisted commands. |
| `--config` | `HARNESS_CONFIG` | `harness.config.json` | Path to harness JSON configuration. |
| `--log` | `HARNESS_LOG` | `logs/run.jsonl` | Path to JSONL telemetry output. |
| `--cwd` | — | Current directory | Target workspace root for tools and `.agent/` state. |
| `--session-id` | — | Auto-generated | Explicit session ID for SQLite persistence. |
| `--resume` | — | `None` | Resume a previous session by ID from `.agent/sessions.db` (append a new turn when given a prompt). |
| `--fork` | — | `false` | Fork the `--resume` session into a new branch before continuing or chatting. |
| `--session-db` | — | `<cwd>/.agent/sessions.db` | Custom path for the SQLite session database. |
| `--auto-transcript` / `--no-auto-transcript` | `HARNESS_AUTO_TRANSCRIPT` | `true` | Auto-export Markdown transcript artifact after each run (including `error`, `max_steps_exceeded`, and `--resume`). |
| `--transcript-dir` | `HARNESS_TRANSCRIPT_DIR` | `<cwd>/logs/transcripts` | Directory for exported Markdown transcript artifacts. |
| `--env-file` | — | Auto-discovered `.env` | Explicit `.env` file path (top-level flag before `run`/`chat`/`report`). |

Inside `harness chat`, use `/help`, `/status`, `/fork [new_id]`, `/steer <message>`, and `/exit` (or `/quit`).

### Skills

Markdown skill files in `skills/` (e.g., [fix-and-pr.md](skills/fix-and-pr.md), [topic-research.md](skills/topic-research.md)) declare YAML frontmatter `triggers` and are injected on demand when a goal matches.

---

## Development & Verification

`agent-harness` follows a cheapest-check-first verification pipeline:

```bash
# 1. Format & lint checks
uv run ruff format --check .
uv run ruff check .

# 2. Full test suite (colocated unit tests, architecture gates, adversarial & e2e tests)
uv run pytest

# 3. Targeted suites
uv run pytest tests/architecture/test_architecture.py
uv run pytest tests/adversarial/
uv run pytest tests/e2e/
```

### Benchmarks

Benchmark fixtures and tasks live under `benchmarks/` (`benchmarks/run_benchmark.py`, `benchmarks/tasks.py`) with recorded baselines in `benchmarks/p1_baseline.json` and `benchmarks/p2_results.json`.

---

## Further Reading

- [AGENTS.md](AGENTS.md) — Engineering rules, layer boundaries, and resilience gates.
- [FAILURE_MODES.md](FAILURE_MODES.md) — Catalog of known failure modes (`FM-01`–`FM-14`), reversibility matrix, and mechanical gates.
- [guide.md](guide.md) — Design rationale and architectural philosophy.
