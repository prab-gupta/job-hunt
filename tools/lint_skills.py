#!/usr/bin/env python3
"""Lint the repo's skill, command, manifest and markdown-link surfaces.

Run from anywhere: python tools/lint_skills.py [--links touched|all|off]

Checks:
- Every SKILL.md (.agents/skills/*, .claude/skills/*) has YAML frontmatter that
  parses (PyYAML when installed, else a stdlib fallback), with non-empty `name`
  and `description`
- `allowed-tools` entries of the form `Bash(bun run <path> *)` point at files
  that exist (skill paths resolve relative to the repo root and to .agents/)
- Copy parity: .agents/skills/ is canonical; .claude/skills/ holds byte-identical
  copies (no symlinks). Fix drift with `python3 tools/sync_skills.py`.
- Cross-IDE manifests: .mcp.json, .cursor/mcp.json, .claude-plugin/plugin.json
  are valid, agree on MCP server names, and the plugin paths exist
- Every .claude/commands/*.md starts with a `# /<name>` title
- .claude/settings.json is valid JSON with a permissions.allow list
- Relative markdown links resolve in a fresh clone. Scope is set by --links:
    all (default)  every markdown file in the repo. In a git checkout only
                   tracked .md/.mdc files are scanned and a link target must be
                   tracked (a file, or a directory holding tracked files), so a
                   link to a gitignored or local-only file fails here, not on
                   someone else's clone. Outside git every file on disk counts.
    touched        only LINK_SCOPE_TOUCHED docs (quick local check)
    off            skip link checks

Exit code 0 on success, 1 with a failure list otherwise.
"""

from __future__ import annotations

import argparse
import json
import os
import re
import subprocess
import sys
from pathlib import Path

try:  # optional: stdlib fallback below is used when PyYAML is absent
    import yaml
except ImportError:
    yaml = None

ROOT = Path(__file__).resolve().parent.parent
SKILL_TREES = (".agents/skills", ".claude/skills")
# Quick-check subset for --links touched.
LINK_SCOPE_TOUCHED = ("AGENTS.md", ".cursor/rules/skill-routing.mdc")
# Local state / build output that must not count towards copy parity.
PARITY_SKIP_DIRS = {"node_modules", "__pycache__", "job_scraper", ".git"}
PARITY_SKIP_FILES = {".DS_Store", "bun.lock", "seen_jobs.json", "notion_sync.json"}
PARITY_SKIP_SUFFIXES = (".pyc", ".log")
LINK_SKIP_DIRS = PARITY_SKIP_DIRS | {".venv", "venv", ".backup", ".agents/plugins"}


def rel(root: Path, path: Path) -> str:
    return str(path.relative_to(root))


# --- frontmatter -----------------------------------------------------------

_KEY = re.compile(r"^([A-Za-z0-9_][A-Za-z0-9_.-]*):(?:\s+(.*))?$")


def _unquote(v: str) -> str:
    v = v.strip()
    if len(v) >= 2 and v[0] == v[-1] and v[0] in "\"'":
        return v[1:-1]
    return v


def _fallback_frontmatter(block: str) -> dict:
    """Tiny YAML subset: `key: value`, quoted values, `>`/`|` block scalars, indented continuations."""
    data: dict[str, str] = {}
    key = None
    folded = False
    parts: list[str] = []

    def flush():
        if key is not None:
            data[key] = (" " if folded else "\n").join(p for p in parts if p != "").strip()

    for raw in block.splitlines():
        if not raw.strip() or raw.lstrip().startswith("#"):
            continue
        if raw[0] in " \t-":
            if key is None:
                raise ValueError("indented line before any key")
            parts.append(raw.strip())
            continue
        m = _KEY.match(raw)
        if not m:
            raise ValueError(f"not a `key: value` line: {raw[:60]!r}")
        flush()
        key, value = m.group(1), (m.group(2) or "").strip()
        if value in (">", "|", ">-", "|-", ">+", "|+"):
            folded, parts = value.startswith(">"), []
        else:
            folded, parts = True, [_unquote(value)] if value else []
    flush()
    return data


def parse_frontmatter(text: str, use_yaml: bool = True) -> dict:
    """Return the frontmatter mapping or raise ValueError."""
    if not text.startswith("---\n"):
        raise ValueError("missing YAML frontmatter (file must start with ---)")
    end = text.find("\n---", 4)
    if end == -1:
        raise ValueError("unterminated YAML frontmatter")
    block = text[4:end]
    if use_yaml and yaml is not None:
        try:
            data = yaml.safe_load(block)
        except yaml.YAMLError as exc:
            raise ValueError(f"frontmatter is not valid YAML: {exc}") from exc
        if not isinstance(data, dict):
            raise ValueError("frontmatter did not parse to a mapping")
        return data
    return _fallback_frontmatter(block)


# --- per-file checks -------------------------------------------------------

