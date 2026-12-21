"""Tests for U5 sweeper and coordinator graph routing using MockATS and real tracker stdio."""
from __future__ import annotations

import json
import subprocess
import sys
import urllib.error
from pathlib import Path
from unittest import mock

import pytest

ROOT = Path(__file__).resolve().parent.parent.parent
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))
TRACKER_KEEPER_DIR = ROOT / ".agents/skills/tracker-keeper"
if str(TRACKER_KEEPER_DIR) not in sys.path:
    sys.path.insert(0, str(TRACKER_KEEPER_DIR))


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


class _PaginatedFakeTracker:
    def __init__(
        self,
        rows: list[dict],
        *,
        page_size: int = 50,
        echo_offset: bool = True,
        supports_keys_only: bool = True,
    ) -> None:
        self.rows = list(rows)
        self.page_size = page_size
        self.echo_offset = echo_offset
        self.supports_keys_only = supports_keys_only
        self.search_calls: list[dict] = []
        self.added: list[dict] = []

    def call(self, tool: str, **kwargs):
        if tool == "search_rows":
            self.search_calls.append(dict(kwargs))
            if kwargs.get("keys_only"):
                if not self.supports_keys_only:
                    # an older server rejects the unknown argument (additionalProperties False)
                    from runner.mcp_clients import TrackerToolError

                    raise TrackerToolError("search_rows: unexpected argument keys_only")
                from runner.nodes import sweeper

                return {"total": len(self.rows), "keys": [sweeper._row_key(r) for r in self.rows]}
            limit = min(int(kwargs.get("limit") or 20), self.page_size)
            offset = int(kwargs.get("offset") or 0)
            res = {"total": len(self.rows), "rows": self.rows[offset : offset + limit]}
            if self.echo_offset:
                res["offset"] = offset
            return res
        if tool == "add_row":
            self.added.append(dict(kwargs))
            return {"ok": True}
        raise AssertionError(f"unexpected tracker tool {tool!r}")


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


def test_sweeper_norm_url_and_row_key_match_sync_tracker() -> None:
    import sync_tracker
    from runner.nodes import sweeper

    urls = [
        "https://boards.greenhouse.io/acme/jobs/123/?utm_source=linkedin&gh_jid=999&ref=abc#apply",
        "https://boards.greenhouse.io/acme/job_app?for=acme&token=xyz&language=en",
        "https://jobs.ashbyhq.com/co?ashby_jid=42&b=2&a=1&source=board",
        "https://example.com/careers?req_id=R-7&foo=bar&gh_jid=11",
        "/jobs/role/?id=7&hl=en",
        "",
    ]
    for url in urls:
        assert sweeper._norm_url(url) == sync_tracker.norm_url(url), url

    for row in (
        {"url": urls[0], "company": "Acme", "role": "AI Eng"},
        {"url": "", "company": "  Acme   Labs ", "role": "Senior\tAI  Engineer"},
    ):
        kind, val = sync_tracker.dedupe_key(row)
        assert sweeper._row_key(row) == f"{kind}:{val}"


def test_sweeper_enabled_portals_skips_disabled(tmp_path: Path) -> None:
    from runner.nodes import sweeper

    for name, enabled in (("alpha-search", True), ("beta-search", False), ("no-cli-search", True)):
        pdir = tmp_path / ".agents/skills" / name
        pdir.mkdir(parents=True)
        (pdir / "SKILL.md").write_text(
            f"---\nname: {name}\nenabled: {'true' if enabled else 'false'}\n---\n",
            encoding="utf-8",
        )
        if name != "no-cli-search":
            cli = pdir / "cli/src/cli.ts"
            cli.parent.mkdir(parents=True)
            cli.write_text("// stub\n", encoding="utf-8")

    found = sweeper.enabled_portals(tmp_path)
    assert [p["name"] for p in found] == ["alpha-search"]


