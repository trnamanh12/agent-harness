"""Automated architectural boundary, purity, and failure-mode gate checks."""

from __future__ import annotations

import ast
from pathlib import Path

from harness.hooks.policy import SecurityPolicy

REPO_ROOT = Path(__file__).resolve().parents[2]
SRC_HARNESS = REPO_ROOT / "src" / "harness"
FAILURE_MODES_DOC = REPO_ROOT / "FAILURE_MODES.md"

ALLOWED_CONTRACT_STDLIB = {
    "__future__",
    "collections.abc",
    "dataclasses",
    "enum",
    "pathlib",
    "typing",
}

FORBIDDEN_POLICY_IMPORTS = {
    "asyncio",
    "httpx",
    "mcp",
    "subprocess",
    "tempfile",
}

FORBIDDEN_JUNK_DIRS = {
    "common",
    "controllers",
    "helpers",
    "managers",
    "models",
    "services",
    "utils",
}

FORBIDDEN_VAGUE_FILES = {
    "base.py",
    "common.py",
    "handler_utils.py",
    "helpers.py",
    "manager.py",
    "utils.py",
}


def _iter_prod_python_files() -> list[Path]:
    return sorted(
        p
        for p in SRC_HARNESS.rglob("*.py")
        if not p.name.endswith("_test.py") and "__pycache__" not in p.parts
    )


def _extract_imports(path: Path) -> set[str]:
    tree = ast.parse(path.read_text(encoding="utf-8"), filename=str(path))
    imports: set[str] = set()
    for node in ast.walk(tree):
        if isinstance(node, ast.Import):
            for alias in node.names:
                imports.add(alias.name)
        elif isinstance(node, ast.ImportFrom) and node.module:
            imports.add(node.module)
    return imports


def _top_package(module_name: str) -> str:
    return module_name.split(".")[0]


def _harness_layer(module_name: str) -> str | None:
    parts = module_name.split(".")
    if len(parts) >= 2 and parts[0] == "harness":
        return parts[1]
    return None


def test_contracts_remain_pure_and_compact() -> None:
    contracts_dir = SRC_HARNESS / "contracts"
    contract_files = sorted(
        p
        for p in contracts_dir.glob("*.py")
        if p.name != "__init__.py" and not p.name.endswith("_test.py")
    )
    assert contract_files, "Expected contract files in src/harness/contracts"

    for path in contract_files:
        lines = path.read_text(encoding="utf-8").splitlines()
        assert len(lines) <= 30, f"{path.name} has {len(lines)} lines (> 30)"

        imports = _extract_imports(path)
        for mod in imports:
            assert not mod.startswith("harness"), (
                f"Contract {path.name} must not import concrete package '{mod}'"
            )
            assert mod in ALLOWED_CONTRACT_STDLIB or _top_package(mod) == "typing", (
                f"Contract {path.name} imported disallowed module '{mod}'"
            )


def test_layer_dependency_boundaries() -> None:
    for path in _iter_prod_python_files():
        rel = path.relative_to(SRC_HARNESS)
        if len(rel.parts) < 2:
            continue
        layer = rel.parts[0]
        imports = _extract_imports(path)
        harness_deps = {dep for mod in imports if (dep := _harness_layer(mod)) is not None}

        if layer == "contracts":
            assert not harness_deps, f"{rel} imports harness layers: {sorted(harness_deps)}"
        elif layer == "core":
            forbidden = harness_deps - {"contracts", "core"}
            assert not forbidden, f"{rel} violates domain core boundary: {sorted(forbidden)}"
        elif layer == "tools":
            forbidden = harness_deps & {"cli", "hooks"}
            assert not forbidden, f"{rel} must not depend on {sorted(forbidden)}"
        elif layer == "resilience":
            forbidden = harness_deps & {"cli", "hooks"}
            assert not forbidden, f"{rel} must not depend on {sorted(forbidden)}"
        elif layer == "hooks":
            forbidden = harness_deps & {"cli"}
            assert not forbidden, f"{rel} must not depend on cli: {sorted(forbidden)}"
        elif layer == "context":
            forbidden = harness_deps & {"cli", "tools", "hooks"}
            assert not forbidden, f"{rel} violates context boundary: {sorted(forbidden)}"
        elif layer == "indexing":
            forbidden = harness_deps & {"cli", "tools", "hooks"}
            assert not forbidden, f"{rel} violates indexing boundary: {sorted(forbidden)}"

        if rel.as_posix() == "hooks/policy.py":
            bad_io = {_top_package(m) for m in imports} & FORBIDDEN_POLICY_IMPORTS
            assert not bad_io, f"policy.py must stay zero-I/O, found {sorted(bad_io)}"
            assert not (harness_deps & {"cli", "tools", "resilience"}), (
                f"policy.py must not import runtime adapters: {sorted(harness_deps)}"
            )


def test_no_junk_drawer_packages_or_vague_files() -> None:
    for path in SRC_HARNESS.rglob("*"):
        if "__pycache__" in path.parts:
            continue
        if path.is_dir():
            assert path.name not in FORBIDDEN_JUNK_DIRS, (
                f"Junk-drawer directory '{path.relative_to(REPO_ROOT)}' violates AGENTS.md"
            )
        elif path.is_file() and path.suffix == ".py":
            assert path.name not in FORBIDDEN_VAGUE_FILES, (
                f"Vague filename '{path.relative_to(REPO_ROOT)}' violates AGENTS.md"
            )


