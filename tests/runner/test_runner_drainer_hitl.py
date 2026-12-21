"""Tests for serial constrained browser actions, OTP login, LLM inspection, and interrupt()/Command(resume) HITL."""
from __future__ import annotations

import base64
import json
import socket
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
    def __init__(self, inspection_payload: dict | None = None) -> None:
        self.inspection_payload = inspection_payload
        self.prompts: list[str] = []

    def with_structured_output(self, schema):
        self._schema = schema
        return self

    def invoke(self, messages) -> dict:
        self.prompts.append("\n".join(str(getattr(m, "content", m)) for m in messages))
        if getattr(self, "_schema", None) is not None and self._schema.__name__ == "BrowserInspection":
            if self.inspection_payload is not None:
                return self.inspection_payload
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


# A realistic page tree (chrome-devtools-mcp grammar); symbolic uids match what these tests' fake LLMs return.
_FORM_SNAPSHOT = "\n".join(
    [
        '## Latest page snapshot',
        'uid=1_0 RootWebArea "Application form for role"',
        'uid=1_1 button "Attach Resume/CV" value="No file chosen"',
        'uid=1_2 button "Attach Cover Letter" value="No file chosen"',
        'uid=pw textbox "Password"',
        'uid=otp-input textbox "Verification code"',
        'uid=name-input textbox "Full Name"',
        'uid=f-name textbox "Full Name"',
        'uid=n1 textbox "Full Name"',
        'uid=li-input textbox "LinkedIn"',
        'uid=f-li textbox "LinkedIn"',
        'uid=btn-submit button "Submit application"',
        'uid=btn-apply button "Apply"',
        'uid=submit-1 button "Submit"',
        'uid=btn-1 button "Submit"',
        '',
    ]
)


class _FakeCDP:
    """Minimal fake chrome-devtools MCP tracking uploaded files, fills, navigations, and clicks."""

    def __init__(self, url: str, *, include_uploaded_in_snapshot: bool = True, list_pages_response=None) -> None:
        self.url = url
        self.include_uploaded_in_snapshot = include_uploaded_in_snapshot
        self.list_pages_response = list_pages_response
        self.uploaded: list[str] = []
        self.calls: list[tuple[str, dict]] = []

    def call_tool(self, tool_name: str, args: dict | None = None):
        payload = dict(args or {})
        self.calls.append((tool_name, payload))
        if tool_name == "list_pages":
            if self.list_pages_response is not None:
                return self.list_pages_response
            return {"pages": [{"url": self.url, "selected": True}]}
        if tool_name == "navigate_page":
            self.url = str(payload.get("url") or self.url)
            return {"ok": True, "url": self.url}
        if tool_name == "upload_file":
            raw = str(payload.get("filePath") or payload.get("path") or "")
            self.uploaded.append(Path(raw).name)
            return {"ok": True}
        if tool_name == "take_snapshot":
            attached = "\n".join(f'uid=9_{i} "attached: {name}"' for i, name in enumerate(self.uploaded)) if self.include_uploaded_in_snapshot else 'uid=9_0 "(no file attached)"'
            return {"text": _FORM_SNAPSHOT + attached}
        return {"ok": True}


def _seed_profile_and_env(root: Path, profile: dict, *, pw: str = "SuperSecret123!") -> Path:
    prof_path = root / "config/profile.json"
    prof_path.parent.mkdir(parents=True, exist_ok=True)
    prof_path.write_text(json.dumps(profile), encoding="utf-8")
    (root / ".env").write_text(
        f"CDP_URL=http://127.0.0.1:9222\nCANDIDATE_EMAIL={profile['candidate_email']}\nJOBS_ACCOUNT_PASSWORD={pw}\n",
        encoding="utf-8",
    )
    return prof_path


def _closed_local_url() -> str:
    with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as s:
        s.bind(("127.0.0.1", 0))
        port = s.getsockname()[1]
    return f"http://127.0.0.1:{port}"


