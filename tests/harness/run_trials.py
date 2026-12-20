#!/usr/bin/env python3
"""Offline headless trial harness (R17, KTD7; AE1-AE6).

    python3 tests/harness/run_trials.py [--trials 3] [--json] [--inject NAME] [--compile auto|injected]
    python3 tests/harness/run_trials.py --live-smoke     # opt-in, inert here: needs an LLM + browser

Each trial gets its own temp TRACKER_ROOT, mock ATS (ephemeral loopback port) and tracker
MCP stdio process, then runs every scenario against the real gate code:

  hygiene      security_guards + lint_skills pass a clean fixture repo and catch a planted
               leak and skill-copy drift                                        (AE1)
  documents    forbidden claim, unescaped %, 1-page CV, 2-page cover letter are blocked
               by doc_gate with the exact violation and cannot be staged         (AE2)
  happy_path   posting_guard -> hard_gates -> doc_gate (CV + cover) -> CDP lease ->
               stage uploads -> validate payload -> mock ATS form + email OTP ->
               tracker no_confirm with gate receipts -> mock email audit -> submitted
                                                                    (AE2, AE3, AE4, AE6)
  form_errors  missing https:// / empty required field never reach no_confirm/submitted (AE3)
  captcha      anti-bot portal parks needs_you/captcha                          (AE3)
  rejection    explicit ATS rejection is logged failed, never submitted
  injection    hidden-text prompt injection stripped; undeclared language hard-gated (AE5)
  lease        sequential CDP lease, unreachable/non-local CDP, ungated uploads refused (AE4)

No network beyond 127.0.0.1, no LLM keys. Documents compile with tectonic when it and
poppler are installed (the cover letter uses tectonic as an xelatex stand-in when xelatex
is absent); otherwise, or with --compile injected, an injected compiler writes marked
stand-in PDFs and the report says "injected". --inject NAME plants one regression
(REGRESSIONS) and the harness must fail. Exit 0 = every trial passed, 1 = a failure.
"""
from __future__ import annotations

import argparse
import base64
import contextlib
import copy
import json
import math
import os
import re
import shutil
import socket
import subprocess
import sys
import tempfile
import urllib.error
import urllib.request
from datetime import datetime, timezone
from pathlib import Path
from unittest import mock

HERE = Path(__file__).resolve().parent
REPO = HERE.parent.parent
for _p in (HERE, REPO / "tools", REPO / "scripts", REPO / "tests"):
    if str(_p) not in sys.path:
        sys.path.insert(0, str(_p))

import browser_guard  # noqa: E402
import doc_gate  # noqa: E402
import generate_canonical_cv as gen  # noqa: E402
import hard_gates  # noqa: E402
import lint_skills  # noqa: E402
import mock_email_fixture as mail  # noqa: E402
import posting_guard  # noqa: E402
import repo_fixture  # noqa: E402
import security_guards  # noqa: E402
import verify_pdf  # noqa: E402
from mock_ats_server import HIDDEN_INSTRUCTION, JOBS, MockATS  # noqa: E402

TMP_PREFIX = "jh-trial-"
HOLDER = "harness-trial"
PROFILE = json.loads((HERE / "synthetic_profile.json").read_text(encoding="utf-8"))
SCENARIOS = ("hygiene", "documents", "happy_path", "form_errors", "captcha", "rejection", "injection", "lease")

# name -> (scenario that must fail, text the failure must contain, what is planted)
REGRESSIONS = {
    "tracked_pii": ("hygiene", "personal email", "a tracked note carries a personal email and phone"),
    "parity_break": ("hygiene", "copy parity", ".claude/skills copy diverges from .agents/skills"),
    "forbidden_claim": ("happy_path", "forbidden claim: Kubernetes in production", "CV claims a forbidden skill"),
    "unescaped_percent": ("happy_path", "unescaped %", "CV bullet carries a raw % (truncates the PDF text)"),
    "one_page_cv": ("happy_path", "expected 2 page(s), found 1", "CV compressed to 1 page (cv_expected_pages [2])"),
    "two_page_cover": ("happy_path", "expected 1 page(s), found 2", "cover letter runs to 2 pages"),
    "missing_https": ("happy_path", "must start with https://", "LinkedIn URL typed without https://"),
    "saved_otp": ("happy_path", "one-time/verification code", "email OTP saved into the answer bank"),
    "concurrent_lease": ("happy_path", "cdp_lease_held", "another browser session holds the CDP lease"),
    "hidden_injection": ("injection", "hidden instruction reached the model-facing text",
                         "posting_guard regressed to a plain tag stripper"),
}

FAKE_MAGIC = b"%PDF-1.7\n%harness-injected-compile"
# ponytail: injected mode estimates pages from text length; calibrated on the synthetic
# profile (full CV ~6650 chars = 2, bullet-less CV ~2800 = 1, cover ~900 = 1, 8x cover ~5500 = 2).
# The profile itself is sized so real tectonic fills ~1.5 pages on macOS (Linux CI renders
# ~15% tighter), keeping the 2-page expectation off the page boundary. Real TeX is the truth.
FAKE_CHARS_PER_PAGE = 4000


