"""Integration tests for unmocked graph.run_pass(), graph.resume_thread(), and enriched cli status."""
from __future__ import annotations

import json
import stat
import sys
from pathlib import Path
from unittest import mock

import pytest

ROOT = Path(__file__).resolve().parent.parent.parent
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))


class _GraphFakeLLM:
    def __init__(self, inspections: dict[str, dict]) -> None:
        self.inspections = inspections
        self._schema = None

    def with_structured_output(self, schema):
        clone = _GraphFakeLLM(self.inspections)
        clone._schema = schema
        return clone

    def invoke(self, messages) -> dict:
        text = "\n".join(str(getattr(m, "content", m)) for m in messages)
        name = self._schema.__name__ if self._schema is not None else ""
        if name == "BrowserInspection":
            for key, payload in self.inspections.items():
                if key in text:
                    return dict(payload)
            return {
                "status": "ready",
                "cover_letter_required": False,
                "fields": [{"name": "full_name", "label": "Full Name", "required": True, "value": "Avery Synthwell", "uid": "f1"}],
                "answer_bank": {},
                "submit_uid": "submit-btn",
            }
        return {
            "summary": [
                "Ships LLM tool-calling workflows in Python",
                "Builds Playwright browser test automation",
                "Cut support response time by 40% in production",
            ],
            "skills": {"AI": "MCP, Python", "Web": "Playwright"},
            "cover_body": "Interested in joining the team.",
        }


class _GraphFakeCDP:
    def __init__(self) -> None:
        self.active_url = ""
        self.uploaded: list[str] = []

    def call_tool(self, tool_name: str, args: dict | None = None):
        payload = dict(args or {})
        if tool_name == "list_pages":
            return {"pages": [{"url": self.active_url, "selected": True}]} if self.active_url else {"pages": []}
        if tool_name == "navigate_page":
            self.active_url = str(payload.get("url") or self.active_url)
            self.uploaded = []
            return {"ok": True}
        if tool_name == "upload_file":
            raw = str(payload.get("filePath") or payload.get("path") or "")
            self.uploaded.append(Path(raw).name)
            return {"ok": True}
        if tool_name == "take_snapshot":
            attached = "\n".join(f'uid=9_{i} "attached: {name}"' for i, name in enumerate(self.uploaded))
            return {"text": (
                f'## Latest page snapshot\nuid=1_0 RootWebArea "Apply" url="{self.active_url}"\n'
                'uid=1_1 button "Attach Resume/CV" value="No file chosen"\n'
                'uid=1_2 button "Attach Cover Letter" value="No file chosen"\n'
                'uid=f1 textbox "Full Name"\nuid=submit-btn button "Submit"\n' + attached
            )}
        return {"ok": True}


def _seed(root: Path, profile: dict, cdp_url: str, *, env_email: str = "you@example.com") -> Path:
    prof_path = root / "config/profile.json"
    prof_path.parent.mkdir(parents=True, exist_ok=True)
    prof_path.write_text(json.dumps(profile), encoding="utf-8")
    (root / ".env").write_text(
        f"CDP_URL={cdp_url}\nCANDIDATE_EMAIL={env_email}\nJOBS_ACCOUNT_PASSWORD=Pass!1234\n",
        encoding="utf-8",
    )
    return prof_path


def _patch_fake_cv(tracker_root: Path, prof_path: Path, fake_compile):
    import doc_gate
    import generate_canonical_cv

    def _gen(tailoring: dict, profile_path=None, out_dir=None, root=None):
        prof = json.loads(Path(profile_path or prof_path).read_text(encoding="utf-8"))
        target_dir = Path(out_dir or (tracker_root / "cv"))
        target_dir.mkdir(parents=True, exist_ok=True)
        tex_path = target_dir / f"{generate_canonical_cv.out_name(tailoring)}.tex"
        tex_path.write_text(generate_canonical_cv.render_cv(prof, tailoring), encoding="utf-8")
        res = doc_gate.run_gate(
            tex_path,
            "cv",
            prof,
            str(tailoring.get("url") or ""),
            tailoring["company"],
            tailoring["role"],
            root=root or tracker_root,
            compiler=fake_compile,
        )
        assert res["ok"], res
        return {"tex": str(tex_path), **res}

    return _gen


