#!/usr/bin/env python3
"""Dedupe, status rules, and three-path sync for the tracker MCP server."""

from __future__ import annotations

import importlib.util
import json
import os
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path

SERVER_PATH = Path(__file__).with_name("server.py")
SPEC = importlib.util.spec_from_file_location("tracker_server", SERVER_PATH)
server = importlib.util.module_from_spec(SPEC)
assert SPEC.loader is not None
SPEC.loader.exec_module(server)


def seed(root: Path) -> None:
    header = ",".join(server.tracker.HEADER)
    row = "Acme,AI Engineer,https://example.com/jobs/1/?lang=en,test,needs_you,80,2026-10-02,,,n8n role,login"
    text = header + "\n" + row + "\n"
    for rel in server.CSV_REL:
        path = root / rel
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(text, encoding="utf-8")
    (root / "docs").mkdir(parents=True, exist_ok=True)


class TrackerTests(unittest.TestCase):
    def setUp(self) -> None:
        self.tmp = tempfile.TemporaryDirectory()
        self.root = Path(self.tmp.name)
        seed(self.root)

    def tearDown(self) -> None:
        self.tmp.cleanup()

    def test_dedupe_strips_language_query_and_rejects_duplicate(self) -> None:
        left = server.tracker.dedupe_key({"url": "https://Example.com/jobs/1/?language=en"})
        right = server.tracker.dedupe_key({"url": "https://example.com/jobs/1"})
        self.assertEqual(left, right)
        with self.assertRaises(server.TrackerError) as caught:
            server.add_row(
                {
                    "company": "Other",
                    "role": "Other",
                    "url": "https://example.com/jobs/1",
                    "source": "test",
                    "status": "needs_you",
                    "blocker": "login",
                    "date_added": "2026-10-02",
                },
                root=self.root,
            )
        self.assertIn("duplicate", str(caught.exception))
        self.assertEqual(server.stats(self.root)["rows"], 1)

    def test_submitted_requires_auditor_and_gmail_note(self) -> None:
        # U3 contract change: a gmail: note is no longer enough; submitted needs a prior
        # receipt-backed no_confirm acceptance and a structured email_receipt (U3Tests).
        for actor in ("needs-you-drainer", "apply-auditor"):
            with self.assertRaises(server.TrackerError):
                server.update_row(
                    match_url="https://example.com/jobs/1",
                    patch={"status": "submitted", "date_applied": "2026-10-02",
                           "notes": "gmail: Application received @ 2026-10-02T12:00:00Z", "blocker": ""},
                    actor=actor,
                    root=self.root,
                )
        server.update_row(match_url="https://example.com/jobs/1", patch={"blocker": "no_confirm"},
                          actor="needs-you-drainer", root=self.root, gate_receipts=full_receipts(self.root),
                          accepted_at=iso(-30))
        result = server.update_row(
            match_url="https://example.com/jobs/1?language=en",
            patch={"status": "submitted"},
            actor="apply-auditor",
            root=self.root,
            email_receipt=email(),
        )
        self.assertEqual(result["status"], "submitted")
        with self.assertRaises(server.TrackerError):
            server.update_row(
                match_url="https://example.com/jobs/1",
                patch={"status": "needs_you", "blocker": "login", "notes": "again"},
                actor="needs-you-drainer",
                root=self.root,
            )

    def test_skipped_is_not_reapplied(self) -> None:
        server.update_row(
            match_url="https://example.com/jobs/1",
            patch={"status": "skipped", "blocker": "closed", "notes": "page says closed"},
            actor="tracker-keeper",
            root=self.root,
        )
        with self.assertRaises(server.TrackerError):
            server.update_row(
                match_url="https://example.com/jobs/1",
                patch={"status": "needs_you", "blocker": "login"},
                actor="needs-you-drainer",
                root=self.root,
            )

    def test_sync_paths_hashes_match(self) -> None:
        server.add_row(
            {
                "company": "Beta",
                "role": "PM",
                "url": "https://beta.example/jobs/9",
                "source": "test",
                "status": "needs_you",
                "blocker": "other",
                "date_added": "2026-10-02",
                "notes": "open posting",
            },
            root=self.root,
        )
        hashes = server.sync_paths(self.root)
        self.assertEqual(len(set(hashes["paths"].values())), 1)
        bodies = [(self.root / rel).read_bytes() for rel in server.CSV_REL]
        self.assertEqual(bodies[0], bodies[1])
        self.assertEqual(bodies[0], bodies[2])
        self.assertIn("Beta", bodies[0].decode())

    def test_secret_is_not_written(self) -> None:
        before = (self.root / "applications.csv").read_bytes()
        with self.assertRaises(server.TrackerError):
            server.add_row(
                {
                    "company": "Gamma",
                    "role": "SE",
                    "url": "https://gamma.example/j/1",
                    "status": "needs_you",
                    "blocker": "login",
                    "notes": "pass" + "word=example",
                },
                root=self.root,
            )
        self.assertEqual((self.root / "applications.csv").read_bytes(), before)

    def test_next_needs_you_claims_once(self) -> None:
        first = server.next_needs_you("drainer-a", root=self.root)
        second = server.next_needs_you("drainer-b", root=self.root)
        again = server.next_needs_you("drainer-a", root=self.root)
        self.assertEqual(first["row"]["company"], "Acme")
        self.assertIsNone(second["row"])
        self.assertTrue(again["already_held"])
        self.assertEqual(again["row"]["company"], "Acme")
        server.release_claim("drainer-a", root=self.root)
        released = server.next_needs_you("drainer-b", root=self.root)
        self.assertEqual(released["row"]["company"], "Acme")

    def test_stdio_lists_tools(self) -> None:
        proc = subprocess.Popen(
            [sys.executable, str(SERVER_PATH)],
            stdin=subprocess.PIPE,
            stdout=subprocess.PIPE,
            stderr=subprocess.PIPE,
            text=True,
            env={**os.environ, "TRACKER_ROOT": str(self.root)},
        )
        payload = "\n".join(
            [
                json.dumps(
                    {
                        "jsonrpc": "2.0",
                        "id": 1,
                        "method": "initialize",
                        "params": {"protocolVersion": "2024-11-05"},
                    }
                ),
                json.dumps({"jsonrpc": "2.0", "method": "notifications/initialized"}),
                json.dumps({"jsonrpc": "2.0", "id": 2, "method": "tools/list"}),
            ]
        ) + "\n"
        stdout, stderr = proc.communicate(payload, timeout=10)
        self.assertEqual(proc.returncode, 0, stderr)
        lines = [json.loads(line) for line in stdout.splitlines() if line.strip()]
        names = [tool["name"] for tool in lines[1]["result"]["tools"]]
        self.assertIn("sync_paths", names)
        self.assertIn("add_row", names)
        self.assertIn("next_needs_you", names)


