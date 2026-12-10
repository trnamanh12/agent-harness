"""Tree-sitter AST parser extracting whole functions, classes, and exact line ranges."""

from __future__ import annotations

import hashlib
import re
from dataclasses import dataclass
from pathlib import Path
from typing import Literal

import tree_sitter
import tree_sitter_python

SymbolKind = Literal["function", "async_function", "class", "method"]

_PYTHON_LANGUAGE = tree_sitter.Language(tree_sitter_python.language())
_WHITESPACE_RE = re.compile(r"\s+")


def compute_sha256(data: bytes) -> str:
    """Return lowercase SHA-256 hex digest of raw bytes."""
    return hashlib.sha256(data).hexdigest()


@dataclass(frozen=True)
class ParsedSymbol:
    """Whole AST symbol span with declaration signature and exact 1-indexed lines."""

    name: str
    qualified_name: str
    kind: SymbolKind
    signature: str
    start_line: int
    end_line: int
    source_code: str


@dataclass(frozen=True)
class ParsedFile:
    """Parsed structural summary of a single source file."""

    rel_path: str
    sha256: str
    line_count: int
    symbols: tuple[ParsedSymbol, ...]


def _node_line_span(node: tree_sitter.Node) -> tuple[int, int]:
    start_line = node.start_point.row + 1
    end_row = node.end_point.row
    if node.end_point.column == 0 and end_row > node.start_point.row:
        end_line = end_row
    else:
        end_line = end_row + 1
    return start_line, max(start_line, end_line)


def _extract_signature(definition: tree_sitter.Node, source_bytes: bytes) -> str:
    body = definition.child_by_field_name("body")
    end_byte = body.start_byte if body is not None else definition.end_byte
    raw_header = source_bytes[definition.start_byte : end_byte].decode("utf-8", errors="replace")
    collapsed = _WHITESPACE_RE.sub(" ", raw_header).strip()
    if collapsed.endswith(":"):
        collapsed = collapsed[:-1].rstrip()
    return collapsed


def _extract_symbol_source(lines: list[str], start_line: int, end_line: int) -> str:
    return "\n".join(lines[start_line - 1 : end_line])


class TreeSitterPythonParser:
    """Extracts whole functions, methods, and classes using Tree-sitter."""

    def __init__(self) -> None:
        self._parser = tree_sitter.Parser(_PYTHON_LANGUAGE)

    def parse_bytes(self, rel_path: str, data: bytes) -> ParsedFile:
        """Parse UTF-8 Python bytes into exact whole-symbol AST records."""
        sha = compute_sha256(data)
        text = data.decode("utf-8", errors="replace")
        lines = text.splitlines()
        tree = self._parser.parse(data)

        symbols: list[ParsedSymbol] = []
        for child in tree.root_node.children:
            self._collect_top_level(child, data, lines, symbols)

        return ParsedFile(
            rel_path=rel_path,
            sha256=sha,
            line_count=len(lines),
            symbols=tuple(symbols),
        )

    def parse_file(self, file_path: Path, *, root: Path) -> ParsedFile:
        """Read and parse file_path relative to root."""
        resolved_root = root.resolve()
        resolved_file = file_path.resolve()
        rel = resolved_file.relative_to(resolved_root).as_posix()
        return self.parse_bytes(rel, resolved_file.read_bytes())

    def _collect_top_level(
        self,
        node: tree_sitter.Node,
        data: bytes,
        lines: list[str],
        out: list[ParsedSymbol],
    ) -> None:
        outer = node
        defn = node
        if node.type == "decorated_definition":
            inner = node.child_by_field_name("definition")
            if inner is None:
                return
            defn = inner

        if defn.type == "function_definition":
            sym = self._build_function_symbol(
                outer=outer,
                defn=defn,
                data=data,
                lines=lines,
                class_name=None,
            )
            if sym is not None:
                out.append(sym)
        elif defn.type == "class_definition":
            cls_sym = self._build_class_symbol(outer=outer, defn=defn, data=data, lines=lines)
            if cls_sym is None:
                return
            out.append(cls_sym)
            body = defn.child_by_field_name("body")
            if body is not None:
                for member in body.children:
                    self._collect_class_member(member, data, lines, cls_sym.name, out)

    def _collect_class_member(
        self,
        node: tree_sitter.Node,
        data: bytes,
        lines: list[str],
        class_name: str,
        out: list[ParsedSymbol],
    ) -> None:
        outer = node
        defn = node
        if node.type == "decorated_definition":
            inner = node.child_by_field_name("definition")
            if inner is None:
                return
            defn = inner

        if defn.type == "function_definition":
            sym = self._build_function_symbol(
                outer=outer,
                defn=defn,
                data=data,
                lines=lines,
                class_name=class_name,
            )
            if sym is not None:
                out.append(sym)

    @staticmethod
    def _build_function_symbol(
        *,
        outer: tree_sitter.Node,
        defn: tree_sitter.Node,
        data: bytes,
        lines: list[str],
        class_name: str | None,
    ) -> ParsedSymbol | None:
        name_node = defn.child_by_field_name("name")
        if name_node is None or name_node.text is None:
            return None
        name = name_node.text.decode("utf-8", errors="replace")
        is_async = any(ch.type == "async" for ch in defn.children)
        kind: SymbolKind = (
            "method" if class_name else ("async_function" if is_async else "function")
        )
        qname = f"{class_name}.{name}" if class_name else name
        start_line, end_line = _node_line_span(outer)
        return ParsedSymbol(
            name=name,
            qualified_name=qname,
            kind=kind,
            signature=_extract_signature(defn, data),
            start_line=start_line,
            end_line=end_line,
            source_code=_extract_symbol_source(lines, start_line, end_line),
        )

    @staticmethod
    def _build_class_symbol(
        *,
        outer: tree_sitter.Node,
        defn: tree_sitter.Node,
        data: bytes,
        lines: list[str],
    ) -> ParsedSymbol | None:
        name_node = defn.child_by_field_name("name")
        if name_node is None or name_node.text is None:
            return None
        name = name_node.text.decode("utf-8", errors="replace")
        start_line, end_line = _node_line_span(outer)
        return ParsedSymbol(
            name=name,
            qualified_name=name,
            kind="class",
            signature=_extract_signature(defn, data),
            start_line=start_line,
            end_line=end_line,
            source_code=_extract_symbol_source(lines, start_line, end_line),
        )
