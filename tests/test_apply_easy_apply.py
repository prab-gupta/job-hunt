"""Runs tests/apply_easy_apply.test.js (node:test) under unittest; skipped when node is absent."""
import shutil
import subprocess
import unittest
from pathlib import Path

REPO = Path(__file__).resolve().parent.parent


@unittest.skipUnless(shutil.which("node"), "node not installed")
class ApplyEasyApplyGuards(unittest.TestCase):
    def test_node_suite(self):
        res = subprocess.run(["node", "--test", "tests/apply_easy_apply.test.js"], cwd=REPO,
                             capture_output=True, text=True)
        self.assertEqual(res.returncode, 0, res.stdout[-2000:] + res.stderr[-500:])


if __name__ == "__main__":
    unittest.main()