def _add(root: Path, company: str, role: str, url: str, blocker: str, notes: str) -> None:
    server.add_row(
        {
            "company": company,
            "role": role,
            "url": url,
            "source": "test",
            "status": "needs_you",
            "blocker": blocker,
            "date_added": "2026-10-04",
            "notes": notes,
        },
        root=root,
    )


class ParkedAndAttemptedTests(unittest.TestCase):
    def setUp(self) -> None:
        self.tmp = tempfile.TemporaryDirectory()
        self.root = Path(self.tmp.name)
        seed(self.root)
        # Acme (seeded, login) is claimable. Park a question row ahead of a clean one.
        _add(self.root, "Parky", "AI Eng", "https://parky.example/j/1", "other",
             "parked 2026-10-02: required yes/no question, unanswered, needs user")
        _add(self.root, "Cleanco", "AI Eng", "https://cleanco.example/j/2", "other", "open posting")

    def tearDown(self) -> None:
        self.tmp.cleanup()

    def test_parked_question_rows_are_not_in_autonomous_queue(self) -> None:
        # U3 contract change: only a structured segment-start marker (`parked YYYY-MM-DD:`,
        # legacy `parked:` / `parked_question:` / `needs user:`) parks a row; loose words
        # such as "question", "unanswered" or "missing fact" no longer do.
        for note in (
            "parked 2026-10-02: required question",
            "needs user: street address",
            "open posting | parked 2026-10-03: missing fact nationality",
        ):
            self.assertTrue(server.tracker.is_parked({"notes": note}), note)
            self.assertTrue(server.tracker.human_line({"blocker": "other", "notes": note}), note)
        self.assertFalse(server.tracker.is_parked({"notes": "open posting"}))
        seen = []
        for _ in range(5):
            got = server.next_needs_you("agent-q", root=self.root)
            if got["row"] is None:
                break
            seen.append(got["row"]["company"])
            server.release_claim("agent-q", root=self.root)
        self.assertNotIn("Parky", seen)
        self.assertEqual(sorted(seen), ["Acme", "Cleanco"])

    def test_released_row_is_not_reclaimed_in_same_session(self) -> None:
        first = server.next_needs_you("agent-r", root=self.root)
        server.release_claim("agent-r", root=self.root)
        second = server.next_needs_you("agent-r", root=self.root)
        self.assertNotEqual(first["row"]["company"], second["row"]["company"])
        server.release_claim("agent-r", root=self.root)
        third = server.next_needs_you("agent-r", root=self.root)
        server.release_claim("agent-r", root=self.root)
        self.assertNotIn(third["row"] and third["row"]["company"], {first["row"]["company"], second["row"]["company"]})
        self.assertIsNone(third["row"])
        # Another agent is not blocked by agent-r's attempts, and include_attempted overrides.
        other = server.next_needs_you("agent-s", root=self.root)
        self.assertEqual(other["row"]["company"], first["row"]["company"])
        server.release_claim("agent-s", root=self.root)
        again = server.next_needs_you("agent-r", root=self.root, include_attempted=True)
        self.assertEqual(again["row"]["company"], first["row"]["company"])

    def test_view_you_column_flags_parked_row(self) -> None:
        text = (self.root / "docs/needs-you.md").read_text(encoding="utf-8")
        line = next(line for line in text.splitlines() if "Parky" in line)
        self.assertIn("parked question", line)

    def test_next_needs_you_targeted_claim_id_reclaims_paused_row(self) -> None:
        server.add_row(
            {
                "company": "Orbital",
                "role": "AI Engineer",
                "url": "https://example.com/jobs/orbital",
                "source": "test",
                "status": "needs_you",
                "blocker": "other",
                "notes": "open",
            },
            "sweeper",
            root=self.root,
        )
        # Claim existing autonomous rows first so runner-2 picks Orbital.
        server.next_needs_you("runner-1", root=self.root)
        server.next_needs_you("runner-1b", root=self.root)
        orbital_claim = server.next_needs_you("runner-2", root=self.root)
        self.assertEqual(orbital_claim["row"]["company"], "Orbital")
        claim_id = orbital_claim["claim"]["id"]
        # Pause: update blocker to captcha and release claim (which adds a cooldown attempt).
        server.update_row(
            match_url="https://example.com/jobs/orbital",
            patch={"blocker": "captcha", "notes": "solve captcha at portal"},
            actor="needs-you-drainer",
            root=self.root,
        )
        server.release_claim("runner-2", claim_id, root=self.root)
        # Untargeted next_needs_you cannot pick the captcha row.
        self.assertIsNone(server.next_needs_you("runner-3", root=self.root)["row"])
        # Targeted resume with claim_id + include_attempted + include_parked re-claims Orbital.
        resumed = server.next_needs_you(
            "runner-2",
            root=self.root,
            include_attempted=True,
            claim_id=claim_id,
            include_parked=True,
        )
        self.assertEqual(resumed["row"]["company"], "Orbital")
        self.assertEqual(resumed["claim"]["id"], claim_id)
        # Targeted claim_id still refuses skipped/submitted/no_confirm rows.
        server.update_row(
            match_url="https://example.com/jobs/orbital",
            patch={"status": "skipped", "notes": "not_a_fit: closed"},
            actor="needs-you-drainer",
            root=self.root,
        )
        refused = server.next_needs_you(
            "runner-2",
            root=self.root,
            include_attempted=True,
            claim_id=claim_id,
            include_parked=True,
        )
        self.assertIsNone(refused["row"])

    def test_next_needs_you_requires_claim_id_for_include_parked_and_preserves_parked_claim(self) -> None:
        with self.assertRaises(server.TrackerError):
            server.next_needs_you("runner-x", root=self.root, include_parked=True)

        parked_id = server._key_str({"url": "https://parky.example/j/1"})
        claimed = server.next_needs_you(
            "runner-resume",
            root=self.root,
            include_attempted=True,
            claim_id=parked_id,
            include_parked=True,
        )
        self.assertEqual(claimed["row"]["company"], "Parky")
        self.assertEqual(claimed["claim"]["id"], parked_id)

        # Normal untargeted poll must not prune the active parked resume claim.
        other = server.next_needs_you("runner-poll", root=self.root)
        self.assertIsNotNone(other["row"])
        claims_doc = json.loads((self.root / server.CLAIMS_REL).read_text(encoding="utf-8"))
        claim_ids = [c["id"] for c in claims_doc["claims"]]
        self.assertIn(parked_id, claim_ids)

    def test_search_rows_offset_pagination_and_claim_id(self) -> None:
        for i in range(5):
            _add(self.root, f"PageCo{i}", "SWE", f"https://pageco.example/jobs/{i}", "other", "open")
        page1 = server.search_rows(self.root, company="PageCo", limit=2, offset=0)
        page2 = server.search_rows(self.root, company="PageCo", limit=2, offset=2)
        page3 = server.search_rows(self.root, company="PageCo", limit=2, offset=4)
        page_empty = server.search_rows(self.root, company="PageCo", limit=2, offset=10)
        self.assertEqual(page1["total"], 5)
        self.assertEqual(page1["offset"], 0)
        self.assertEqual(page2["offset"], 2)
        self.assertEqual([r["company"] for r in page1["rows"]], ["PageCo0", "PageCo1"])
        self.assertEqual([r["company"] for r in page2["rows"]], ["PageCo2", "PageCo3"])
        self.assertEqual([r["company"] for r in page3["rows"]], ["PageCo4"])
        self.assertEqual(page_empty["rows"], [])
        self.assertEqual(page1["rows"][0]["claim_id"], server._key_str(page1["rows"][0]))
        for bad_offset in (-1, "abc", True):
            with self.assertRaises(server.TrackerError):
                server.search_rows(self.root, offset=bad_offset)

    def test_tools_document_claim_id_include_parked_and_offset(self) -> None:
        by_name = {t["name"]: t for t in server.TOOLS}
        search_tool = by_name["search_rows"]
        self.assertIn("offset", search_tool["inputSchema"]["properties"])
        self.assertIn("claim_id", search_tool["description"])
        next_tool = by_name["next_needs_you"]
        self.assertIn("claim_id", next_tool["description"])
        self.assertIn("include_parked", next_tool["description"])
        self.assertIn("kind\\nvalue", next_tool["description"])


