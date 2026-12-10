"""Unit tests for TreeSitterPythonParser."""

from __future__ import annotations

from pathlib import Path

from harness.indexing.ast_parser import TreeSitterPythonParser


def test_parses_functions_classes_decorators_and_exact_spans(tmp_path: Path) -> None:
    sample = tmp_path / "mod.py"
    sample.write_text(
        "\n".join(
            [
                '"""Sample module."""',
                "",
                "def add(a: int, b: int) -> int:",
                "    return a + b",
                "",
                "@staticmethod",
                "async def fetch_data(",
                "    url: str,",
                ") -> str:",
                "    return url",
                "",
                "class Service:",
                "    def __init__(self, name: str) -> None:",
                "        self.name = name",
                "",
                "    @property",
                "    def label(self) -> str:",
                "        return self.name",
                "",
            ]
        ),
        encoding="utf-8",
    )

    parsed = TreeSitterPythonParser().parse_file(sample, root=tmp_path)
    assert parsed.rel_path == "mod.py"
    assert len(parsed.sha256) == 64

    by_qname = {s.qualified_name: s for s in parsed.symbols}
    assert set(by_qname) == {
        "add",
        "fetch_data",
        "Service",
        "Service.__init__",
        "Service.label",
    }

    assert by_qname["add"].kind == "function"
    assert (by_qname["add"].start_line, by_qname["add"].end_line) == (3, 4)
    assert by_qname["add"].signature == "def add(a: int, b: int) -> int"

    assert by_qname["fetch_data"].kind == "async_function"
    assert (by_qname["fetch_data"].start_line, by_qname["fetch_data"].end_line) == (6, 10)
    assert "async def fetch_data(" in by_qname["fetch_data"].signature

    assert by_qname["Service"].kind == "class"
    assert (by_qname["Service"].start_line, by_qname["Service"].end_line) == (12, 18)

    assert by_qname["Service.__init__"].kind == "method"
    assert (by_qname["Service.__init__"].start_line, by_qname["Service.__init__"].end_line) == (
        13,
        14,
    )

    assert by_qname["Service.label"].kind == "method"
    assert (by_qname["Service.label"].start_line, by_qname["Service.label"].end_line) == (16, 18)
    assert "@property" in by_qname["Service.label"].source_code