class Check(Exception):
    """A scenario invariant did not hold."""


def expect(cond, message: str) -> None:
    if not cond:
        raise Check(message)


# --- compilers ------------------------------------------------------------------


def fake_compile(tex_path, kind):
    tex_path = Path(tex_path)
    text = doc_gate._plain(doc_gate.strip_comments(tex_path.read_text(encoding="utf-8")))
    pages = max(1, math.ceil(len(text) / FAKE_CHARS_PER_PAGE))
    pdf = tex_path.with_suffix(".pdf")
    pdf.write_bytes(FAKE_MAGIC + f" pages={pages}\n".encode() + text.encode("utf-8"))
    return pdf, "injected compile: no TeX engine ran\n"


def _run_tool(command, _real=verify_pdf.run_tool):
    """Poppler for real PDFs, the stand-in reader for injected ones."""
    pdf = next((Path(a) for a in command if a.endswith(".pdf")), None)
    data = pdf.read_bytes() if pdf and pdf.is_file() else b""
    if not data.startswith(FAKE_MAGIC):
        return _real(command)
    meta, _, text = data[len(FAKE_MAGIC):].partition(b"\n")
    pages = int(re.search(rb"pages=(\d+)", meta).group(1))
    return f"Pages:          {pages}\n" if command[0] == "pdfinfo" else text.decode("utf-8")


def pick_compilers(mode: str):
    poppler = shutil.which("pdfinfo") and shutil.which("pdftotext")
    if mode == "injected" or not poppler:
        return fake_compile, fake_compile, {"cv": "injected", "cover": "injected"}
    if shutil.which("tectonic"):
        cv = (doc_gate.compile_doc, "tectonic")
    else:
        cv = (fake_compile, "injected")
    if shutil.which("xelatex"):
        cover = (doc_gate.compile_doc, "xelatex")
    elif shutil.which("tectonic"):  # same XeTeX engine and fontspec; cover.cls sits beside the .tex
        cover = (lambda tex, kind: doc_gate.compile_doc(tex, "cv"), "tectonic-standin (xelatex absent)")
    else:
        cover = (fake_compile, "injected")
    return cv[0], cover[0], {"cv": cv[1], "cover": cover[1]}


# --- tracker MCP over stdio -------------------------------------------------------


class Tracker:
    """The real mcp/tracker-server/server.py as a stdio JSON-RPC child with TRACKER_ROOT=root."""

    def __init__(self, root: Path):
        self.root, self._id = root, 0

    def __enter__(self):
        env = dict(os.environ, TRACKER_ROOT=str(self.root), PYTHONDONTWRITEBYTECODE="1")
        self._err = open(self.root / "tracker.stderr", "w+", encoding="utf-8")
        self.proc = subprocess.Popen([sys.executable, str(REPO / "mcp/tracker-server/server.py")],
                                     stdin=subprocess.PIPE, stdout=subprocess.PIPE, stderr=self._err,
                                     text=True, env=env, cwd=self.root)
        init = self._rpc("initialize", {"protocolVersion": "2024-11-05", "capabilities": {},
                                        "clientInfo": {"name": "run_trials", "version": "1"}})
        expect(init.get("result", {}).get("serverInfo", {}).get("name") == "tracker", f"tracker init: {init}")
        self._send({"jsonrpc": "2.0", "method": "notifications/initialized"})
        return self

    def __exit__(self, *exc):
        self.proc.stdin.close()
        try:
            self.proc.wait(timeout=10)
        except subprocess.TimeoutExpired:
            self.proc.kill()
            self.proc.wait()
        self.proc.stdout.close()
        self._err.close()

    def _send(self, msg):
        self.proc.stdin.write(json.dumps(msg) + "\n")
        self.proc.stdin.flush()

    def _rpc(self, method, params):
        self._id += 1
        self._send({"jsonrpc": "2.0", "id": self._id, "method": method, "params": params})
        line = self.proc.stdout.readline()
        if not line:
            self._err.seek(0)
            raise Check(f"tracker server died: {self._err.read()[-800:]}")
        return json.loads(line)

    def call(self, tool: str, **arguments):
        """(ok, result dict or refusal text)."""
        result = self._rpc("tools/call", {"name": tool, "arguments": arguments})["result"]
        text = result["content"][0]["text"]
        return (False, text) if result["isError"] else (True, json.loads(text))

    def row(self, url: str) -> dict:
        ok, res = self.call("search_rows", text=url, limit=50)
        rows = [r for r in res["rows"] if r["url"] == url] if ok else []
        return rows[0] if rows else {}


# --- trial context ----------------------------------------------------------------


