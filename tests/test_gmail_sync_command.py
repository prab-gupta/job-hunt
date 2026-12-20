"""U6 / R13, R15: /gmail-sync carries the #974 sender rule and the docs use one contract.

Covers: get_thread/get_message sender-address verification (never display names),
Gmail tool-name normalization, remediation errors, and no legacy references
(CLAUDE.md, SETUP.md, documents/README.md, a .proficiently data dir, shared/references,
job_search_tracker.csv, lualatex, the old `drafted` status) in commands or skills.
"""
from __future__ import annotations

import re
import unittest
from pathlib import Path

REPO = Path(__file__).resolve().parent.parent
GMAIL = REPO / ".claude/commands/gmail-sync.md"
LEGACY = re.compile(
    r"CLAUDE\.md|SETUP\.md|documents/README|\.proficiently|proficiently:|shared/references|"
    r"job_search_tracker|lualatex|DATA_DIR|`drafted`|drafted ->|drafted →"
)


def doc_files():
    yield from sorted((REPO / ".claude/commands").glob("*.md"))
    for tree in (".agents/skills", ".claude/skills"):
        for p in sorted((REPO / tree).rglob("*.md")):
            if "node_modules" not in p.parts:
                yield p


class GmailSync(unittest.TestCase):
    def setUp(self):
        self.text = GMAIL.read_text(encoding="utf-8")

    def test_sender_address_rule(self):
        low = self.text.lower()
        self.assertIn("get_thread", self.text)
        self.assertIn("get_message", self.text)
        self.assertIn("never trust display names", low)
        self.assertRegex(low, r"sender\W+address")
        self.assertRegex(low, r"domain")
        self.assertIn("email_receipt", self.text)

    def test_tool_name_normalization_and_remediation(self):
        for needle in ("search_threads", "list_messages", "connection refused", "Timeout", "invalid_grant"):
            self.assertIn(needle, self.text)

    def test_only_apply_auditor_sets_submitted(self):
        self.assertIn("apply-auditor", self.text)
        self.assertIn("update_row", self.text)


class NoLegacyRefs(unittest.TestCase):
    def test_commands_and_skills_use_unified_contract(self):
        hits = []
        for path in doc_files():
            for n, line in enumerate(path.read_text(encoding="utf-8").splitlines(), 1):
                if LEGACY.search(line):
                    hits.append(f"{path.relative_to(REPO)}:{n}: {line.strip()[:100]}")
        self.assertEqual(hits, [], "\n".join(hits))

    def test_evaluation_flows_reference_guards(self):
        for rel in (".agents/skills/sweeper/SKILL.md", ".agents/skills/job-scraper/SKILL.md",
                    ".agents/skills/job-search/SKILL.md", ".agents/skills/job-application-assistant/04-job-evaluation.md"):
            text = (REPO / rel).read_text(encoding="utf-8")
            self.assertIn("posting_guard", text, rel)
            self.assertIn("hard_gates", text, rel)


if __name__ == "__main__":
    unittest.main()
