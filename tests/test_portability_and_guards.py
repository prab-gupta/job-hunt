"""Portability and static safety guard tests for runner/ and canonical skill loading."""
from __future__ import annotations

import shutil
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path

import repo_fixture as fx

sg = fx.sg
ROOT = Path(__file__).resolve().parent.parent


class PortabilityAndGuardsTests(unittest.TestCase):
    def test_tracker_server_loads_canonical_sync_tracker_without_claude_copy(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            copy_root = Path(tmp)
            shutil.copytree(ROOT / "mcp/tracker-server", copy_root / "mcp/tracker-server")
            shutil.copytree(ROOT / ".agents/skills/tracker-keeper", copy_root / ".agents/skills/tracker-keeper")
            for rel in ("applications.csv", "data/csvs/applications.csv", "loop/applications.csv"):
                dst = copy_root / rel
                dst.parent.mkdir(parents=True, exist_ok=True)
                shutil.copy(ROOT / "templates/applications_template.csv", dst)
            res = subprocess.run(
                [sys.executable, str(copy_root / "mcp/tracker-server/server.py"), "call", "stats", "{}"],
                cwd=copy_root,
                capture_output=True,
                text=True,
            )
            self.assertEqual(res.returncode, 0, res.stderr)
            self.assertNotIn(".claude/skills", res.stderr)

    def test_sweeper_skill_does_not_use_invalid_closed_blocker(self) -> None:
        text = (ROOT / ".agents/skills/sweeper/SKILL.md").read_text(encoding="utf-8")
        self.assertNotIn("blocker `closed`", text)

    def test_deepeval_ignore_rule_is_required(self) -> None:
        self.assertIn(".deepeval/", sg.REQUIRED_IGNORE_RULES)
        with tempfile.TemporaryDirectory() as tmp:
            repo = fx.make_clean_repo(Path(tmp))
            gi = repo / ".gitignore"
            gi.write_text(gi.read_text(encoding="utf-8").replace(".deepeval/\n", ""), encoding="utf-8")
            errs = sg.run_all(repo)
            self.assertTrue(any(".deepeval/" in e for e in errs), errs)

    def test_runner_static_guards_reject_forbidden_patterns(self) -> None:
        bad_cases = [
            ("runner/bad_launch.py", "def f(p):\n    return p.chromium.launch()\n", "launch("),
            ("runner/bad_persistent.py", "def f(p):\n    return p.chromium.launch_persistent_context('/tmp/x')\n", "launch("),
            ("runner/bad_sync.py", "import sync_tracker\n", "sync_tracker"),
            ("runner/bad_sync_from.py", "from .skills import sync_tracker\n", "sync_tracker"),
            ("runner/bad_sync_importlib.py", "import importlib\nimportlib.import_module('sync_tracker')\n", "dynamic sync_tracker"),
            ("runner/bad_sync_dunder.py", "__import__('sync_tracker')\n", "dynamic sync_tracker"),
            ("runner/bad_csv.py", "open('applications.csv', 'w').write('x')\n", "applications.csv"),
            (
                "runner/nodes/drainer.py",
                'def submit():\n    return {"actor": "apply-auditor"}\n',
                "apply-auditor",
            ),
        ]
        for rel, body, needle in bad_cases:
            with self.subTest(rel=rel), tempfile.TemporaryDirectory() as tmp:
                repo = fx.make_clean_repo(Path(tmp))
                fx.write(repo, rel, body)
                errs = sg.run_all(repo)
                self.assertTrue(any(needle in e for e in errs), f"expected {needle!r} in {errs}")

    def test_runner_static_guards_allow_auditor_actor_in_auditor_only(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            repo = fx.make_clean_repo(Path(tmp))
            fx.write(repo, "runner/nodes/auditor.py", 'ACTOR = "apply-auditor"\n')
            errs = sg.run_all(repo)
            self.assertEqual(errs, [])


if __name__ == "__main__":
    unittest.main()
