---
name: harness-extend-and-verify
description: >-
  Extend agent-harness with LLM providers (native google-genai SDK, thinking
  levels, opaque ToolCall metadata), .env config, and security-gated MCP tools
  (web_search, fetch_url, write_file), then verify with ruff, architecture
  tests, pytest, and VS Code debugging. Use when modifying src/harness/, adding
  providers/tools/CLI flags, or debugging agent-harness locally.
---

# Harness Extend & Verify

Extend `agent-harness` cleanly while preserving layer boundaries, native provider capabilities, security gates, and cheapest-first verification.

## 1. Architectural Boundaries & Mechanical Gates

- Follow `AGENTS.md` one-way dependency flow:
  `Transport / CLI -> Application / Core -> Domain` (adapters implement contracts).
- Satisfy `tests/architecture/test_architecture.py`:
  - Contracts `<= 30` lines using stdlib-only protocols.
  - No bare `except:` or silently swallowed broad exception handlers.
  - Capability-named files (no `utils/`, `helpers/`, `common.py`) and colocated `*_test.py` unit tests.

## 2. LLM Provider & Config Conventions

- **Prefer native provider SDKs** (e.g., `google-genai` inside `GeminiChatClient`) rather than OpenAI-compatible shims so thinking levels, Google Search grounding, and opaque `extra_content` / `thought_signature` preservation across multi-turn tool calls work without drift (see `FAILURE_MODES.md` `FM-13`).
- **Strict configuration precedence:**
  `CLI flags > shell env vars > .env` (`python-dotenv` with `HARNESS_*` defaults).
  `--provider gemini` strictly reads `GEMINI_API_KEY`.
- **Isolate offline tests from developer `.env`:** Ensure unit and offline E2E tests override/clear env defaults so they never depend on or leak local credentials.

## 3. Tool & Security Reversibility Gate

Classify every new tool in `src/harness/hooks/policy.py` and `FAILURE_MODES.md`:

- **Safe / Read-Only** (e.g., `search_tools`, `read_file`, grounded `web_search`): allowed by default except protected secret paths.
- **Reversible Workspace Mutation** (e.g., `edit_file`, `write_file` within `--cwd`): gated by workspace boundary & approval policy.
- **Permanent / Network / High-Blast-Radius** (e.g., `run_shell`, `fetch_url`): enforce SSRF guards, secret-reference denial, and fail-closed approval.

## 4. Cheapest-First Verification Commands (Run Before Commit)

Run in exact order:

```bash
.venv/bin/ruff format --check src tests && .venv/bin/ruff check src tests
.venv/bin/pytest tests/architecture/test_architecture.py
.venv/bin/pytest <focused_test_files>
.venv/bin/pytest
```

Watch specifically for `E501` (max line length `100`) and `B904` (`raise ... from err` or `raise ... from None`) configured in `pyproject.toml`.

## 5. Local Breakpoint Debugging Quickstart

Use `.vscode/launch.json` (`Debug: Topic Research (CLI + MCP Subprocess)` or `Debug: E2E Topic Research Test (pytest)`), which configure `subProcess: true` and `envFile: "${workspaceFolder}/.env"`.

Set breakpoints in outer-to-inner execution order:
1. `src/harness/cli/main.py` (CLI flags, `.env` resolution, provider wiring)
2. `src/harness/core/agent_loop.py` (loop turns, context assembly, LLM call)
3. `src/harness/hooks/policy.py` (tool approval & security guardrails)
4. `src/harness/tools/` / MCP `stdio` subprocess