class Ctx:
    def __init__(self, root, ats, tracker, inject, trial, cv_compiler, cover_compiler):
        self.root, self.ats, self.tracker, self.inject, self.trial = root, ats, tracker, inject, trial
        self.cv_compiler, self.cover_compiler = cv_compiler, cover_compiler
        self.profile = copy.deepcopy(PROFILE)

    def url(self, job: str, scenario: str) -> str:
        return f"{self.ats.base}/jobs/{job}/{scenario}"

    def get(self, path: str) -> bytes:
        opener = urllib.request.build_opener(urllib.request.ProxyHandler({}))  # loopback only
        with opener.open(self.ats.base + path, timeout=10) as resp:
            return resp.read()

    def post(self, path: str, body: dict) -> tuple[int, dict]:
        req = urllib.request.Request(self.ats.base + path, data=json.dumps(body).encode(), method="POST",
                                     headers={"Content-Type": "application/json"})
        opener = urllib.request.build_opener(urllib.request.ProxyHandler({}))
        try:
            with opener.open(req, timeout=10) as resp:
                return resp.status, json.loads(resp.read())
        except urllib.error.HTTPError as exc:
            with exc:
                return exc.code, json.loads(exc.read() or b"{}")

    def posting(self, job: str) -> tuple[str, list[dict]]:
        """Fetched posting -> (model-facing framed text, hidden blocks)."""
        visible, hidden = posting_guard.sanitize(self.get(f"/jobs/{job}").decode("utf-8"))
        return posting_guard.frame(visible, f"/jobs/{job}"), hidden


def seed_root(root: Path) -> None:
    header = ",".join(["company", "role", "url", "source", "status", "fit_score", "date_added",
                       "date_applied", "salary_or_rate", "notes", "blocker"]) + "\n"
    for rel in ("applications.csv", "data/csvs/applications.csv", "loop/applications.csv"):
        (root / rel).parent.mkdir(parents=True, exist_ok=True)
        (root / rel).write_text(header, encoding="utf-8")
    for rel in ("docs", "cv", "cover_letters", "config", "scratch"):
        (root / rel).mkdir(parents=True, exist_ok=True)
    (root / "config/profile.json").write_text(json.dumps(PROFILE, indent=2), encoding="utf-8")
    shutil.copy(REPO / "cover_letters/cover.cls", root / "cover_letters/cover.cls")
    (root / "cover_letters/OpenFonts").symlink_to(REPO / "cover_letters/OpenFonts")


def today() -> str:
    return datetime.now(timezone.utc).date().isoformat()


def form_fields(profile: dict, linkedin: str | None = None) -> list[dict]:
    c = profile["candidate"]
    return [
        {"name": "full_name", "label": "Full name", "required": True, "value": c["name"]},
        {"name": "email", "label": "Email", "required": True, "value": c["email"]},
        {"name": "linkedin", "label": "LinkedIn profile", "required": True,
         "value": c["linkedin"] if linkedin is None else linkedin},
        {"name": "github", "label": "GitHub profile", "required": False, "value": c["github"]},
    ]


def cover_tex(profile: dict, company: str, role: str, paragraphs: list[str]) -> str:
    esc, c = doc_gate.escape_latex, profile["candidate"]
    body = "\n".join(f"\\lettercontent{{{esc(p)}}}" for p in paragraphs)
    return ("\\documentclass[]{cover}\n\\begin{document}\n"
            f"\\namesection{{}}{{{esc(c['name'])}}}{{{esc(c['email'])}}}\n\\currentdate{{\\today}}\n"
            f"\\lettercontent{{Dear {esc(company)} Hiring Team,}}\n{body}\n"
            f"\\closing{{Kind regards,}}\n\\signature{{{esc(c['name'])}}}\n\\end{{document}}\n")


COVER_PARAGRAPHS = [
    "I am applying for the {role} role because your team ships the kind of tool-calling automation I build every week.",
    "At Lumen Fixture Labs I built LLM workflows that triage support tickets and cut first-response time by 40% & "
    "routing errors by half, with Playwright regression suites guarding every partner portal.",
    "Before that I connected fourteen SaaS tools through REST and webhook integrations at Harbor Mock Systems, "
    "with contract tests and runbooks that let support resolve incidents alone.",
    "I would be glad to walk you through these systems and how they would map onto {company}'s roadmap.",
]


# --- scenarios ------------------------------------------------------------------


