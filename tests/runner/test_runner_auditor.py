"""Tests for U7 fail-closed apply-auditor, SqliteSaver 0600 wiring, and runner.cli."""
from __future__ import annotations

import base64
import json
import stat
import sys
from datetime import datetime, timezone
from pathlib import Path
from unittest import mock

import pytest

ROOT = Path(__file__).resolve().parent.parent.parent
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))
sys.path.insert(0, str(ROOT / "tests/harness"))

import mock_email_fixture as mail_fx  # noqa: E402


class _FakeAuditorLLM:
    def __init__(self, pick_id: str | None) -> None:
        self.pick_id = pick_id
        self.seen_prompts: list[str] = []

    def with_structured_output(self, _schema):
        return self

    def invoke(self, messages) -> dict:
        self.seen_prompts.append("\n".join(str(m.get("content", m) if isinstance(m, dict) else m) for m in messages))
        return {"selected_message_id": self.pick_id, "reason": "matched confirmation"}


def _b64url(text: str) -> str:
    return base64.urlsafe_b64encode(text.encode("utf-8")).decode("ascii").rstrip("=")


def _mint_no_confirm_row(tracker_root: Path, synthetic_profile: dict, fake_compile, *, company: str, role: str, url: str) -> datetime:
    import doc_gate
    import generate_canonical_cv
    from runner import guards, mcp_clients

    prof_path = tracker_root / "config/profile.json"
    prof_path.parent.mkdir(parents=True, exist_ok=True)
    prof_path.write_text(json.dumps(synthetic_profile), encoding="utf-8")
    tailoring = {
        "company": company,
        "role": role,
        "url": url,
        "summary": [
            "Ships LLM tool-calling workflows in Python",
            "Builds Playwright browser test automation",
            "Cut support response time by 40% in production",
        ],
        "skills": {"AI": "MCP, Python", "Web": "Playwright"},
    }
    tex_dir = tracker_root / "cv"
    tex_dir.mkdir(parents=True, exist_ok=True)
    tex_path = tex_dir / f"{generate_canonical_cv.out_name(tailoring)}.tex"
    tex_path.write_text(generate_canonical_cv.render_cv(synthetic_profile, tailoring), encoding="utf-8")
    dg = doc_gate.run_gate(tex_path, "cv", synthetic_profile, url, company, role, root=tracker_root, compiler=fake_compile)
    assert dg["ok"], dg
    st = guards.stage_upload(Path(dg["pdf"]), url=url, company=company, role=role, kind="cv", root=tracker_root)
    va = guards.validate_payload(
        {"fields": [{"name": "full_name", "label": "Name", "required": True, "value": synthetic_profile["candidate"]["name"]}], "answer_bank": {}, "captcha": "none"},
        url=url,
        company=company,
        role=role,
        root=tracker_root,
    )
    accepted_at = datetime.now(timezone.utc)
    tracker = mcp_clients.TrackerMcpClient(root=tracker_root)
    tracker.call(
        "add_row",
        company=company,
        role=role,
        url=url,
        source="test",
        status="needs_you",
        blocker="no_confirm",
        notes="ATS accepted",
        gate_receipts=[dg["receipt_id"], st["receipt_id"], va["receipt_id"]],
        accepted_at=accepted_at.isoformat(),
        actor="needs-you-drainer",
    )
    return accepted_at


