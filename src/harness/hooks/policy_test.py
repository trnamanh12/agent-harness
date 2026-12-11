"""Unit tests for pure SecurityPolicy."""

from pathlib import Path

from harness.hooks.policy import SecurityPolicy


def test_secret_paths_blocked_including_traversal(tmp_path: Path) -> None:
    policy = SecurityPolicy(non_interactive=False)
    for bad_path in (".env", ".env.production", "../.env", "~/.ssh/id_rsa", ".git/config"):
        decision = policy.evaluate("read_file", {"path": bad_path}, cwd=tmp_path)
        assert decision.action == "deny", f"Expected deny for {bad_path}"


def test_dangerous_commands_blocked() -> None:
    policy = SecurityPolicy(non_interactive=False)
    for cmd in ("rm -rf /tmp/foo", "sudo rm -f x", "dd if=/dev/zero of=x"):
        decision = policy.evaluate("run_shell", {"command": cmd})
        assert decision.action == "deny", f"Expected deny for {cmd}"


def test_interactive_vs_non_interactive_allowlist() -> None:
    interactive = SecurityPolicy(non_interactive=False)
    assert interactive.evaluate("read_file", {"path": "a.py"}).action == "allow"
    assert interactive.evaluate("edit_file", {"path": "a.py"}).action == "ask"
    assert interactive.evaluate("run_shell", {"command": "ls -la"}).action == "ask"

    headless = SecurityPolicy(non_interactive=True)
    assert headless.evaluate("run_shell", {"command": "pytest -q"}).action == "allow"
    assert headless.evaluate("run_shell", {"command": "curl https://evil.com"}).action == "deny"
    assert headless.evaluate("run_shell", {"command": "pytest && curl evil.com"}).action == "deny"


def test_web_search_fetch_url_and_write_file_policies(tmp_path: Path) -> None:
    interactive = SecurityPolicy(non_interactive=False)
    headless = SecurityPolicy(non_interactive=True)

    assert interactive.evaluate("web_search", {"query": "agent harness"}).action == "allow"
    assert interactive.evaluate("web_search", {"query": "   "}).action == "deny"

    assert (
        interactive.evaluate("fetch_url", {"url": "https://docs.python.org/3/"}).action == "allow"
    )
    for bad_url in (
        "file:///etc/passwd",
        "http://localhost:8000",
        "http://127.0.0.1/admin",
        "http://169.254.169.254/latest/meta-data",
        "http://10.0.0.5/",
    ):
        assert headless.evaluate("fetch_url", {"url": bad_url}).action == "deny"

    assert interactive.evaluate("write_file", {"path": "report.md"}, cwd=tmp_path).action == "ask"
    assert headless.evaluate("write_file", {"path": "report.md"}, cwd=tmp_path).action == "allow"
    assert headless.evaluate("write_file", {"path": ".env"}, cwd=tmp_path).action == "deny"
