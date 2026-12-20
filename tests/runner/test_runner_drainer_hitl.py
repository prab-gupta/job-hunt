"""Tests for U6 serial constrained browser actions, OTP login, and interrupt()/Command(resume) HITL."""
from __future__ import annotations

import json
import sys
import threading
import time
from datetime import datetime, timedelta, timezone
from pathlib import Path
from unittest import mock

import pytest
from langgraph.checkpoint.sqlite import SqliteSaver
from langgraph.types import Command

ROOT = Path(__file__).resolve().parent.parent.parent
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))


class _FakeDrainerLLM:
    def with_structured_output(self, _schema):
        return self

    def invoke(self, _messages) -> dict:
        return {
            "summary": [
                "Ships LLM tool-calling workflows in Python",
                "Builds Playwright browser test automation",
                "Cut support response time by 40% in production",
            ],
            "skills": {
                "AI & Automation": "MCP, Playwright, LangGraph",
                "Software": "Python, TypeScript, SQL",
            },
            "cover_body": "Excited to apply for this automation role.",
        }


def _seed_profile_and_env(root: Path, profile: dict, *, pw: str = "SuperSecret123!") -> Path:
    prof_path = root / "config/profile.json"
    prof_path.parent.mkdir(parents=True, exist_ok=True)
    prof_path.write_text(json.dumps(profile), encoding="utf-8")
    (root / ".env").write_text(
        f"CDP_URL=http://127.0.0.1:9222\nCANDIDATE_EMAIL={profile['candidate_email']}\nJOBS_ACCOUNT_PASSWORD={pw}\n",
        encoding="utf-8",
    )
    return prof_path


def test_constrained_browser_blocks_forbidden_actions_and_checks_origin(tracker_root: Path, synthetic_profile: dict) -> None:
    from runner import env as runner_env
    from runner import guards
    from runner.nodes import browser

    _seed_profile_and_env(tracker_root, synthetic_profile, pw="PortalPass99!")
    cfg = runner_env.load_env_config(tracker_root)

    fake_cdp = mock.MagicMock()
    fake_cdp.call_tool.return_value = {"url": "https://evil-phish.example.com/login"}
    session = browser.ConstrainedBrowserSession(
        cdp=fake_cdp,
        root=tracker_root,
        posting_url="https://jobs.northwind.example.com/apply",
        env_cfg=cfg,
    )

    with pytest.raises(PermissionError):
        session.call_safe("evaluate_script", {"function": "() => document.cookie"})
    with pytest.raises(PermissionError):
        session.call_safe("navigate_page", {"url": "file:///etc/passwd"})
    with pytest.raises(PermissionError):
        session.call_safe("upload_file", {"filePath": str(tracker_root / ".env")})
    with pytest.raises(PermissionError):
        session.fill_field(uid="pw", value=browser.PASSWORD_SENTINEL, active_url="https://evil-phish.example.com/login")

    # Matching origin injects password locally without exposing it in caller dicts.
    session.fill_field(uid="pw", value=browser.PASSWORD_SENTINEL, active_url="https://jobs.northwind.example.com/login")
    fake_cdp.call_tool.assert_called_with("fill", {"uid": "pw", "value": "PortalPass99!"})

    # Submit refuses without verified receipt bundle.
    with pytest.raises(guards.GateRefusedError):
        session.submit_with_receipts(
            submit_uid="btn-submit",
            company="Northwind",
            role="AI Engineer",
            receipt_ids=[],
            cover_letter_required=False,
        )


def test_drainer_happy_path_with_login_otp_and_conditional_cover_letter(
    tracker_root: Path, mock_ats, synthetic_profile: dict, fake_compile
) -> None:
    from runner import env as runner_env
    from runner import mcp_clients
    from runner.nodes import drainer

    prof_path = _seed_profile_and_env(tracker_root, synthetic_profile, pw="OtpFlowPw88!")
    cfg = runner_env.load_env_config(tracker_root)
    tracker = mcp_clients.TrackerMcpClient(root=tracker_root)
    row_url = f"{mock_ats.base}/jobs/northwind"
    tracker.call(
        "add_row",
        company="Northwind Robotics",
        role="AI Automation Engineer",
        url=row_url,
        source="test",
        status="needs_you",
        blocker="login",
        notes="account required",
        actor="sweeper",
    )

    fake_gmail = mock.MagicMock()
    fake_gmail.search_messages.return_value = [{"id": "otp-1"}]
    fake_gmail.read_message.return_value = {
        "id": "otp-1",
        "snippet": "Your verification code is 482913",
        "body": "Use verification code 482913 to finish login.",
    }

    fake_cdp = mock.MagicMock()
    fake_cdp.call_tool.return_value = {"ok": True}

    def inspect_fn(_session, state):
        return {
            "status": "ready",
            "cover_letter_required": True,
            "needs_otp": True,
            "fields": [
                {"name": "full_name", "label": "Full Name", "required": True, "value": synthetic_profile["candidate"]["name"]},
                {"name": "linkedin", "label": "LinkedIn", "required": True, "value": "https://www.linkedin.com/in/avery"},
            ],
            "answer_bank": {},
            "active_url": row_url,
        }

    db_path = tracker_root / "loop/runner_checkpoints.sqlite"
    with SqliteSaver.from_conn_string(str(db_path)) as saver:
        graph = drainer.build_drainer_graph(
            tracker=tracker,
            cdp=fake_cdp,
            gmail=fake_gmail,
            llm=_FakeDrainerLLM(),
            env_cfg=cfg,
            profile_path=prof_path,
            root=tracker_root,
            checkpointer=saver,
            posting_fetcher=lambda _u: "<p>AI Automation Engineer in Turin, Italy. 3+ years Python & Playwright.</p>",
            cv_compiler=fake_compile,
            cover_compiler=fake_compile,
            inspector=inspect_fn,
            cdp_url=mock_ats.base,
        )
        out = graph.invoke(
            {"thread_id": "t-northwind", "agent_name": "runner-t-northwind"},
            config={"configurable": {"thread_id": "t-northwind"}},
        )

    assert out["outcome"] == "no_confirm"
    assert out["cover_letter_required"] is True
    rows = tracker.call("search_rows", company="Northwind Robotics", limit=5)["rows"]
    assert rows[0]["status"] == "needs_you"
    assert rows[0]["blocker"] == "no_confirm"
    # Verify neither password nor OTP was persisted into SQLite checkpoints.
    raw_db = db_path.read_bytes()
    assert b"OtpFlowPw88!" not in raw_db
    assert b"482913" not in raw_db
    assert not (tracker_root / "loop/.cdp.lock").exists()