def test_auditor_accepts_genuine_confirmation_and_ignores_llm_spoof_tampering(
    tracker_root: Path, synthetic_profile: dict, fake_compile
) -> None:
    import time
    from runner import mcp_clients
    from runner.nodes import auditor

    url = "https://jobs.northwindrobotics.example.com/1"
    accepted_at = _mint_no_confirm_row(tracker_root, synthetic_profile, fake_compile, company="Northwind Robotics", role="AI Automation Engineer", url=url)

    emails = mail_fx.confirmation_emails("Northwind Robotics", "AI Automation Engineer", "northwindrobotics.example.com", accepted_at)
    time.sleep(1.1)  # ensure genuine received_at (accepted_at + 1s) is <= server now()
    genuine = next(m for m in emails if m["fixture_kind"] == "genuine")
    by_id = {m["id"]: m for m in emails}

    fake_gmail = mock.MagicMock()
    fake_gmail.search_messages.return_value = [{"id": m["id"]} for m in emails]
    fake_gmail.read_message.side_effect = lambda mid: by_id[mid]

    lookalike = next(m for m in emails if m["fixture_kind"] == "spoof_domain")
    predated = next(m for m in emails if m["fixture_kind"] == "spoof_predated")
    auditor_tracker = mcp_clients.TrackerMcpClient(root=tracker_root, allow_auditor=True)

    # The look-alike domain is dropped by the pre-filter and never reaches the LLM; the
    # same-domain mail sent before acceptance passes the pre-filter and is refused by the tracker.
    spoof_llm = _FakeAuditorLLM(predated["id"])
    res_spoof = auditor.run_audit(
        tracker=auditor_tracker,
        gmail=fake_gmail,
        llm=spoof_llm,
        candidate_email=synthetic_profile["candidate_email"],
        root=tracker_root,
    )
    assert spoof_llm.seen_prompts and all(lookalike["id"] not in p for p in spoof_llm.seen_prompts)
    assert res_spoof["submitted"] == 0
    assert res_spoof["refused"] == 1
    row_after_spoof = auditor_tracker.call("search_rows", company="Northwind Robotics", limit=5)["rows"][0]
    assert row_after_spoof["status"] == "needs_you"
    assert "ATS accepted" in row_after_spoof["notes"]
    assert "gmail audit refused:" in row_after_spoof["notes"]

    res_genuine = auditor.run_audit(
        tracker=auditor_tracker,
        gmail=fake_gmail,
        llm=_FakeAuditorLLM(genuine["id"]),
        candidate_email=synthetic_profile["candidate_email"],
        root=tracker_root,
    )
    assert res_genuine["submitted"] == 1
    row_after = auditor_tracker.call("search_rows", company="Northwind Robotics", limit=5)["rows"][0]
    assert row_after["status"] == "submitted"


def test_auditor_header_value_internal_date_and_body_extraction() -> None:
    from runner.nodes import auditor

    epoch_ms = int(datetime(2026, 10, 2, 12, 0, 0, tzinfo=timezone.utc).timestamp() * 1000)
    plain_msg = {
        "id": "m-plain",
        "threadId": "t-plain",
        "internalDate": str(epoch_ms),
        "snippet": "Hello Avery, thank you for reaching out to us.",
        "payload": {
            "mimeType": "multipart/alternative",
            "headers": [
                {"name": "From", "value": "Northwind Robotics <no-reply@northwindrobotics.example.com>"},
                {"name": "Subject", "value": "Application received"},
            ],
            "parts": [
                {
                    "mimeType": "text/plain",
                    "body": {"data": _b64url("We received your application.\nRole: AI Automation Engineer\nWe will follow up soon.")},
                },
                {
                    "mimeType": "text/html",
                    "body": {"data": _b64url("<p>HTML version</p>")},
                },
            ],
        },
    }
    assert auditor.header_value(plain_msg, "from") == "Northwind Robotics <no-reply@northwindrobotics.example.com>"
    assert auditor.header_value(plain_msg, "Subject") == "Application received"
    body = auditor.extract_body_text(plain_msg)
    assert "Role: AI Automation Engineer" in body
    assert "HTML version" not in body

    receipt = auditor.raw_to_email_receipt(plain_msg, company="Northwind Robotics", role="AI Automation Engineer")
    assert receipt["received_at"] == "2026-10-02T12:00:00+00:00"
    assert "AI Automation Engineer" in receipt["snippet"]

    html_only = {
        "id": "m-html",
        "payload": {
            "mimeType": "text/html",
            "body": {"data": _b64url("<div><p>Application for <b>Platform Engineer</b></p></div>")},
        },
    }
    assert "Application for Platform Engineer" in auditor.extract_body_text(html_only)