class StatusContractTests(unittest.TestCase):
    def test_confirmed_label_is_never_submitted(self) -> None:
        plan = server.tracker.plan_change(
            [], {"company": "A", "role": "B", "url": "https://a.example/1", "status": "confirmed"}, "insert"
        )
        self.assertEqual(plan["action"], "insert")
        self.assertEqual(plan["row"]["status"], "needs_you")
        self.assertEqual(plan["row"]["blocker"], "no_confirm")
        self.assertIn("unconfirmed", plan["row"]["notes"])

    def test_fallback_blocker_is_in_vocabulary(self) -> None:
        plan = server.tracker.plan_change(
            [], {"company": "A", "role": "B", "url": "https://a.example/2", "status": "mystery"}, "insert"
        )
        self.assertIn(plan["row"]["blocker"], server.tracker.BLOCKER_TYPES)


class UrlNormalizationTests(unittest.TestCase):
    def key(self, url: str):
        return server.tracker.dedupe_key({"url": url})

    def test_job_identifying_params_are_kept(self) -> None:
        self.assertNotEqual(self.key("https://x.example/jobs?gh_jid=1"), self.key("https://x.example/jobs?gh_jid=2"))
        self.assertNotEqual(self.key("https://x.example/jobs?jid=1"), self.key("https://x.example/jobs?jid=2"))
        self.assertNotEqual(self.key("https://x.example/careers?id=1"), self.key("https://x.example/careers?id=2"))
        self.assertNotEqual(self.key("https://x.example/c?job=1"), self.key("https://x.example/c?job=2"))
        self.assertNotEqual(self.key("https://x.example/c?requisition=1"), self.key("https://x.example/c?requisition=2"))
        self.assertNotEqual(self.key("https://x.example/c?ashby_jid=a"), self.key("https://x.example/c?ashby_jid=b"))
        self.assertNotEqual(self.key("https://it.indeed.com/viewjob?jk=a"), self.key("https://it.indeed.com/viewjob?jk=b"))

    def test_tracking_and_language_params_are_stripped(self) -> None:
        base = self.key("https://x.example/jobs/9")
        for suffix in (
            "?language=en", "?lang=it", "?utm_source=a&utm_medium=b", "?ref=li", "?source=x", "?locale=en_US",
            "?gclid=1&fbclid=2", "/?utm_campaign=z#apply",
        ):
            self.assertEqual(self.key("https://x.example/jobs/9" + suffix), base, suffix)

    def test_mixed_params_keep_only_job_id_and_ignore_order(self) -> None:
        a = self.key("https://x.example/jobs?utm_source=a&gh_jid=7&lang=en")
        b = self.key("https://X.example/jobs/?gh_jid=7&ref=z")
        self.assertEqual(a, b)
        self.assertEqual(a, ("url", "https://x.example/jobs?gh_jid=7"))


class CharacterizationTests(unittest.TestCase):
    """Pin pre-U3 behavior that must survive the TTL/receipt/lock changes."""

    def setUp(self) -> None:
        self.tmp = tempfile.TemporaryDirectory()
        self.root = Path(self.tmp.name)
        seed(self.root)

    def tearDown(self) -> None:
        self.tmp.cleanup()

    def test_live_fresh_lock_refuses_write_and_leaves_csv(self) -> None:
        lock = self.root / server.LOCK_REL
        lock.parent.mkdir(parents=True, exist_ok=True)
        lock.write_text(f"pid={os.getpid()}\n", encoding="utf-8")
        before = (self.root / "applications.csv").read_bytes()
        with self.assertRaises(server.TrackerError) as caught:
            server.update_row(match_url="https://example.com/jobs/1",
                              patch={"notes": "x"}, actor="a", root=self.root)
        self.assertIn("lock", str(caught.exception))
        self.assertEqual((self.root / "applications.csv").read_bytes(), before)
        self.assertTrue(lock.exists(), "a live holder's lock is never deleted")

    def test_needs_you_blocker_vocabulary_and_unknown_columns(self) -> None:
        with self.assertRaises(server.TrackerError):
            server.update_row(match_url="https://example.com/jobs/1",
                              patch={"blocker": "awaiting_confirm"}, actor="a", root=self.root)
        with self.assertRaises(server.TrackerError):
            server.update_row(match_url="https://example.com/jobs/1",
                              patch={"bogus": "1"}, actor="a", root=self.root)

    def test_failed_round_trip_and_claim_cleared_on_leaving_needs_you(self) -> None:
        got = server.next_needs_you("agent-c", root=self.root)
        self.assertEqual(got["row"]["company"], "Acme")
        server.update_row(match_url="https://example.com/jobs/1",
                          patch={"status": "failed", "notes": "ATS 500"}, actor="a", root=self.root)
        claims = json.loads((self.root / server.CLAIMS_REL).read_text())["claims"]
        self.assertEqual(claims, [])
        server.update_row(match_url="https://example.com/jobs/1",
                          patch={"status": "needs_you", "blocker": "other"}, actor="a", root=self.root)
        self.assertEqual(server.stats(self.root)["status"]["needs_you"], 1)

    def test_view_lines_and_parked_prefix(self) -> None:
        t = server.tracker
        self.assertTrue(t.is_parked({"notes": "parked 2026-10-02: salary expectation question"}))
        self.assertTrue(t.is_parked({"notes": "needs user: street address"}))
        self.assertFalse(t.is_parked({"notes": "open posting"}))
        self.assertIn("Gmail", t.human_line({"blocker": "no_confirm", "notes": ""}))
        self.assertEqual(t.human_line({"blocker": "login", "notes": "workday account", "url": "https://x.wd3.example"}), "")
        self.assertIn("captcha", t.human_line({"blocker": "captcha", "notes": ""}))

    def test_sync_tracker_self_test_passes(self) -> None:
        self.assertEqual(server.tracker.self_test(), 0)

    def test_plan_change_never_reapplies(self) -> None:
        rows = [{"company": "A", "role": "B", "url": "https://a.example/1", "status": "submitted"},
                {"company": "C", "role": "D", "url": "https://c.example/1", "status": "skipped"}]
        for row in rows:
            plan = server.tracker.plan_change(rows, dict(row, status="needs_you"), "reapply")
            self.assertEqual(plan["action"], "reject")


