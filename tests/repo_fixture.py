"""Builds a minimal, clean fixture repo for the guard/lint tests (offline, stdlib)."""
from __future__ import annotations

import json
import sys
from pathlib import Path

TOOLS = Path(__file__).resolve().parent.parent / "tools"
if str(TOOLS) not in sys.path:
    sys.path.insert(0, str(TOOLS))

import security_guards as sg  # noqa: E402

TRACKER = {"command": "python3", "args": ["mcp/tracker-server/server.py"]}


def write(root: Path, rel: str, text: str) -> Path:
    p = root / rel
    p.parent.mkdir(parents=True, exist_ok=True)
    p.write_text(text, encoding="utf-8")
    return p


def write_json(root: Path, rel: str, data) -> Path:
    return write(root, rel, json.dumps(data, indent=2))


SKILL_MD = "---\nname: demo\ndescription: >\n  A demo skill\n  over two lines.\n---\n\n# Demo\n"


def make_clean_repo(root: Path) -> Path:
    write_json(root, ".claude/settings.json", {"permissions": {"allow": sorted(sg.ALLOWED_PERMISSIONS)}})
    rules = list(sg.REQUIRED_IGNORE_RULES) + sorted(sg.ALLOWED_IGNORE_NEGATIONS)
    write(root, ".gitignore", "\n".join(rules) + "\n")
    servers = {"mcpServers": {"tracker": TRACKER}}
    write_json(root, ".mcp.json", servers)
    write_json(root, ".cursor/mcp.json", servers)
    write_json(
        root,
        ".claude-plugin/plugin.json",
        {
            "name": "demo",
            "version": "0.1.0",
            "description": "demo plugin",
            "skills": "./.agents/skills",
            "commands": "./.claude/commands",
            **servers,
        },
    )
    for tree in (".agents/skills", ".claude/skills"):
        write(root, f"{tree}/demo/SKILL.md", SKILL_MD)
        write_json(root, f"{tree}/demo/cli/package.json", {"name": "demo", "scripts": {"test": "bun test"}})
    write(root, ".claude/commands/go.md", "# /go\n\nDo it.\n")
    write(root, ".cursor/rules/skill-routing.mdc", "---\ndescription: routing\nalwaysApply: true\n---\n\n# Routing\n")
    write(root, "AGENTS.md", "---\nframework_version: 1.0.0\n---\n\n# Agents\n\nSee [skills](.agents/skills/demo/SKILL.md).\n")
    return root