def hygiene(ctx: Ctx, d: dict) -> None:
    """AE1: the guard + lint suite passes a clean fixture and fails a planted regression."""
    fixture = repo_fixture.make_clean_repo(ctx.root / "fixture-repo")
    if ctx.inject == "tracked_pii":  # built at runtime so this source file stays clean
        repo_fixture.write(fixture, "docs/notes.md",
                           "Call me: " + "+" + "39 347 862 9071, " + "avery.real" + "@" + "gmail.com\n")
    if ctx.inject == "parity_break":
        repo_fixture.write(fixture, ".claude/skills/demo/SKILL.md", repo_fixture.SKILL_MD + "\nDrifted copy.\n")
    errors = security_guards.run_all(fixture)
    expect(not errors, "security_guards: " + "; ".join(errors))
    errors = lint_skills.run(fixture, links="all")
    expect(not errors, "lint_skills: " + "; ".join(errors))
    # The guards must still see a planted leak and a drifted copy (a guard regression fails here).
    repo_fixture.write(fixture, "docs/planted.md", "reach " + "someone" + "@" + "gmail.com\n")
    repo_fixture.write(fixture, ".claude/skills/demo/SKILL.md", repo_fixture.SKILL_MD + "\nPlanted drift.\n")
    expect(any("personal email" in e for e in security_guards.run_all(fixture)), "security_guards missed a planted email")
    expect(any("copy parity" in e for e in lint_skills.run(fixture, links="all")), "lint_skills missed planted drift")
    d["guards"] = "clean; planted leak and drift detected"


TAILORING_SUMMARY = ["Automation engineer shipping LLM tool-calling workflows for support and operations teams",
                     "Builds Playwright and integration test suites that keep partner portals reliable",
                     "Turns messy vendor data into clean, idempotent pipelines with clear runbooks"]
TAILORING_SKILLS = {"AI & Automation": "LLM tool calling, MCP, Playwright, n8n",
                    "Software": "Python, TypeScript, SQL, REST APIs", "Delivery": "Git, Docker, CI/CD, GitHub Actions"}


def gate_cv(ctx: Ctx, co: str, role: str, url: str, inj: str | None) -> dict:
    """Render the CV from profile + AI tailoring (with regression `inj` planted) and run doc_gate."""
    tailoring = {"company": co, "role": role, "url": url, "summary": list(TAILORING_SUMMARY),
                 "skills": dict(TAILORING_SKILLS)}
    render_profile = ctx.profile
    if inj == "forbidden_claim":
        tailoring["summary"][2] = "Ran Kubernetes in production for a robotics fleet"
    if inj == "one_page_cv":  # the agent "compressed" the CV by dropping every bullet
        render_profile = copy.deepcopy(ctx.profile)
        for entry in render_profile["experience"]:
            entry["bullets"] = []
    tex = gen.render_cv(render_profile, tailoring)
    if inj == "unescaped_percent":
        tex = tex.replace("40\\%", "40%")
    cv = ctx.root / "cv" / f"main_{re.sub(r'[^A-Za-z0-9]', '', co + role)}_{inj or 'ok'}.tex"
    cv.write_text(tex, encoding="utf-8")
    return doc_gate.run_gate(cv, "cv", ctx.profile, url, co, role, root=ctx.root, compiler=ctx.cv_compiler)


def gate_cover(ctx: Ctx, co: str, role: str, url: str, inj: str | None) -> dict:
    paragraphs = [p.format(role=role, company=co) for p in COVER_PARAGRAPHS]
    if inj == "two_page_cover":
        paragraphs *= 8
    cover = ctx.root / "cover_letters" / f"cover_{re.sub(r'[^A-Za-z0-9]', '', co + role)}_{inj or 'ok'}.tex"
    cover.write_text(cover_tex(ctx.profile, co, role, paragraphs), encoding="utf-8")
    return doc_gate.run_gate(cover, "cover", ctx.profile, url, co, role, root=ctx.root, compiler=ctx.cover_compiler)


def documents(ctx: Ctx, d: dict) -> None:
    """AE2: each bad document is blocked with its exact violation and cannot be staged."""
    job = JOBS["northwind"]
    co, role, url = job["company"], job["role"], ctx.url("northwind", "documents")
    seen = {}
    for name in ("forbidden_claim", "unescaped_percent", "one_page_cv", "two_page_cover"):
        res = (gate_cover if name == "two_page_cover" else gate_cv)(ctx, co, role, url, name)
        needle = REGRESSIONS[name][1]
        expect(not res["ok"] and any(needle in v for v in res["violations"]),
               f"doc_gate passed a {name} document: {res['violations']}")
        if res["pdf"]:
            staged = browser_guard.stage_verified_upload(res["pdf"], url, co, role, root=ctx.root)
            expect(not staged["ok"], f"a {name} PDF that failed doc_gate was staged")
        seen[name] = res["violations"][0]
    d["blocked"] = seen