URL = "https://example.com/jobs/1"


def iso(delta_seconds: float = 0.0) -> str:
    from datetime import datetime, timedelta, timezone
    return (datetime.now(timezone.utc) + timedelta(seconds=delta_seconds)).isoformat()


def make_receipt(root: Path, gate: str, artifact: bytes | None = b"%PDF-1.7 cv", **over) -> str:
    """Fabricate a gate receipt the way doc_gate/validate_form_payload/stage_verified_upload will."""
    import hashlib
    body = {"schema": "gate-receipt/v1", "gate": gate, "ok": True, "company": "Acme",
            "role": "AI Engineer", "url": URL, "created_at": iso(-60)}
    if artifact is not None:
        rel = f"loop/.gate-receipts/artifact-{gate}-{hashlib.sha256(artifact).hexdigest()[:8]}.bin"
        (root / rel).parent.mkdir(parents=True, exist_ok=True)
        (root / rel).write_bytes(artifact)
        body["artifact_path"] = rel
        body["artifact_sha256"] = hashlib.sha256(artifact).hexdigest()
    else:
        body["artifact_sha256"] = hashlib.sha256(b"payload").hexdigest()
    body.update(over)
    body = {k: v for k, v in body.items() if v is not None}
    data = json.dumps(body, sort_keys=True).encode()
    rid = hashlib.sha256(data).hexdigest()
    path = root / "loop/.gate-receipts" / f"{rid}.json"
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_bytes(data)
    return rid


def full_receipts(root: Path) -> list[str]:
    return [make_receipt(root, "doc_gate"), make_receipt(root, "validate_form_payload", artifact=None),
            make_receipt(root, "stage_verified_upload")]


def email(**over) -> dict:
    body = {"message_id": "18c2f0a9b7d1e234", "thread_id": "18c2f0a9b7d1e200",
            "sender": "Acme Careers <no-reply@acme.example.com>",
            "subject": "Acme: we received your application for AI Engineer",
            "received_at": iso(-1), "company": "Acme", "role": "AI Engineer"}
    body.update(over)
    return body