def test_sweeper_search_portal_cli_flags_formats_errors_and_timeout(tmp_path: Path) -> None:
    from runner.nodes import sweeper

    def _run_ok(payload: str, seen: list[list[str]]):
        def _inner(cmd, **kwargs):
            seen.append(list(cmd))
            assert kwargs.get("timeout") == 60
            return subprocess.CompletedProcess(cmd, 0, stdout=payload, stderr="")
        return _inner

    seen: list[list[str]] = []
    with mock.patch("runner.nodes.sweeper.subprocess.run", side_effect=_run_ok('[{"company":"A"}]', seen)):
        assert sweeper.search_portal_cli(tmp_path / "linkedin-search/cli/src/cli.ts", query="AI", location="Berlin, Germany", root=tmp_path) == [{"company": "A"}]
        assert "--location" in seen[-1] and "-q" in seen[-1] and "--jobage" in seen[-1]

    with mock.patch("runner.nodes.sweeper.subprocess.run", side_effect=_run_ok('{"jobs":[{"company":"B"}]}', seen)):
        assert sweeper.search_portal_cli(tmp_path / "freehire-search/cli/src/cli.ts", query="AI", location="Remote (EU)", root=tmp_path) == [{"company": "B"}]
        assert "--location" not in seen[-1]
        assert "--remote" in seen[-1] and "remote" in seen[-1]
        assert "--region" in seen[-1] and "eu" in seen[-1]

    with mock.patch("runner.nodes.sweeper.subprocess.run", side_effect=_run_ok('{"results":[{"company":"C"}]}', seen)):
        assert sweeper.search_portal_cli(tmp_path / "jobbank-search/cli/src/cli.ts", query="Python", location="Remote", root=tmp_path) == [{"company": "C"}]
        assert "--key" in seen[-1] and "--location" not in seen[-1]

    with mock.patch("runner.nodes.sweeper.subprocess.run", side_effect=_run_ok("[]", seen)):
        sweeper.search_portal_cli(tmp_path / "jobdanmark-search/cli/src/cli.ts", query="Python", location="Remote", root=tmp_path)
        assert "--text" in seen[-1] and "--location" not in seen[-1]
        sweeper.search_portal_cli(tmp_path / "jobindex-search/cli/src/cli.ts", query="Python", location="Remote", root=tmp_path)
        assert "-q" in seen[-1] and "--location" not in seen[-1]
        sweeper.search_portal_cli(tmp_path / "jobnet-search/cli/src/cli.ts", query="Python", location="Remote", root=tmp_path)
        assert "--search-string" in seen[-1] and "--location" not in seen[-1]

    with mock.patch("runner.nodes.sweeper.subprocess.run", return_value=subprocess.CompletedProcess([], 1, stdout="", stderr="boom")):
        with pytest.raises(RuntimeError, match="boom"):
            sweeper.search_portal_cli(tmp_path / "freehire-search/cli/src/cli.ts", query="AI", root=tmp_path)

    with mock.patch("runner.nodes.sweeper.subprocess.run", side_effect=subprocess.TimeoutExpired(cmd=["bun"], timeout=60)):
        with pytest.raises(RuntimeError, match="timed out"):
            sweeper.search_portal_cli(tmp_path / "freehire-search/cli/src/cli.ts", query="AI", root=tmp_path)


def test_sweeper_freehire_discovery_omits_descriptions_other_portals_unchanged() -> None:
    from runner.nodes import sweeper

    fh = sweeper._build_portal_search_args("freehire-search", query="AI", location="Remote (EU)", jobage=14, limit=20)
    assert "--no-description" in fh
    assert fh[fh.index("--limit") + 1] == "20"
    for portal in ("linkedin-search", "jobindex-search", "jobbank-search", "jobdanmark-search", "jobnet-search"):
        args = sweeper._build_portal_search_args(portal, query="AI", location="Remote", jobage=14, limit=20)
        assert "--no-description" not in args


def test_sweeper_default_queries_from_profile(tmp_path: Path) -> None:
    from runner.nodes import sweeper

    prof = tmp_path / "profile.json"
    prof.write_text(
        json.dumps(
            {
                "target_tracks": [
                    {"name": "Track A", "roles": ["AI Engineer", "Automation Engineer"]},
                    {"name": "Track B", "roles": ["ai engineer", "Solutions Engineer"]},
                ],
                "geo_preferences": {"tier1": ["Remote (EU)", "Berlin, Germany"]},
            }
        ),
        encoding="utf-8",
    )
    assert sweeper._default_queries(prof) == [
        ("AI Engineer", "Remote (EU)"),
        ("Automation Engineer", "Remote (EU)"),
        ("Solutions Engineer", "Remote (EU)"),
    ]


