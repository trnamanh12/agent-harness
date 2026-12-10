"""Unit tests for RepoMapIndex SQLite SHA-256 caching, max_tokens, and read_symbol."""

from __future__ import annotations

from pathlib import Path

import pytest

from harness.indexing.repo_map import RepoMapIndex


def test_repo_map_skips_unchanged_files_and_reads_exact_symbol(tmp_path: Path) -> None:
    (tmp_path / "pkg_a").mkdir()
    mod = tmp_path / "pkg_a" / "calc.py"
    mod.write_text(
        "\n".join(
            [
                "class Calc:",
                "    def sub(self, a: int, b: int) -> int:",
                "        return a - b",
                "",
                "def helper(x: int) -> int:",
                "    return x * 2",
                "",
            ]
        ),
        encoding="utf-8",
    )
    (tmp_path / ".env").write_text("SECRET=123\n", encoding="utf-8")

    with RepoMapIndex(tmp_path / ".agent" / "index.db", root=tmp_path) as index:
        stats1 = index.sync_repo()
        assert stats1.parsed_files == 1
        assert stats1.skipped_files == 0

        # Second sync with unchanged SHA-256 skips parsing
        stats2 = index.sync_repo()
        assert stats2.parsed_files == 0
        assert stats2.skipped_files == 1

        rmap = index.render_repo_map(max_tokens=500)
        assert "pkg_a/calc.py" in rmap
        assert "L1-3 class Calc" in rmap
        assert "L2-3 def sub(self, a: int, b: int) -> int" in rmap
        assert "L5-6 def helper(x: int) -> int" in rmap
        assert ".env" not in rmap

        sym_src = index.read_symbol("pkg_a/calc.py", "Calc.sub")
        assert sym_src == "2:     def sub(self, a: int, b: int) -> int:\n3:         return a - b"

        # Editing the file and calling index_file updates line numbers immediately
        mod.write_text(
            "\n".join(
                [
                    "# added comment 1",
                    "# added comment 2",
                    "class Calc:",
                    "    def sub(self, a: int, b: int) -> int:",
                    "        return a + b",
                    "",
                ]
            ),
            encoding="utf-8",
        )
        assert index.index_file(mod) is True
        assert index.index_file(mod) is False
        updated = index.read_symbol("pkg_a/calc.py", "sub")
        assert updated == "4:     def sub(self, a: int, b: int) -> int:\n5:         return a + b"

        with pytest.raises(ValueError, match="Available: Calc, Calc.sub"):
            index.read_symbol("pkg_a/calc.py", "missing_fn")


def test_repo_map_enforces_max_tokens_and_prunes_deleted_files(tmp_path: Path) -> None:
    for i in range(15):
        (tmp_path / f"mod_{i:02d}.py").write_text(
            f"def fn_{i:02d}(alpha: int, beta: int) -> int:\n    return alpha + beta + {i}\n",
            encoding="utf-8",
        )

    with RepoMapIndex(tmp_path / ".agent" / "index.db", root=tmp_path) as index:
        capped = index.render_repo_map(max_tokens=80)
        assert "more files omitted within max_tokens=80" in capped

        (tmp_path / "mod_00.py").unlink()
        stats = index.sync_repo()
        assert stats.removed_files == 1
        assert index.get_file_symbols("mod_00.py") == []