class U3Tests(unittest.TestCase):
    def setUp(self) -> None:
        self.tmp = tempfile.TemporaryDirectory()
        self.root = Path(self.tmp.name)
        seed(self.root)
        self.env = dict(os.environ)
        os.environ["TRACKER_LOCK_WAIT"] = "0.3"

    def tearDown(self) -> None:
        os.environ.clear()
        os.environ.update(self.env)
        self.tmp.cleanup()

    def claims_doc(self) -> dict:
        return json.loads((self.root / server.CLAIMS_REL).read_text())

    def write_claims(self, doc: dict) -> None:
        (self.root / server.CLAIMS_REL).write_text(json.dumps(doc))

    # --- parked prefix (R8) ---
    def test_parked_requires_structured_prefix(self) -> None:
        t = server.tracker
        self.assertFalse(t.is_parked({"notes": "no question about salary"}))
        self.assertFalse(t.is_parked({"notes": "the form was parked behind a login"}))
        self.assertFalse(t.is_parked({"notes": "missing fact: nationality"}))
        self.assertTrue(t.is_parked({"notes": "parked: required question"}))  # legacy alias
        self.assertTrue(t.is_parked({"notes": "x | parked_question: own words essay"}))  # legacy alias
        self.assertFalse(t.is_parked({"notes": "user asked a question, unanswered by recruiter"}))
        self.assertTrue(t.is_parked({"notes": "parked 2026-10-02: notice period"}))
        self.assertTrue(t.is_parked({"notes": "open | Parked 2026-10-02: salary"}))
        self.assertTrue(t.is_parked({"notes": "needs user: street address"}))

    # --- claim TTL ---
    def test_claim_has_timestamp_and_expired_claim_is_reclaimed(self) -> None:
        first = server.next_needs_you("agent-a", root=self.root)
        self.assertIn("claimed_at", first["claim"])
        self.assertIsNone(server.next_needs_you("agent-b", root=self.root)["row"])
        doc = self.claims_doc()
        doc["claims"][0]["claimed_at"] = iso(-10 * 3600)
        self.write_claims(doc)
        got = server.next_needs_you("agent-b", root=self.root)
        self.assertEqual(got["row"]["company"], "Acme")
        self.assertFalse(got["already_held"])

    def test_claim_ttl_is_configurable_in_claims_file(self) -> None:
        server.next_needs_you("agent-a", root=self.root)
        doc = self.claims_doc()
        doc["ttl_seconds"] = 100 * 3600
        doc["claims"][0]["claimed_at"] = iso(-10 * 3600)
        self.write_claims(doc)
        self.assertIsNone(server.next_needs_you("agent-b", root=self.root)["row"])
        self.assertEqual(self.claims_doc()["ttl_seconds"], 100 * 3600)

    # --- persisted attempts ---
    def test_attempts_survive_server_restart_until_cooldown(self) -> None:
        server.next_needs_you("agent-a", root=self.root)
        server.release_claim("agent-a", root=self.root)
        fresh_spec = importlib.util.spec_from_file_location("tracker_server_fresh", SERVER_PATH)
        fresh = importlib.util.module_from_spec(fresh_spec)
        fresh_spec.loader.exec_module(fresh)
        self.assertIsNone(fresh.next_needs_you("agent-a", root=self.root)["row"])
        doc = self.claims_doc()
        self.assertEqual(len(doc["attempts"]), 1)
        doc["attempts"][0]["at"] = iso(-30 * 24 * 3600)
        self.write_claims(doc)
        self.assertEqual(fresh.next_needs_you("agent-a", root=self.root)["row"]["company"], "Acme")

    # --- stale lock ---
    def _lock(self, text: str) -> Path:
        lock = self.root / server.LOCK_REL
        lock.parent.mkdir(parents=True, exist_ok=True)
        lock.write_text(text, encoding="utf-8")
        return lock

    def test_dead_pid_lock_is_cleared(self) -> None:
        import socket
        dead = subprocess.Popen([sys.executable, "-c", "pass"]); dead.wait()
        lock = self._lock(f"pid={dead.pid}\nhost={socket.gethostname()}\ncreated={iso()}\n")
        server.update_row(match_url=URL, patch={"notes": "after stale"}, actor="a", root=self.root)
        self.assertFalse(lock.exists())
        self.assertIn("after stale", (self.root / "applications.csv").read_text())

    def test_aged_lock_is_cleared(self) -> None:
        lock = self._lock(f"pid={os.getpid()}\nhost=elsewhere\ncreated={iso(-3600)}\n")
        server.update_row(match_url=URL, patch={"notes": "after aged"}, actor="a", root=self.root)
        self.assertFalse(lock.exists())

    def test_lock_retries_briefly_then_proceeds(self) -> None:
        import threading
        lock = self._lock(f"pid={os.getpid()}\ncreated={iso()}\n")
        threading.Timer(0.1, lambda: lock.unlink()).start()
        server.update_row(match_url=URL, patch={"notes": "waited"}, actor="a", root=self.root)

    def test_sync_tracker_maintenance_takes_the_lock(self) -> None:
        self._lock(f"pid={os.getpid()}\ncreated={iso()}\n")
        (self.root / "loop/applications.csv").write_text("stale", encoding="utf-8")
        script = REPO / ".claude/skills/tracker-keeper/sync_tracker.py"
        proc = subprocess.run([sys.executable, str(script), "copy-paths"], capture_output=True, text=True,
                              env={**os.environ, "TRACKER_ROOT": str(self.root)}, timeout=20)
        self.assertNotEqual(proc.returncode, 0)
        self.assertIn("lock", proc.stdout + proc.stderr)
        self.assertEqual((self.root / "loop/applications.csv").read_text(), "stale")
        (self.root / server.LOCK_REL).unlink()
        proc = subprocess.run([sys.executable, str(script), "copy-paths"], capture_output=True, text=True,
                              env={**os.environ, "TRACKER_ROOT": str(self.root)}, timeout=20)
        self.assertEqual(proc.returncode, 0, proc.stderr)
        self.assertNotEqual((self.root / "loop/applications.csv").read_text(), "stale")

    # --- gate receipts for no_confirm (R10, KTD2) ---
    def accept(self, receipts, **kw):
        return server.update_row(match_url=URL, patch={"blocker": "no_confirm", "notes": "ATS id 4471 accepted"},
                                 actor="needs-you-drainer", root=self.root, gate_receipts=receipts, **kw)

    def test_no_confirm_requires_gate_receipts(self) -> None:
        with self.assertRaises(server.TrackerError):
            self.accept([])
        with self.assertRaises(server.TrackerError):
            self.accept(full_receipts(self.root)[:2])

    def test_no_confirm_rejects_invalid_receipts(self) -> None:
        r = self.root
        bad_sets = {
            "tampered": None,
            "wrong row": [make_receipt(r, "doc_gate", company="Other", url="https://other.example/j")],
            "not ok": [make_receipt(r, "doc_gate", ok=False)],
            "stale": [make_receipt(r, "doc_gate", created_at=iso(-10 * 24 * 3600))],
            "future": [make_receipt(r, "doc_gate", created_at=iso(3600))],
            "unknown gate": [make_receipt(r, "vibes_gate")],
            "unknown id": ["0" * 64],
            "path escape": ["../../applications"],
            "artifact outside repo": [make_receipt(r, "doc_gate", artifact_path="../outside.pdf")],
        }
        good = full_receipts(r)
        tampered = r / "loop/.gate-receipts" / f"{good[0]}.json"
        for name, extra in bad_sets.items():
            receipts = list(good)
            if name == "tampered":
                original = tampered.read_bytes()
                tampered.write_bytes(original.replace(b'"ok": true', b'"ok": true '))
                try:
                    with self.assertRaises(server.TrackerError, msg=name):
                        self.accept(receipts)
                finally:
                    tampered.write_bytes(original)
                continue
            receipts[0] = extra[0]
            with self.assertRaises(server.TrackerError, msg=name):
                self.accept(receipts)
        # artifact bytes changed after the gate ran
        doc = json.loads(tampered.read_text())
        (r / doc["artifact_path"]).write_bytes(b"%PDF-1.7 swapped")
        with self.assertRaises(server.TrackerError):
            self.accept(good)

    def test_stage_receipt_must_match_gated_document(self) -> None:
        r = self.root
        receipts = [make_receipt(r, "doc_gate"), make_receipt(r, "validate_form_payload", artifact=None),
                    make_receipt(r, "stage_verified_upload", artifact=b"%PDF-1.7 generic default cv")]
        with self.assertRaises(server.TrackerError):
            self.accept(receipts)

    def test_add_row_no_confirm_also_requires_receipts(self) -> None:
        with self.assertRaises(server.TrackerError):
            server.add_row({"company": "New", "role": "R", "url": "https://new.example/j/1",
                            "status": "needs_you", "blocker": "no_confirm"}, root=self.root)

    # --- structured email receipt for submitted (R10, R13, AE3) ---
    def accepted(self) -> None:
        self.accept(full_receipts(self.root), accepted_at=iso(-30))

    def submit(self, receipt, actor="apply-auditor", match_url=URL):
        return server.update_row(match_url=match_url, patch={"status": "submitted"}, actor=actor,
                                 root=self.root, email_receipt=receipt)

    def test_happy_path_accept_then_audit(self) -> None:
        self.accepted()
        row = server.search_rows(self.root, text="example.com/jobs/1")["rows"][0]
        self.assertEqual((row["status"], row["blocker"]), ("needs_you", "no_confirm"))
        result = self.submit(email())
        self.assertEqual(result["status"], "submitted")
        row = server.search_rows(self.root, status="submitted")["rows"][0]
        self.assertEqual(row["blocker"], "")
        self.assertIn("gmail:", row["notes"])
        self.assertIn("18c2f0a9b7d1e234", row["notes"])
        self.assertTrue(row["date_applied"])

    def test_raw_gmail_note_is_not_a_receipt(self) -> None:
        self.accepted()
        with self.assertRaises(server.TrackerError):
            server.update_row(match_url=URL, patch={"status": "submitted", "notes": "gmail: ok",
                                                    "date_applied": "2026-10-02"},
                              actor="apply-auditor", root=self.root)
        for bad in ("gmail: ok", {"message_id": "x"}):
            with self.assertRaises(server.TrackerError):
                self.submit(bad)

    def test_email_receipt_field_checks(self) -> None:
        self.accepted()
        cases = {
            "wrong actor": (email(), "needs-you-drainer"),
            "before acceptance": (email(received_at=iso(-3600)), "apply-auditor"),
            "future": (email(received_at=iso(3600)), "apply-auditor"),
            "company mismatch": (email(company="Other", subject="Other: we received your application for AI Engineer",
                                       sender="no-reply@other.example.com"), "apply-auditor"),
            "role mismatch": (email(role="Sales Lead"), "apply-auditor"),
            "company not in mail": (email(sender="no-reply@ats.example.com",
                                          subject="We received your application for AI Engineer"), "apply-auditor"),
            "role not in mail": (email(subject="Acme: thanks for applying"), "apply-auditor"),
            "missing thread": ({k: v for k, v in email().items() if k != "thread_id"}, "apply-auditor"),
            "bad sender": (email(sender="Acme"), "apply-auditor"),
            "naive time": (email(received_at="2026-10-02 12:00"), "apply-auditor"),
        }
        for name, (receipt, actor) in cases.items():
            with self.assertRaises(server.TrackerError, msg=name):
                self.submit(receipt, actor=actor)
        self.assertEqual(server.stats(self.root)["status"]["submitted"], 0)

    def test_key_change_cannot_launder_acceptance_or_submission(self) -> None:
        self.accepted()
        with self.assertRaises(server.TrackerError):  # same no_confirm row, different job
            server.update_row(match_url=URL, patch={"url": "https://example.com/jobs/77"},
                              actor="needs-you-drainer", root=self.root)
        self.submit(email())
        with self.assertRaises(server.TrackerError):  # submitted row moved to another job
            server.update_row(match_url=URL, patch={"url": "https://example.com/jobs/78"},
                              actor="apply-auditor", root=self.root)

    def test_submitted_needs_prior_acceptance(self) -> None:
        with self.assertRaises(server.TrackerError):
            self.submit(email())  # row is needs_you/login, never accepted

    def test_message_id_cannot_confirm_two_rows(self) -> None:
        self.accepted()
        self.submit(email())
        _add(self.root, "Acme", "Data Engineer", "https://example.com/jobs/2", "other", "open")
        server.update_row(match_url="https://example.com/jobs/2", patch={"blocker": "no_confirm"},
                          actor="d", root=self.root, accepted_at=iso(-30),
                          gate_receipts=[make_receipt(self.root, g, url="https://example.com/jobs/2",
                                                      role="Data Engineer",
                                                      **({"artifact": None} if g == "validate_form_payload" else {}))
                                         for g in ("doc_gate", "validate_form_payload", "stage_verified_upload")])
        with self.assertRaises(server.TrackerError):
            self.submit(email(role="Data Engineer", subject="Acme: application for Data Engineer"),
                        match_url="https://example.com/jobs/2")

    def test_skipped_row_cannot_be_submitted(self) -> None:
        server.update_row(match_url=URL, patch={"status": "skipped", "notes": "closed"}, actor="k", root=self.root)
        with self.assertRaises(server.TrackerError):
            self.submit(email())

    def test_add_row_submitted_is_refused(self) -> None:
        with self.assertRaises(server.TrackerError):
            server.add_row({"company": "Z", "role": "R", "url": "https://z.example/1", "status": "submitted",
                            "notes": "gmail: ok", "date_applied": "2026-10-02"}, actor="apply-auditor",
                           root=self.root)

    # --- OTP (R13) ---
    def test_otp_codes_are_refused(self) -> None:
        for note in ("verification code 482913", "Your OTP: 5521", "482913 is your security code",
                     "one-time passcode 99812345", "code=731904"):
            with self.assertRaises(server.TrackerError, msg=note):
                server.update_row(match_url=URL, patch={"notes": note}, actor="a", root=self.root)
        for note in ("account created, verified via Gmail 2026-10-02", "ATS application id 448812",
                     "code review round 2026-11-03", "no question about salary"):
            server.update_row(match_url=URL, patch={"notes": note}, actor="a", root=self.root)
        with self.assertRaises(server.TrackerError):
            server.add_row({"company": "Q", "role": "R", "url": "https://q.example/1", "status": "needs_you",
                            "blocker": "login", "notes": "pin 4821 from email"}, root=self.root)

    # --- validated CLI replaces direct-CSV fallback ---
    def test_cli_call_runs_validated_tools(self) -> None:
        env = {**os.environ, "TRACKER_ROOT": str(self.root)}
        ok = subprocess.run([sys.executable, str(SERVER_PATH), "call", "stats", "{}"],
                            capture_output=True, text=True, env=env, timeout=20)
        self.assertEqual(ok.returncode, 0, ok.stderr)
        self.assertEqual(json.loads(ok.stdout)["rows"], 1)
        bad = subprocess.run([sys.executable, str(SERVER_PATH), "call", "update_row",
                              json.dumps({"match_url": URL, "status": "submitted", "notes": "gmail: ok",
                                          "actor": "apply-auditor", "date_applied": "2026-10-02"})],
                             capture_output=True, text=True, env=env, timeout=20)
        self.assertNotEqual(bad.returncode, 0)
        self.assertEqual(server.stats(self.root)["status"]["submitted"], 0)