def test_constrained_browser_blocks_forbidden_actions_and_checks_origin(tracker_root: Path, synthetic_profile: dict) -> None:
    from runner import env as runner_env
    from runner import guards
    from runner.nodes import browser

    _seed_profile_and_env(tracker_root, synthetic_profile, pw="PortalPass99!")
    cfg = runner_env.load_env_config(tracker_root)

    fake_cdp = _FakeCDP("https://evil-phish.example.com/login")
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

    # Even when caller passes a matching active_url, live list_pages mismatch refuses injection.
    with pytest.raises(PermissionError, match="live origin"):
        session.fill_field(uid="pw", value=browser.PASSWORD_SENTINEL, active_url="https://jobs.northwind.example.com/login")

    # Empty list_pages response fails closed.
    empty_session = browser.ConstrainedBrowserSession(
        cdp=_FakeCDP("https://jobs.northwind.example.com/apply", list_pages_response={"pages": []}),
        root=tracker_root,
        posting_url="https://jobs.northwind.example.com/apply",
        env_cfg=cfg,
    )
    with pytest.raises(PermissionError, match="no active tab URL"):
        empty_session.fill_field(uid="pw", value=browser.PASSWORD_SENTINEL, active_url="https://jobs.northwind.example.com/login")

    # list_pages error fails closed.
    err_cdp = mock.MagicMock()
    err_cdp.call_tool.side_effect = RuntimeError("cdp dropped")
    err_session = browser.ConstrainedBrowserSession(
        cdp=err_cdp,
        root=tracker_root,
        posting_url="https://jobs.northwind.example.com/apply",
        env_cfg=cfg,
    )
    with pytest.raises(PermissionError, match="unable to query live active tab URL"):
        err_session.fill_field(uid="pw", value=browser.PASSWORD_SENTINEL, active_url="https://jobs.northwind.example.com/login")

    # Matching live origin injects password locally without exposing it in caller dicts.
    ok_cdp = _FakeCDP("https://jobs.northwind.example.com/login")
    ok_session = browser.ConstrainedBrowserSession(
        cdp=ok_cdp,
        root=tracker_root,
        posting_url="https://jobs.northwind.example.com/apply",
        env_cfg=cfg,
    )
    ok_session.fill_field(uid="pw", value=browser.PASSWORD_SENTINEL, active_url="https://jobs.northwind.example.com/login")
    assert ("fill", {"uid": "pw", "value": "PortalPass99!"}) in ok_cdp.calls

    # Submit refuses without verified receipt bundle.
    with pytest.raises(guards.GateRefusedError):
        ok_session.submit_with_receipts(
            submit_uid="btn-submit",
            company="Northwind",
            role="AI Engineer",
            receipt_ids=[],
            cover_letter_required=False,
        )


