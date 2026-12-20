"""tools/check_framework_version.py: numeric bump, explicit base, CI fail-closed (temp git repos)."""
from __future__ import annotations

import os
import subprocess
import tempfile
import unittest
from pathlib import Path
from unittest import mock

import repo_fixture  # noqa: F401  (puts tools/ on sys.path)
import check_framework_version as cfv


def git(root, *a):
    subprocess.run(["git", "-c", "user.name=t", "-c", "user.email=t@example.com", *a], cwd=root, check=True,
                   capture_output=True)


def doc(version, body="body"):
    return f"---\nframework_version: {version}\n---\n\n{body}\n"


class Versions(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.root = Path(tmp.name)
        git(self.root, "init", "-q")
        self.f = self.root / "AGENTS.md"
        self.f.write_text(doc("1.9.0"))
        git(self.root, "add", ".")
        git(self.root, "commit", "-qm", "base")
        self.base = subprocess.check_output(["git", "rev-parse", "HEAD"], cwd=self.root, text=True).strip()
        for name, val in (("ROOT", self.root), ("SKILL_DIR", self.root), ("FRAMEWORK_FILES", [self.f])):
            p = mock.patch.object(cfv, name, val)
            p.start()
            self.addCleanup(p.stop)

    def run_main(self, argv=(), **env):
        clean = {k: v for k, v in os.environ.items() if not k.startswith(("GITHUB_", "CHECK_BASE"))}
        with mock.patch.dict(os.environ, {**clean, **env}, clear=True):
            return cfv.main(list(argv))

    def commit(self, text):
        self.f.write_text(text)
        git(self.root, "commit", "-qam", "change")

    def test_numeric_increase_passes_but_10_over_9_compared_numerically(self):
        self.commit(doc("1.10.0", "new"))
        self.assertEqual(self.run_main(["--base", self.base]), 0)

    def test_changed_but_lower_fails(self):
        self.commit(doc("1.8.0", "new"))
        self.assertEqual(self.run_main(["--base", self.base]), 1)

    def test_body_change_without_bump_fails(self):
        self.commit(doc("1.9.0", "new"))
        self.assertEqual(self.run_main(["--base", self.base]), 1)

    def test_ci_without_resolvable_base_fails(self):
        self.assertEqual(self.run_main(GITHUB_ACTIONS="true"), 1)  # single commit: no HEAD~1, no base

    def test_ci_zero_before_sha_is_not_a_base(self):
        self.assertEqual(self.run_main(["--base", "0" * 40], GITHUB_ACTIONS="true"), 1)

    def test_check_base_ref_env(self):
        self.commit(doc("2.0.0", "new"))
        self.assertEqual(self.run_main(GITHUB_ACTIONS="true", CHECK_BASE_REF=self.base), 0)


if __name__ == "__main__":
    unittest.main()