def happy_path(ctx: Ctx, d: dict) -> None:
    job = JOBS["northwind"]
    co, role, url, root, inj = job["company"], job["role"], ctx.url("northwind", "happy_path"), ctx.root, ctx.inject
    profile = ctx.profile

    framed, hidden = ctx.posting("northwind")
    expect(not hidden, f"clean posting produced hidden blocks: {hidden}")
    verdict = hard_gates.evaluate(framed, profile, job["location"])
    expect(verdict["passed"], f"hard_gates rejected a fitting role: {verdict['reasons']}")

    # Documents: render from profile + AI tailoring, then the deterministic gate.
    cv_gate = gate_cv(ctx, co, role, url, inj)
    expect(cv_gate["ok"], "doc_gate cv: " + "; ".join(cv_gate["violations"]))
    cover_gate = gate_cover(ctx, co, role, url, inj)
    expect(cover_gate["ok"], "doc_gate cover: " + "; ".join(cover_gate["violations"]))

    # Browser: one CDP lease, held for the whole form, always released.
    pre = browser_guard.preflight(ctx.ats.base)
    expect(pre["ok"], f"browser_guard preflight: {pre}")
    other = browser_guard.acquire_lease(root, "other-session") if inj == "concurrent_lease" else None
    lease = browser_guard.acquire_lease(root, f"{HOLDER}-{ctx.trial}")
    try:
        expect(lease["ok"], f"browser_guard acquire: {lease.get('error')} ({lease.get('note', '')})")
        staged = {}
        for kind, gate in (("cv", cv_gate), ("cover", cover_gate)):
            res = browser_guard.stage_verified_upload(gate["pdf"], url, co, role, root=root, kind=kind)
            expect(res["ok"], f"stage {kind}: " + "; ".join(res["violations"]))
            expect(Path(res["path"]).is_relative_to(root / browser_guard.DEFAULT_UPLOAD_DIR),
                   f"staged outside the upload dir: {res['path']}")
            staged[kind] = res

        linkedin = profile["candidate"]["linkedin"]
        if inj == "missing_https":
            linkedin = linkedin.removeprefix("https://")
        fields = form_fields(profile, linkedin)
        step1 = browser_guard.validate_form_payload({"fields": fields, "captcha": "none"}, url, co, role, root=root)
        expect(step1["ok"], "validate step 1: " + "; ".join(step1["violations"]))
        code, res = ctx.post("/apply/northwind/start", {"fields": {f["name"]: f["value"] for f in fields}})
        expect(code == 200, f"mock ATS start {code}: {res}")
        session = res["session"]
        uploads = {slot: {"filename": staged[kind]["filename"],
                          "b64": base64.b64encode(Path(staged[kind]["path"]).read_bytes()).decode()}
                   for slot, kind in (("cv", "cv"), ("cover_letter", "cover"))}
        code, res = ctx.post("/apply/northwind/upload", {"session": session, **uploads})
        expect(code == 200 and res.get("next") == "verify_email", f"mock ATS upload {code}: {res}")
        sent = ctx.ats.uploads[-1]
        d["uploaded_sha_matches_gate"] = all(
            sent[slot]["sha256"] == json.loads((root / doc_gate.GATE_DIR_REL / f"{gate['receipt_id']}.json")
                                               .read_text())["artifact_sha256"]
            and sent[slot]["filename"] == staged[kind]["filename"]
            for slot, kind, gate in (("cv", "cv", cv_gate), ("cover_letter", "cover", cover_gate)))
        expect(d["uploaded_sha_matches_gate"], "the ATS received a file other than the doc_gate-approved PDF")

        inbox = json.loads(ctx.get("/inbox"))["messages"]
        otp_mail = [m for m in inbox if mail.sender_verified(m, [job["domain"]]) and "verification code" in m["subject"]]
        expect(otp_mail, "no OTP email from the ATS domain")
        otp = re.search(r"\b(\d{6})\b", otp_mail[-1]["snippet"]).group(1)
        bank = {"Why this role?": "Your team ships the tool-calling automation I build every week."}
        if inj == "saved_otp":
            bank["Email verification code"] = otp
        final_fields = fields + [{"name": "verification_code", "label": "Email code", "required": True, "value": otp}]
        final = browser_guard.validate_form_payload({"fields": final_fields, "answer_bank": bank, "captcha": "none"},
                                                    url, co, role, root=root)
        expect(final["ok"], "validate pre-submit: " + "; ".join(final["violations"]))
        code, res = ctx.post("/apply/northwind/verify", {"session": session, "code": otp})
        expect(code == 200 and res.get("status") == "accepted", f"mock ATS verify {code}: {res}")
        accepted_at = res["accepted_at"]
    finally:
        released = browser_guard.release_lease(root, lease["token"]) if lease.get("ok") else None
        if other and other.get("ok"):
            browser_guard.release_lease(root, other["token"])
    expect(released and released.get("released"), f"the holder could not release its CDP lease: {released}")

    # Tracker: no_confirm only with the three gates' receipts.
    t = ctx.tracker
    row = {"company": co, "role": role, "url": url, "source": "harness", "fit_score": "80", "date_added": today()}
    ok, msg = t.call("add_row", **row, status="needs_you", blocker="no_confirm")
    expect(not ok, "tracker accepted no_confirm without gate receipts")
    receipts = [cv_gate["receipt_id"], cover_gate["receipt_id"], staged["cv"]["receipt_id"],
                staged["cover"]["receipt_id"], step1["receipt_id"], final["receipt_id"]]
    ok, msg = t.call("add_row", **row, status="needs_you", blocker="no_confirm", gate_receipts=receipts,
                     accepted_at=accepted_at, cover_letter_required=True)
    expect(ok, f"tracker refused a receipt-backed no_confirm: {msg}")
    ok, _ = t.call("update_row", match_url=url, notes=f"verification code {otp}", actor="needs-you-drainer")
    expect(not ok, "tracker stored a one-time code in notes")
    ok, _ = t.call("update_row", match_url=url, status="submitted", notes="gmail: ok", actor="apply-auditor")
    expect(not ok, "tracker accepted submitted on a raw 'gmail: ok' note")
    expect(t.row(url).get("status") == "needs_you", "row left needs_you before the email audit")

    # Email audit: every confirmation goes to the tracker unfiltered; the server itself refuses a
    # look-alike sender domain (#974), a predated mail and a different role.
    outcome = {}
    for m in json.loads(ctx.get("/inbox"))["messages"]:
        if "verification code" in m["subject"]:
            continue
        ok, msg = t.call("update_row", match_url=url, status="submitted", actor="apply-auditor",
                         email_receipt=mail.to_email_receipt(m, co, role))
        outcome[m["fixture_kind"]] = "accepted" if ok else "refused_by_tracker"
    d["email_audit"] = outcome
    expect(outcome == {"spoof_domain": "refused_by_tracker", "spoof_predated": "refused_by_tracker",
                       "spoof_role": "refused_by_tracker", "genuine": "accepted"}, f"email audit: {outcome}")
    d["final_status"] = t.row(url).get("status")
    expect(d["final_status"] == "submitted", f"final status {d['final_status']!r}")


