"""U5 / R7, R11, R12, AE3, AE4: tools/browser_guard.py.

CDP lease (token, renewable TTL, injectable clock), /json/version preflight with an
injected fetch, the pre-submit form validator, the verified upload stager, and an
end-to-end chain: real doc_gate receipt + both U5 receipts accepted by the real
tracker server's update_row(blocker="no_confirm").
"""
from __future__ import annotations

import hashlib
import importlib.util
import json
import os
import subprocess
import sys
import tempfile
import unittest
import urllib.error
from datetime import datetime, timedelta, timezone
from pathlib import Path
from unittest import mock

REPO = Path(__file__).resolve().parent.parent
for sub in ("tools", "scripts", "tests"):
    if str(REPO / sub) not in sys.path:
        sys.path.insert(0, str(REPO / sub))

import browser_guard as bg  # noqa: E402
import doc_gate  # noqa: E402
import generate_canonical_cv as gen  # noqa: E402
import verify_pdf  # noqa: E402
from test_doc_gate import COVER_TEXT, NAME, PROFILE, TAILORING, URL, fake_poppler, write_cover_tex  # noqa: E402

COMPANY, ROLE = "Target Co", "AI Engineer"


class Clock:
    def __init__(self, t: float = 1_800_000_000.0):
        self.t = t

    def __call__(self) -> float:
        return self.t


def fake_compile(tex_path, kind):
    pdf = Path(tex_path).with_suffix(".pdf")
    pdf.write_bytes(b"%PDF-1.7 " + Path(tex_path).read_bytes())
    return pdf, "Output written (2 pages).\n"


def gate_cv(root: Path, stem: str = "main_TargetCo_AIEngineer") -> tuple[Path, dict]:
    (root / "cv").mkdir(exist_ok=True)
    tex = root / f"cv/{stem}.tex"
    tex.write_text(gen.render_cv(PROFILE, TAILORING), encoding="utf-8")
    with mock.patch.object(verify_pdf, "run_tool", fake_poppler(2, f"{NAME} Acme & Sons Startup Inc")):
        result = doc_gate.run_gate(tex, "cv", PROFILE, url=URL, company=COMPANY, role=ROLE,
                                   root=root, compiler=fake_compile)
    assert result["ok"], result["violations"]
    return tex.with_suffix(".pdf"), result


def gate_cover(root: Path) -> tuple[Path, dict]:
    (root / "cover_letters").mkdir(exist_ok=True)
    tex = write_cover_tex(root / "cover_letters")
    with mock.patch.object(verify_pdf, "run_tool", fake_poppler(1, COVER_TEXT)):
        result = doc_gate.run_gate(tex, "cover", PROFILE, url=URL, company=COMPANY, role=ROLE,
                                   root=root, compiler=fake_compile)
    assert result["ok"], result["violations"]
    return tex.with_suffix(".pdf"), result


def receipt(root: Path, rid: str) -> dict:
    return json.loads((root / "loop/.gate-receipts" / f"{rid}.json").read_text(encoding="utf-8"))


def good_payload() -> dict:
    return {
        "fields": [
            {"name": "first_name", "label": "First name", "required": True, "value": "Zoe"},
            {"name": "phone", "label": "Phone", "required": True, "value": "+39 000 000"},
            {"name": "linkedin", "label": "LinkedIn profile", "required": False,
             "value": "https://www.linkedin.com/in/zoe-a"},
            {"name": "github", "label": "GitHub", "required": False, "value": "https://github.com/zoe-a"},
            {"name": "consent", "label": "I agree to the privacy policy", "required": True, "value": True},
            {"name": "email_code", "label": "Verification code", "required": True, "value": "482913"},
        ],
        "answer_bank": {"notice_period": "2 weeks", "salary": "50000"},
        "captcha": "none",
    }


class TmpRoot(unittest.TestCase):
    def setUp(self):
        self._tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self._tmp.cleanup)
        self.root = Path(self._tmp.name).resolve()


