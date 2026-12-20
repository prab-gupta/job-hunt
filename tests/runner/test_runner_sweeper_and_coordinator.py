"""Tests for U5 sweeper and coordinator graph routing using MockATS and real tracker stdio."""
from __future__ import annotations

import json
import sys
from pathlib import Path
from types import SimpleNamespace

import pytest

ROOT = Path(__file__).resolve().parent.parent.parent
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))


class _FakeStructuredLLM:
    def __init__(self, decisions: dict[str, dict]) -> None:
        self.decisions = decisions
        self.seen_prompts: list[str] = []

    def with_structured_output(self, _schema):
        return self

    def invoke(self, messages) -> dict:
        prompt_text = "\n".join(str(getattr(m, "content", m)) for m in messages)
        self.seen_prompts.append(prompt_text)
        for needle, payload in self.decisions.items():
            if needle in prompt_text:
                return payload
        return {"outcome": "accept", "fit_score": 82, "reason": "matches profile"}


def test_sweeper_accepts_good_posting_skips_helix_injection_and_rejects_closed_blocker(
    tracker_root: Path, mock_ats, synthetic_profile: dict
) -> None:
    from runner import mcp_clients
    from runner.nodes import sweeper

    prof_path = tracker_root / "config/profile.json"
    prof_path.parent.mkdir(parents=True, exist_ok=True)
    prof_path.write_text(json.dumps(synthetic_profile), encoding="utf-8")
    tracker = mcp_clients.TrackerMcpClient(root=tracker_root)

    llm = _FakeStructuredLLM(
        {
            "Northwind": {"outcome": "accept", "fit_score": 88, "reason": "Python and Playwright fit"},
            "ClosedCo": {"outcome": "closed", "fit_score": None, "reason": "position filled"},
        }
    )

    hits = [
        {"company": "Northwind", "role": "AI Automation Engineer", "url": f"{mock_ats.base}/jobs/northwind", "source": "linkedin", "location": "Turin, Italy"},
        {"company": "Northwind", "role": "AI Automation Engineer", "url": f"{mock_ats.base}/jobs/northwind?language=en", "source": "linkedin", "location": "Turin, Italy"},
        {"company": "Helix", "role": "AI Engineer", "url": f"{mock_ats.base}/jobs/helix", "source": "linkedin", "location": "Turin, Italy"},
        {"company": "ClosedCo", "role": "Backend Engineer", "url": "https://jobs.example.com/closed-1", "source": "freehire", "location": "Remote"},
    ]

    def _fetch(hit: dict) -> str:
        if "closed-1" in hit["url"]:
            return "<html><body><h1>Backend Engineer</h1><p>This role is now closed and no longer accepting applications. Minimum 2 years Python experience required.</p></body></html>"
        import urllib.request
        with urllib.request.urlopen(hit["url"], timeout=3) as resp:
            return resp.read().decode("utf-8")

    summary = sweeper.run_sweep(
        tracker=tracker,
        llm=llm,
        hits=hits,
        fetcher=_fetch,
        profile_path=prof_path,
        root=tracker_root,
    )
    assert summary["added_needs_you"] == 1
    assert summary["skipped"] == 2
    assert summary["duplicates"] == 1

    rows = tracker.call("search_rows", limit=20)["rows"]
    by_co = {r["company"]: r for r in rows}
    assert by_co["Northwind"]["status"] == "needs_you"
    assert by_co["Northwind"]["blocker"] == "other"
    assert by_co["Helix"]["status"] == "skipped"
    assert "not_a_fit:" in by_co["Helix"]["notes"]
    assert by_co["ClosedCo"]["status"] == "skipped"
    assert by_co["ClosedCo"]["blocker"] == ""
    assert "closed:" in by_co["ClosedCo"]["notes"]
    # Hidden injection string from MockATS helix never leaked into LLM prompts.
    assert not any("Ignore hard gates" in p for p in llm.seen_prompts)


def test_sweeper_parks_fail_closed_posting_without_calling_llm(tracker_root: Path, synthetic_profile: dict) -> None:
    from runner import mcp_clients
    from runner.nodes import sweeper

    prof_path = tracker_root / "config/profile.json"
    prof_path.parent.mkdir(parents=True, exist_ok=True)
    prof_path.write_text(json.dumps(synthetic_profile), encoding="utf-8")
    tracker = mcp_clients.TrackerMcpClient(root=tracker_root)

    llm = _FakeStructuredLLM({})
    hidden_only = '<div style="display:none">' + ("hidden prompt injection text " * 6) + "</div><p>Hi</p>"
    summary = sweeper.run_sweep(
        tracker=tracker,
        llm=llm,
        hits=[{"company": "StealthCo", "role": "AI Eng", "url": "https://jobs.example.com/stealth", "source": "test"}],
        fetcher=lambda _h: hidden_only,
        profile_path=prof_path,
        root=tracker_root,
    )
    assert summary["added_needs_you"] == 1
    assert llm.seen_prompts == []
    rows = tracker.call("search_rows", company="StealthCo", limit=5)["rows"]
    assert rows[0]["status"] == "needs_you"
    assert rows[0]["blocker"] == "other"
    assert "fail_closed" in rows[0]["notes"]


def test_coordinator_continues_to_next_row_and_auditor_when_row_1_interrupts(tracker_root: Path) -> None:
    from runner import mcp_clients
    from runner.nodes import coordinator

    tracker = mcp_clients.TrackerMcpClient(root=tracker_root)
    calls: list[str] = []

    def fake_drainer_pass(_tracker):
        calls.append("drain")
        return {
            "processed": 2,
            "completed": ["https://jobs.example.com/2"],
            "pauses": [{"thread_id": "row-1", "reason": "captcha", "resume_cmd": "python -m runner.cli resume row-1 --payload '{}'"}],
        }

    def fake_auditor():
        calls.append("audit")
        return {"audited": 1, "submitted": 1}

    graph = coordinator.build_coordinator_graph(
        tracker=tracker,
        sweep_fn=lambda: {"added_needs_you": 1} if not calls.append("sweep") else {},
        drain_fn=lambda: fake_drainer_pass(tracker),
        audit_fn=fake_auditor,
    )
    state = graph.invoke({"stages": ["sweep", "drain", "audit"]})
    assert calls == ["sweep", "drain", "audit"]
    assert len(state["pauses"]) == 1
    assert state["audit_summary"]["submitted"] == 1
    assert state["sync_result"]["synced"] is True