def test_drainer_interrupt_releases_lease_and_claim_then_refreshes_expired_doc_gate_on_resume(
    tracker_root: Path, mock_ats, synthetic_profile: dict, fake_compile
) -> None:
    from runner import env as runner_env
    from runner import mcp_clients
    from runner.nodes import drainer

    prof_path = _seed_profile_and_env(tracker_root, synthetic_profile)
    cfg = runner_env.load_env_config(tracker_root)
    tracker = mcp_clients.TrackerMcpClient(root=tracker_root)
    row_url = f"{mock_ats.base}/jobs/orbital"
    tracker.call(
        "add_row",
        company="Orbital Freight",
        role="Solutions Engineer",
        url=row_url,
        source="test",
        status="needs_you",
        blocker="other",
        notes="open",
        actor="sweeper",
    )

    fake_cdp = mock.MagicMock()
    fake_cdp.call_tool.return_value = {"ok": True}
    inspect_calls = {"n": 0}

    def inspect_fn(_session, _state):
        inspect_calls["n"] += 1
        if inspect_calls["n"] == 1:
            return {
                "status": "pause",
                "blocker": "captcha",
                "reason": "Solve CAPTCHA at Orbital portal",
                "fields": [{"name": "full_name", "label": "Full Name", "required": True, "value": "Avery Synthwell"}],
                "answer_bank": {},
                "active_url": row_url,
            }
        return {
            "status": "ready",
            "cover_letter_required": False,
            "fields": [{"name": "full_name", "label": "Full Name", "required": True, "value": "Avery Synthwell"}],
            "answer_bank": {},
            "active_url": row_url,
        }

    db_path = tracker_root / "loop/runner_checkpoints.sqlite"
    with SqliteSaver.from_conn_string(str(db_path)) as saver:
        graph = drainer.build_drainer_graph(
            tracker=tracker,
            cdp=fake_cdp,
            gmail=None,
            llm=_FakeDrainerLLM(),
            env_cfg=cfg,
            profile_path=prof_path,
            root=tracker_root,
            checkpointer=saver,
            posting_fetcher=lambda _u: "<p>Solutions Engineer, remote in EU. 2+ years APIs.</p>",
            cv_compiler=fake_compile,
            inspector=inspect_fn,
            cdp_url=mock_ats.base,
        )
        paused = graph.invoke(
            {"thread_id": "t-orbital", "agent_name": "runner-t-orbital"},
            config={"configurable": {"thread_id": "t-orbital"}},
        )
        assert "__interrupt__" in paused
        # Both CDP lease and tracker claim MUST be released before interrupt returns.
        assert not (tracker_root / "loop/.cdp.lock").exists()
        claims_file = tracker_root / "loop/.needs-you-claims.json"
        if claims_file.is_file():
            assert json.loads(claims_file.read_text(encoding="utf-8")).get("claims", []) == []

        # Age the doc_gate receipt by 25 hours so resume must refresh doc_gate automatically.
        for rec_file in (tracker_root / "loop/.gate-receipts").glob("*.json"):
            rec = json.loads(rec_file.read_text(encoding="utf-8"))
            if rec.get("gate") == "doc_gate":
                rec["created_at"] = (datetime.now(timezone.utc) - timedelta(hours=25)).isoformat()
                rec_file.write_text(json.dumps(rec), encoding="utf-8")

        resumed = graph.invoke(
            Command(resume={"captcha": "human_cleared"}),
            config={"configurable": {"thread_id": "t-orbital"}},
        )

    assert resumed["outcome"] == "no_confirm"
    rows = tracker.call("search_rows", company="Orbital Freight", limit=5)["rows"]
    assert rows[0]["blocker"] == "no_confirm"
    assert not (tracker_root / "loop/.cdp.lock").exists()


def test_browser_semaphore_serializes_concurrent_drainer_threads(tracker_root: Path, mock_ats) -> None:
    from runner import guards
    from runner.nodes import browser

    active = {"count": 0, "max": 0}
    lock = threading.Lock()

    def worker(idx: int) -> None:
        with browser.acquire_browser_slot(holder=f"w-{idx}", cdp_url=mock_ats.base, root=tracker_root):
            with lock:
                active["count"] += 1
                active["max"] = max(active["max"], active["count"])
            time.sleep(0.05)
            with lock:
                active["count"] -= 1

    t1 = threading.Thread(target=worker, args=(1,))
    t2 = threading.Thread(target=worker, args=(2,))
    t1.start()
    t2.start()
    t1.join()
    t2.join()
    assert active["max"] == 1
    assert not (tracker_root / "loop/.cdp.lock").exists()