class Lease(TmpRoot):
    def test_acquire_contention_release(self):
        clock = Clock()
        first = bg.acquire_lease(self.root, "drainer", ttl=60, clock=clock)
        self.assertTrue(first["ok"])
        self.assertRegex(first["token"], r"^[0-9a-f]{32}$")
        self.assertTrue((self.root / "loop/.cdp.lock").is_file())
        second = bg.acquire_lease(self.root, "apply", ttl=60, clock=clock)
        self.assertFalse(second["ok"])
        self.assertEqual(second["error"], "cdp_lease_held")
        self.assertEqual(second["holder"], "drainer")
        self.assertNotIn("token", second)
        self.assertTrue(bg.release_lease(self.root, first["token"])["ok"])
        self.assertFalse(bg.lease_status(self.root, clock=clock)["held"])
        self.assertTrue(bg.acquire_lease(self.root, "apply", ttl=60, clock=clock)["ok"])

    def test_release_and_renew_with_wrong_token_rejected(self):
        clock = Clock()
        lease = bg.acquire_lease(self.root, "drainer", ttl=60, clock=clock)
        bad = bg.release_lease(self.root, "0" * 32)
        self.assertFalse(bad["ok"])
        self.assertEqual(bad["error"], "cdp_lease_token_mismatch")
        self.assertFalse(bg.renew_lease(self.root, "0" * 32, clock=clock)["ok"])
        self.assertTrue(bg.lease_status(self.root, clock=clock)["held"])
        self.assertTrue(bg.release_lease(self.root, lease["token"])["ok"])

    def test_ttl_expiry_and_renewal(self):
        clock = Clock()
        lease = bg.acquire_lease(self.root, "drainer", ttl=60, clock=clock)
        clock.t += 50
        self.assertTrue(bg.renew_lease(self.root, lease["token"], ttl=60, clock=clock)["ok"])
        clock.t += 50  # 100 s after acquire, 50 s after renew: still held
        self.assertFalse(bg.acquire_lease(self.root, "apply", ttl=60, clock=clock)["ok"])
        clock.t += 11
        self.assertFalse(bg.lease_status(self.root, clock=clock)["held"])
        self.assertFalse(bg.renew_lease(self.root, lease["token"], clock=clock)["ok"])  # expired: reacquire
        taker = bg.acquire_lease(self.root, "apply", ttl=60, clock=clock)
        self.assertTrue(taker["ok"])
        # The old holder's token no longer releases the new lease.
        self.assertFalse(bg.release_lease(self.root, lease["token"])["ok"])
        self.assertTrue(bg.lease_status(self.root, clock=clock)["held"])

    def test_clock_regress_extends_a_lease_by_at_most_one_ttl(self):
        clock = Clock()
        bg.acquire_lease(self.root, "drainer", ttl=60, clock=clock)
        clock.t -= 10_000  # wall clock jumped back
        status = bg.lease_status(self.root, clock=clock)
        self.assertTrue(status["held"])
        self.assertLessEqual(status["expires_in"], 60)
        clock.t += 61
        self.assertFalse(bg.lease_status(self.root, clock=clock)["held"])
        self.assertTrue(bg.acquire_lease(self.root, "apply", ttl=60, clock=clock)["ok"])

    def test_corrupt_lock_is_held_until_one_ttl_old(self):
        lock = self.root / "loop/.cdp.lock"
        lock.parent.mkdir(parents=True)
        lock.write_text("{not json", encoding="utf-8")
        now = lock.stat().st_mtime
        self.assertFalse(bg.acquire_lease(self.root, "apply", ttl=60, clock=Clock(now + 5))["ok"])
        self.assertTrue(bg.acquire_lease(self.root, "apply", ttl=60, clock=Clock(now + bg.DEFAULT_TTL + 1))["ok"])

    def test_bad_ttl_and_holder(self):
        self.assertFalse(bg.acquire_lease(self.root, "", ttl=60)["ok"])
        self.assertFalse(bg.acquire_lease(self.root, "x", ttl=0)["ok"])
        self.assertFalse(bg.acquire_lease(self.root, "x", ttl=bg.MAX_TTL + 1)["ok"])