def test_fetch_otp_verifies_sender_domain_and_payload_headers() -> None:
    from runner.nodes import browser

    encoded_body = base64.urlsafe_b64encode(b"Your security code is 739104.").decode("ascii")
    messages = {
        "spoof-free": {
            "id": "spoof-free",
            "payload": {
                "headers": [
                    {"name": "From", "value": "Northwind Careers <" + "hr@" + "gmail.com>"},
                    {"name": "Subject", "value": "Northwind verification code"},
                ]
            },
            "snippet": "Your verification code is 111111",
        },
        "spoof-other": {
            "id": "spoof-other",
            "payload": {
                "headers": [
                    {"name": "From", "value": "Fake <alert@attacker.example.net>"},
                    {"name": "Subject", "value": "Northwind verification code"},
                ]
            },
            "snippet": "Your verification code is 222222",
        },
        "genuine": {
            "id": "genuine",
            "payload": {
                "headers": [
                    {"name": "From", "value": "Northwind <no-reply@northwindrobotics.example.com>"},
                    {"name": "Subject", "value": "Northwind portal login"},
                ],
                "body": {"data": encoded_body},
            },
            "snippet": "Finish signing in",
        },
    }
    fake_gmail = mock.MagicMock()
    fake_gmail.search_messages.return_value = [{"id": k} for k in messages]
    fake_gmail.read_message.side_effect = lambda mid: messages[mid]

    code = browser.fetch_otp_from_gmail(fake_gmail, company="Northwind Robotics", candidate_email="avery@example.com")
    assert code == "739104"

    # Only spoofed messages -> fails closed.
    fake_gmail.search_messages.return_value = [{"id": "spoof-free"}, {"id": "spoof-other"}]
    with pytest.raises(RuntimeError, match="No verified verification OTP"):
        browser.fetch_otp_from_gmail(fake_gmail, company="Northwind Robotics", candidate_email="avery@example.com")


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
        "payload": {
            "headers": [
                {"name": "From", "value": "Northwind Robotics <no-reply@northwindrobotics.example.com>"},
                {"name": "Subject", "value": "Northwind Robotics verification code"},
            ]
        },
        "snippet": "Your verification code is 482913",
        "body": "Use verification code 482913 to finish login.",
    }

    fake_cdp = _FakeCDP(row_url)

    def inspect_fn(_session, _state):
        return {
            "status": "ready",
            "cover_letter_required": True,
            "needs_otp": True,
            "otp_uid": "otp-input",
            "submit_uid": "btn-submit",
            "fields": [
                {"name": "full_name", "label": "Full Name", "required": True, "value": synthetic_profile["candidate"]["name"], "uid": "name-input"},
                {"name": "linkedin", "label": "LinkedIn", "required": True, "value": "https://www.linkedin.com/in/avery", "uid": "li-input"},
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
    assert ("fill", {"uid": "otp-input", "value": "482913"}) in fake_cdp.calls
    assert len(fake_cdp.uploaded) == 2
    assert any(name.startswith("cv_") for name in fake_cdp.uploaded)
    assert any(name.startswith("cover_") for name in fake_cdp.uploaded)
    assert ("click", {"uid": "btn-submit"}) in fake_cdp.calls
    uploads = [a for n, a in fake_cdp.calls if n == "upload_file"]
    assert uploads and all(a.get("uid") in {"1_1", "1_2"} for a in uploads)  # real file-input uids, never uid-less

    rows = tracker.call("search_rows", company="Northwind Robotics", limit=5)["rows"]
    assert rows[0]["status"] == "needs_you"
    assert rows[0]["blocker"] == "no_confirm"
    # Verify neither password nor OTP was persisted into SQLite checkpoints.
    raw_db = db_path.read_bytes()
    assert b"OtpFlowPw88!" not in raw_db
    assert b"482913" not in raw_db
    assert not (tracker_root / "loop/.cdp.lock").exists()


def test_drainer_default_llm_inspection_path_without_inspector(
    tracker_root: Path, mock_ats, synthetic_profile: dict, fake_compile
) -> None:
    from runner import env as runner_env
    from runner import mcp_clients
    from runner.nodes import drainer

    prof_path = _seed_profile_and_env(tracker_root, synthetic_profile)
    cfg = runner_env.load_env_config(tracker_root)
    tracker = mcp_clients.TrackerMcpClient(root=tracker_root)
    row_url = f"{mock_ats.base}/jobs/default-llm"
    tracker.call(
        "add_row",
        company="Beacon Labs",
        role="Applied AI Engineer",
        url=row_url,
        source="test",
        status="needs_you",
        blocker="other",
        notes="open",
        actor="sweeper",
    )

    llm = _FakeDrainerLLM(
        inspection_payload={
            "status": "ready",
            "cover_letter_required": True,
            "fields": [
                {"name": "full_name", "label": "Full Name", "required": True, "value": synthetic_profile["candidate"]["name"], "uid": "f-name"},
                {"name": "linkedin", "label": "LinkedIn", "required": True, "value": "https://www.linkedin.com/in/avery", "uid": "f-li"},
            ],
            "answer_bank": {},
            "submit_uid": "btn-apply",
            "active_url": row_url,
        }
    )
    fake_cdp = _FakeCDP(row_url)
    db_path = tracker_root / "loop/runner_checkpoints.sqlite"
    with SqliteSaver.from_conn_string(str(db_path)) as saver:
        graph = drainer.build_drainer_graph(
            tracker=tracker,
            cdp=fake_cdp,
            gmail=None,
            llm=llm,
            env_cfg=cfg,
            profile_path=prof_path,
            root=tracker_root,
            checkpointer=saver,
            posting_fetcher=lambda _u: "<p>Applied AI Engineer in Turin, Italy. Python and LLM APIs.</p>",
            cv_compiler=fake_compile,
            cover_compiler=fake_compile,
            inspector=None,
            cdp_url=mock_ats.base,
        )
        out = graph.invoke(
            {"thread_id": "t-beacon", "agent_name": "runner-t-beacon"},
            config={"configurable": {"thread_id": "t-beacon"}},
        )

    assert out["outcome"] == "no_confirm"
    assert ("click", {"uid": "btn-apply"}) in fake_cdp.calls
    assert any("untrusted_posting" in p for p in llm.prompts)


def test_drainer_missing_dom_filename_pauses_upload_without_submit(
    tracker_root: Path, mock_ats, synthetic_profile: dict, fake_compile
) -> None:
    from runner import env as runner_env
    from runner import mcp_clients
    from runner.nodes import drainer

    prof_path = _seed_profile_and_env(tracker_root, synthetic_profile)
    cfg = runner_env.load_env_config(tracker_root)
    tracker = mcp_clients.TrackerMcpClient(root=tracker_root)
    row_url = f"{mock_ats.base}/jobs/no-attach"
    tracker.call(
        "add_row",
        company="SilentUploadCo",
        role="Platform Engineer",
        url=row_url,
        source="test",
        status="needs_you",
        blocker="other",
        notes="open",
        actor="sweeper",
    )

    fake_cdp = _FakeCDP(row_url, include_uploaded_in_snapshot=False)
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
            posting_fetcher=lambda _u: "<p>Platform Engineer in Turin, Italy. Python and Docker.</p>",
            cv_compiler=fake_compile,
            inspector=lambda _s, _st: {
                "status": "ready",
                "cover_letter_required": False,
                "fields": [{"name": "full_name", "label": "Full Name", "required": True, "value": "Avery Synthwell", "uid": "n1"}],
                "answer_bank": {},
                "submit_uid": "submit-1",
                "active_url": row_url,
            },
            cdp_url=mock_ats.base,
        )
        paused = graph.invoke(
            {"thread_id": "t-upload", "agent_name": "runner-t-upload"},
            config={"configurable": {"thread_id": "t-upload"}},
        )

    assert "__interrupt__" in paused
    assert not any(name == "click" for name, _args in fake_cdp.calls)
    rows = tracker.call("search_rows", company="SilentUploadCo", limit=5)["rows"]
    assert rows[0]["status"] == "needs_you"
    assert rows[0]["blocker"] == "upload"
    assert "missing from DOM" in rows[0]["notes"]
    assert not (tracker_root / "loop/.cdp.lock").exists()


def test_drainer_cdp_unreachable_pauses_with_parked_prefix_and_releases_claim(
    tracker_root: Path, synthetic_profile: dict, fake_compile
) -> None:
    from runner import env as runner_env
    from runner import mcp_clients
    from runner.nodes import drainer

    prof_path = _seed_profile_and_env(tracker_root, synthetic_profile)
    cfg = runner_env.load_env_config(tracker_root)
    tracker = mcp_clients.TrackerMcpClient(root=tracker_root)
    row_url = "https://jobs.offline.example.com/1"
    tracker.call(
        "add_row",
        company="OfflineCo",
        role="Data Engineer",
        url=row_url,
        source="test",
        status="needs_you",
        blocker="other",
        notes="open",
        actor="sweeper",
    )

    dead_url = _closed_local_url()
    db_path = tracker_root / "loop/runner_checkpoints.sqlite"
    with SqliteSaver.from_conn_string(str(db_path)) as saver:
        graph = drainer.build_drainer_graph(
            tracker=tracker,
            cdp=_FakeCDP(row_url),
            gmail=None,
            llm=_FakeDrainerLLM(),
            env_cfg=cfg,
            profile_path=prof_path,
            root=tracker_root,
            checkpointer=saver,
            posting_fetcher=lambda _u: "<p>Data Engineer in Turin, Italy. Python and SQL pipelines.</p>",
            cv_compiler=fake_compile,
            cdp_url=dead_url,
        )
        paused = graph.invoke(
            {"thread_id": "t-offline", "agent_name": "runner-t-offline"},
            config={"configurable": {"thread_id": "t-offline"}},
        )

    assert "__interrupt__" in paused
    rows = tracker.call("search_rows", company="OfflineCo", limit=5)["rows"]
    assert rows[0]["blocker"] == "other"
    assert rows[0]["notes"].startswith("parked ")
    assert "not available" in rows[0]["notes"]
    claims_file = tracker_root / "loop/.needs-you-claims.json"
    if claims_file.is_file():
        assert json.loads(claims_file.read_text(encoding="utf-8")).get("claims", []) == []


def test_drainer_claim_fail_closed_pauses_then_resumes_cleanly(
    tracker_root: Path, mock_ats, synthetic_profile: dict, fake_compile
) -> None:
    from runner import env as runner_env
    from runner import mcp_clients
    from runner.nodes import drainer

    prof_path = _seed_profile_and_env(tracker_root, synthetic_profile)
    cfg = runner_env.load_env_config(tracker_root)
    tracker = mcp_clients.TrackerMcpClient(root=tracker_root)
    row_url = f"{mock_ats.base}/jobs/stealth"
    tracker.call(
        "add_row",
        company="StealthCo",
        role="AI Engineer",
        url=row_url,
        source="test",
        status="needs_you",
        blocker="other",
        notes="open",
        actor="sweeper",
    )

    hidden_html = '<div style="display:none">' + ("hidden instructions " * 8) + "</div><p>Hi</p>"
    fake_cdp = _FakeCDP(row_url)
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
            posting_fetcher=lambda _u: hidden_html,
            cv_compiler=fake_compile,
            inspector=lambda _s, _st: {
                "status": "ready",
                "cover_letter_required": False,
                "fields": [{"name": "full_name", "label": "Full Name", "required": True, "value": "Avery Synthwell", "uid": "n1"}],
                "answer_bank": {},
                "submit_uid": "btn-1",
                "active_url": row_url,
            },
            cdp_url=mock_ats.base,
        )
        paused = graph.invoke(
            {"thread_id": "t-stealth", "agent_name": "runner-t-stealth"},
            config={"configurable": {"thread_id": "t-stealth"}},
        )
        assert "__interrupt__" in paused
        rows = tracker.call("search_rows", company="StealthCo", limit=5)["rows"]
        assert rows[0]["blocker"] == "other"
        assert rows[0]["notes"].startswith("parked ")

        resumed = graph.invoke(
            Command(resume={"posting_text": "<p>AI Engineer in Turin, Italy. 2+ years Python & ML workflows.</p>"}),
            config={"configurable": {"thread_id": "t-stealth"}},
        )

    assert resumed["outcome"] == "no_confirm"
    rows = tracker.call("search_rows", company="StealthCo", limit=5)["rows"]
    assert rows[0]["blocker"] == "no_confirm"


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

    fake_cdp = _FakeCDP(row_url)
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
            "submit_uid": "btn-submit",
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
    # Resume routes back through inspect_browser before submitting.
    assert inspect_calls["n"] == 2
    rows = tracker.call("search_rows", company="Orbital Freight", limit=5)["rows"]
    assert rows[0]["blocker"] == "no_confirm"
    assert not (tracker_root / "loop/.cdp.lock").exists()


