"""R15/R16: tools/lint_skills.py works without PyYAML and checks parity, manifests, links."""
from __future__ import annotations

import json
import tempfile
import unittest
from pathlib import Path

import repo_fixture as fx  # noqa: F401  (also puts tools/ on sys.path)
import lint_skills as ls


class Frontmatter(unittest.TestCase):
    def test_stdlib_fallback_parses_folded_and_quoted(self):
        text = '---\nname: demo\ndescription: >\n  one\n  two\nargument-hint: "x: y"\nallowed-tools: Read, Bash(bun run a *)\n---\nbody'
        data = ls.parse_frontmatter(text, use_yaml=False)
        self.assertEqual(data["name"], "demo")
        self.assertEqual(data["description"], "one two")
        self.assertEqual(data["argument-hint"], "x: y")
        self.assertIn("bun run", data["allowed-tools"])

    def test_garbage_frontmatter_rejected(self):
        with self.assertRaises(ValueError):
            ls.parse_frontmatter("---\nthis is not a mapping\n---\n", use_yaml=False)

    def test_missing_frontmatter_rejected(self):
        with self.assertRaises(ValueError):
            ls.parse_frontmatter("# no frontmatter", use_yaml=False)


class Lint(unittest.TestCase):
    def setUp(self):
        self._tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self._tmp.cleanup)
        self.root = fx.make_clean_repo(Path(self._tmp.name))

    def run_lint(self, links="all"):
        return ls.run(self.root, links=links)

    def assertFails(self, needle, links="all"):
        errs = self.run_lint(links)
        self.assertTrue(any(needle in e for e in errs), f"expected {needle!r} in {errs}")

    def test_clean_fixture_passes(self):
        self.assertEqual(self.run_lint(), [])

    def test_missing_name_fails(self):
        for tree in (".agents", ".claude"):
            fx.write(self.root, f"{tree}/skills/demo/SKILL.md", "---\ndescription: x\n---\n")
        self.assertFails("missing required key 'name'")

    def test_copy_divergence_fails(self):
        fx.write(self.root, ".claude/skills/demo/SKILL.md", fx.SKILL_MD + "drift\n")
        self.assertFails("copy parity")

    def test_missing_copy_and_extra_copy_fail(self):
        fx.write(self.root, ".agents/skills/only-agents/SKILL.md", fx.SKILL_MD.replace("demo", "only-agents"))
        fx.write(self.root, ".claude/skills/only-claude/SKILL.md", fx.SKILL_MD.replace("demo", "only-claude"))
        errs = " ".join(self.run_lint())
        self.assertIn("only-agents", errs)
        self.assertIn("only-claude", errs)

    def test_symlinked_skill_fails(self):
        import shutil
        shutil.rmtree(self.root / ".agents/skills/demo")
        (self.root / ".agents/skills/demo").symlink_to(self.root / ".claude/skills/demo", target_is_directory=True)
        self.assertFails("symlink")

    def test_parity_ignores_local_state(self):
        fx.write(self.root, ".agents/skills/demo/cli/node_modules/x/index.js", "1")
        fx.write(self.root, ".claude/skills/demo/cli/bun.lock", "{}")
        self.assertEqual(self.run_lint(), [])

    def test_manifest_drift_fails(self):
        fx.write_json(self.root, ".cursor/mcp.json", {"mcpServers": {}})
        self.assertFails("MCP server set differs")

    def test_plugin_missing_name_fails(self):
        fx.write_json(self.root, ".claude-plugin/plugin.json", {"version": "1"})
        self.assertFails("plugin.json")

    def test_plugin_path_must_exist(self):
        p = self.root / ".claude-plugin/plugin.json"
        d = json.loads(p.read_text())
        d["skills"] = "./nope"
        p.write_text(json.dumps(d))
        self.assertFails("does not exist")

    def test_broken_link_detected_but_urls_anchors_code_ignored(self):
        fx.write(self.root, "docs_ok.md", "[a](https://x.example/y) [b](#top) [c](AGENTS.md#x) `[d](nope.md)`\n```\n[e](nope2.md)\n```\n")
        self.assertEqual(self.run_lint(), [])
        fx.write(self.root, "docs_bad.md", "see [gone](missing/file.md)\n")
        self.assertFails("docs_bad.md:1: broken link")

    def test_links_scope_modes(self):
        fx.write(self.root, "legacy.md", "[gone](missing.md)\n")
        self.assertEqual(self.run_lint(links="touched"), [])
        self.assertEqual(self.run_lint(links="off"), [])
        self.assertFails("legacy.md", links="all")
        fx.write(self.root, "AGENTS.md", "# A\n[gone](missing.md)\n")
        self.assertFails("AGENTS.md:2: broken link", links="touched")

    def test_default_link_scope_is_all(self):
        fx.write(self.root, "legacy.md", "[gone](missing.md)\n")
        self.assertTrue(any("legacy.md" in e for e in ls.run(self.root)))

    def test_link_to_untracked_file_fails_in_git_checkout(self):
        import subprocess
        fx.write(self.root, "local_only.md", "x\n")
        fx.write(self.root, "docs_link.md", "[x](local_only.md)\n")
        subprocess.run(["git", "init", "-q"], cwd=self.root, check=True)
        subprocess.run(["git", "add", "-A"], cwd=self.root, check=True)
        subprocess.run(["git", "rm", "-q", "--cached", "local_only.md"], cwd=self.root, check=True)
        self.assertFails("docs_link.md:1: broken link")

    def test_command_title_required(self):
        fx.write(self.root, ".claude/commands/go.md", "no title\n")
        self.assertFails("must start with a '# /<name>' title")


class CiRequiresYaml(unittest.TestCase):
    def test_missing_pyyaml_fails_in_ci_only(self):
        from unittest import mock
        with mock.patch.object(ls, "yaml", None), mock.patch("sys.argv", ["lint_skills", "--links", "off"]):
            with mock.patch.dict("os.environ", {"CI": "true"}):
                self.assertEqual(ls.main(), 1)
            env = {k: v for k, v in __import__("os").environ.items() if k != "CI"}
            with mock.patch.dict("os.environ", env, clear=True):
                self.assertEqual(ls.main(), 0)


if __name__ == "__main__":
    unittest.main()