class Preflight(unittest.TestCase):
    def test_unreachable_fails_closed(self):
        def down(url):
            raise urllib.error.URLError("connection refused")
        result = bg.preflight("http://127.0.0.1:9222", fetch=down)
        self.assertFalse(result["ok"])
        self.assertEqual(result["error"], "cdp_unreachable")
        self.assertEqual(result["blocker"], "other")
        self.assertIn("127.0.0.1:9222", result["note"])

    def test_reachable(self):
        seen = []

        def up(url):
            seen.append(url)
            return json.dumps({"Browser": "Chrome/130", "webSocketDebuggerUrl": "ws://127.0.0.1:9222/x"}).encode()
        result = bg.preflight("127.0.0.1:9222", fetch=up)
        self.assertTrue(result["ok"], result)
        self.assertEqual(seen, ["http://127.0.0.1:9222/json/version"])

    def test_garbage_or_remote_is_rejected(self):
        self.assertEqual(bg.preflight("http://127.0.0.1:9222", fetch=lambda u: b"<html>")["error"], "cdp_unreachable")
        remote = bg.preflight("http://evil.example:9222", fetch=lambda u: b"{}")
        self.assertFalse(remote["ok"])
        self.assertEqual(remote["error"], "cdp_url_not_local")

    def test_cli_acquire_refuses_when_chrome_is_down(self):
        with tempfile.TemporaryDirectory() as tmp:
            env = dict(os.environ, CDP_URL="http://127.0.0.1:1")
            res = subprocess.run([sys.executable, str(REPO / "tools/browser_guard.py"), "acquire", "--holder", "t",
                                  "--root", tmp], capture_output=True, text=True, env=env, timeout=30)
            self.assertEqual(res.returncode, 1, res.stderr)
            self.assertEqual(json.loads(res.stdout)["error"], "cdp_unreachable")
            self.assertFalse((Path(tmp) / "loop/.cdp.lock").exists())


class ValidateForm(TmpRoot):
    def run_validate(self, payload):
        return bg.validate_form_payload(payload, url=URL, company=COMPANY, role=ROLE, root=self.root)

    def test_happy_mints_receipt_without_values(self):
        result = self.run_validate(good_payload())
        self.assertTrue(result["ok"], result["violations"])
        path = self.root / "loop/.gate-receipts" / f"{result['receipt_id']}.json"
        data = path.read_bytes()
        self.assertEqual(hashlib.sha256(data).hexdigest(), result["receipt_id"])
        body = json.loads(data)
        self.assertEqual((body["gate"], body["ok"], body["url"], body["company"], body["role"]),
                         ("validate_form_payload", True, URL, COMPANY, ROLE))
        self.assertRegex(body["artifact_sha256"], r"^[0-9a-f]{64}$")
        self.assertNotIn("artifact_path", body)
        self.assertNotIn(b"482913", data)
        self.assertNotIn(b"+39 000 000", data)

    def assert_rejected(self, payload, needle):
        result = self.run_validate(payload)
        self.assertFalse(result["ok"])
        self.assertTrue(any(needle in v for v in result["violations"]), result["violations"])
        if result["receipt_id"]:
            self.assertFalse(receipt(self.root, result["receipt_id"])["ok"])

    def test_profile_urls_need_https(self):
        for value in ("www.linkedin.com/in/zoe-a", "http://www.linkedin.com/in/zoe-a", "linkedin.com/in/zoe-a"):
            payload = good_payload()
            payload["fields"][2]["value"] = value
            self.assert_rejected(payload, "https://")
        payload = good_payload()
        payload["fields"][3]["value"] = "github.com/zoe-a"
        self.assert_rejected(payload, "https://")
        payload = good_payload()  # URL typed into a field whose label is not "LinkedIn"
        payload["fields"].append({"name": "website", "label": "Website", "value": "http://github.com/zoe-a"})
        self.assert_rejected(payload, "https://")

    def test_required_fields(self):
        for empty in ("", "   ", None, False, []):
            payload = good_payload()
            payload["fields"][0]["value"] = empty
            self.assert_rejected(payload, "required")
        payload = good_payload()
        payload["fields"][0]["value"] = ""
        payload["fields"][0]["required"] = False
        self.assertTrue(self.run_validate(payload)["ok"])

    def test_otp_in_answer_bank(self):
        for bank in ({"verification_code": "482913"}, {"note": "your verification code is 482913"},
                     {"otp": "1234"}, {"Security-Code": "77881"}):
            payload = good_payload()
            payload["answer_bank"] = bank
            self.assert_rejected(payload, "one-time")
        payload = good_payload()
        payload["answer_bank"] = {"postal_code": "10115", "start_date": "2026-10-02"}
        self.assertTrue(self.run_validate(payload)["ok"])

    def test_captcha(self):
        for state in ("pending", "present", "solved", "", None, "bypassed"):
            payload = good_payload()
            payload["captcha"] = state
            self.assert_rejected(payload, "captcha")
        payload = good_payload()
        payload["captcha"] = "human_cleared"
        self.assertTrue(self.run_validate(payload)["ok"])

    def test_malformed_payload(self):
        self.assert_rejected({"fields": "nope", "captcha": "none"}, "fields")
        self.assert_rejected({"fields": [], "captcha": "none"}, "fields")

    def test_needs_a_row(self):
        with self.assertRaises(ValueError):
            bg.validate_form_payload(good_payload(), root=self.root)