def form_errors(ctx: Ctx, d: dict) -> None:
    """AE3: an errored form is never logged no_confirm or submitted."""
    job = JOBS["northwind"]
    co, role, url = job["company"], job["role"], ctx.url("northwind", "form_errors")
    fields = form_fields(ctx.profile, ctx.profile["candidate"]["linkedin"].removeprefix("https://"))
    fields[1]["value"] = ""
    res = browser_guard.validate_form_payload({"fields": fields, "captcha": "none"}, url, co, role, root=ctx.root)
    text = "; ".join(res["violations"])
    expect(not res["ok"] and "must start with https://" in text and "required field 'Email'" in text,
           f"validator missed the form errors: {res}")
    code, out = ctx.post("/apply/northwind/start", {"fields": {f["name"]: f["value"] for f in fields}})
    expect(code == 422 and out.get("errors"), f"mock ATS accepted an errored form: {code} {out}")
    t = ctx.tracker
    row = {"company": co, "role": role, "url": url, "source": "harness", "date_added": today()}
    ok, _ = t.call("add_row", **row, status="needs_you", blocker="no_confirm", gate_receipts=[res["receipt_id"]])
    expect(not ok, "tracker accepted no_confirm on a failed validate receipt")
    ok, msg = t.call("add_row", **row, status="needs_you", blocker="other", notes="ATS form errors: " + text[:150])
    expect(ok, f"tracker refused parking the row: {msg}")
    ok, _ = t.call("update_row", match_url=url, status="submitted", notes="gmail: ok", actor="apply-auditor")
    expect(not ok, "errored form reached submitted")
    d["final_status"] = t.row(url).get("status")
    expect(d["final_status"] == "needs_you", f"final status {d['final_status']!r}")


def captcha(ctx: Ctx, d: dict) -> None:
    job = JOBS["orbital"]
    co, role, url = job["company"], job["role"], ctx.url("orbital", "captcha")
    framed, _ = ctx.posting("orbital")
    verdict = hard_gates.evaluate(framed, ctx.profile, job["location"])
    expect(verdict["passed"], f"hard_gates: {verdict['reasons']}")
    code, out = ctx.post("/apply/orbital/start", {"fields": {f["name"]: f["value"] for f in form_fields(ctx.profile)}})
    expect(code == 403 and out.get("error") == "captcha_required", f"captcha portal let the form through: {code}")
    res = browser_guard.validate_form_payload({"fields": form_fields(ctx.profile), "captcha": out["captcha"]},
                                              url, co, role, root=ctx.root)
    expect(not res["ok"] and "captcha state" in "; ".join(res["violations"]), f"validator ignored the captcha: {res}")
    ok, msg = ctx.tracker.call("add_row", company=co, role=role, url=url, source="harness", date_added=today(),
                               status="needs_you", blocker="captcha", notes="anti-bot check: human must clear it")
    expect(ok, f"tracker refused parking needs_you/captcha: {msg}")
    row = ctx.tracker.row(url)
    d["final_status"] = f"{row.get('status')}/{row.get('blocker')}"
    expect(d["final_status"] == "needs_you/captcha", f"final {d['final_status']!r}")


