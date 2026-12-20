#!/usr/bin/env python3
"""
scripts/verify_readiness.py
Single-command preflight: tooling, security guards, skill lint, framework
version, tracker tests, root tests and the offline headless harness
(tests/harness/run_trials.py, 3 trials) and config/profile.json completeness
(a missing profile is only a warning, so a fresh clone and CI still pass).
Counts are read from the real test output, never hardcoded. Exit 0 only when
every check passes. Passing does not prove the profile's facts are true.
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


# Preference/vocabulary values a real profile may legitimately share with the example
# (a "Software Engineer" title, "English"/"Native", "Remote (EU)", an "AI Engineer" target).
_GENERIC_SECTIONS = {"_docs", "target_tracks", "geo_preferences", "technical_skills_groups", "cv_expected_pages"}
_GENERIC_KEYS = {"title", "degree", "start", "end", "language", "level", "notice_period"}


def _leftovers(example, value, path=""):
    """Paths where a string leaf still equals the example's string at the same path."""
    if isinstance(example, dict) and isinstance(value, dict):
        for k, ex in example.items():
            if k in _GENERIC_KEYS or (not path and k in _GENERIC_SECTIONS) or k not in value:
                continue
            yield from _leftovers(ex, value[k], f"{path}.{k}" if path else k)
    elif isinstance(example, list) and isinstance(value, list):
        for i, (ex, v) in enumerate(zip(example, value)):
            yield from _leftovers(ex, v, f"{path}[{i}]")
    elif isinstance(example, str) and example.strip() and example == value:
        yield path


def test_profile_completeness(path=ROOT / "config/profile.json"):
    if not path.is_file():
        return True, f"WARNING: {path.name} missing; run ./setup.sh and /setup before applying"
    try:
        profile = json.loads(path.read_text(encoding="utf-8"))
        example = json.loads((ROOT / "config/profile.example.json").read_text(encoding="utf-8"))
    except (OSError, ValueError) as exc:
        return False, f"{path.name} unreadable: {exc}"
    if not isinstance(profile, dict):
        return False, f"{path.name} is not a JSON object"
    candidate = profile.get("candidate") if isinstance(profile.get("candidate"), dict) else {}
    empty = [name for name, v in (("experience", profile.get("experience")),
                                  ("candidate.languages", candidate.get("languages")),
                                  ("hard_gates", profile.get("hard_gates")),
                                  ("geo_preferences", profile.get("geo_preferences"))) if not v]
    leftovers = list(_leftovers(example, profile))
    problems = ([f"empty: {', '.join(empty)}"] if empty else []) + (
        [f"example placeholder values still at: {', '.join(leftovers[:8])}"
         + (f" (+{len(leftovers) - 8} more)" if len(leftovers) > 8 else "")] if leftovers else [])
    if problems:
        return False, "; ".join(problems)
    return True, "no example placeholders, required sections filled (facts not verified)"


def test_runner_optional_status(root: Path = ROOT):
    uv_bin = shutil.which("uv")
    venv_py = root / ".venv/bin/python"
    if uv_bin and venv_py.is_file():
        return True, f"optional runner env ready ({uv_bin})"
    if uv_bin:
        return True, f"optional: uv installed ({uv_bin}); run ./bootstrap.sh to sync runner/.venv"
    return True, "optional: uv not installed (stdlib skill mode ready)"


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
        ("Profile completeness", test_profile_completeness),
        ("Optional LangGraph Runner", test_runner_optional_status),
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