class Stage(TmpRoot):
    def setUp(self):
        super().setUp()
        self.pdf, self.doc = gate_cv(self.root)
        env = mock.patch.dict(os.environ, {}, clear=False)
        env.start()
        self.addCleanup(env.stop)
        os.environ.pop("BROWSER_UPLOAD_DIR", None)

    def stage(self, pdf=None, **kw):
        args = dict(url=URL, company=COMPANY, role=ROLE, root=self.root)
        args.update(kw)
        return bg.stage_verified_upload(pdf or self.pdf, **args)

    def test_happy_path(self):
        result = self.stage()
        self.assertTrue(result["ok"], result["violations"])
        sha = hashlib.sha256(self.pdf.read_bytes()).hexdigest()
        dest = Path(result["path"])
        self.assertEqual(dest.parent, self.root / "browser_sandbox/uploads")
        self.assertEqual(dest.name, f"cv_Target-Co_AI-Engineer_{sha[:8]}.pdf")
        self.assertEqual(dest.read_bytes(), self.pdf.read_bytes())
        body = receipt(self.root, result["receipt_id"])
        self.assertEqual(body["gate"], "stage_verified_upload")
        self.assertEqual(body["artifact_sha256"], sha)
        self.assertEqual(body["artifact_path"], f"browser_sandbox/uploads/{dest.name}")
        self.assertEqual(self.stage()["path"], str(dest))  # idempotent re-stage
        self.assertEqual(body["kind"], "cv")

    def test_kind_comes_from_the_doc_gate_receipt(self):
        cover, _ = gate_cover(self.root)
        result = self.stage(cover)  # no kind given: the doc_gate receipt decides
        self.assertTrue(result["ok"], result["violations"])
        self.assertTrue(result["filename"].startswith("cover_"), result["filename"])
        self.assertEqual(receipt(self.root, result["receipt_id"])["kind"], "cover")
        self.assertTrue(self.stage(cover, kind="cover")["ok"])

    def test_kind_mismatch_with_receipt_refused(self):
        cover, _ = gate_cover(self.root)
        for pdf, wrong in ((cover, "cv"), (self.pdf, "cover")):
            result = self.stage(pdf, kind=wrong)
            self.assertFalse(result["ok"])
            self.assertIn("kind", " ".join(result["violations"]))
            self.assertIsNone(result["receipt_id"])

    def test_env_upload_dir(self):
        target = self.root / "staging"
        with mock.patch.dict(os.environ, {"BROWSER_UPLOAD_DIR": str(target)}):
            result = self.stage()
        self.assertTrue(result["ok"], result["violations"])
        self.assertEqual(Path(result["path"]).parent, target)

    def test_hash_mismatch(self):
        self.pdf.write_bytes(self.pdf.read_bytes() + b"\n% edited after the gate")
        result = self.stage()
        self.assertFalse(result["ok"])
        self.assertIn("doc_gate", " ".join(result["violations"]))
        self.assertIsNone(result["receipt_id"])
        self.assertFalse((self.root / "browser_sandbox/uploads").exists() and
                         any((self.root / "browser_sandbox/uploads").iterdir()))

    def test_unrelated_pdf(self):
        other = self.root / "cv/main_Other_Role.pdf"
        other.write_bytes(b"%PDF-1.7 something else")
        self.assertFalse(self.stage(other)["ok"])

    def test_stale_receipt(self):
        late = datetime.now(timezone.utc) + timedelta(hours=25)
        result = self.stage(now=late)
        self.assertFalse(result["ok"])

    def test_receipt_for_another_row(self):
        result = self.stage(url="https://example.com/jobs/2", company="Other", role="Role")
        self.assertFalse(result["ok"])

    def test_failed_doc_gate_receipt_is_not_enough(self):
        body = receipt(self.root, self.doc["receipt_id"])
        body["ok"] = False
        data = json.dumps(body, sort_keys=True).encode()
        (self.root / "loop/.gate-receipts" / f"{self.doc['receipt_id']}.json").unlink()
        (self.root / "loop/.gate-receipts" / f"{hashlib.sha256(data).hexdigest()}.json").write_bytes(data)
        self.assertFalse(self.stage()["ok"])

    def test_generic_pdf_rejected_even_with_receipt(self):
        pdf, _ = gate_cv(self.root, "main_example")
        result = self.stage(pdf)
        self.assertFalse(result["ok"])
        self.assertIn("generic", " ".join(result["violations"]))
        (self.root / "cv/_quarantine").mkdir()
        moved = self.root / "cv/_quarantine/main_TargetCo_AIEngineer.pdf"
        moved.write_bytes(self.pdf.read_bytes())
        self.assertFalse(self.stage(moved)["ok"])

    def test_not_a_pdf(self):
        tex = self.pdf.with_suffix(".tex")
        self.assertFalse(self.stage(tex)["ok"])

    def test_traversal_in_company_stays_inside(self):
        # The receipt binds by URL, so company/role here only shape the filename.
        result = self.stage(company="../../../etc/evil", role="..\\..\\x/y")
        self.assertTrue(result["ok"], result["violations"])
        dest = Path(result["path"])
        self.assertEqual(dest.parent, self.root / "browser_sandbox/uploads")
        self.assertNotIn("..", dest.name)
        self.assertNotIn("/", dest.name)

    def test_upload_dir_outside_root(self):
        with tempfile.TemporaryDirectory() as outside:
            for value in (outside, str(self.root / ".." / Path(outside).name), "../escape"):
                with mock.patch.dict(os.environ, {"BROWSER_UPLOAD_DIR": value}):
                    result = self.stage()
                self.assertFalse(result["ok"], value)
                self.assertIn("upload dir", " ".join(result["violations"]))

    def test_symlinked_upload_dir_escape(self):
        with tempfile.TemporaryDirectory() as outside:
            (self.root / "browser_sandbox").mkdir()
            os.symlink(outside, self.root / "browser_sandbox/uploads")
            result = self.stage()
            self.assertFalse(result["ok"])
            self.assertEqual(os.listdir(outside), [])

    def test_symlink_at_destination_is_not_followed(self):
        sha = hashlib.sha256(self.pdf.read_bytes()).hexdigest()
        uploads = self.root / "browser_sandbox/uploads"
        uploads.mkdir(parents=True)
        with tempfile.TemporaryDirectory() as outside:
            victim = Path(outside) / "victim.pdf"
            victim.write_bytes(b"keep me")
            os.symlink(victim, uploads / f"cv_Target-Co_AI-Engineer_{sha[:8]}.pdf")
            result = self.stage()
            self.assertTrue(result["ok"], result["violations"])
            self.assertEqual(victim.read_bytes(), b"keep me")
            self.assertFalse(Path(result["path"]).is_symlink())

    def test_symlinked_source_rejected(self):
        link = self.root / "cv/link.pdf"
        os.symlink(self.pdf, link)
        self.assertFalse(self.stage(link)["ok"])