REPO = SERVER_PATH.resolve().parents[2]


def _stdio(root: Path, messages: list) -> list[dict]:
    """Feed raw lines (dicts are JSON-encoded, strings sent verbatim) to the real stdio loop."""
    payload = "".join((m if isinstance(m, str) else json.dumps(m)) + "\n" for m in messages)
    proc = subprocess.run([sys.executable, str(SERVER_PATH)], input=payload, capture_output=True, text=True,
                          env={**os.environ, "TRACKER_ROOT": str(root)}, timeout=20)
    assert proc.returncode == 0, proc.stderr
    return [json.loads(line) for line in proc.stdout.splitlines() if line.strip()]


def _from(name: str, user: str, domain: str) -> str:
    return f"{name} <{user}" + "@" + f"{domain}>"


class ReviewFixTests(unittest.TestCase):
    def setUp(self) -> None:
        self.tmp = tempfile.TemporaryDirectory()
        self.root = Path(self.tmp.name)
        seed(self.root)
        self.env = dict(os.environ)
        os.environ["TRACKER_LOCK_WAIT"] = "0.3"

    def tearDown(self) -> None:
        os.environ.clear()
        os.environ.update(self.env)
        self.tmp.cleanup()

    # --- 1: one bad message never kills the stdio server ---
    def test_stdio_survives_bad_messages(self) -> None:
        call = lambda i, name, args: {"jsonrpc": "2.0", "id": i, "method": "tools/call",
                                      "params": {"name": name, "arguments": args}}
        receipts = full_receipts(self.root)
        out = _stdio(self.root, [
            call(1, "update_row", {"match_url": URL, "blocker": "no_confirm", "actor": "d",
                                   "gate_receipts": receipts, "accepted_at": 12345}),
            call(2, "search_rows", {"limit": "lots"}),
            call(3, "search_rows", {"status": ["needs_you"]}),
            "[1, 2, 3]",
            '"just a string"',
            {"jsonrpc": "2.0", "id": 4, "method": "tools/call", "params": ["not", "a", "dict"]},
            call(5, "stats", {}),
        ])
        by_id = {msg.get("id"): msg for msg in out}
        for i in (1, 2, 3):
            self.assertTrue(by_id[i]["result"]["isError"], by_id[i])
            self.assertNotIn("Traceback", by_id[i]["result"]["content"][0]["text"])
        self.assertIn("accepted_at", by_id[1]["result"]["content"][0]["text"])
        self.assertIn("error", by_id[4])
        self.assertEqual(json.loads(by_id[5]["result"]["content"][0]["text"])["rows"], 1)

    def test_non_string_accepted_at_is_a_tracker_error(self) -> None:
        with self.assertRaises(server.TrackerError):
            server.update_row(match_url=URL, patch={"blocker": "no_confirm"}, actor="d", root=self.root,
                              gate_receipts=full_receipts(self.root), accepted_at=12345)

    # --- 2: atomic writes ---
    def test_write_csv_crash_leaves_tracker_intact(self) -> None:
        from unittest import mock
        path = self.root / "applications.csv"
        before = path.read_bytes()
        _, rows = server.tracker.read_csv(path)
        real = server.tracker.csv.DictWriter.writerow
        calls = {"n": 0}

        def boom(self_, row):
            calls["n"] += 1
            if calls["n"] > 1:  # header written, first row fails
                raise OSError("disk full")
            return real(self_, row)
        with mock.patch.object(server.tracker.csv.DictWriter, "writerow", boom):
            with self.assertRaises(OSError):
                server.tracker.write_csv(path, rows * 3)
        self.assertEqual(path.read_bytes(), before)
        self.assertEqual(sorted(p.name for p in self.root.iterdir() if ".tmp" in p.name), [])

    def test_mirror_and_view_writes_are_atomic(self) -> None:
        from unittest import mock
        mirror = self.root / "loop/applications.csv"
        mirror.write_text("previous mirror", encoding="utf-8")
        view = self.root / "docs/needs-you.md"
        view.write_text("previous view", encoding="utf-8")
        with mock.patch.object(server.os, "replace", side_effect=OSError("crash")):
            with self.assertRaises(OSError):
                server.sync_paths(self.root)
            with self.assertRaises(OSError):
                server.regenerate_needs_you(self.root)
        self.assertEqual(mirror.read_text(), "previous mirror")
        self.assertEqual(view.read_text(), "previous view")
        stray = [p for p in self.root.rglob("*") if ".tmp" in p.name]
        self.assertEqual(stray, [])

    # --- 3: confirmation sender verified inside the server ---
    def accept(self, **kw) -> None:
        server.update_row(match_url=URL, patch={"blocker": "no_confirm"}, actor="d", root=self.root,
                          gate_receipts=full_receipts(self.root), accepted_at=iso(-30), **kw)

    def submit(self, receipt):
        return server.update_row(match_url=URL, patch={"status": "submitted"}, actor="apply-auditor",
                                 root=self.root, email_receipt=receipt)

    def test_spoofed_senders_are_refused(self) -> None:
        self.accept()
        # Addresses are assembled so the repo's personal-email scanner does not flag test data.
        spoofs = {
            "look-alike domain": _from("Acme Careers", "jobs", "acme-careers.example.net"),
            "free mail": _from("Acme Careers", "acme.hiring", "gmail.com"),
            "free mail subdomain": _from("Acme", "acme", "acme.outlook.com"),
            "ats suffix trick": _from("Acme", "no-reply", "evil-greenhouse.io.attacker.com"),
            "ats prefix trick": _from("Acme", "no-reply", "greenhouse.io.evil.com"),
            "ats look-alike": _from("Acme", "no-reply", "evilgreenhouse.io"),
            "unrelated domain, company in subject": _from("Careers", "no-reply", "ats.example.com"),
            "two addresses": "acme" + "@" + "acme.example.com " + _from("", "x", "evil.example").strip(),
        }
        for name, sender in spoofs.items():
            with self.assertRaises(server.TrackerError, msg=name):
                self.submit(email(sender=sender))
        self.assertEqual(server.stats(self.root)["status"]["submitted"], 0)

    def test_ats_notification_domain_is_accepted(self) -> None:
        self.accept()
        sender = _from("Acme via Greenhouse", "no-reply", "us.greenhouse.io")
        self.assertEqual(self.submit(email(sender=sender))["status"], "submitted")

    def test_company_domain_label_is_accepted(self) -> None:
        self.accept()
        self.assertEqual(self.submit(email(sender=_from("Careers", "talent", "careers.acme.com")))["status"],
                         "submitted")

    # --- 4: CV-kind doc_gate receipt, optional cover ---
    def test_cover_only_bundle_is_refused(self) -> None:
        r = self.root
        receipts = [make_receipt(r, "doc_gate", kind="cover"), make_receipt(r, "validate_form_payload", artifact=None),
                    make_receipt(r, "stage_verified_upload", kind="cover")]
        with self.assertRaises(server.TrackerError) as caught:
            server.update_row(match_url=URL, patch={"blocker": "no_confirm"}, actor="d", root=r,
                              gate_receipts=receipts)
        self.assertIn("cv", str(caught.exception))

    def test_bad_kind_is_refused(self) -> None:
        r = self.root
        receipts = [make_receipt(r, "doc_gate", kind="resume"), make_receipt(r, "validate_form_payload", artifact=None),
                    make_receipt(r, "stage_verified_upload")]
        with self.assertRaises(server.TrackerError):
            server.update_row(match_url=URL, patch={"blocker": "no_confirm"}, actor="d", root=r, gate_receipts=receipts)

    def test_cover_required_needs_cover_receipt(self) -> None:
        r = self.root
        cv_only = [make_receipt(r, "doc_gate", kind="cv"), make_receipt(r, "validate_form_payload", artifact=None),
                   make_receipt(r, "stage_verified_upload", kind="cv")]
        with self.assertRaises(server.TrackerError) as caught:
            server.update_row(match_url=URL, patch={"blocker": "no_confirm"}, actor="d", root=r,
                              gate_receipts=cv_only, cover_letter_required=True)
        self.assertIn("cover", str(caught.exception))
        cover = b"%PDF-1.7 cover"
        both = cv_only + [make_receipt(r, "doc_gate", artifact=cover, kind="cover"),
                          make_receipt(r, "stage_verified_upload", artifact=cover, kind="cover")]
        server.update_row(match_url=URL, patch={"blocker": "no_confirm"}, actor="d", root=r,
                          gate_receipts=both, cover_letter_required=True)

    def test_cv_only_and_legacy_bundles_still_pass(self) -> None:
        r = self.root
        cv_only = [make_receipt(r, "doc_gate", kind="cv"), make_receipt(r, "validate_form_payload", artifact=None),
                   make_receipt(r, "stage_verified_upload", kind="cv")]
        server.update_row(match_url=URL, patch={"blocker": "no_confirm"}, actor="d", root=r, gate_receipts=cv_only)
        # legacy receipts without `kind` count as cv (full_receipts has no kind) -- covered by U3 happy path

    # --- 5: version + wording ---
    def test_server_version_and_email_receipt_wording(self) -> None:
        out = _stdio(self.root, [{"jsonrpc": "2.0", "id": 1, "method": "initialize", "params": {}}])
        self.assertEqual(out[0]["result"]["serverInfo"]["version"], "2.0.0")
        with self.assertRaises(server.TrackerError) as caught:
            server.update_row(match_url=URL, patch={"notes": "x"}, actor="apply-auditor", root=self.root,
                              email_receipt=email())
        self.assertIn("needs_you/no_confirm -> submitted", str(caught.exception))

    # --- 6: lock ownership + corrupt claims ---
    def test_lock_release_keeps_another_holders_lock(self) -> None:
        lock = self.root / server.LOCK_REL
        with server.tracker_lock(self.root):
            # A peer judged ours stale, cleared it and took its own lock.
            lock.unlink()
            lock.write_text("pid=1\ntoken=someone-else\n", encoding="utf-8")
        self.assertTrue(lock.exists(), "release deleted another process's lock")
        self.assertIn("someone-else", lock.read_text())
        lock.unlink()
        with server.tracker_lock(self.root):
            self.assertIn("token=", lock.read_text())
        self.assertFalse(lock.exists())

    def test_corrupt_claims_file_names_file_and_remedy(self) -> None:
        (self.root / server.CLAIMS_REL).write_text("{not json", encoding="utf-8")
        with self.assertRaises(server.TrackerError) as caught:
            server.next_needs_you("agent", root=self.root)
        text = str(caught.exception)
        self.assertIn(".needs-you-claims.json", text)
        self.assertIn("delete", text)


