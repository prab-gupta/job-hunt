"""Docs must not drift from the code: paths, commands, gate flags, tracker vocabulary.

Offline and stdlib only. A path that is gitignored (generated locally, e.g. config/profile.json)
counts as real; everything else must exist in the checkout.
"""
from __future__ import annotations

import importlib.util
import re
import subprocess
import sys
import unittest
from functools import cache
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
DOCS = ("README.md", "ARCHITECTURE.md", "SETUP-PROMPT.md", "CONTRIBUTING.md", "AGENTS.md")
REMOVED_DOCS = DOCS + ("AGENT-INSTRUCTIONS.md", "SECURITY.md", "mcp/tracker-server/README.md")
GATE_TOOLS = ("doc_gate", "browser_guard", "hard_gates", "posting_guard")
SKIP = re.compile(r"[<>*{}$|\\]|://|^[/~-]|^\.\.")
CMD = re.compile(r"\b(?:python3|node(?: --test)?|bun run)\s+([^\s`'\"]+)")
INLINE = re.compile(r"`([^`\n]+)`")
# Bare repo paths anywhere (also inside code fences); a token ending in <, * or { is a pattern.
BARE = re.compile(r"(?<![\w/.:-])((?:\.agents|\.claude|\.cursor|\.github|tools|scripts|tests|mcp|config|templates|"
                  r"cover_letters|cv)/[\w./-]*[\w/])(?![\w./<*{|-])")
REMOVED = [
    (re.compile(r"CLAUDE\.md"), "CLAUDE.md is not a file to read"),
    (re.compile(r"\bSETUP\.md"), "SETUP.md was removed"),
    (re.compile(r"shared/references"), "shared/references was removed"),
    (re.compile(r"job_search_tracker"), "the tracker is applications.csv"),
    (re.compile(r"(?i)strict(?:ly)?\s+2[- ]page|exactly 2 pages"), "CV pages come from cv_expected_pages"),
]


def text(rel: str) -> str:
    return (ROOT / rel).read_text(encoding="utf-8")


@cache
def ignored(rel: str) -> bool:
    res = subprocess.run(["git", "check-ignore", "-q", "--", rel], cwd=ROOT, capture_output=True)
    return res.returncode == 0


def resolves(rel: str) -> bool:
    rel = rel.rstrip(".,;:)")
    return (ROOT / rel).exists() or ignored(rel)


def candidate_paths(doc: str) -> list[str]:
    """Paths run by python3/node/bun, plus inline-code tokens whose top-level folder is in the repo
    (so `texlive/texlive:latest` or `gate-receipt/v1` are not mistaken for paths)."""
    found = [m.group(1).removeprefix("./") for m in CMD.finditer(doc)]
    for m in INLINE.finditer(doc):
        for tok in m.group(1).split():
            tok = tok.removeprefix("./")
            if "/" in tok and not SKIP.search(tok) and resolves(tok.split("/", 1)[0]):
                found.append(tok)
    found += [m.group(1) for m in BARE.finditer(doc)]
    found = [p for p in found if not SKIP.search(p) and ("/" in p or p.endswith((".py", ".js", ".sh")))]
    return list(dict.fromkeys(found))


@cache
def help_flags(tool: str) -> frozenset[str]:
    script = str(ROOT / "tools" / f"{tool}.py")
    subs = {"browser_guard": ["acquire", "renew", "release", "status", "preflight", "stage", "validate"],
            "posting_guard": ["sanitize", "research"]}.get(tool, [])
    out = ""
    for sub in [None] + subs:
        args = [sys.executable, script] + ([sub] if sub else []) + ["--help"]
        res = subprocess.run(args, capture_output=True, text=True, cwd=ROOT)
        assert res.returncode == 0, res.stderr
        out += res.stdout
    return frozenset(re.findall(r"--[a-z][a-z-]*", out))


