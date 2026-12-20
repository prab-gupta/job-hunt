#!/usr/bin/env python3
"""
scripts/verify_readiness.py
Single-command preflight: tooling, security guards, skill lint, framework
version, tracker tests, root tests and the offline headless harness
(tests/harness/run_trials.py, 3 trials). Counts are read from the real test
output, never hardcoded. Exit 0 only when every check passes.
"""

import json
import re
import shutil
import subprocess
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent


def run(*cmd):
    return subprocess.run(list(cmd), cwd=ROOT, capture_output=True, text=True)


def check(name, fn):
    sys.stdout.write(f"Checking {name}... ")
    sys.stdout.flush()
    try:
        ok, msg = fn()
    except Exception as e:  # noqa: BLE001 - report, never crash the preflight
        print(f"ERROR: {e}")
        return False
    print(f"PASSED ({msg})" if ok else f"FAILED: {msg}")
    return ok


def unittest_check(*args):
    res = run(sys.executable, "-m", "unittest", *args)
    out = res.stderr + res.stdout  # unittest writes its summary to stderr
    ran = re.search(r"^Ran (\d+) tests?", out, re.M)
    count = ran.group(1) if ran else "0"
    if res.returncode == 0 and ran and int(count) > 0:
        return True, f"{count}/{count} tests OK"
    return False, f"{count} ran, exit {res.returncode}\n{out[-1500:]}"


def script_check(path):
    res = run(sys.executable, path)
    last = (res.stdout.strip().splitlines() or [""])[-1]
    return res.returncode == 0, last if res.returncode == 0 else res.stdout[-1500:] + res.stderr[-500:]


def tool_check(binary, hint):
    return lambda: (True, shutil.which(binary)) if shutil.which(binary) else (False, f"{binary} not found. {hint}")


def test_python_version():
    v = sys.version_info
    if v >= (3, 11):
        return True, f"Python {v.major}.{v.minor}.{v.micro}"
    return False, f"Requires Python 3.11+, found {v.major}.{v.minor}"


def test_mcp_config():
    path = ROOT / ".mcp.json"
    if not path.exists():
        return False, ".mcp.json missing"
    if "tracker" in json.loads(path.read_text()).get("mcpServers", {}):
        return True, "tracker MCP registered"
    return False, "tracker missing from mcpServers in .mcp.json"


def test_git_hygiene():
    res = run("git", "ls-files")
    if res.returncode != 0:
        return True, "Not a git repo"
    tracked = res.stdout.splitlines()
    leaks = [f for f in tracked if "node_modules" in f or "/venv/" in f or f.endswith(".pyc")]
    if leaks:
        return False, f"Found {len(leaks)} forbidden build files tracked in git!"
    return True, f"{len(tracked)} clean tracked files"


def main():
    print("=== AI Job Search Framework Readiness Check ===")
    checks = [
        ("Python Version", test_python_version),
        ("Security Guards", lambda: script_check("tools/security_guards.py")),
        ("Skill Lint", lambda: script_check("tools/lint_skills.py")),
        ("Framework Version", lambda: script_check("tools/check_framework_version.py")),
        ("Tracker Server Unit Tests", lambda: unittest_check("discover", "-s", "mcp/tracker-server", "-p", "test_*.py")),
        ("Root Unit Tests", lambda: unittest_check("discover", "-s", "tests")),
        ("Headless Harness (3 offline trials)", lambda: script_check("tests/harness/run_trials.py")),
        ("Tectonic LaTeX Engine", tool_check("tectonic", "Install via: brew install tectonic")),
        ("XeLaTeX (cover letters)", tool_check("xelatex", "Install via: brew install --cask mactex-no-gui")),
        ("Poppler pdfinfo", tool_check("pdfinfo", "Install via: brew install poppler")),
        ("MCP Server Configuration", test_mcp_config),
        ("Git Index Hygiene", test_git_hygiene),
    ]
    passed = sum(check(name, fn) for name, fn in checks)
    print("Info: a Gmail MCP (list_messages/get_message or search_threads/get_thread) is optional, "
          "not bundled; install it yourself to let apply-auditor find confirmation emails.")
    print(f"\nResult: {passed}/{len(checks)} checks passed.")
    if passed == len(checks):
        print("Framework is ready.")
        sys.exit(0)
    print("Please review failed checks above.")
    sys.exit(1)


if __name__ == "__main__":
    main()
