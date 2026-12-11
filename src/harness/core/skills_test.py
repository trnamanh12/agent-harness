"""Unit tests for on-demand SkillLoader."""

from pathlib import Path

from harness.core.skills import SkillLoader


def test_skill_loader_lazy_and_idempotent(tmp_path: Path) -> None:
    skills_dir = tmp_path / "skills"
    skills_dir.mkdir()
    (skills_dir / "fix-and-pr.md").write_text(
        "---\nname: fix-and-pr\ntriggers: fix, bug, test\n---\n# Fix Workflow\nRun pytest.\n",
        encoding="utf-8",
    )
    (skills_dir / "deploy.md").write_text(
        "---\nname: deploy\ntriggers: release, deploy\n---\n# Deploy\n",
        encoding="utf-8",
    )

    loader = SkillLoader(skills_dir)
    # Unmatched goal loads nothing
    assert loader.match_and_load("Explain this architecture") is None

    # Matched goal loads fix-and-pr once
    loaded = loader.match_and_load("Please fix the failing test bug")
    assert loaded is not None
    assert "Fix Workflow" in loaded
    assert "Deploy" not in loaded

    # Re-running with matching keywords is idempotent (returns None)
    assert loader.match_and_load("Fix another bug") is None


def test_repo_topic_research_skill_matches_research_goals() -> None:
    loader = SkillLoader(Path("skills"))
    loaded = loader.match_and_load("Research the latest Python 3.13 free-threading architecture")
    assert loaded is not None
    assert "web_search" in loaded
    assert "fetch_url" in loaded
    assert "write_file" in loaded