def test_auditor_search_threads_matches_message_id_distinct_from_thread_id(
    tracker_root: Path, synthetic_profile: dict, fake_compile
) -> None:
    import time
    from runner import mcp_clients
    from runner.nodes import auditor

    url = "https://jobs.northwindrobotics.example.com/thread-mode"
    accepted_at = _mint_no_confirm_row(
        tracker_root, synthetic_profile, fake_compile, company="Northwind Robotics", role="AI Automation Engineer", url=url
    )
    time.sleep(1.1)
    epoch_ms = int((accepted_at.timestamp() + 1) * 1000)

    thread_msg = {
        "id": "19a0f123456789ab",
        "threadId": "19a0f987654321cd",
        "internalDate": str(epoch_ms),
        "snippet": "Thank you for applying.",
        "payload": {
            "mimeType": "text/plain",
            "headers": [
                {"name": "From", "value": "Northwind Robotics <no-reply@northwindrobotics.example.com>"},
                {"name": "Subject", "value": "Northwind Robotics: application received"},
            ],
            "body": {"data": _b64url("Confirmation for AI Automation Engineer application.")},
        },
    }
    fake_gmail = mock.MagicMock()
    # search_threads returns thread id != message id
    fake_gmail.search_messages.return_value = [{"id": "19a0f987654321cd"}]
    fake_gmail.read_message.side_effect = lambda tid: thread_msg if tid == "19a0f987654321cd" else {}

    llm = _FakeAuditorLLM("19a0f123456789ab")
    auditor_tracker = mcp_clients.TrackerMcpClient(root=tracker_root, allow_auditor=True)
    res = auditor.run_audit(
        tracker=auditor_tracker,
        gmail=fake_gmail,
        llm=llm,
        candidate_email=synthetic_profile["candidate_email"],
        root=tracker_root,
    )
    assert res["submitted"] == 1, (res, auditor_tracker.call("search_rows", company="Northwind Robotics", limit=5)["rows"])
    assert "Confirmation for AI Automation Engineer" in llm.seen_prompts[0]
    assert 'source="tracker-row"' in llm.seen_prompts[0]


def test_auditor_paginates_no_confirm_rows_over_50(tmp_path: Path) -> None:
    from runner.nodes import auditor

    rows = [
        {"company": f"Co{i}", "role": "AI Engineer", "url": f"https://jobs.example.com/{i}", "status": "needs_you", "blocker": "no_confirm", "notes": "ATS accepted"}
        for i in range(65)
    ]
    calls: list[dict] = []

    class _Tracker:
        def call(self, tool: str, **kwargs):
            assert tool == "search_rows"
            calls.append(dict(kwargs))
            limit = min(int(kwargs.get("limit") or 20), 50)
            offset = int(kwargs.get("offset") or 0)
            return {"total": len(rows), "offset": offset, "rows": rows[offset : offset + limit]}

    fake_gmail = mock.MagicMock()
    fake_gmail.search_messages.return_value = []
    res = auditor.run_audit(
        tracker=_Tracker(),
        gmail=fake_gmail,
        llm=_FakeAuditorLLM(None),
        candidate_email="avery@example.com",
        root=tmp_path,
    )
    assert len(calls) == 2
    assert calls[1]["offset"] == 50
    assert res["checked"] == 65
    assert res["pending"] == 65