def test_sweeper_paginates_search_rows_over_50(tmp_path: Path, synthetic_profile: dict) -> None:
    from runner.nodes import sweeper

    prof_path = tmp_path / "config/profile.json"
    prof_path.parent.mkdir(parents=True)
    prof_path.write_text(json.dumps(synthetic_profile), encoding="utf-8")

    existing = [
        {"company": f"Co{i}", "role": "Engineer", "url": f"https://jobs.example.com/job-{i}"}
        for i in range(120)
    ]
    fake_tracker = _PaginatedFakeTracker(existing, page_size=50, echo_offset=True)
    llm = _FakeStructuredLLM({})
    fetcher = mock.MagicMock(return_value="<p>Valid posting with Python and Playwright requirements for 2 years experience.</p>")

    summary = sweeper.run_sweep(
        tracker=fake_tracker,
        llm=llm,
        hits=[
            {"company": "Co110", "role": "Engineer", "url": "https://jobs.example.com/job-110?ref=xyz", "source": "test"},
            {"company": "FreshCo", "role": "Engineer", "url": "https://jobs.example.com/job-999", "source": "test", "location": "Remote"},
        ],
        fetcher=fetcher,
        profile_path=prof_path,
        root=tmp_path,
    )
    # one keys_only call builds seen_keys for all 120 rows (no offset pagination)
    dedupe_calls = [c for c in fake_tracker.search_calls if c.get("keys_only")]
    assert len(dedupe_calls) == 1
    assert len(fake_tracker.search_calls) <= 2
    assert summary["duplicates"] == 1
    assert summary["added_needs_you"] == 1
    assert fetcher.call_count == 1


def test_sweeper_falls_back_to_pagination_on_server_without_keys_only(tmp_path: Path, synthetic_profile: dict) -> None:
    from runner.nodes import sweeper

    prof_path = tmp_path / "config/profile.json"
    prof_path.parent.mkdir(parents=True)
    prof_path.write_text(json.dumps(synthetic_profile), encoding="utf-8")

    existing = [
        {"company": f"Co{i}", "role": "Engineer", "url": f"https://jobs.example.com/job-{i}"}
        for i in range(120)
    ]
    fake_tracker = _PaginatedFakeTracker(existing, page_size=50, echo_offset=True, supports_keys_only=False)
    fetcher = mock.MagicMock(return_value="<p>Valid posting with Python and Playwright requirements for 2 years experience.</p>")

    summary = sweeper.run_sweep(
        tracker=fake_tracker,
        llm=_FakeStructuredLLM({}),
        hits=[
            {"company": "Co110", "role": "Engineer", "url": "https://jobs.example.com/job-110?ref=xyz", "source": "test"},
            {"company": "FreshCo", "role": "Engineer", "url": "https://jobs.example.com/job-999", "source": "test", "location": "Remote"},
        ],
        fetcher=fetcher,
        profile_path=prof_path,
        root=tmp_path,
    )
    assert [c.get("offset") for c in fake_tracker.search_calls if "offset" in c] == [50, 100]
    assert summary["duplicates"] == 1
    assert summary["added_needs_you"] == 1


def test_server_keys_only_matches_sweeper_row_key_on_real_tracker(tracker_root: Path) -> None:
    import sync_tracker
    from runner import mcp_clients
    from runner.nodes import sweeper

    def row(**fields: str) -> dict:
        base = {column: "" for column in sync_tracker.HEADER}
        base.update({"status": "needs_you", "blocker": "login", "source": "test", "date_added": "2026-10-02"})
        base.update(fields)
        return base

    sync_tracker.write_csv(
        tracker_root / "applications.csv",
        [
            row(company="Acme", role="AI Engineer", url="https://example.com/jobs/1/?utm_source=x&gh_jid=7#top"),
            row(company="  Gamma  Co ", role="Platform\tLead", url=""),
            row(company="GAMMA CO", role="platform lead", url=""),
            row(company="Delta", role="Data", url="HTTPS://Jobs.Example.org/d/3/?lang=en"),
        ],
    )
    tracker = mcp_clients.TrackerMcpClient(root=tracker_root)
    rows = tracker.call("search_rows", limit=50)["rows"]
    total = tracker.call("search_rows", limit=50)["total"]
    assert total == len(rows) == 4
    res = tracker.call("search_rows", keys_only=True)
    assert res["total"] == total
    assert res["keys"] == [sweeper._row_key(r) for r in rows]


