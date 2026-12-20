"""setup.sh: failed portal-CLI installs are loud and fatal; a missing bun is only a warning."""
import os
import shutil
import stat
import subprocess
import tempfile
import unittest
from pathlib import Path

REPO = Path(__file__).resolve().parent.parent


@unittest.skipUnless(shutil.which("bash"), "bash not installed")
class SetupSh(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.root = Path(tmp.name) / "repo"
        for rel in ("config/.env.example", "config/profile.example.json", "templates/applications_template.csv"):
            (self.root / rel).parent.mkdir(parents=True, exist_ok=True)
            (self.root / rel).write_text("x\n")
        (self.root / ".agents/skills/demo-search/cli").mkdir(parents=True)
        shutil.copy(REPO / "setup.sh", self.root / "setup.sh")
        self.bin = Path(tmp.name) / "bin"
        self.bin.mkdir()
        py = self.bin / "python3"
        py.symlink_to(shutil.which("python3"))

    def fake_bun(self, exit_code):
        bun = self.bin / "bun"
        bun.write_text(f'#!/bin/sh\n[ "$1" = "--version" ] && echo 1.0.0 && exit 0\necho boom >&2\nexit {exit_code}\n')
        bun.chmod(bun.stat().st_mode | stat.S_IEXEC)

    def run_setup(self):
        env = dict(os.environ, PATH=f"{self.bin}:/usr/bin:/bin")
        return subprocess.run(["bash", "setup.sh"], cwd=self.root, env=env, capture_output=True, text=True)

    def test_failed_install_exits_nonzero_and_names_the_dir(self):
        self.fake_bun(1)
        res = self.run_setup()
        self.assertEqual(res.returncode, 1, res.stdout + res.stderr)
        self.assertIn(".agents/skills/demo-search/cli", res.stderr)
        self.assertNotIn("Setup complete", res.stdout)

    def test_successful_install_completes(self):
        self.fake_bun(0)
        res = self.run_setup()
        self.assertEqual(res.returncode, 0, res.stdout + res.stderr)
        self.assertIn("Setup complete", res.stdout)

    @unittest.skipIf(any(shutil.which(b, path="/usr/bin:/bin") for b in ("bun", "npm")), "bun/npm on system PATH")
    def test_missing_bun_is_only_a_warning(self):
        res = self.run_setup()
        self.assertEqual(res.returncode, 0, res.stdout + res.stderr)
        self.assertIn("skipped portal CLI installs", res.stdout)


if __name__ == "__main__":
    unittest.main()
