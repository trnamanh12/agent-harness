"""Pydantic v2 input schemas for MCP tools."""

from __future__ import annotations

from typing import Literal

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