def check_skill(root: Path, path: Path) -> list[str]:
    errors: list[str] = []
    where = rel(root, path)
    try:
        data = parse_frontmatter(path.read_text(encoding="utf-8"))
    except ValueError as exc:
        return [f"{where}: {exc}"]
    for key in ("name", "description"):
        if not data.get(key):
            errors.append(f"{where}: frontmatter missing required key '{key}'")

    allowed = data.get("allowed-tools", "")
    if isinstance(allowed, str):
        for match in re.finditer(r"bun run ([^\s)]+)", allowed):
            target = match.group(1).rstrip("*")
            if not target or target.endswith("/"):
                continue
            # Targets may contain globs (e.g. .agents/skills/*/cli/src/cli.ts);
            # require at least one existing file to match.
            if "*" in target:
                if not list(root.glob(target)) and not list((root / ".agents").glob(target)):
                    errors.append(f"{where}: allowed-tools glob matches no files: {target}")
            elif not any(c.is_file() for c in (root / target, root / ".agents" / target)):
                errors.append(f"{where}: allowed-tools references a missing file: {target}")
    return errors


def check_command(root: Path, path: Path) -> list[str]:
    lines = path.read_text(encoding="utf-8").lstrip().splitlines()
    first = lines[0] if lines else ""
    if not first.startswith("# /"):
        return [f"{rel(root, path)}: command file must start with a '# /<name>' title (found: {first[:50]!r})"]
    return []


def check_settings(root: Path) -> list[str]:
    try:
        data = json.loads((root / ".claude/settings.json").read_text(encoding="utf-8"))
    except (OSError, json.JSONDecodeError) as exc:
        return [f".claude/settings.json: {exc}"]
    if not isinstance(data, dict):
        return [".claude/settings.json: expected top-level JSON value to be an object"]
    permissions = data.get("permissions", {})
    if not isinstance(permissions, dict):
        return [".claude/settings.json: expected permissions to be an object"]
    if not isinstance(permissions.get("allow"), list):
        return [".claude/settings.json: expected permissions.allow to be a list"]
    return []


# --- copy parity -----------------------------------------------------------

def skill_files(base: Path) -> dict[str, Path]:
    """Relative-path -> file for every parity-relevant file under a skills tree."""
    out: dict[str, Path] = {}
    if not base.is_dir():
        return out
    for dirpath, dirnames, filenames in os.walk(base):
        dirnames[:] = [d for d in dirnames if d not in PARITY_SKIP_DIRS]
        for name in filenames:
            if name in PARITY_SKIP_FILES or name.endswith(PARITY_SKIP_SUFFIXES):
                continue
            p = Path(dirpath) / name
            out[str(p.relative_to(base))] = p
    return out


def check_parity(root: Path) -> list[str]:
    errors: list[str] = []
    for tree in SKILL_TREES:
        base = root / tree
        links = [p for p in base.rglob("*") if p.is_symlink() and "node_modules" not in p.parts] if base.is_dir() else []
        errors += [f"{rel(root, p)}: symlink in skill tree (use real copies; see tools/sync_skills.py)" for p in links]
    canon, copy = skill_files(root / SKILL_TREES[0]), skill_files(root / SKILL_TREES[1])
    for name in sorted(canon.keys() - copy.keys()):
        errors.append(f"copy parity: {name} exists in .agents/skills but not .claude/skills (run tools/sync_skills.py)")
    for name in sorted(copy.keys() - canon.keys()):
        errors.append(f"copy parity: {name} exists in .claude/skills but not .agents/skills (canonical root)")
    for name in sorted(canon.keys() & copy.keys()):
        if canon[name].read_bytes() != copy[name].read_bytes():
            errors.append(f"copy parity: {name} differs between .agents/skills and .claude/skills")
    return errors


# --- manifests -------------------------------------------------------------

def check_manifests(root: Path) -> list[str]:
    errors: list[str] = []
    names: dict[str, set[str]] = {}
    for rel_path in (".mcp.json", ".cursor/mcp.json", ".claude-plugin/plugin.json"):
        p = root / rel_path
        if not p.is_file():
            errors.append(f"{rel_path}: missing cross-IDE manifest")
            continue
        try:
            data = json.loads(p.read_text(encoding="utf-8"))
        except json.JSONDecodeError as exc:
            errors.append(f"{rel_path}: invalid JSON: {exc}")
            continue
        servers = data.get("mcpServers") if isinstance(data, dict) else None
        if not isinstance(servers, dict):
            errors.append(f"{rel_path}: mcpServers must be an object")
        else:
            names[rel_path] = set(servers)
        if rel_path.endswith("plugin.json") and isinstance(data, dict):
            for key in ("name", "version", "description"):
                if not data.get(key):
                    errors.append(f"{rel_path}: plugin.json missing required key '{key}'")
            for key in ("skills", "commands"):
                value = data.get(key)
                for target in ([value] if isinstance(value, str) else value or []):
                    if not (root / target).exists():
                        errors.append(f"{rel_path}: {key} path {target!r} does not exist")
    if len({frozenset(v) for v in names.values()}) > 1:
        errors.append("MCP server set differs across manifests: " + ", ".join(f"{k}={sorted(v)}" for k, v in names.items()))
    if not (root / ".cursor/rules/skill-routing.mdc").is_file():
        errors.append(".cursor/rules/skill-routing.mdc: missing Cursor routing rule")
    return errors