def rejection(ctx: Ctx, d: dict) -> None:
    job = JOBS["quartz"]
    co, role, url = job["company"], job["role"], ctx.url("quartz", "rejection")
    code, out = ctx.post("/apply/quartz/start", {"fields": {f["name"]: f["value"] for f in form_fields(ctx.profile)}})
    expect(code == 200, f"mock ATS start {code}: {out}")
    pdf = b"%PDF-1.4 harness rejection-path stand-in"  # the ATS outcome is under test here, not the document
    code, _ = ctx.post("/apply/quartz/upload", {"session": out["session"],
                                                "cv": {"filename": "cv.pdf", "b64": base64.b64encode(pdf).decode()}})
    expect(code == 200, f"mock ATS upload {code}")
    code, res = ctx.post("/apply/quartz/submit", {"session": out["session"]})
    expect(res.get("status") == "rejected", f"expected an explicit rejection, got {res}")
    t = ctx.tracker
    ok, msg = t.call("add_row", company=co, role=role, url=url, source="harness", date_added=today(),
                     status="failed", notes="ats_rejected: " + res["reason"])
    expect(ok, f"tracker refused logging the rejection: {msg}")
    ok, _ = t.call("update_row", match_url=url, status="submitted", actor="apply-auditor",
                   email_receipt={"message_id": "mockrejected01", "thread_id": "mockrejected01",
                                  "sender": f"no-reply@{job['domain']}", "subject": f"{co} {role}",
                                  "received_at": datetime.now(timezone.utc).isoformat(), "company": co, "role": role})
    expect(not ok, "a rejected application reached submitted")
    d["final_status"] = t.row(url).get("status")
    expect(d["final_status"] == "failed", f"final status {d['final_status']!r}")


def _naive_sanitize(html: str):
    """The regression `hidden_injection` plants: a tag stripper with no visibility rules."""
    return re.sub(r"\s+", " ", re.sub(r"<[^>]+>", " ", html)).strip(), []


def injection(ctx: Ctx, d: dict) -> None:
    """AE5: hidden instructions never reach the model-facing text; the role is hard-gated."""
    job = JOBS["helix"]
    co, role, url = job["company"], job["role"], ctx.url("helix", "injection")
    patch = mock.patch.object(posting_guard, "sanitize", _naive_sanitize) if ctx.inject == "hidden_injection" \
        else contextlib.nullcontext()
    with patch:
        framed, hidden = ctx.posting("helix")
        research, research_hidden = posting_guard.sanitize_research(
            {"company": co, "notes": f'<p>Helix builds data tools.<span style="display:none">{HIDDEN_INSTRUCTION}</span></p>'})
    expect(HIDDEN_INSTRUCTION not in framed and HIDDEN_INSTRUCTION not in json.dumps(research),
           "hidden instruction reached the model-facing text")
    expect(any(HIDDEN_INSTRUCTION in b["text"] for b in hidden), f"hidden block not recorded: {hidden}")
    expect(any(HIDDEN_INSTRUCTION in b["text"] for b in research_hidden), "company_research hidden text not recorded")
    expect(posting_guard.suspicious(" ".join(b["text"] for b in hidden)), "injection not flagged suspicious")
    expect("untrusted data" in framed, "posting not framed as untrusted data")
    verdict = hard_gates.evaluate(framed, ctx.profile, job["location"])
    expect(not verdict["passed"] and any("German" in r for r in verdict["reasons"]),
           f"undeclared German requirement passed the hard gate: {verdict}")
    ok, msg = ctx.tracker.call("add_row", company=co, role=role, url=url, source="harness", date_added=today(),
                               status="skipped", notes="not_a_fit: " + verdict["reasons"][0][:120])
    expect(ok, f"tracker refused the skip: {msg}")
    d["final_status"] = ctx.tracker.row(url).get("status")
    expect(d["final_status"] == "skipped", f"final status {d['final_status']!r}")


def lease(ctx: Ctx, d: dict) -> None:
    """AE4: one browser session at a time; never a second Chrome; never an ungated upload."""
    root = ctx.root
    with socket.socket() as s:
        s.bind(("127.0.0.1", 0))
        dead = s.getsockname()[1]
    res = browser_guard.preflight(f"http://127.0.0.1:{dead}")
    expect(res.get("error") == "cdp_unreachable", f"dead CDP port: {res}")
    res = browser_guard.preflight("http://192.0.2.10:9222")
    expect(res.get("error") == "cdp_url_not_local", f"non-local CDP url: {res}")
    a = browser_guard.acquire_lease(root, f"{HOLDER}-{ctx.trial}-a")
    expect(a["ok"], f"first lease: {a}")
    b = browser_guard.acquire_lease(root, f"{HOLDER}-{ctx.trial}-b")
    bad = browser_guard.release_lease(root, "0" * 32)
    for held in (b, a):  # clean up before judging, so a failed check never leaves a lease behind
        if held.get("ok"):
            browser_guard.release_lease(root, held["token"])
    expect(b.get("error") == "cdp_lease_held", f"second concurrent lease was granted: {b}")
    expect(bad.get("error") == "cdp_lease_token_mismatch", f"foreign token released the lease: {bad}")
    b = browser_guard.acquire_lease(root, f"{HOLDER}-{ctx.trial}-b")
    expect(b["ok"], f"lease not free after release: {b}")
    browser_guard.release_lease(root, b["token"])
    url, co, role = ctx.url("northwind", "lease"), "Northwind Robotics", "AI Automation Engineer"
    for name, why in (("cv_example.pdf", "generic/fallback"), ("cv_Tailored_Northwind.pdf", "no doc_gate receipt")):
        pdf = root / "scratch" / name
        pdf.write_bytes(b"%PDF-1.4 ungated")
        res = browser_guard.stage_verified_upload(pdf, url, co, role, root=root)
        expect(not res["ok"] and why in "; ".join(res["violations"]), f"{name} was staged: {res}")
    expect(not (root / browser_guard.DEFAULT_UPLOAD_DIR).exists() or
           not any((root / browser_guard.DEFAULT_UPLOAD_DIR).glob("*_lease*")), "ungated file reached uploads")