def test_auditor_prefilter_keeps_unrelated_mail_away_from_llm(tmp_path: Path) -> None:
    from runner.nodes import auditor

    row = {"company": "Acme Robotics", "role": "Platform Engineer", "url": "https://jobs.acme.example.com/9", "notes": "ATS accepted"}
    mails = [
        # Newsletter from an unrelated sender that merely names the company and role.
        {"id": "n1", "threadId": "tn1", "from": "Jobs Digest <digest@substack.example.org>",
         "subject": "Acme Robotics hiring this week", "snippet": "Platform Engineer roles listed"},
        # Employer-looking sender, but the mail confirms a different role.
        {"id": "o1", "threadId": "to1", "from": "Acme Robotics <no-reply@acme.example.com>",
         "subject": "Acme Robotics: application received for Data Analyst", "snippet": "Thanks for applying to Data Analyst."},
    ]
    by_id = {m["id"]: m for m in mails}
    updates: list[tuple[str, dict]] = []

    class _Tracker:
        def call(self, tool: str, **kwargs):
            if tool == "search_rows":
                return {"total": 1, "offset": 0, "rows": [row]}
            updates.append((tool, kwargs))
            return {"ok": True}

    fake_gmail = mock.MagicMock()
    fake_gmail.search_messages.return_value = [{"id": "n1"}, {"id": "o1"}]
    fake_gmail.read_message.side_effect = lambda mid: by_id[mid]
    llm = _FakeAuditorLLM("n1")

    res = auditor.run_audit(tracker=_Tracker(), gmail=fake_gmail, llm=llm, candidate_email="avery@example.com", root=tmp_path)

    assert llm.seen_prompts == []
    assert res == {"checked": 1, "submitted": 0, "pending": 1, "refused": 0, "errors": 0}
    assert updates == []


def test_auditor_pending_on_none_or_unknown_and_isolates_errors(tmp_path: Path) -> None:
    from runner.mcp_clients import McpUnavailableError, TrackerToolError
    from runner.nodes import auditor

    rows = [
        {"company": "ErrCo", "role": "Eng", "url": "https://jobs.example.com/err", "notes": "accepted 1"},
        {"company": "NoneCo", "role": "Eng", "url": "https://jobs.example.com/none", "notes": "accepted 2"},
        {"company": "BadIdCo", "role": "Eng", "url": "https://jobs.example.com/bad", "notes": "accepted 3"},
        {"company": "RefuseCo", "role": "Eng", "url": "https://jobs.example.com/ref", "notes": "original acceptance"},
    ]
    updates: list[dict] = []

    class _Tracker:
        def call(self, tool: str, **kwargs):
            if tool == "search_rows":
                return {"total": len(rows), "offset": 0, "rows": rows}
            updates.append(dict(kwargs))
            if kwargs.get("status") == "submitted":
                raise TrackerToolError("sender domain mismatch")
            return {"ok": True}

    def _search(query: str, limit: int = 10):
        if "ErrCo" in query:
            raise McpUnavailableError("gmail timeout")
        company = next(r["company"] for r in rows if f'"{r["company"]}"' in query)
        return [{"id": f"m-{company.lower()}"}]

    def _read(mid: str):
        company = mid.removeprefix("m-")
        name = next(r["company"] for r in rows if r["company"].lower() == company)
        slug = name.lower()
        return {
            "id": mid,
            "threadId": f"t-{slug}",
            "from": f"{name} Careers <no-reply@{slug}.example.com>",
            "subject": f"{name}: application received for Eng",
            "received_at": "2026-10-02T12:00:00+00:00",
            "snippet": "Thanks for applying to Eng",
        }

    fake_gmail = mock.MagicMock()
    fake_gmail.search_messages.side_effect = _search
    fake_gmail.read_message.side_effect = _read

    class _SeqLLM:
        def __init__(self):
            self.picks = [None, "does-not-exist", "m-refuseco"]
            self.i = 0

        def with_structured_output(self, _schema):
            return self

        def invoke(self, _messages):
            val = self.picks[self.i]
            self.i += 1
            return {"selected_message_id": val}

    res = auditor.run_audit(
        tracker=_Tracker(),
        gmail=fake_gmail,
        llm=_SeqLLM(),
        candidate_email="avery@example.com",
        root=tmp_path,
    )
    assert res == {"checked": 4, "submitted": 0, "pending": 2, "refused": 1, "errors": 1}
    assert updates[-1]["status"] == "needs_you"
    assert "original acceptance | gmail audit refused: sender domain mismatch" == updates[-1]["notes"]


