"""Tests for the stdlib-only cross-harness bootstrap doctor CLI."""
from __future__ import annotations

import json
import os
import shutil
import stat
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path
from unittest import mock

ROOT = Path(__file__).resolve().parent.parent
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))


def _seed_minimal_repo(repo: Path) -> None:
    for rel in (
        "setup.sh",
        "config/.env.example",
        "config/profile.example.json",
        "templates/applications_template.csv",
        ".mcp.json",
        ".cursor/mcp.json",
        ".claude-plugin/plugin.json",
    ):
        src = ROOT / rel
        dst = repo / rel
        dst.parent.mkdir(parents=True, exist_ok=True)
        shutil.copy(src, dst)
    (repo / ".agents/skills/sweeper").mkdir(parents=True, exist_ok=True)
    (repo / ".agents/skills/sweeper/SKILL.md").write_text("---\nname: sweeper\ndescription: x\n---\n", encoding="utf-8")


class BootstrapTests(unittest.TestCase):
    def test_bootstrap_initializes_files_chmod_600_and_reports_human_checklist(self) -> None:
        from runner import bootstrap

        with tempfile.TemporaryDirectory() as tmp:
            repo = Path(tmp) / "repo"
            home = Path(tmp) / "home"
            repo.mkdir()
            home.mkdir()
            _seed_minimal_repo(repo)

            res = bootstrap.run_doctor(
                root=repo,
                home=home,
                apply_mcp=False,
                yes=False,
                run_readiness=False,
                probe_cdp=False,
            )
            self.assertEqual(res["exit_code"], 1)  # profile incomplete, CDP/Gmail missing
            self.assertTrue((repo / ".env").is_file())
            self.assertEqual(stat.S_IMODE((repo / ".env").stat().st_mode), 0o600)
            self.assertTrue((repo / "config/profile.json").is_file())
            for csv_rel in ("applications.csv", "data/csvs/applications.csv", "loop/applications.csv"):
                self.assertTrue((repo / csv_rel).is_file(), csv_rel)
            output = res["report"]
            self.assertIn("zcode (unverified snippet)", output)
            self.assertIn("Human checklist:", output)

    def test_apply_mcp_backs_up_and_merges_codex_and_antigravity_idempotently(self) -> None:
        from runner import bootstrap

        with tempfile.TemporaryDirectory() as tmp:
            repo = Path(tmp) / "repo"
            home = Path(tmp) / "home"
            repo.mkdir()
            (home / ".codex/skills/sweeper").mkdir(parents=True)
            (home / ".gemini/antigravity").mkdir(parents=True)
            _seed_minimal_repo(repo)

            codex_cfg = home / ".codex/config.toml"
            codex_cfg.write_text('[mcp_servers.existing]\ncommand = "echo"\nargs = ["hi"]\n', encoding="utf-8")
            ag_cfg = home / ".gemini/antigravity/mcp_config.json"
            ag_cfg.write_text(json.dumps({"mcpServers": {"gmail": {"command": "gmail-mcp", "args": []}}}), encoding="utf-8")

            first = bootstrap.run_doctor(
                root=repo,
                home=home,
                apply_mcp=True,
                yes=True,
                run_readiness=False,
                probe_cdp=False,
            )
            # Second run must be idempotent without duplicating TOML sections.
            second = bootstrap.run_doctor(
                root=repo,
                home=home,
                apply_mcp=True,
                yes=True,
                run_readiness=False,
                probe_cdp=False,
            )

            codex_text = codex_cfg.read_text(encoding="utf-8")
            self.assertIn("[mcp_servers.existing]", codex_text)
            self.assertEqual(codex_text.count("[mcp_servers.tracker]"), 1)
            ag_data = json.loads(ag_cfg.read_text(encoding="utf-8"))
            self.assertIn("gmail", ag_data["mcpServers"])
            self.assertIn("tracker", ag_data["mcpServers"])
            backups = list((home / "job-agent-backups").glob("*"))
            self.assertGreaterEqual(len(backups), 2)
            self.assertEqual(stat.S_IMODE((home / "job-agent-backups").stat().st_mode), 0o700)
            for b in backups:
                self.assertEqual(stat.S_IMODE(b.stat().st_mode), 0o600)
            self.assertIn("stale", first["report"].lower())
            self.assertIn("~/.codex/skills", first["report"])
            self.assertEqual(second["warnings"], first["warnings"])

    def test_bootstrap_cli_exits_zero_when_all_checks_pass(self) -> None:
        from runner import bootstrap

        with tempfile.TemporaryDirectory() as tmp:
            repo = Path(tmp) / "repo"
            home = Path(tmp) / "home"
            repo.mkdir()
            (home / ".gemini/antigravity").mkdir(parents=True)
            _seed_minimal_repo(repo)
            (home / ".gemini/antigravity/mcp_config.json").write_text(
                json.dumps({"mcpServers": {"gmail": {"command": "gmail-mcp", "args": []}}}),
                encoding="utf-8",
            )
            shutil.copy(ROOT / "tests/harness/synthetic_profile.json", repo / "config/profile.json")
            (repo / ".env").write_text(
                "CDP_URL=http://127.0.0.1:9222\nCANDIDATE_EMAIL=avery@example.com\nANTHROPIC_API_KEY=sk-ant-test\n",
                encoding="utf-8",
            )
            os.chmod(repo / ".env", 0o600)

            with (
                mock.patch.object(bootstrap, "_which", return_value="/usr/bin/tool"),
                mock.patch.object(bootstrap, "_probe_cdp", return_value=(True, "Chrome CDP reachable")),
                mock.patch.object(bootstrap, "_run_readiness", return_value=(True, "readiness ok")),
            ):
                res = bootstrap.run_doctor(
                    root=repo,
                    home=home,
                    apply_mcp=False,
                    yes=False,
                    run_readiness=True,
                    probe_cdp=True,
                )
            self.assertEqual(res["exit_code"], 0, res["report"])

    def test_bootstrap_sh_has_valid_bash_syntax(self) -> None:
        res = subprocess.run(["bash", "-n", str(ROOT / "bootstrap.sh")], capture_output=True, text=True)
        self.assertEqual(res.returncode, 0, res.stderr)


if __name__ == "__main__":
    unittest.main()