def test_sweeper_login_required_reject_urlless_dupe_and_spa_empty_posting(
    tracker_root: Path, synthetic_profile: dict
) -> None:
    from runner import mcp_clients
    from runner.nodes import sweeper

    prof_path = tracker_root / "config/profile.json"
    prof_path.parent.mkdir(parents=True, exist_ok=True)
    prof_path.write_text(json.dumps(synthetic_profile), encoding="utf-8")
    tracker = mcp_clients.TrackerMcpClient(root=tracker_root)

    valid_body = "<html><body><h1>Role</h1><p>We are hiring a Python and Playwright engineer with 2 years experience building APIs and automations.</p></body></html>"
    llm = _FakeStructuredLLM(
        {
            "LoginCo": {"outcome": "login_required", "fit_score": 80, "reason": "account creation required"},
            "RejectCo": {"outcome": "reject", "fit_score": 20, "reason": "unrelated sales role"},
        }
    )
    hits = [
        {"company": "LoginCo", "role": "AI Engineer", "url": "https://jobs.example.com/login-1", "source": "test", "location": "Remote"},
        {"company": "RejectCo", "role": "Account Exec", "url": "https://jobs.example.com/reject-1", "source": "test", "location": "Remote"},
        {"company": "NoUrlCo", "role": "AI Engineer", "url": "", "source": "test", "location": "Remote"},
        {"company": "  nourlco  ", "role": "ai   engineer", "url": "", "source": "test", "location": "Remote"},
        {"company": "SpaCo", "role": "Frontend Eng", "url": "https://jobs.example.com/spa-1", "source": "test", "location": "Remote"},
    ]

    def _fetch(hit: dict) -> str:
        if "spa-1" in hit["url"]:
            return "<html><body><div id='root'></div></body></html>"
        return valid_body

    summary = sweeper.run_sweep(
        tracker=tracker,
        llm=llm,
        hits=hits,
        fetcher=_fetch,
        profile_path=prof_path,
        root=tracker_root,
    )
    assert summary["added_needs_you"] == 3  # LoginCo, NoUrlCo, SpaCo
    assert summary["skipped"] == 1  # RejectCo
    assert summary["duplicates"] == 1  # duplicate URL-less NoUrlCo

    rows = {r["company"]: r for r in tracker.call("search_rows", limit=20)["rows"]}
    assert rows["LoginCo"]["status"] == "needs_you"
    assert rows["LoginCo"]["blocker"] == "login"
    assert rows["RejectCo"]["status"] == "skipped"
    assert rows["RejectCo"]["notes"].startswith("not_a_fit:")
    assert rows["SpaCo"]["status"] == "needs_you"
    assert rows["SpaCo"]["blocker"] == "other"
    assert "browser fetch" in rows["SpaCo"]["notes"].lower()


def test_sweeper_isolates_per_hit_fetch_errors_and_server_duplicate(
    tracker_root: Path, synthetic_profile: dict
) -> None:
    from runner import mcp_clients
    from runner.nodes import sweeper

    prof_path = tracker_root / "config/profile.json"
    prof_path.parent.mkdir(parents=True, exist_ok=True)
    prof_path.write_text(json.dumps(synthetic_profile), encoding="utf-8")
    tracker = mcp_clients.TrackerMcpClient(root=tracker_root)

    valid_body = "<html><body><h1>Role</h1><p>Python and Playwright automation engineer role with 2 years experience in EU.</p></body></html>"

    def _fetch(hit: dict) -> str:
        if "dead" in hit["url"]:
            raise urllib.error.URLError("404 not found")
        return valid_body

    summary = sweeper.run_sweep(
        tracker=tracker,
        llm=_FakeStructuredLLM({}),
        hits=[
            {"company": "DeadCo", "role": "AI Eng", "url": "https://jobs.example.com/dead", "source": "test"},
            {"company": "LiveCo", "role": "AI Eng", "url": "https://jobs.example.com/live", "source": "test", "location": "Remote"},
        ],
        fetcher=_fetch,
        profile_path=prof_path,
        root=tracker_root,
    )
    assert summary["errors"] == 1
    assert summary["added_needs_you"] == 1

    # Server-side duplicate error in _add_row_dedupe_safe increments duplicates rather than raising.
    dup_summary = {"duplicates": 0, "added_needs_you": 0, "skipped": 0, "errors": 0}
    seen: set[str] = set()
    sweeper._add_row_dedupe_safe(
        tracker,
        dup_summary,
        seen,
        "url:https://jobs.example.com/live",
        {
            "company": "LiveCo",
            "role": "AI Eng",
            "url": "https://jobs.example.com/live",
            "source": "test",
            "status": "needs_you",
            "blocker": "other",
            "notes": "dup test",
            "actor": "sweeper",
        },
    )
    assert dup_summary["duplicates"] == 1
    assert dup_summary["errors"] == 0


