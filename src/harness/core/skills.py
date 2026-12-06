"""On-demand lazy Markdown skill loader."""

from __future__ import annotations

import re
from dataclasses import dataclass
from pathlib import Path


@dataclass(frozen=True)
class SkillDescriptor:
    """Lightweight metadata parsed from a skill file's frontmatter."""

    name: str
    triggers: tuple[str, ...]
    path: Path


def _parse_frontmatter(path: Path) -> SkillDescriptor | None:
    triggers: list[str] = []
    name = path.stem
    in_frontmatter = False
    with path.open("r", encoding="utf-8") as handle:
        for idx, raw_line in enumerate(handle):
            line = raw_line.strip()
            if idx == 0 and line == "---":
                in_frontmatter = True
                continue
            if in_frontmatter and line == "---":
                break
            if not in_frontmatter:
                break
            if line.startswith("name:"):
                name = line.split(":", 1)[1].strip() or path.stem
            elif line.startswith("triggers:"):
                raw_triggers = line.split(":", 1)[1]
                triggers = [t.strip().lower() for t in raw_triggers.split(",") if t.strip()]
    if not triggers:
        return None
    return SkillDescriptor(name=name, triggers=tuple(triggers), path=path)


class SkillLoader:
    """Loads matching Markdown skills on demand and idempotently."""

    def __init__(self, skills_dir: Path | str = Path("skills")) -> None:
        self.skills_dir = Path(skills_dir)
        self._descriptors: list[SkillDescriptor] | None = None
        self._loaded: set[str] = set()

    def _discover(self) -> list[SkillDescriptor]:
        if self._descriptors is not None:
            return self._descriptors
        found: list[SkillDescriptor] = []
        if self.skills_dir.is_dir():
            for md_file in sorted(self.skills_dir.glob("*.md")):
                desc = _parse_frontmatter(md_file)
                if desc is not None:
                    found.append(desc)
        self._descriptors = found
        return found

    def match_and_load(self, goal: str) -> str | None:
        """Return newly matched skill contents for goal, skipping already-loaded skills."""
        goal_lower = goal.lower()
        chunks: list[str] = []
        for desc in self._discover():
            if desc.name in self._loaded:
                continue
            matched = any(
                re.search(rf"\b{re.escape(trigger)}\b", goal_lower) for trigger in desc.triggers
            )
            if matched:
                self._loaded.add(desc.name)
                chunks.append(desc.path.read_text(encoding="utf-8").strip())
        return "\n\n".join(chunks) if chunks else None