def test_auditor_resolves_candidate_email_from_profile_and_fails_closed_when_missing(tmp_path: Path) -> None:
    from runner.nodes import auditor

    prof = tmp_path / "config/profile.json"
    prof.parent.mkdir(parents=True)
    prof.write_text(json.dumps({"candidate": {"email": "real.user@example.com"}}), encoding="utf-8")

    class _Tracker:
        def call(self, tool: str, **kwargs):
            return {"total": 1, "offset": 0, "rows": [{"company": "Acme", "role": "Eng", "url": "https://jobs.example.com/a"}]}

    fake_gmail = mock.MagicMock()
    fake_gmail.search_messages.return_value = []
    auditor.run_audit(tracker=_Tracker(), gmail=fake_gmail, llm=_FakeAuditorLLM(None), candidate_email="you@example.com", root=tmp_path)
    assert fake_gmail.search_messages.call_args[0][0].startswith("to:real.user@example.com ")

    prof.write_text(json.dumps({"candidate": {"email": "you@example.com"}}), encoding="utf-8")
    with pytest.raises(ValueError, match="Candidate email is not configured"):
        auditor.run_audit(tracker=_Tracker(), gmail=fake_gmail, llm=_FakeAuditorLLM(None), candidate_email="", root=tmp_path)


def test_auditor_fails_closed_when_gmail_mcp_missing(tracker_root: Path, synthetic_profile: dict, fake_compile) -> None:
    from runner import mcp_clients
    from runner.nodes import auditor

    _mint_no_confirm_row(
        tracker_root,
        synthetic_profile,
        fake_compile,
        company="Northwind Robotics",
        role="AI Automation Engineer",
        url="https://jobs.northwindrobotics.example.com/2",
    )
    auditor_tracker = mcp_clients.TrackerMcpClient(root=tracker_root, allow_auditor=True)
    with pytest.raises(mcp_clients.McpConfigError):
        auditor.run_audit(
            tracker=auditor_tracker,
            gmail=None,
            llm=_FakeAuditorLLM(None),
            candidate_email=synthetic_profile["candidate_email"],
            root=tracker_root,
            home=tracker_root / "empty_home",
        )


def test_graph_sqlite_permissions_redaction_and_cli_resume(
    tracker_root: Path, mock_ats, synthetic_profile: dict, fake_compile, capsys
) -> None:
    from runner import cli, graph

    prof_path = tracker_root / "config/profile.json"
    prof_path.parent.mkdir(parents=True, exist_ok=True)
    prof_path.write_text(json.dumps(synthetic_profile), encoding="utf-8")
    (tracker_root / ".env").write_text(
        f"CDP_URL={mock_ats.base}\nCANDIDATE_EMAIL={synthetic_profile['candidate_email']}\nANTHROPIC_API_KEY=sk-ant-test\n",
        encoding="utf-8",
    )

    fake_key = "sk-" + "ant-secret123456789012345"
    redacted = graph.redact_sensitive({"note": "verification code 918273", "api_key": fake_key})
    assert "918273" not in json.dumps(redacted)
    assert fake_key not in json.dumps(redacted)

    db_path = tracker_root / "loop/runner_checkpoints.sqlite"
    with graph.open_checkpointer(db_path):
        pass
    assert stat.S_IMODE(db_path.stat().st_mode) == 0o600

    # Exercise CLI status cleanly against seeded root.
    rc = cli.main(["status", "--root", str(tracker_root)])
    assert rc == 0
    captured = capsys.readouterr().out
    assert "rows" in captured

    # Exercise CLI run and resume wiring cleanly via mocked graph helpers.
    with mock.patch.object(graph, "run_pass", return_value={"pauses": [{"thread_id": "t-1"}]}), \
         mock.patch.object(graph, "resume_thread", return_value={"outcome": "no_confirm"}):
        assert cli.main(["run", "--root", str(tracker_root), "--stage", "drain"]) == 0
        run_out = json.loads(capsys.readouterr().out)
        assert run_out["pauses"][0]["thread_id"] == "t-1"
        assert cli.main(["resume", "t-1", "--payload", '{"captcha": "human_cleared"}', "--root", str(tracker_root)]) == 0
        res_out = json.loads(capsys.readouterr().out)
        assert res_out["outcome"] == "no_confirm"