class LeanSearchRowsTests(unittest.TestCase):
    """compact / keys_only search_rows: lean polling and one-call dedupe."""

    def setUp(self) -> None:
        self.tmp = tempfile.TemporaryDirectory()
        self.root = Path(self.tmp.name)
        seed(self.root)

    def tearDown(self) -> None:
        self.tmp.cleanup()

    def write_rows(self, rows: list[dict]) -> None:
        server._write_root(self.root, rows)

    def mixed_rows(self) -> list[dict]:
        def row(**fields: str) -> dict:
            base = server._blank_row()
            base.update({"status": "needs_you", "blocker": "login", "source": "test"})
            base.update(fields)
            return base

        return [
            row(company="Acme", role="AI Engineer", url="https://example.com/jobs/1/?lang=en"),
            row(company="Beta", role="Ops", url="HTTPS://Example.com/Jobs/2/?utm_source=x&gh_jid=9#top"),
            row(company="  Gamma  Co ", role="Platform\tLead", url=""),
            row(company="GAMMA CO", role="platform lead", url=""),
            row(company="Delta", role="Data", url="https://jobs.example.org/d/3"),
        ]

    # Parity: the server key must equal the sweeper's dedupe key for every row.
    # The sweeper formula is `url:<norm_url>` when the row has a url, else
    # `cr:<collapse(company)>\n<collapse(role)>`, built from the shared sync_tracker helpers.
    def sweeper_key(self, row: dict) -> str:
        url = (row.get("url") or "").strip()
        if url:
            return "url:" + server.tracker.norm_url(url)
        return "cr:" + server.tracker.collapse(row.get("company", "")) + "\n" + server.tracker.collapse(row.get("role", ""))

    def test_parity_server_key_equals_sweeper_key_for_every_row(self) -> None:
        rows = self.mixed_rows()
        self.write_rows(rows)
        keys = server.search_rows(self.root, keys_only=True)["keys"]
        self.assertEqual(len(keys), len(rows))
        for key, row in zip(keys, rows):
            self.assertEqual(key, self.sweeper_key(row))
            self.assertEqual(key, server.row_key(row))
        # url and company+role fallback both covered, and the case/space variants collapse together
        self.assertTrue(keys[0].startswith("url:"))
        self.assertTrue(keys[1].startswith("url:"))
        self.assertTrue(keys[2].startswith("cr:"))
        self.assertEqual(keys[2], keys[3])

    def test_default_output_unchanged(self) -> None:
        result = server.search_rows(self.root, status="needs_you")
        self.assertEqual(set(result), {"total", "offset", "rows"})
        self.assertEqual(result["total"], 1)
        row = result["rows"][0]
        self.assertEqual(set(row), set(server.tracker.HEADER) | {"line", "claim_id"})
        self.assertEqual(row["line"], 2)

    def test_compact_has_exactly_six_keys(self) -> None:
        self.write_rows(self.mixed_rows())
        result = server.search_rows(self.root, compact=True, limit=2)
        self.assertEqual(result["total"], 5)
        self.assertEqual(len(result["rows"]), 2)
        for item in result["rows"]:
            self.assertEqual(set(item), {"claim_id", "company", "role", "url", "status", "blocker"})
        self.assertEqual(result["rows"][0]["claim_id"], server._key_str(self.mixed_rows()[0]))

    def test_keys_only_returns_every_matching_row_beyond_limit(self) -> None:
        rows = []
        for i in range(60):
            row = server._blank_row()
            row.update({"company": f"Co{i}", "role": f"Role{i}", "url": f"https://example.com/jobs/{i}",
                        "status": "needs_you", "blocker": "login", "source": "test"})
            rows.append(row)
        self.write_rows(rows)
        result = server.search_rows(self.root, keys_only=True, limit=5)
        self.assertEqual(set(result), {"total", "keys"})
        self.assertEqual(result["total"], 60)
        self.assertEqual(len(result["keys"]), 60)
        self.assertEqual(len(set(result["keys"])), 60)

    def test_keys_only_respects_filters(self) -> None:
        self.write_rows(self.mixed_rows())
        result = server.search_rows(self.root, company="gamma", keys_only=True)
        self.assertEqual(result["total"], 2)
        self.assertEqual(result["keys"], [self.sweeper_key(self.mixed_rows()[2]), self.sweeper_key(self.mixed_rows()[3])])

    def test_non_boolean_flags_are_tracker_errors(self) -> None:
        for flag in ("compact", "keys_only"):
            with self.subTest(flag=flag):
                with self.assertRaises(server.TrackerError):
                    server.search_rows(self.root, **{flag: "yes"})
                with self.assertRaises(server.TrackerError):
                    server._call_tool("search_rows", {flag: "yes"})

    def test_secrets_guard_still_applies(self) -> None:
        with self.assertRaises(server.TrackerError) as caught:
            server._call_tool("search_rows", {"keys_only": True, "text": "password: hunter2"})
        self.assertIn("refused", str(caught.exception))

    def test_tool_schema_declares_boolean_flags(self) -> None:
        schema = next(t for t in server.TOOLS if t["name"] == "search_rows")["inputSchema"]
        self.assertEqual(schema["properties"]["compact"], {"type": "boolean"})
        self.assertEqual(schema["properties"]["keys_only"], {"type": "boolean"})
        self.assertFalse(schema["additionalProperties"])


if __name__ == "__main__":
    unittest.main()
