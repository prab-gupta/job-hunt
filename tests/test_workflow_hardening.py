"""Workflow hardening: the commands the docs tell agents to run actually exist (R15).

Every `python3 tools|scripts|mcp/... <subcommand>` line in AGENTS.md, .claude/commands and
the skill markdown must name a tracked script and, for scripts with subcommands, a
subcommand that script accepts. The non-negotiable application order in AGENTS.md
(sanitize -> hard gates -> tailored CV) and the tracker README's tool table are pinned
against the code too.
"""
from __future__ import annotations

import json
import os
import re
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path

REPO = Path(__file__).resolve().parent.parent
CMD = re.compile(r"python3 ((?:tools|scripts|mcp/tracker-server)/[A-Za-z_/-]+\.py)(?: ([a-z][a-z_-]*))?")


def doc_files():
    yield REPO / "AGENTS.md"
    yield from sorted((REPO / ".claude/commands").glob("*.md"))
    for path in sorted((REPO / ".agents/skills").rglob("*.md")):
        if "node_modules" not in path.parts:
            yield path


def referenced_commands() -> dict[tuple[str, str], str]:
    found = {}
    for path in doc_files():
        for script, sub in CMD.findall(path.read_text(encoding="utf-8")):
            found.setdefault((script, sub), str(path.relative_to(REPO)))
    return found


class DocumentedCommands(unittest.TestCase):
    def test_commands_were_found(self):
        scripts = {script for script, _ in referenced_commands()}
        for needed in ("tools/posting_guard.py", "tools/hard_gates.py", "tools/doc_gate.py",
                       "tools/browser_guard.py", "mcp/tracker-server/server.py"):
            self.assertIn(needed, scripts)

    def test_every_script_exists_and_every_subcommand_parses(self):
        for (script, sub), where in sorted(referenced_commands().items()):
            with self.subTest(script=script, sub=sub, doc=where):
                path = REPO / script
                self.assertTrue(path.is_file(), f"{where} references missing {script}")
                if not sub or "add_subparsers" not in path.read_text(encoding="utf-8"):
                    continue
                res = subprocess.run([sys.executable, str(path), sub, "--help"], cwd=REPO,
                                     capture_output=True, text=True, timeout=60)
                self.assertEqual(res.returncode, 0, f"{where}: `{script} {sub}` is not a subcommand: {res.stderr}")

    def test_tracker_cli_fallback_runs(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            header = "company,role,url,source,status,fit_score,date_added,date_applied,salary_or_rate,notes,blocker\n"
            for rel in ("applications.csv", "data/csvs/applications.csv", "loop/applications.csv"):
                (root / rel).parent.mkdir(parents=True, exist_ok=True)
                (root / rel).write_text(header, encoding="utf-8")
            res = subprocess.run([sys.executable, str(REPO / "mcp/tracker-server/server.py"), "call", "stats", "{}"],
                                 cwd=REPO, capture_output=True, text=True, timeout=60,
                                 env=dict(os.environ, TRACKER_ROOT=str(root), PYTHONDONTWRITEBYTECODE="1"))
        self.assertEqual(res.returncode, 0, res.stderr)
        self.assertEqual(json.loads(res.stdout)["rows"], 0)


class ApplicationOrder(unittest.TestCase):
    def test_four_step_rule_sanitizes_and_gates_before_tailoring(self):
        text = (REPO / "AGENTS.md").read_text(encoding="utf-8")
        section = text[text.index("## Non-Negotiable AI-in-the-Loop Application Rule"):]
        order = [section.index(s) for s in ("tools/posting_guard.py sanitize", "tools/hard_gates.py",
                                            "scripts/generate_canonical_cv.py", "doc_gate")]
        self.assertEqual(order, sorted(order))

    def test_browser_rules_lease_validate_and_stage(self):
        text = " ".join((REPO / "AGENTS.md").read_text(encoding="utf-8").split())
        for needle in ("tools/browser_guard.py acquire", "tools/browser_guard.py validate",
                       "tools/browser_guard.py stage", "Never run browser agents in parallel",
                       "never store it in notes, an answer bank"):
            self.assertIn(needle, text)


class TrackerToolTable(unittest.TestCase):
    def test_readme_lists_exactly_the_server_tools(self):
        import importlib.util
        spec = importlib.util.spec_from_file_location("tracker_server_wh", REPO / "mcp/tracker-server/server.py")
        server = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(server)
        readme = (REPO / "mcp/tracker-server/README.md").read_text(encoding="utf-8")
        readme = readme[readme.index("## Tools"):]
        readme = readme[:readme.index("\n## ", 1)]
        table = set(re.findall(r"^\| `([a-z_]+)` \|", readme, re.M))
        self.assertEqual(table, {tool["name"] for tool in server.TOOLS})


class NeedsYouPolling(unittest.TestCase):
    """Drainer and coordinator poll tracker state; they never work the markdown view as a list."""

    SKILLS = (".agents/skills/needs-you-drainer/SKILL.md", ".agents/skills/coordinator/SKILL.md")
    WORK_LIST = re.compile(r"from the top|work\s+`?docs/needs-you\.md`?", re.I)

    def test_skills_do_not_use_view_as_work_list(self):
        for rel in self.SKILLS:
            text = (REPO / rel).read_text(encoding="utf-8")
            self.assertIsNone(self.WORK_LIST.search(text), rel)
            self.assertIn("next_needs_you", text, rel)

    def test_drainer_names_stats_and_compact_search(self):
        text = (REPO / ".agents/skills/needs-you-drainer/SKILL.md").read_text(encoding="utf-8")
        self.assertIn("`stats`", text)
        self.assertIn("compact=true", text)


if __name__ == "__main__":
    unittest.main()
