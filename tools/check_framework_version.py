#!/usr/bin/env python3
"""CI check: ensure that modified framework files have updated version markers.

Fails if any markdown file under .agents/skills/job-application-assistant/ is
modified in git without a change/bump to its 'framework_version' frontmatter key.
(Canonical path is now .agents/skills/job-application-assistant/.)
Also ensures all framework files have a valid 'framework_version' frontmatter key.
"""

from __future__ import annotations
import argparse
import os
import re
import subprocess
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
# Canonical root (KTD3); .claude/skills holds a parity-checked copy (tools/lint_skills.py).
SKILL_DIR = ROOT / ".agents/skills/job-application-assistant"
FRAMEWORK_FILES = sorted(SKILL_DIR.glob("*.md"))

# Add root AGENTS.md if it exists
root_agents = ROOT / "AGENTS.md"
if root_agents.exists():
    FRAMEWORK_FILES.append(root_agents)

def run_git(args: list[str]) -> tuple[int, str, str]:
    res = subprocess.run(["git"] + args, cwd=str(ROOT), capture_output=True, text=True)
    return res.returncode, res.stdout, res.stderr

def _resolves(ref: str) -> bool:
    return bool(ref) and not re.fullmatch(r"0+", ref) and run_git(["rev-parse", "--verify", "--quiet", ref + "^{commit}"])[0] == 0


def get_base_commit(base: str | None = None) -> str | None:
    """Explicit --base / CHECK_BASE_REF wins (push: github.event.before; all-zero = new branch, ignored)."""
    base = base or os.environ.get("CHECK_BASE_REF")
    if base and _resolves(base):
        return base
    # If in GitHub Actions PR, use the target branch's base ref
    base_ref = os.environ.get("GITHUB_BASE_REF")
    if base_ref:
        for cand in (f"origin/{base_ref}", base_ref):
            if _resolves(cand):
                return cand

    # If running in GitHub Actions but not a PR (e.g. push to master)
    if os.environ.get("GITHUB_ACTIONS"):
        return "HEAD~1" if _resolves("HEAD~1") else None

    # Otherwise (running locally), check uncommitted changes against HEAD
    return "HEAD" if _resolves("HEAD") else None

def parse_frontmatter(path: Path) -> dict:
    if not path.exists():
        return {}
    text = path.read_text(encoding="utf-8")
    if not text.startswith("---\n"):
        return {}
    end = text.find("\n---", 4)
    if end == -1:
        return {}
    
    # Simple parser for YAML/frontmatter
    data = {}
    for line in text[4:end].splitlines():
        if ":" in line:
            k, v = line.split(":", 1)
            data[k.strip()] = v.strip().strip('"').strip("'")
    return data

def has_non_trivial_changes(file_path: Path, base_commit: str) -> bool:
    # Get diff of the file from base_commit to HEAD
    rel_path = str(file_path.relative_to(ROOT))
    rc, stdout, stderr = run_git(["diff", "-U0", base_commit, "--", rel_path])
    if rc != 0:
        # If diff fails (e.g. file is new/untracked), it's a change
        return True
    
    # Parse diff lines
    # We want to count lines added/removed that:
    # - do not match framework_version line
    # - are not empty/whitespace only
    meaningful_changes = 0
    version_changed = False
    
    for line in stdout.splitlines():
        if line.startswith("+++") or line.startswith("---") or line.startswith("@@"):
            continue
        if line.startswith("+") or line.startswith("-"):
            content = line[1:].strip()
            if not content:
                continue
            if re.match(r"^framework_version\s*:", content):
                version_changed = True
                continue
            # Check if it's just frontmatter syntax (e.g. ---)
            if content == "---":
                continue
            meaningful_changes += 1
            
    # If the version key itself was modified, we don't fail, regardless of other changes
    if version_changed:
        return False
        
    # If there are meaningful changes but the version was not changed
    return meaningful_changes > 0

def _version_tuple(text: str | None):
    m = re.fullmatch(r"v?(\d+(?:\.\d+)*)", (text or "").strip())
    return tuple(int(x) for x in m.group(1).split(".")) if m else None


def version_not_increased(path: Path, base_commit: str) -> str | None:
    """Return a problem string when framework_version changed but did not numerically increase."""
    rel = str(path.relative_to(ROOT))
    rc, old_text, _ = run_git(["show", f"{base_commit}:{rel}"])
    if rc != 0:
        return None  # new file: nothing to compare
    old_raw = None
    if old_text.startswith("---\n"):
        for line in old_text.split("\n---", 1)[0].splitlines():
            if line.startswith("framework_version"):
                old_raw = line.split(":", 1)[1].strip().strip('"').strip("'")
    new_raw = parse_frontmatter(path).get("framework_version")
    if old_raw == new_raw:
        return None  # unchanged; has_non_trivial_changes decides
    old, new = _version_tuple(old_raw), _version_tuple(new_raw)
    if new is None or (old_raw is not None and old is None):
        return f"framework_version {old_raw!r} -> {new_raw!r} is not a numeric dotted version"
    if old is not None and new <= old:
        return f"framework_version must increase ({old_raw} -> {new_raw})"
    return None


def main(argv=None) -> int:
    ap = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    ap.add_argument("--base", default=None, help="base ref to diff against (default: CHECK_BASE_REF, PR base, HEAD~1)")
    args = ap.parse_args(argv)
    errors = []
    if not FRAMEWORK_FILES or not SKILL_DIR.is_dir():
        errors.append(f"{SKILL_DIR.relative_to(ROOT)}: framework docs not found (expected 01-10 *.md)")

    # 1. Lint: Check that all framework files have framework_version in frontmatter
    for path in FRAMEWORK_FILES:
        rel_path = str(path.relative_to(ROOT))
        fm = parse_frontmatter(path)
        if "framework_version" not in fm:
            errors.append(f"{rel_path}: missing 'framework_version' in frontmatter")
            
    # 2. Check for missing version bumps in modified files
    base_commit = get_base_commit(args.base)
    if base_commit:
        print(f"Comparing HEAD against base commit: {base_commit}")
        for path in FRAMEWORK_FILES:
            rel_path = str(path.relative_to(ROOT))
            if "framework_version" not in parse_frontmatter(path):
                # Skip checking changes if it doesn't even have frontmatter (already reported above)
                continue
            problem = version_not_increased(path, base_commit)
            if problem:
                errors.append(f"{rel_path}: {problem}")
            elif has_non_trivial_changes(path, base_commit):
                errors.append(
                    f"{rel_path}: modified without bumping 'framework_version'. "
                    f"Please update the version in the frontmatter."
                )
    elif os.environ.get("GITHUB_ACTIONS"):
        errors.append("no base commit resolvable in CI (shallow clone? pass --base / CHECK_BASE_REF); "
                      "refusing to skip the version-bump check")
    else:
        print("No base commit found (e.g. initial commit). Skipping diff checks.")

    if errors:
        print("Framework Version Check Failed:")
        for err in errors:
            print(f"  - {err}")
        return 1
        
    print("Framework Version Check: OK")
    return 0

if __name__ == "__main__":
    sys.exit(main())