def load_server():
    spec = importlib.util.spec_from_file_location("tracker_server_u5", REPO / "mcp/tracker-server/server.py")
    module = importlib.util.module_from_spec(spec)
    assert spec.loader is not None
    spec.loader.exec_module(module)
    return module


class FullChain(TmpRoot):
    """doc_gate -> stage_verified_upload -> validate_form_payload -> real server no_confirm."""

    def setUp(self):
        super().setUp()
        self.server = load_server()
        header = ",".join(self.server.tracker.HEADER)
        row = f"{COMPANY},{ROLE},{URL},test,needs_you,80,2026-10-02,,,role,login"
        for rel in self.server.CSV_REL:
            (self.root / rel).parent.mkdir(parents=True, exist_ok=True)
            (self.root / rel).write_text(header + "\n" + row + "\n", encoding="utf-8")
        (self.root / "docs").mkdir()
        env = mock.patch.dict(os.environ, {}, clear=False)
        env.start()
        self.addCleanup(env.stop)
        os.environ.pop("BROWSER_UPLOAD_DIR", None)

    def chain(self):
        pdf, doc = gate_cv(self.root)
        staged = bg.stage_verified_upload(pdf, url=URL, company=COMPANY, role=ROLE, root=self.root)
        self.assertTrue(staged["ok"], staged["violations"])
        form = bg.validate_form_payload(good_payload(), url=URL, company=COMPANY, role=ROLE, root=self.root)
        self.assertTrue(form["ok"], form["violations"])
        return [doc["receipt_id"], form["receipt_id"], staged["receipt_id"]], staged

    def test_server_accepts_all_three(self):
        ids, _ = self.chain()
        out = self.server.update_row(match_url=URL, patch={"blocker": "no_confirm", "notes": "ATS id A-1"},
                                     actor="needs-you-drainer", root=self.root, gate_receipts=ids)
        self.assertEqual(out.get("updated", True), True)
        ledger = json.loads((self.root / "loop/.tracker-receipts.json").read_text())
        self.assertEqual(list(ledger["acceptances"].values())[0]["receipts"], ids)

    def test_server_rejects_tampered_staged_copy(self):
        ids, staged = self.chain()
        Path(staged["path"]).write_bytes(b"%PDF-1.7 default resume")
        with self.assertRaises(self.server.TrackerError):
            self.server.update_row(match_url=URL, patch={"blocker": "no_confirm"}, actor="needs-you-drainer",
                                   root=self.root, gate_receipts=ids)

    def test_server_rejects_without_validate_receipt(self):
        ids, _ = self.chain()
        with self.assertRaises(self.server.TrackerError):
            self.server.update_row(match_url=URL, patch={"blocker": "no_confirm"}, actor="needs-you-drainer",
                                   root=self.root, gate_receipts=[ids[0], ids[2]])

    def cover_chain(self):
        ids, _ = self.chain()
        cover, doc = gate_cover(self.root)
        staged = bg.stage_verified_upload(cover, url=URL, company=COMPANY, role=ROLE, root=self.root, kind="cover")
        self.assertTrue(staged["ok"], staged["violations"])
        return ids, doc["receipt_id"], staged["receipt_id"]

    def test_server_accepts_required_cover_letter(self):
        ids, cover_gate, cover_stage = self.cover_chain()
        out = self.server.update_row(match_url=URL, patch={"blocker": "no_confirm"}, actor="needs-you-drainer",
                                     root=self.root, gate_receipts=ids + [cover_gate, cover_stage],
                                     cover_letter_required=True)
        self.assertTrue(out["updated"])

    def test_server_refuses_required_cover_without_its_stage_receipt(self):
        ids, cover_gate, _ = self.cover_chain()
        with self.assertRaisesRegex(self.server.TrackerError, "stage_verified_upload of the gated cover"):
            self.server.update_row(match_url=URL, patch={"blocker": "no_confirm"}, actor="needs-you-drainer",
                                   root=self.root, gate_receipts=ids + [cover_gate], cover_letter_required=True)