def test_run_pass_multi_row_non_looping_optional_gmail_resume_and_cli_status(
    tracker_root: Path, mock_ats, synthetic_profile: dict, fake_compile, capsys
) -> None:
    from runner import cli, config, graph, mcp_clients
    from runner.nodes import drainer

    prof_path = _seed(tracker_root, synthetic_profile, mock_ats.base, env_email="you@example.com")
    tracker = mcp_clients.TrackerMcpClient(root=tracker_root)

    url_stealth = f"{mock_ats.base}/jobs/stealth-1"
    url_captcha = f"{mock_ats.base}/jobs/captcha-2"
    url_ok = f"{mock_ats.base}/jobs/ready-3"

    tracker.call("add_row", company="StealthCo", role="AI Eng", url=url_stealth, source="t", status="needs_you", blocker="other", notes="open", actor="sweeper")
    tracker.call("add_row", company="CaptchaCo", role="ML Eng", url=url_captcha, source="t", status="needs_you", blocker="other", notes="open", actor="sweeper")
    tracker.call("add_row", company="ReadyCo", role="Automation Eng", url=url_ok, source="t", status="needs_you", blocker="other", notes="open", actor="sweeper")

    hidden_html = '<div style="display:none">' + ("hidden injection text " * 8) + "</div><p>Short</p>"
    good_html = "<p>Senior Automation Engineer in Turin, Italy. 2+ years Python and Playwright.</p>"

    fake_cdp = _GraphFakeCDP()
    fake_llm = _GraphFakeLLM(
        {
            "captcha-2": {
                "status": "pause",
                "blocker": "captcha",
                "reason": "Solve CAPTCHA manually",
                "fields": [{"name": "full_name", "label": "Full Name", "required": True, "value": "Avery Synthwell", "uid": "f1"}],
                "answer_bank": {},
                "submit_uid": "submit-btn",
                "active_url": url_captcha,
            },
            "ready-3": {
                "status": "ready",
                "cover_letter_required": False,
                "fields": [{"name": "full_name", "label": "Full Name", "required": True, "value": "Avery Synthwell", "uid": "f1"}],
                "answer_bank": {},
                "submit_uid": "submit-btn",
                "active_url": url_ok,
            },
        }
    )
    db_path = tracker_root / "loop/runner_checkpoints.sqlite"
    empty_home = tracker_root / "empty_home"
    empty_home.mkdir()

    with mock.patch.object(mcp_clients.ChromeDevtoolsMcpClient, "from_env", return_value=fake_cdp), \
         mock.patch.object(config, "build_chat_model", return_value=fake_llm), \
         mock.patch.object(config, "fetch_url", side_effect=lambda u: hidden_html if "stealth-1" in u else good_html), \
         mock.patch.object(drainer.guards, "generate_cv", side_effect=_patch_fake_cv(tracker_root, prof_path, fake_compile)):
        # Drain works even with Gmail MCP completely unconfigured.
        out = graph.run_pass(root=tracker_root, stages=["drain"], db_path=db_path, home=empty_home)

    drain = out["drain_summary"]
    assert drain["processed"] == 3
    assert drain["completed"] == [url_ok]
    assert len(drain["pauses"]) == 2
    assert drain["errors"] == []
    assert out["sync_result"]["synced"] is True
    assert stat.S_IMODE(db_path.stat().st_mode) == 0o600

    # Verify blocker="other" row got parked prefix so subsequent autonomous drain won't loop on it.
    stealth_row = tracker.call("search_rows", company="StealthCo", limit=5)["rows"][0]
    assert stealth_row["blocker"] == "other"
    assert stealth_row["notes"].startswith("parked ")

    # Enriched CLI status shows thread metadata without needing LLM/MCP keys.
    assert cli.main(["status", "--root", str(tracker_root), "--db", str(db_path)]) == 0
    status_out = json.loads(capsys.readouterr().out)
    assert len(status_out["checkpoint_threads"]) == 4
    by_company = {c.get("company"): c for c in status_out["checkpoints"]}
    assert by_company["CaptchaCo"]["status"] == "paused"
    assert by_company["CaptchaCo"]["blocker"] == "captcha"
    assert by_company["CaptchaCo"]["reason"] == "Solve CAPTCHA manually"
    assert by_company["StealthCo"]["status"] == "paused"
    assert by_company["ReadyCo"]["status"] == "no_confirm"

    # Resume the paused captcha thread end-to-end via unmocked graph.resume_thread().
    captcha_tid = by_company["CaptchaCo"]["thread_id"]
    fake_llm_after = _GraphFakeLLM(
        {
            "captcha-2": {
                "status": "ready",
                "cover_letter_required": False,
                "fields": [{"name": "full_name", "label": "Full Name", "required": True, "value": "Avery Synthwell", "uid": "f1"}],
                "answer_bank": {},
                "submit_uid": "submit-btn",
                "active_url": url_captcha,
            }
        }
    )
    with mock.patch.object(mcp_clients.ChromeDevtoolsMcpClient, "from_env", return_value=fake_cdp), \
         mock.patch.object(config, "build_chat_model", return_value=fake_llm_after), \
         mock.patch.object(drainer.guards, "generate_cv", side_effect=_patch_fake_cv(tracker_root, prof_path, fake_compile)):
        resumed = graph.resume_thread(
            thread_id=captcha_tid,
            payload={"captcha": "human_cleared"},
            root=tracker_root,
            db_path=db_path,
            home=empty_home,
        )
    assert resumed["outcome"] == "no_confirm"
    captcha_row = tracker.call("search_rows", company="CaptchaCo", limit=5)["rows"][0]
    assert captcha_row["blocker"] == "no_confirm"