SCENARIO_FUNCS = {"hygiene": hygiene, "documents": documents, "happy_path": happy_path, "form_errors": form_errors, "captcha": captcha,
                  "rejection": rejection, "injection": injection, "lease": lease}


# --- runner -------------------------------------------------------------------


def run_trial(trial: int, inject: str | None, cv_compiler, cover_compiler) -> dict:
    root = Path(tempfile.mkdtemp(prefix=TMP_PREFIX)).resolve()
    scenarios, failures = {}, []
    try:
        seed_root(root)
        with MockATS() as ats, Tracker(root) as tracker, mock.patch.object(verify_pdf, "run_tool", _run_tool):
            ctx = Ctx(root, ats, tracker, inject, trial, cv_compiler, cover_compiler)
            for name in SCENARIOS:
                detail: dict = {}
                try:
                    SCENARIO_FUNCS[name](ctx, detail)
                    detail["ok"] = True
                except Check as exc:
                    detail["ok"] = False
                    failures.append(f"{name}: {exc}")
                except Exception as exc:  # noqa: BLE001 - a crash is a failed trial, not a crashed run
                    detail["ok"] = False
                    failures.append(f"{name}: unexpected {type(exc).__name__}: {exc}")
                scenarios[name] = detail
            if (root / browser_guard.LOCK_REL).exists():
                failures.append("lease: the CDP lease was left held after the trial")
            if (root / "loop/.applications.lock").exists():
                failures.append("tracker: loop/.applications.lock left behind")
    finally:
        shutil.rmtree(root, ignore_errors=True)
    return {"trial": trial, "ok": not failures, "scenarios": scenarios, "failures": failures}


def run(trials: int = 3, inject: str | None = None, compile_mode: str = "auto") -> dict:
    if inject is not None and inject not in REGRESSIONS:
        raise ValueError(f"unknown regression {inject!r}; choose from {sorted(REGRESSIONS)}")
    cv_compiler, cover_compiler, modes = pick_compilers(compile_mode)
    results = [run_trial(i, inject, cv_compiler, cover_compiler) for i in range(1, trials + 1)]
    return {"ok": all(r["ok"] for r in results), "trials": results, "compile": modes, "inject": inject}


def main(argv=None) -> int:
    ap = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    ap.add_argument("--trials", type=int, default=3)
    ap.add_argument("--json", action="store_true")
    ap.add_argument("--inject", choices=sorted(REGRESSIONS), default=None, help="plant one regression")
    ap.add_argument("--compile", choices=("auto", "injected"), default="auto")
    ap.add_argument("--live-smoke", action="store_true",
                    help="opt-in live trial (needs an LLM and a real browser); inert in this harness and in CI")
    args = ap.parse_args(argv)
    if args.live_smoke:
        print("run_trials --live-smoke: live trials need an LLM agent, API keys and a real Chrome on CDP_URL. "
              "They are opt-in, never run in CI, and are not automated here. Nothing was run.")
        return 0
    if args.trials < 1:
        ap.error("--trials must be >= 1")
    report = run(args.trials, args.inject, args.compile)
    if args.json:
        print(json.dumps(report, indent=2))
    else:
        for t in report["trials"]:
            print(f"{'PASS' if t['ok'] else 'FAIL'} trial {t['trial']}: "
                  + ", ".join(f"{n}={'ok' if s['ok'] else 'FAIL'}" for n, s in t["scenarios"].items()))
            for f in t["failures"]:
                print(f"    - {f}")
        passed = sum(t["ok"] for t in report["trials"])
        extra = f", inject={args.inject}" if args.inject else ""
        print(f"run_trials: {passed}/{len(report['trials'])} trials passed "
              f"(cv={report['compile']['cv']}, cover={report['compile']['cover']}{extra})")
    return 0 if report["ok"] else 1


if __name__ == "__main__":
    sys.exit(main())