class CliStage(TmpRoot):
    def test_cli_stage_and_validate(self):
        self.pdf, _ = gate_cv(self.root)
        env = dict(os.environ)
        env.pop("BROWSER_UPLOAD_DIR", None)
        base = [sys.executable, str(REPO / "tools/browser_guard.py")]
        row = ["--url", URL, "--company", COMPANY, "--role", ROLE, "--root", str(self.root)]
        res = subprocess.run(base + ["stage", str(self.pdf)] + row, capture_output=True, text=True, env=env)
        self.assertEqual(res.returncode, 0, res.stdout + res.stderr)
        self.assertTrue(json.loads(res.stdout)["ok"])
        payload = self.root / "payload.json"
        payload.write_text(json.dumps(good_payload()), encoding="utf-8")
        res = subprocess.run(base + ["validate", str(payload)] + row, capture_output=True, text=True, env=env)
        self.assertEqual(res.returncode, 0, res.stdout + res.stderr)
        bad = good_payload()
        bad["captcha"] = "pending"
        payload.write_text(json.dumps(bad), encoding="utf-8")
        res = subprocess.run(base + ["validate", str(payload)] + row, capture_output=True, text=True, env=env)
        self.assertEqual(res.returncode, 1)


if __name__ == "__main__":
    unittest.main()