def test_capability_packages_have_colocated_tests() -> None:
    misplaced = [p for p in SRC_HARNESS.rglob("test_*.py") if "__pycache__" not in p.parts]
    assert misplaced == [], f"Use colocated '*_test.py' naming inside src/harness: {misplaced}"

    for pkg in ("cli", "context", "contracts", "core", "hooks", "indexing", "resilience", "tools"):
        pkg_dir = SRC_HARNESS / pkg
        tests = list(pkg_dir.glob("*_test.py"))
        assert tests, f"Capability package '{pkg}' is missing colocated *_test.py unit tests"


def test_no_bare_or_silent_broad_except() -> None:
    for path in _iter_prod_python_files():
        tree = ast.parse(path.read_text(encoding="utf-8"), filename=str(path))
        for node in ast.walk(tree):
            if not isinstance(node, ast.ExceptHandler):
                continue
            assert node.type is not None, f"Bare 'except:' forbidden at {path}:{node.lineno}"

            exc_name = ast.unparse(node.type)
            if exc_name in {"Exception", "BaseException"}:
                is_silent = len(node.body) == 1 and (
                    isinstance(node.body[0], ast.Pass)
                    or (
                        isinstance(node.body[0], ast.Expr)
                        and isinstance(node.body[0].value, ast.Constant)
                        and node.body[0].value.value is Ellipsis
                    )
                    or (
                        isinstance(node.body[0], ast.Return)
                        and (
                            node.body[0].value is None
                            or (
                                isinstance(node.body[0].value, ast.Constant)
                                and node.body[0].value.value is None
                            )
                        )
                    )
                )
                assert not is_silent, (
                    f"Silent broad 'except {exc_name}' forbidden at {path}:{node.lineno}"
                )


def _discover_mcp_server_tools() -> set[str]:
    server_path = SRC_HARNESS / "tools" / "mcp_server.py"
    tree = ast.parse(server_path.read_text(encoding="utf-8"), filename=str(server_path))
    tools: set[str] = set()
    for node in ast.walk(tree):
        if isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef)):
            for dec in node.decorator_list:
                if (
                    isinstance(dec, ast.Call)
                    and isinstance(dec.func, ast.Attribute)
                    and dec.func.attr == "tool"
                ):
                    tools.add(node.name)
    return tools


def test_all_tools_classified_in_failure_modes_and_policy() -> None:
    assert FAILURE_MODES_DOC.is_file(), "FAILURE_MODES.md must exist at repository root"
    fm_text = FAILURE_MODES_DOC.read_text(encoding="utf-8")

    discovered_tools = _discover_mcp_server_tools() | {"search_tools", "rewrite_function"}
    for tool_name in sorted(discovered_tools):
        assert f"`{tool_name}`" in fm_text, (
            f"Tool '{tool_name}' must be classified in FAILURE_MODES.md reversibility matrix"
        )

    interactive = SecurityPolicy(non_interactive=False)
    headless = SecurityPolicy(non_interactive=True)

    # Safe / Read-Only tools are allowed
    assert interactive.evaluate("search_tools", {"query": "read"}).action == "allow"
    assert interactive.evaluate("read_file", {"path": "README.md"}).action == "allow"
    assert interactive.evaluate("repo_map", {"max_tokens": 500}).action == "allow"
    assert interactive.evaluate("search_code", {"query": "paginate", "top_k": 5}).action == "allow"
    assert (
        interactive.evaluate("read_symbol", {"file_path": "a.py", "symbol_name": "f"}).action
        == "allow"
    )
    assert (
        headless.evaluate("read_symbol", {"file_path": ".env", "symbol_name": "x"}).action == "deny"
    )
    assert interactive.evaluate("git_ops", {"operation": "status"}).action == "allow"
    assert interactive.evaluate("git_ops", {"operation": "diff"}).action == "allow"
    assert interactive.evaluate("web_search", {"query": "python 3.13"}).action == "allow"
    assert interactive.evaluate("fetch_url", {"url": "https://example.com"}).action == "allow"
    assert headless.evaluate("fetch_url", {"url": "http://169.254.169.254/"}).action == "deny"

    # Reversible workspace mutations require interactive approval and block secret paths
    assert interactive.evaluate("edit_file", {"path": "src/app.py"}).action == "ask"
    assert interactive.evaluate("write_file", {"path": "reports/out.md"}).action == "ask"
    assert interactive.evaluate("rewrite_function", {"path": "src/app.py"}).action == "ask"
    assert headless.evaluate("edit_file", {"path": ".env"}).action == "deny"
    assert headless.evaluate("write_file", {"path": ".env"}).action == "deny"
    assert headless.evaluate("rewrite_function", {"path": ".env"}).action == "deny"

    # Permanent / High-Blast-Radius actions: interactive ask, fail-closed headlessly
    assert interactive.evaluate("git_ops", {"operation": "commit"}).action == "ask"
    assert interactive.evaluate("run_shell", {"command": "pytest"}).action == "ask"
    assert headless.evaluate("run_shell", {"command": "curl https://example.com"}).action == "deny"
    assert headless.evaluate("run_shell", {"command": "rm -rf /tmp/x"}).action == "deny"
