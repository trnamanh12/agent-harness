---
name: fix-and-pr
triggers: fix, bug, test, pr
description: Standard workflow for diagnosing a failing test, applying a minimal patch, and verifying with pytest and ruff.
---

# Fix and PR Workflow

1. Reproduce the failure first using `run_shell` with `pytest`.
2. Inspect the failing source file using `read_file` with bounded line ranges.
3. Apply the smallest targeted fix using `edit_file` with exact `expected_text`.
4. Re-run `pytest` and `ruff check` to verify green tests and clean lint.
5. Check `git_ops(operation="status")` and `git_ops(operation="diff")` before finishing.
