"""Pydantic v2 input schemas for MCP tools."""

from __future__ import annotations

from typing import Literal
from urllib.parse import urlparse

from pydantic import BaseModel, Field, model_validator


class ReadFileArgs(BaseModel):
    """Arguments for reading a bounded line range from a file."""

    path: str = Field(min_length=1)
    start_line: int = Field(default=1, ge=1)
    end_line: int | None = Field(default=None, ge=1)
    cwd: str | None = None

    @model_validator(mode="after")
    def _validate_range(self) -> ReadFileArgs:
        if self.end_line is not None and self.end_line < self.start_line:
            raise ValueError("end_line must be >= start_line")
        return self


class EditFileArgs(BaseModel):
    """Arguments for an exact-match line-range patch."""

    path: str = Field(min_length=1)
    start_line: int = Field(ge=1)
    end_line: int = Field(ge=1)
    expected_text: str
    new_text: str
    cwd: str | None = None

    @model_validator(mode="after")
    def _validate_range(self) -> EditFileArgs:
        if self.end_line < self.start_line:
            raise ValueError("end_line must be >= start_line")
        return self


class RunShellArgs(BaseModel):
    """Arguments for executing a shell command."""

    command: str = Field(min_length=1)
    timeout: float = Field(default=30.0, gt=0.0, le=300.0)
    cwd: str | None = None


class GitOpsArgs(BaseModel):
    """Arguments for constrained git operations."""

    operation: Literal["status", "diff", "commit"]
    message: str | None = None
    cwd: str | None = None

    @model_validator(mode="after")
    def _validate_commit_message(self) -> GitOpsArgs:
        if self.operation == "commit" and (not self.message or not self.message.strip()):
            raise ValueError("commit operation requires a non-empty message")
        return self


class RepoMapArgs(BaseModel):
    """Arguments for rendering a compact AST symbol map of the repository."""

    max_tokens: int = Field(default=1000, ge=50, le=20_000)
    cwd: str | None = None


class ReadSymbolArgs(BaseModel):
    """Arguments for reading a single function, method, or class by name."""

    file_path: str = Field(min_length=1)
    symbol_name: str = Field(min_length=1)
    cwd: str | None = None


class SearchCodeArgs(BaseModel):
    """Arguments for hybrid keyword + vector AST code search."""

    query: str = Field(min_length=1)
    top_k: int = Field(default=5, ge=1, le=25)
    cwd: str | None = None


class WriteFileArgs(BaseModel):
    """Arguments for atomically creating or overwriting a workspace file."""

    path: str = Field(min_length=1)
    content: str
    cwd: str | None = None


class WebSearchArgs(BaseModel):
    """Arguments for Gemini Google Search grounded web research."""

    query: str = Field(min_length=1, max_length=400)
    max_results: int = Field(default=5, ge=1, le=10)
    cwd: str | None = None

    @model_validator(mode="after")
    def _validate_non_blank_query(self) -> WebSearchArgs:
        if not self.query.strip():
            raise ValueError("query must be a non-empty string")
        return self


class FetchUrlArgs(BaseModel):
    """Arguments for SSRF-guarded HTTP/HTTPS web page retrieval."""

    url: str = Field(min_length=1, max_length=2048)
    max_chars: int = Field(default=8000, ge=200, le=50_000)
    timeout: float = Field(default=15.0, gt=0.0, le=60.0)
    cwd: str | None = None

    @model_validator(mode="after")
    def _validate_http_url(self) -> FetchUrlArgs:
        parsed = urlparse(self.url.strip())
        if parsed.scheme.lower() not in {"http", "https"} or not parsed.hostname:
            raise ValueError("url must be a valid http:// or https:// URL with a hostname")
        return self
