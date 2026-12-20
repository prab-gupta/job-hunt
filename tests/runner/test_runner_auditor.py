"""Tests for U7 fail-closed apply-auditor, SqliteSaver 0600 wiring, and runner.cli."""
from __future__ import annotations

import json
import stat
import sys
from datetime import datetime, timedelta, timezone
from pathlib import Path
from unittest import mock

import pytest
from langgraph.checkpoint.sqlite import SqliteSaver

ROOT = Path(__file__).resolve().parent.parent.parent
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))
sys.path.insert(0, str(ROOT / "tests/harness"))

import mock_email_fixture as mail_fx  # noqa: E402


class _FakeAuditorLLM:
    def __init__(self, pick_id: str | None) -> None:
        self.pick_id = pick_id

    def with_structured_output(self, _schema):
        return self

    def invoke(self, _messages) -> dict:
        return {"selected_message_id": self.pick_id, "reason": "matched confirmation"}


def _mint_no_confirm_row(tracker_root: Path, synthetic_profile: dict, fake_compile, *, company: str, role: str, url: str) -> datetime:
    import generate_canonical_cv
    import doc_gate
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

    # Even if LLM picks spoof_domain first, Python builds email_receipt from raw Gmail fields so tracker refuses spoof;
    # when LLM picks genuine, Python builds receipt from raw Gmail fields and tracker marks submitted.
    spoof = next(m for m in emails if m["fixture_kind"] == "spoof_domain")
    auditor_tracker = mcp_clients.TrackerMcpClient(root=tracker_root, allow_auditor=True)

    res_spoof = auditor.run_audit(
        tracker=auditor_tracker,
        gmail=fake_gmail,
        llm=_FakeAuditorLLM(spoof["id"]),
        candidate_email=synthetic_profile["candidate_email"],
        root=tracker_root,
    )
    assert res_spoof["submitted"] == 0
    row_after_spoof = auditor_tracker.call("search_rows", company="Northwind Robotics", limit=5)["rows"][0]
    assert row_after_spoof["status"] == "needs_you"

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
    from runner import cli, graph, mcp_clients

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