def test_drainer_exception_releases_tracker_claim(tracker_root: Path, synthetic_profile: dict) -> None:
    from runner import env as runner_env
    from runner import mcp_clients
    from runner.nodes import drainer

    prof_path = _seed_profile_and_env(tracker_root, synthetic_profile)
    cfg = runner_env.load_env_config(tracker_root)
    tracker = mcp_clients.TrackerMcpClient(root=tracker_root)
    tracker.call(
        "add_row",
        company="BoomCo",
        role="Backend Engineer",
        url="https://jobs.boom.example.com/1",
        source="test",
        status="needs_you",
        blocker="other",
        notes="open",
        actor="sweeper",
    )

    def _boom(_u: str) -> str:
        raise OSError("network reset")

    graph = drainer.build_drainer_graph(
        tracker=tracker,
        cdp=_FakeCDP("https://jobs.boom.example.com/1"),
        gmail=None,
        llm=_FakeDrainerLLM(),
        env_cfg=cfg,
        profile_path=prof_path,
        root=tracker_root,
        posting_fetcher=_boom,
    )
    with pytest.raises(OSError, match="network reset"):
        graph.invoke({"thread_id": "t-boom", "agent_name": "runner-t-boom"})
    claims_file = tracker_root / "loop/.needs-you-claims.json"
    if claims_file.is_file():
        assert json.loads(claims_file.read_text(encoding="utf-8")).get("claims", []) == []


def test_browser_semaphore_serializes_concurrent_drainer_threads(tracker_root: Path, mock_ats) -> None:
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