def test_sweeper_browser_only_hits_and_framed_metadata(
    tracker_root: Path, mock_ats, synthetic_profile: dict
) -> None:
    from runner import mcp_clients
    from runner.nodes import sweeper

    prof_path = tracker_root / "config/profile.json"
    prof_path.parent.mkdir(parents=True, exist_ok=True)
    prof_path.write_text(json.dumps(synthetic_profile), encoding="utf-8")
    tracker = mcp_clients.TrackerMcpClient(root=tracker_root)
    llm = _FakeStructuredLLM({})

    # Without CDP, browser_only hits park as needs_you/other without plain HTTP fetch.
    fetcher = mock.MagicMock(side_effect=AssertionError("plain fetcher must not be called for browser_only"))
    res_no_cdp = sweeper.run_sweep(
        tracker=tracker,
        llm=llm,
        hits=[{"company": "BoardNoCdp", "role": "AI Eng", "url": "https://board.example.com/1", "source": "board", "browser_only": True}],
        fetcher=fetcher,
        profile_path=prof_path,
        root=tracker_root,
        cdp=None,
    )
    assert res_no_cdp["added_needs_you"] == 1
    assert fetcher.call_count == 0

    # With CDP, navigate_page and take_snapshot run under acquire_browser_slot, and hit metadata is framed.
    fake_cdp = mock.MagicMock()

    def _cdp_call(tool: str, args: dict):
        if tool == "take_snapshot":
            return {"text": 'uid=1_0 RootWebArea "AI Eng"\n  uid=1_1 heading "AI Eng" level="1"\n  uid=1_2 "Python and Playwright engineer with 2 years experience in Remote EU."'}
        return {"ok": True}

    fake_cdp.call_tool.side_effect = _cdp_call
    res_cdp = sweeper.run_sweep(
        tracker=tracker,
        llm=llm,
        hits=[{"company": "BoardWithCdp", "role": "AI Eng", "url": "https://board.example.com/2", "source": "board", "location": "Remote", "browser_only": True}],
        fetcher=fetcher,
        profile_path=prof_path,
        root=tracker_root,
        cdp=fake_cdp,
        cdp_url=mock_ats.base,
    )
    assert res_cdp["added_needs_you"] == 1
    called_tools = [c.args[0] for c in fake_cdp.call_tool.call_args_list]
    assert called_tools == ["navigate_page", "take_snapshot"]
    assert llm.seen_prompts and 'source="portal-hit"' in llm.seen_prompts[-1]

    # When CDP is unreachable, park cleanly as needs_you/other.
    res_unreach = sweeper.run_sweep(
        tracker=tracker,
        llm=llm,
        hits=[{"company": "BoardUnreach", "role": "AI Eng", "url": "https://board.example.com/3", "source": "board", "browser_only": True}],
        fetcher=fetcher,
        profile_path=prof_path,
        root=tracker_root,
        cdp=fake_cdp,
        cdp_url="http://127.0.0.1:1",
    )
    assert res_unreach["added_needs_you"] == 1
    rows = {r["company"]: r for r in tracker.call("search_rows", limit=20)["rows"]}
    assert "unavailable" in rows["BoardUnreach"]["notes"].lower()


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


def test_browser_only_fetch_falls_back_to_screenshot_transcription(tracker_root) -> None:
    from runner.mcp_clients import McpUnavailableError
    from runner.nodes import sweeper

    class Cdp:
        def __init__(self) -> None:
            self.calls: list[str] = []

        def call_tool(self, name, args=None):
            self.calls.append(name)
            if name == "take_snapshot":
                raise McpUnavailableError("chrome-devtools tool 'take_snapshot' error: page crashed")
            if name == "take_screenshot":
                from pathlib import Path

                Path(args["filePath"]).write_bytes(b"\x89PNG\r\n")
            return {"ok": True}

    class VisionLLM:
        def with_structured_output(self, schema):
            return self

        def invoke(self, messages):
            assert messages[-1]["content"][1]["type"] == "image_url"
            return {"text": "AI Engineer, Remote EU. Python required."}

    cdp = Cdp()
    hit = {"url": "https://board.example.com/9"}
    text = sweeper._fetch_via_browser(hit, cdp=cdp, cdp_url=None, root=tracker_root, env_cfg=None, llm=VisionLLM())
    assert "AI Engineer" in text and "take_screenshot" in cdp.calls
    # without an LLM there is nothing to read the picture: the original error semantics are kept
    import pytest

    with pytest.raises(McpUnavailableError):
        sweeper._fetch_via_browser(hit, cdp=Cdp(), cdp_url=None, root=tracker_root, env_cfg=None)