def test_run_pass_audit_fails_closed_without_gmail_and_uses_profile_email(
    tracker_root: Path, mock_ats, synthetic_profile: dict
) -> None:
    from runner import config, graph, mcp_clients
    from runner.nodes import auditor

    _seed(tracker_root, synthetic_profile, mock_ats.base, env_email="you@example.com")
    empty_home = tracker_root / "empty_home"
    empty_home.mkdir()
    db_path = tracker_root / "loop/runner_checkpoints.sqlite"

    # Audit strictly fails closed when Gmail MCP is unconfigured.
    with mock.patch.object(config, "build_chat_model", return_value=_GraphFakeLLM({})):
        with pytest.raises(mcp_clients.McpConfigError):
            graph.run_pass(root=tracker_root, stages=["audit"], db_path=db_path, home=empty_home)

    # When Gmail MCP is present, candidate_email resolves from profile.json instead of placeholder you@example.com.
    seen = {}

    def _fake_audit(**kwargs):
        seen["candidate_email"] = kwargs["candidate_email"]
        return {"checked": 0, "submitted": 0, "pending": 0, "refused": 0}

    with mock.patch.object(mcp_clients.GmailMcpClient, "from_env", return_value=mock.MagicMock()), \
         mock.patch.object(config, "build_chat_model", return_value=_GraphFakeLLM({})), \
         mock.patch.object(auditor, "run_audit", side_effect=_fake_audit):
        graph.run_pass(root=tracker_root, stages=["audit"], db_path=db_path, home=empty_home)

    assert seen["candidate_email"] == synthetic_profile["candidate_email"]


def test_run_pass_drain_isolates_row_errors_and_continues(
    tracker_root: Path, mock_ats, synthetic_profile: dict, fake_compile
) -> None:
    from runner import config, graph, mcp_clients
    from runner.nodes import drainer

    prof_path = _seed(tracker_root, synthetic_profile, mock_ats.base)
    tracker = mcp_clients.TrackerMcpClient(root=tracker_root)
    url_bad = f"{mock_ats.base}/jobs/bad-row"
    url_ok = f"{mock_ats.base}/jobs/good-row"
    tracker.call("add_row", company="BadCo", role="AI Eng", url=url_bad, source="t", status="needs_you", blocker="other", notes="open", actor="sweeper")
    tracker.call("add_row", company="GoodCo", role="AI Eng", url=url_ok, source="t", status="needs_you", blocker="other", notes="open", actor="sweeper")

    def _fetch(u: str) -> str:
        if "bad-row" in u:
            raise RuntimeError("boom on bad row")
        return "<p>AI Engineer in Turin, Italy. 2+ years Python and APIs.</p>"

    fake_cdp = _GraphFakeCDP()
    db_path = tracker_root / "loop/runner_checkpoints.sqlite"
    empty_home = tracker_root / "empty_home"
    empty_home.mkdir()

    with mock.patch.object(mcp_clients.ChromeDevtoolsMcpClient, "from_env", return_value=fake_cdp), \
         mock.patch.object(config, "build_chat_model", return_value=_GraphFakeLLM({})), \
         mock.patch.object(config, "fetch_url", side_effect=_fetch), \
         mock.patch.object(drainer.guards, "generate_cv", side_effect=_patch_fake_cv(tracker_root, prof_path, fake_compile)):
        out = graph.run_pass(root=tracker_root, stages=["drain"], db_path=db_path, home=empty_home)

    drain = out["drain_summary"]
    assert len(drain["errors"]) == 1
    assert "boom on bad row" in drain["errors"][0]["error"]
    assert drain["completed"] == [url_ok]
    claims_file = tracker_root / "loop/.needs-you-claims.json"
    if claims_file.is_file():
        assert json.loads(claims_file.read_text(encoding="utf-8")).get("claims", []) == []
