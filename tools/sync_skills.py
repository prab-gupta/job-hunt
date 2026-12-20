#!/usr/bin/env python3
"""Mirror canonical .agents/skills/ into .claude/skills/ as real copies (no symlinks).

Run from anywhere: python3 tools/sync_skills.py
Edit skills under .agents/skills/ only; tools/lint_skills.py fails on drift.
"""
import shutil
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))
from lint_skills import ROOT, skill_files  # noqa: E402


def main() -> int:
    src, dst = ROOT / ".agents/skills", ROOT / ".claude/skills"
    want, have = skill_files(src), skill_files(dst)
    for name in have.keys() - want.keys():
        have[name].unlink()
    for name, path in want.items():
        target = dst / name
        target.parent.mkdir(parents=True, exist_ok=True)
        if not target.exists() or target.read_bytes() != path.read_bytes():
            shutil.copy2(path, target)
    print(f"sync_skills: {len(want)} files mirrored to .claude/skills")
    return 0


if __name__ == "__main__":
    sys.exit(main())