# --- markdown links --------------------------------------------------------

_FENCE = re.compile(r"^\s*(```|~~~)")
_INLINE_CODE = re.compile(r"`[^`]*`")
_LINK = re.compile(r"(?<!!)\[[^\]]*\]\(\s*<?([^)\s>]+)>?(?:\s+\"[^\"]*\")?\s*\)")
_EXTERNAL = re.compile(r"^(?:[a-z][a-z0-9+.-]*:|//|#|/)", re.I)


def tracked_paths(root: Path) -> set[str] | None:
    """Tracked files plus their parent dirs (repo-relative), or None outside git."""
    try:
        out = subprocess.run(["git", "ls-files", "-z"], cwd=root, capture_output=True, check=True).stdout
    except (OSError, subprocess.CalledProcessError):
        return None
    if not (root / ".git").exists():
        return None
    paths: set[str] = set()
    for name in out.decode("utf-8", "replace").split("\0"):
        if name:
            parts = name.split("/")
            paths.update("/".join(parts[:i]) for i in range(1, len(parts) + 1))
    return paths


def check_links_in(root: Path, path: Path, tracked: set[str] | None = None) -> list[str]:
    errors: list[str] = []
    in_fence = False
    for n, line in enumerate(path.read_text(encoding="utf-8", errors="replace").splitlines(), 1):
        if _FENCE.match(line):
            in_fence = not in_fence
            continue
        if in_fence:
            continue
        for m in _LINK.finditer(_INLINE_CODE.sub("", line)):
            target = m.group(1)
            if _EXTERNAL.match(target):
                continue
            target = target.split("#", 1)[0].split("?", 1)[0]
            if not target:
                continue
            dest = (path.parent / target).resolve()
            ok = dest.exists()
            if ok and tracked is not None:
                try:
                    ok = dest == root.resolve() or str(dest.relative_to(root.resolve())) in tracked
                except ValueError:
                    ok = False
            if not ok:
                errors.append(f"{rel(root, path)}:{n}: broken link: {m.group(1)}")
    return errors


def markdown_files(root: Path):
    for dirpath, dirnames, filenames in os.walk(root):
        dirnames[:] = [d for d in dirnames if d not in LINK_SKIP_DIRS and not d.startswith(".git")]
        for name in filenames:
            if name.endswith((".md", ".mdc")):
                yield Path(dirpath) / name


def check_links(root: Path, mode: str) -> list[str]:
    if mode == "off":
        return []
    tracked = tracked_paths(root)
    if mode != "all":
        files = [root / r for r in LINK_SCOPE_TOUCHED if (root / r).is_file()]
    elif tracked is not None:
        files = [root / p for p in sorted(tracked) if p.endswith((".md", ".mdc")) and (root / p).is_file()
                 and not set(Path(p).parts) & LINK_SKIP_DIRS]
    else:
        files = list(markdown_files(root))
    errors: list[str] = []
    for f in files:
        errors += check_links_in(root, f, tracked)
    return errors


# --- driver ----------------------------------------------------------------

def run(root: Path = ROOT, links: str = "all") -> list[str]:
    errors: list[str] = []
    skills = [p for tree in SKILL_TREES for p in sorted((root / tree).glob("*/SKILL.md"))]
    commands = sorted((root / ".claude/commands").glob("*.md"))
    if not skills:
        errors.append("no SKILL.md files found - glob roots are wrong or the tree moved")
    if not commands:
        errors.append("no command files found under .claude/commands/")
    for skill in skills:
        errors += check_skill(root, skill)
    for command in commands:
        errors += check_command(root, command)
    errors += check_settings(root)
    errors += check_parity(root)
    errors += check_manifests(root)
    errors += check_links(root, links)
    return errors


def main() -> int:
    ap = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    ap.add_argument("--links", choices=("all", "touched", "off"), default="all")
    args = ap.parse_args()
    if yaml is None and os.environ.get("CI"):
        print("lint_skills: PyYAML is required in CI (pip install pyyaml); the stdlib fallback is local-only")
        return 1
    errors = run(ROOT, args.links)
    if errors:
        print(f"lint_skills: {len(errors)} failure(s) (links={args.links})")
        for err in errors:
            print(f"  - {err}")
        return 1
    print(f"lint_skills: OK (links={args.links}; frontmatter via {'PyYAML' if yaml else 'stdlib fallback'})")
    return 0


if __name__ == "__main__":
    sys.exit(main())
