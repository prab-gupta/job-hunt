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
                json.dumps(
                    {
                        "mcpServers": {
                            "gmail": {"command": "gmail-mcp", "args": []},
                            "chrome-devtools": {"command": "chrome-devtools-mcp", "args": []},
                        }
                    }
                ),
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

    def test_bootstrap_ide_mode_exits_zero_without_llm_api_keys(self) -> None:
        from runner import bootstrap

        with tempfile.TemporaryDirectory() as tmp:
            repo = Path(tmp) / "repo"
            home = Path(tmp) / "home"
            repo.mkdir()
            (home / ".gemini/antigravity").mkdir(parents=True)
            _seed_minimal_repo(repo)
            (home / ".gemini/antigravity/mcp_config.json").write_text(
                json.dumps(
                    {
                        "mcpServers": {
                            "gmail": {"command": "gmail-mcp", "args": []},
                            "chrome-devtools": {"command": "chrome-devtools-mcp", "args": []},
                        }
                    }
                ),
                encoding="utf-8",
            )
            shutil.copy(ROOT / "tests/harness/synthetic_profile.json", repo / "config/profile.json")
            (repo / ".env").write_text(
                "CDP_URL=http://127.0.0.1:9222\nCANDIDATE_EMAIL=avery@example.com\n",
                encoding="utf-8",
            )
            os.chmod(repo / ".env", 0o600)

            clean_env = {k: v for k, v in os.environ.items() if k not in {"ANTHROPIC_API_KEY", "OPENAI_API_KEY"}}
            with (
                mock.patch.dict(os.environ, clean_env, clear=True),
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
            self.assertIn("optional in coding-IDE mode", res["report"])
            self.assertNotIn("Runner LLM API key", {name for name, _ok, _d in res["checks"]})

    def test_iter_harness_mcp_servers_reads_claude_and_cursor_user_configs(self) -> None:
        from runner import bootstrap

        with tempfile.TemporaryDirectory() as tmp:
            repo = Path(tmp) / "repo"
            home = Path(tmp) / "home"
            repo.mkdir()
            (home / ".cursor").mkdir(parents=True)
            (home / ".claude.json").write_text(
                json.dumps(
                    {
                        "mcpServers": {"gmail-global": {"command": "g-bin", "args": []}},
                        "projects": {
                            str(repo.resolve()): {
                                "mcpServers": {"chrome-devtools": {"command": "c-bin", "args": []}}
                            },
                            "/other/project": {
                                "mcpServers": {"should-ignore": {"command": "x-bin", "args": []}}
                            },
                        },
                    }
                ),
                encoding="utf-8",
            )
            (home / ".cursor/mcp.json").write_text(
                json.dumps({"mcpServers": {"cursor-extra": {"command": "u-bin", "args": []}}}),
                encoding="utf-8",
            )
            found = {name for _p, name, _s in bootstrap.iter_harness_mcp_servers(repo, home)}
            self.assertIn("gmail-global", found)
            self.assertIn("chrome-devtools", found)
            self.assertIn("cursor-extra", found)
            self.assertNotIn("should-ignore", found)

    def test_merge_guards_non_dict_servers_and_warns_on_tracker_root_mismatch(self) -> None:
        from runner import bootstrap

        with tempfile.TemporaryDirectory() as tmp:
            repo = Path(tmp) / "repo"
            home = Path(tmp) / "home"
            repo.mkdir()
            home.mkdir()
            spec = bootstrap._canonical_tracker_spec(repo)

            ag_cfg = home / "ag.json"
            ag_cfg.write_text('{"mcpServers": null}', encoding="utf-8")
            ok, msg = bootstrap._merge_antigravity_json(ag_cfg, spec, home, apply=True)
            self.assertTrue(ok, msg)
            self.assertIn("tracker", json.loads(ag_cfg.read_text(encoding="utf-8"))["mcpServers"])

            ag_bad = home / "ag_bad.json"
            ag_bad.write_text('{"mcpServers": ["not-a-dict"]}', encoding="utf-8")
            ok, msg = bootstrap._merge_antigravity_json(ag_bad, spec, home, apply=True)
            self.assertFalse(ok)
            self.assertIn("mcpServers must be an object", msg)

            ag_mismatch = home / "ag_mismatch.json"
            ag_mismatch.write_text(
                json.dumps(
                    {
                        "mcpServers": {
                            "tracker": {
                                "command": "python3",
                                "args": ["server.py"],
                                "env": {"TRACKER_ROOT": str(Path(tmp) / "other-checkout")},
                            }
                        }
                    }
                ),
                encoding="utf-8",
            )
            ok, msg = bootstrap._merge_antigravity_json(ag_mismatch, spec, home, apply=True)
            self.assertFalse(ok)
            self.assertIn("TRACKER_ROOT", msg)

            codex_bad = home / "config.toml"
            codex_bad.write_text('mcp_servers = "bad"\n', encoding="utf-8")
            ok, msg = bootstrap._merge_codex_toml(codex_bad, spec, home, apply=True)
            self.assertFalse(ok)
            self.assertIn("mcp_servers must be a table", msg)

            codex_mismatch = home / "config_mismatch.toml"
            other_root = str(Path(tmp) / "other-checkout")
            codex_mismatch.write_text(
                '[mcp_servers.tracker]\ncommand = "python3"\nargs = ["server.py"]\n'
                f'[mcp_servers.tracker.env]\nTRACKER_ROOT = {json.dumps(other_root)}\n',
                encoding="utf-8",
            )
            ok, msg = bootstrap._merge_codex_toml(codex_mismatch, spec, home, apply=True)
            self.assertFalse(ok)
            self.assertIn("TRACKER_ROOT", msg)

    def test_probe_cdp_uses_browser_guard_preflight(self) -> None:
        from runner import bootstrap

        ok_https, msg_https = bootstrap._probe_cdp("https://127.0.0.1:9222")
        self.assertFalse(ok_https)
        self.assertIn("http://", msg_https)

        def _fake_opener(payload: bytes):
            resp = mock.MagicMock()
            resp.__enter__.return_value = resp
            resp.read.return_value = payload
            opener = mock.MagicMock()
            opener.open.return_value = resp
            return opener

        with mock.patch("urllib.request.build_opener", return_value=_fake_opener(b'{"Browser": "Chrome/130"}')):
            ok_no_ws, _ = bootstrap._probe_cdp("http://127.0.0.1:9222")
        self.assertFalse(ok_no_ws)

        good_payload = b'{"Browser": "Chrome/130", "webSocketDebuggerUrl": "ws://127.0.0.1:9222/devtools/browser/1"}'
        with mock.patch("urllib.request.build_opener", return_value=_fake_opener(good_payload)):
            ok_good, msg_good = bootstrap._probe_cdp("http://127.0.0.1:9222")
        self.assertTrue(ok_good, msg_good)
        self.assertIn("Chrome/130", msg_good)

    def test_fallback_init_copies_csvs_and_validates_repo_manifests(self) -> None:
        from runner import bootstrap

        with tempfile.TemporaryDirectory() as tmp:
            repo = Path(tmp) / "repo"
            repo.mkdir()
            _seed_minimal_repo(repo)
            (repo / "setup.sh").unlink()
            notes = bootstrap._init_deterministic_files(repo)
            self.assertTrue(notes)
            for csv_rel in ("applications.csv", "data/csvs/applications.csv", "loop/applications.csv"):
                self.assertTrue((repo / csv_rel).is_file(), csv_rel)
            ok, msg = bootstrap._validate_repo_manifests(repo)
            self.assertTrue(ok, msg)

            (repo / ".mcp.json").write_text("{not json", encoding="utf-8")
            ok_bad, msg_bad = bootstrap._validate_repo_manifests(repo)
            self.assertFalse(ok_bad)
            self.assertIn(".mcp.json", msg_bad)

            (repo / ".mcp.json").write_text(json.dumps({"mcpServers": {"tracker": {"command": "python3"}}}), encoding="utf-8")
            ok_missing_args, msg_missing_args = bootstrap._validate_repo_manifests(repo)
            self.assertFalse(ok_missing_args)
            self.assertIn("tracker", msg_missing_args)

    def test_doctor_fails_on_placeholder_email_and_missing_chrome_devtools_mcp(self) -> None:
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
                "CDP_URL=http://127.0.0.1:9222\nCANDIDATE_EMAIL=you@example.com\nANTHROPIC_API_KEY=sk-ant-test\n",
                encoding="utf-8",
            )
            os.chmod(repo / ".env", 0o600)

            with (
                mock.patch.object(bootstrap, "_which", return_value="/usr/bin/tool"),
                mock.patch.object(bootstrap, "_probe_cdp", return_value=(True, "Chrome CDP reachable")),
                mock.patch.object(bootstrap, "_run_readiness", return_value=(True, "readiness ok")),
            ):
                res = bootstrap.run_doctor(root=repo, home=home, run_readiness=True, probe_cdp=True)
            check_map = {name: ok for name, ok, _ in res["checks"]}
            self.assertFalse(check_map["Chrome DevTools MCP"])
            self.assertEqual(res["exit_code"], 1)

            # Removing email from profile.json exposes placeholder CANDIDATE_EMAIL detection.
            prof = json.loads((repo / "config/profile.json").read_text(encoding="utf-8"))
            prof.get("candidate", {}).pop("email", None)
            prof.pop("candidate_email", None)
            (repo / "config/profile.json").write_text(json.dumps(prof), encoding="utf-8")
            ok_email, msg_email = bootstrap._candidate_email_ready(repo, {"CANDIDATE_EMAIL": "you@example.com"})
            self.assertFalse(ok_email)
            self.assertIn("you@example.com", msg_email)

    def test_bootstrap_sh_has_valid_bash_syntax(self) -> None:
        res = subprocess.run(["bash", "-n", str(ROOT / "bootstrap.sh")], capture_output=True, text=True)
        self.assertEqual(res.returncode, 0, res.stderr)


if __name__ == "__main__":
    unittest.main()
