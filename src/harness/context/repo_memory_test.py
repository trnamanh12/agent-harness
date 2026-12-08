"""Unit tests for RepoMemoryLoader stale pruning and 1,500-token hard cap."""

from __future__ import annotations

from pathlib import Path

from harness.context.repo_memory import DEFAULT_MEMORY_MAX_TOKENS, RepoMemoryLoader


def test_repo_memory_missing_file_returns_empty(tmp_path: Path) -> None:
    result = RepoMemoryLoader().load(tmp_path)
    assert result.content == ""
    assert result.kept_entries == ()
    assert result.pruned_entries == ()
    assert result.token_count == 0


def test_repo_memory_prunes_stale_paths_and_commands(tmp_path: Path) -> None:
    (tmp_path / "src").mkdir()
    (tmp_path / "src" / "app.py").write_text("x = 1\n", encoding="utf-8")
    agent_dir = tmp_path / ".agent"
    agent_dir.mkdir()
    (agent_dir / "memory.md").write_text(
        "\n".join(
            [
                "## Conventions",
                "- Core module lives at `src/app.py`.",
                "- Legacy module `src/deleted_file.py` must be checked.",
                "- Run tests with `pytest -q`.",
                "- Run nonexistent tool `nonexistent_binary_xyz --check`.",
            ]
        ),
        encoding="utf-8",
    )

    result = RepoMemoryLoader().load(tmp_path)
    assert "src/app.py" in result.content
    assert "pytest -q" in result.content
    assert "deleted_file.py" not in result.content
    assert "nonexistent_binary_xyz" not in result.content
    assert len(result.pruned_entries) == 2
    reasons = [p.reason for p in result.pruned_entries]
    assert any("missing_path:src/deleted_file.py" in r for r in reasons)
    assert any("missing_command:nonexistent_binary_xyz" in r for r in reasons)


def test_repo_memory_enforces_1500_token_hard_cap(tmp_path: Path) -> None:
    (tmp_path / "app.py").write_text("x = 1\n", encoding="utf-8")
    agent_dir = tmp_path / ".agent"
    agent_dir.mkdir()
    long_rule = "- Keep `app.py` clean and well-tested: " + ("word " * 120)
    (agent_dir / "memory.md").write_text("\n".join([long_rule] * 20), encoding="utf-8")

    result = RepoMemoryLoader(max_tokens=5_000).load(tmp_path)
    assert result.token_count <= DEFAULT_MEMORY_MAX_TOKENS
    assert any(p.reason == "token_cap_exceeded" for p in result.pruned_entries)
