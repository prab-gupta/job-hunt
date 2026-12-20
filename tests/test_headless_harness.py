"""U7 / R17, AE1-AE6: the offline headless trial harness (tests/harness/run_trials.py).

Catches multi-step regressions across documents, form gating, browser sequencing,
upload staging, leak checks and posting filtering. Misses live ATS DOM drift and
live-LLM prompt compliance (opt-in `--live-smoke`, never in CI).
"""
from __future__ import annotations

import json
import os
import subprocess
import sys
import tempfile
import time
import unittest
from pathlib import Path

REPO = Path(__file__).resolve().parent.parent
HARNESS = REPO / "tests/harness"
sys.path.insert(0, str(HARNESS))

import run_trials  # noqa: E402

MARKER = "Avery Synthwell"  # the synthetic candidate's name: must never land outside temp roots


def leftovers(since: float) -> list[str]:
    """Harness temp roots still on disk, and repo-side files written since `since` that carry PII."""
    found = [p.name for p in Path(tempfile.gettempdir()).glob(run_trials.TMP_PREFIX + "*")]
    for rel in ("loop", "browser_sandbox", "cv", "cover_letters", "docs", "config"):
        base = REPO / rel
        if not base.is_dir():
            continue
        for p in base.rglob("*"):
            if "OpenFonts" in p.parts or not p.is_file() or p.stat().st_mtime < since:
                continue
            data = p.read_bytes()
            if MARKER.encode() in data or (p.name.endswith(".lock") and run_trials.HOLDER.encode() in data):
                found.append(str(p.relative_to(REPO)))
    return found


class Repeatability(unittest.TestCase):
    """AE6: N >= 3 trials, 100% pass, nothing left behind."""

    def test_three_trials_pass_and_leave_nothing(self):
        start = time.time() - 1
        report = run_trials.run(trials=3)
        failures = [(t["trial"], t["failures"]) for t in report["trials"] if not t["ok"]]
        self.assertTrue(report["ok"], failures)
        self.assertEqual(len(report["trials"]), 3)
        for trial in report["trials"]:
            self.assertEqual(set(trial["scenarios"]), set(run_trials.SCENARIOS))
            happy = trial["scenarios"]["happy_path"]
            self.assertEqual(happy["final_status"], "submitted")
            self.assertTrue(happy["uploaded_sha_matches_gate"])
        self.assertEqual(leftovers(start), [])

    def test_injected_compile_mode_is_marked_and_passes(self):
        report = run_trials.run(trials=1, compile_mode="injected")
        self.assertTrue(report["ok"], [t["failures"] for t in report["trials"]])
        self.assertEqual(report["compile"]["cv"], "injected")
        self.assertEqual(report["compile"]["cover"], "injected")

    def test_parallel_cli_runs_pass_and_leave_nothing(self):
        start = time.time() - 1
        cmd = [sys.executable, str(HARNESS / "run_trials.py"), "--trials", "1", "--json"]
        procs = [subprocess.Popen(cmd, cwd=REPO, stdout=subprocess.PIPE, stderr=subprocess.PIPE, text=True)
                 for _ in range(2)]
        outs = [p.communicate(timeout=300) for p in procs]
        for proc, (out, err) in zip(procs, outs):
            self.assertEqual(proc.returncode, 0, err + out[-2000:])
            self.assertTrue(json.loads(out)["ok"])
        self.assertEqual(leftovers(start), [])

    def test_live_smoke_is_inert(self):
        res = subprocess.run([sys.executable, str(HARNESS / "run_trials.py"), "--live-smoke"],
                             cwd=REPO, capture_output=True, text=True, timeout=60)
        self.assertEqual(res.returncode, 0)
        self.assertIn("live-smoke", res.stdout)
        self.assertIn("LLM", res.stdout)


