"""R16/KTD3: the real repo ships one canonical skill root with parity copies and pinned manifests."""
from __future__ import annotations

import json
import os
import re
import shutil
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path

import repo_fixture as fx
import lint_skills as ls

sg = fx.sg
ROOT = Path(__file__).resolve().parent.parent
REMOVED = [
    "caveman", "caveman-commit", "caveman-compress", "caveman-discover", "caveman-evidence-review",
    "caveman-explore", "caveman-help", "caveman-learn", "caveman-manage", "caveman-optimize",
    "caveman-review", "caveman-setup", "caveman-stats", "cavecrew", "investigate-first", "lean-build",
    "migration", "safe-refactor", "surgical-patch", "verify-and-stop", "compile.mjs", "verbs-gate.mjs",
    "registry.json", "engine-mcp-tools.json", "native-core.md", "generated",
]
UNRELATED = ["company-researcher", "developer-growth", "interview-analyzer", "workspace-organizer", "jobsearch-telegram"]
CANONICAL = [
    "apply", "apply-auditor", "coordinator", "cover-letter", "job-application-assistant", "job-scraper",
    "job-search", "needs-you-drainer", "network-scan", "setup", "sweeper", "tailor-resume",
    "tracker-keeper", "upskill",
]
PORTALS = ["freehire-search", "jobbank-search", "jobdanmark-search", "jobindex-search", "jobnet-search", "linkedin-search"]


class Packaging(unittest.TestCase):
    def test_unrelated_bundles_removed_from_both_trees(self):
        for name in REMOVED:
            self.assertFalse((ROOT / ".agents/skills" / name).exists(), name)
        for name in UNRELATED:
            for tree in (".agents/skills", ".claude/skills"):
                self.assertFalse((ROOT / tree / name).exists(), f"{tree}/{name}")

    def test_canonical_skills_real_dirs_in_both_trees(self):
        for name in CANONICAL + PORTALS:
            for tree in (".agents/skills", ".claude/skills"):
                d = ROOT / tree / name
                self.assertTrue(d.is_dir() and not d.is_symlink(), f"{tree}/{name}")
                self.assertTrue((d / "SKILL.md").is_file(), f"{tree}/{name}/SKILL.md")
        self.assertTrue((ROOT / ".agents/skills/linkedin-search/cli/src/cli.ts").is_file())

    def test_canonical_skills_do_not_link_into_claude_skills(self):
        # Canonical skills (and their parity copies) must point at .agents/skills, never at the copy tree.
        files = [p for p in (ROOT / ".agents/skills").rglob("*")
                 if p.is_file() and "node_modules" not in p.parts and p.suffix in {".md", ".py", ".ts", ".json"}]
        self.assertTrue(any(p.name == "SKILL.md" for p in files))
        for path in files:
            text = path.read_text(encoding="utf-8", errors="replace")
            self.assertNotIn(".claude/skills", text, path.relative_to(ROOT))

    def test_no_symlinks_in_skill_trees(self):
        for tree in (".agents/skills", ".claude/skills"):
            links = [p for p in (ROOT / tree).rglob("*") if p.is_symlink() and "node_modules" not in p.parts]
            self.assertEqual(links, [])

    def test_job_application_docs_canonical_in_agents(self):
        for n in range(1, 11):
            self.assertTrue(list((ROOT / ".agents/skills/job-application-assistant").glob(f"{n:02d}-*.md")), n)

    def test_manifests_present_and_aligned(self):
        mcp = json.loads((ROOT / ".mcp.json").read_text())
        self.assertEqual(mcp, json.loads((ROOT / ".cursor/mcp.json").read_text()))
        plugin = json.loads((ROOT / ".claude-plugin/plugin.json").read_text())
        self.assertEqual(set(plugin["mcpServers"]), set(mcp["mcpServers"]))
        self.assertTrue((ROOT / ".cursor/rules/skill-routing.mdc").is_file())
        self.assertNotIn("hooks", plugin)

    def test_gitignore_cursor_negations(self):
        lines = (ROOT / ".gitignore").read_text().splitlines()
        self.assertNotIn(".cursor/", lines)
        want = [".cursor/*", "!.cursor/mcp.json", "!.cursor/rules/", ".cursor/rules/*", "!.cursor/rules/skill-routing.mdc"]
        idx = [lines.index(w) for w in want]
        self.assertEqual(idx, sorted(idx))

    def test_agents_md_declares_canonical_root(self):
        text = (ROOT / "AGENTS.md").read_text()
        self.assertRegex(text, r"\.agents/skills/.{0,80}canonical|canonical.{0,80}\.agents/skills/")

    def test_real_repo_passes_guards_and_lint(self):
        self.assertEqual(sg.run_all(ROOT), [])
        self.assertEqual(ls.run(ROOT, links="touched"), [])

    def test_verify_readiness_has_no_hardcoded_counts(self):
        src = (ROOT / "scripts/verify_readiness.py").read_text()
        self.assertNotRegex(src, r"\d+/\d+ tests")
        for needle in ("xelatex", "security_guards", "lint_skills", "check_framework_version"):
            self.assertIn(needle, src)

    def test_framework_version_watches_agents_root(self):
        src = (ROOT / "tools/check_framework_version.py").read_text()
        self.assertIn(".agents/skills/job-application-assistant", src)

    def test_framework_version_bump_enforced_in_temp_repo(self):
        with tempfile.TemporaryDirectory() as tmp:
            repo = Path(tmp)
            (repo / "tools").mkdir()
            shutil.copy(ROOT / "tools/check_framework_version.py", repo / "tools")
            doc = repo / ".agents/skills/job-application-assistant/01-candidate-profile.md"
            fx.write(repo, ".agents/skills/job-application-assistant/01-candidate-profile.md", "---\nframework_version: 1.0.0\n---\nold\n")
            git = ["git", "-c", "user.name=t", "-c", "user.email=t@example.com"]
            # Local-run semantics (diff vs HEAD): hide the host CI's own PR/push context.
            env = {k: v for k, v in os.environ.items()
                   if k not in ("GITHUB_ACTIONS", "GITHUB_BASE_REF", "CHECK_BASE_REF")}
            run = lambda *a: subprocess.run(a, cwd=repo, capture_output=True, text=True, env=env)
            run("git", "init", "-q")
            run("git", "add", "-A")
            run(*git, "commit", "-qm", "init")
            script = [sys.executable, "tools/check_framework_version.py"]
            self.assertEqual(run(*script).returncode, 0)
            doc.write_text("---\nframework_version: 1.0.0\n---\nnew\n")
            res = run(*script)
            self.assertEqual(res.returncode, 1, res.stdout)
            self.assertIn("without bumping", res.stdout)
            doc.write_text("---\nframework_version: 1.0.1\n---\nnew\n")
            self.assertEqual(run(*script).returncode, 0)


if __name__ == "__main__":
    unittest.main()