def load_server():
    spec = importlib.util.spec_from_file_location("tracker_server_docs", ROOT / "mcp/tracker-server/server.py")
    module = importlib.util.module_from_spec(spec)
    assert spec.loader is not None
    spec.loader.exec_module(module)
    return module


class DocsFresh(unittest.TestCase):
    def test_docs_exist_and_are_tracked_candidates(self):
        for rel in DOCS:
            self.assertTrue((ROOT / rel).is_file(), rel)
            self.assertFalse(ignored(rel), f"{rel} is gitignored")

    def test_paths_and_commands_resolve(self):
        missing = []
        for rel in DOCS:
            body = text(rel)
            for path in candidate_paths(body):
                if not resolves(path):
                    missing.append(f"{rel}: {path}")
        self.assertEqual(missing, [], "docs name paths that do not exist:\n" + "\n".join(missing))

    def test_gate_flags_exist(self):
        bad = []
        for rel in DOCS:
            for line in text(rel).splitlines():
                for m in re.finditer(r"tools/(" + "|".join(GATE_TOOLS) + r")\.py([^`\n]*)", line):
                    tool, rest = m.group(1), m.group(2)
                    rest = re.split(r"tools/\w+\.py", rest)[0]  # stop at the next tool on the line
                    for flag in re.findall(r"(?<![\w-])--[a-z][a-z-]*", rest):
                        if flag not in help_flags(tool):
                            bad.append(f"{rel}: {tool} {flag}")
        self.assertEqual(bad, [], "\n".join(bad))

    def test_architecture_names_tracker_vocabulary(self):
        server = load_server()
        arch = text("ARCHITECTURE.md")
        words = list(server.tracker.ALLOWED) + list(server.tracker.BLOCKER_TYPES) + list(server.REQUIRED_GATES)
        missing = [w for w in words if not re.search(rf"(?<![\w-]){re.escape(w)}(?![\w-])", arch)]
        self.assertEqual(missing, [])
        self.assertIn(server.RECEIPT_SCHEMA, arch)

    def test_no_phantom_test_files(self):
        bad = []
        for rel in ("README.md", "CONTRIBUTING.md", "ARCHITECTURE.md"):
            for name in set(re.findall(r"\b(test_\w+\.py|[\w.-]+\.test\.js)\b", text(rel))):
                if not (list(ROOT.glob(f"tests/**/{name}")) or (ROOT / "mcp/tracker-server" / name).is_file()):
                    bad.append(f"{rel}: {name}")
        self.assertEqual(bad, [])

    def test_removed_things_stay_removed(self):
        hits = []
        for rel in REMOVED_DOCS:
            for n, line in enumerate(text(rel).splitlines(), 1):
                for rx, why in REMOVED:
                    if rx.search(line):
                        hits.append(f"{rel}:{n}: {why}")
                if "lualatex" in line.lower() and "main_example" not in line:
                    hits.append(f"{rel}:{n}: CVs compile with tectonic (lualatex only for the main_example smoke)")
        self.assertEqual(hits, [], "\n".join(hits))

    def test_readme_links_setup_prompt(self):
        self.assertIn("](SETUP-PROMPT.md)", text("README.md"))
        self.assertIn("](ARCHITECTURE.md)", text("README.md"))


class Detector(unittest.TestCase):
    """The checks above must be able to fail."""

    def test_candidate_paths_flags_a_made_up_tool(self):
        doc = "Run `python3 tools/no_such_gate.py --x` and `templates/<name>/x.md`."
        self.assertEqual(candidate_paths(doc), ["tools/no_such_gate.py"])
        self.assertFalse(resolves("tools/no_such_gate.py"))
        self.assertTrue(resolves("config/profile.json"))  # gitignored, generated by setup.sh

    def test_help_flags_are_real(self):
        self.assertIn("--kind", help_flags("browser_guard"))
        self.assertIn("--json", help_flags("posting_guard"))
        self.assertNotIn("--no-such-flag", help_flags("hard_gates"))


if __name__ == "__main__":
    unittest.main()