class Regressions(unittest.TestCase):
    """AE1-AE5: each injected regression fails its scenario and names the violation."""

    def test_every_regression_fails_its_trial(self):
        self.assertEqual(set(run_trials.REGRESSIONS), {
            "tracked_pii", "parity_break", "forbidden_claim", "unescaped_percent", "one_page_cv",
            "two_page_cover", "missing_https", "saved_otp", "concurrent_lease", "hidden_injection",
        })
        for name, (scenario, needle, _why) in run_trials.REGRESSIONS.items():
            with self.subTest(regression=name):
                mode = "auto" if name in {"one_page_cv", "two_page_cover"} else "injected"  # only these need real page counts
                report = run_trials.run(trials=1, inject=name, compile_mode=mode)
                self.assertFalse(report["ok"], f"{name} did not fail the harness")
                trial = report["trials"][0]
                self.assertFalse(trial["scenarios"][scenario]["ok"], f"{name} did not fail {scenario}")
                text = json.dumps(trial["failures"])
                self.assertIn(needle, text, f"{name}: expected {needle!r} in {text}")
                if scenario == "happy_path":
                    self.assertNotEqual(trial["scenarios"]["happy_path"].get("final_status"), "submitted")

    def test_injected_page_estimate_still_catches_page_regressions(self):
        """FAKE_CHARS_PER_PAGE stays calibrated to the synthetic profile: page regressions fail with no TeX."""
        for name in ("one_page_cv", "two_page_cover"):
            with self.subTest(regression=name):
                scenario, needle, _why = run_trials.REGRESSIONS[name]
                trial = run_trials.run(trials=1, inject=name, compile_mode="injected")["trials"][0]
                self.assertFalse(trial["scenarios"][scenario]["ok"], f"{name} passed under injected compile")
                self.assertIn(needle, json.dumps(trial["failures"]))

    def test_broken_gate_code_fails_the_default_run(self):
        """A regressed gate (not just a bad input) is caught by the default, uninjected scenarios."""
        from unittest import mock
        cases = [
            (mock.patch.object(run_trials.doc_gate, "COVER_PAGES", [1, 2]), "documents", "two_page_cover"),
            (mock.patch.object(run_trials.browser_guard, "_url_problem", lambda *a: None), "form_errors",
             "validator missed the form errors"),
            (mock.patch.object(run_trials.browser_guard, "_held", lambda path, lease, now: (False, None, 0)),
             "lease", "second concurrent lease was granted"),
        ]
        for patch, scenario, needle in cases:
            with self.subTest(scenario=scenario), patch:
                trial = run_trials.run(trials=1, compile_mode="injected")["trials"][0]
                self.assertFalse(trial["scenarios"][scenario]["ok"])
                self.assertIn(needle, json.dumps(trial["failures"]))

    def test_cli_exit_code_on_broken_tree(self):
        res = subprocess.run([sys.executable, str(HARNESS / "run_trials.py"), "--trials", "1",
                              "--inject", "two_page_cover", "--compile", "injected"], cwd=REPO, capture_output=True, text=True, timeout=300)
        self.assertEqual(res.returncode, 1, res.stdout + res.stderr)
        self.assertIn("FAIL", res.stdout)


class Fixtures(unittest.TestCase):
    def test_synthetic_profile_passes_the_pii_scan(self):
        sys.path.insert(0, str(REPO / "tools"))
        import security_guards as sg
        rel = "tests/harness/synthetic_profile.json"
        self.assertEqual(sg.scan_text(rel, (REPO / rel).read_text(encoding="utf-8")), [])
        profile = json.loads((REPO / rel).read_text(encoding="utf-8"))
        self.assertEqual(profile["candidate"]["name"], MARKER)
        self.assertTrue(profile["candidate"]["email"].endswith("@example.com"))

    def test_no_llm_keys_or_network_needed(self):
        src = (HARNESS / "run_trials.py").read_text(encoding="utf-8")
        for needle in ("ANTHROPIC_API_KEY", "OPENAI_API_KEY", "api.anthropic.com"):
            self.assertNotIn(needle, src)


if __name__ == "__main__":
    unittest.main()
