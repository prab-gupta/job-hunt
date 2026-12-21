#!/usr/bin/env python3
"""Supply-chain guards for the template's riskiest surfaces.

Run from anywhere: python tools/security_guards.py

This repo ships pre-approved Claude Code permissions and CLI code that every
fork user executes. These guards make the dangerous changes LOUD, not
impossible: a PR that intentionally needs one of them must update the
allowlists in this file in the same diff, so the change is explicit and
reviewable rather than buried.

Checks:
1. .claude/settings.json — every permissions.allow entry must be in the exact
   allowlist below. Catches permission widening (e.g. Bash(*), Bash(curl:*)),
   which would auto-approve commands on every fork. The same file's `hooks`
   key is held to an allowlist too: a hook runs automatically when its event
   fires, with no prompt, so it is strictly more dangerous than a pre-approved
   permission.
2. .gitignore — the personal-data ignore rules must all still be present,
   and no un-allowlisted negation (!pattern) may re-include them. Catches
   weakening that would make future users silently commit their tracker,
   profile exports, or application archives.
3. .agents/**/package.json — no npm/bun lifecycle scripts (preinstall,
   install, postinstall, prepare, prepack) and no trustedDependencies.
   Catches code execution smuggled into `bun install`.

4. Cross-IDE manifests (.mcp.json, .cursor/mcp.json, .claude-plugin/plugin.json)
   — every MCP server must match the pinned ALLOWED_MCP_SERVERS command/args
   and the server sets must agree across the three files. Hooks are rejected
   in .claude-plugin/plugin.json and .cursor/hooks.json too (ALLOWED_HOOKS).
5. Every tracked or new non-ignored text file is scanned for personal emails,
   phone numbers, private local paths, hardcoded candidate identifiers and
   credential shapes.

Stdlib only. Exit 0 on success, 1 with a failure list otherwise.
"""

import ast
import hashlib
import json
import os
import re
import subprocess
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent

# The exact permission entries the template ships. A PR that adds or changes
# an entry must add it here too - that is the point: the diff shows both.
ALLOWED_PERMISSIONS = {
    "Skill(job-application-assistant)",
    "Bash(bun run:*)",
    "Bash(python salary_lookup.py:*)",
    "Bash(python3 salary_lookup.py:*)",
    "Bash(pdftotext:*)",
}

# Top-level keys .claude/settings.json may carry (hooks are checked separately and must be empty).
SETTINGS_TOP_KEYS = {"permissions", "$schema"}

# Personal-data ignore rules that must never disappear from .gitignore.
REQUIRED_IGNORE_RULES = [
    "salary_data.json",
    # Depth-independent: the job-scraper skill resolves `job_scraper/` relative
    # to its own directory, so the state file lands under .claude/skills/... and
    # a repo-rooted rule silently fails to match it.
    "**/job_scraper/seen_jobs.json",
    "**/job_scraper/notion_sync.json",
    "**/job_scraper/*.md",
    "*_BehavioralReport.pdf",
    "linkedin_Profile.pdf",
    "cv/main_*.*",
    "!cv/main_example.tex",
    # ATS text extractions (/apply step 5d) carry the CV's full text.
    "cv/*.txt",
    "cover_letters/cover_*.*",
    # /apply also recognizes the uppercase Cover_* naming variant.
    "cover_letters/Cover_*.*",
    "documents/cv/**",
    "documents/linkedin/**",
    "documents/diplomas/**",
    "documents/references/**",
    "documents/applications/**",
    "documents/postings/**",
    "documents/interview/**",
    "job_search_tracker.csv",
    "gmail_sync/",
    "reports/",
    "upskill/*.md",
    # Depth-independent twin of the rule above. The upskill *skill* resolves
    # `upskill/` relative to its own directory - the same observed behavior
    # the **/job_scraper rules exist for - so reports can land at
    # .claude/skills/upskill/upskill/*.md where the rooted rule cannot see
    # them. `**/upskill/*.md` would also ignore the skill's own SKILL.md
    # (the directory shares the name), so the report-file prefix is pinned.
    "**/upskill/report-*.md",
    # Not personal data but the same failure mode: /add-portal can generate a
    # skill for a portal that only returns usable content through a paid
    # fetching service, and that skill reads an API token from the environment.
    ".env",
    ".env.*",
    "config/profile.json",
    "config/.env",
    ".secrets/",
    "applications.csv",
    "data/csvs/applications.csv",
    "loop/",
    # Staged upload copies of tailored CVs (tools/browser_guard.py stage).
    "browser_sandbox/",
    "docs/needs-you.md",
    ".cursor/*",
    ".cursor/rules/*",
    # Company research cache (/apply Step 3, /interview Step 2). Referenced
    # from commands, not a skill, so a plain rooted rule is correct here -
    # unlike the **/-prefixed job_scraper/upskill rules above.
    "company_research/*.json",
    ".deepeval/",
]

# Negation (re-include) rules the template legitimately ships. .gitignore is
# order-sensitive: a later `!pattern` re-includes a path an earlier rule
# excluded, so a rule can be physically present in REQUIRED_IGNORE_RULES yet
# no longer ignored (e.g. adding `!salary_data.json`). Set membership on the
# required rules cannot see that. Any negation outside this allowlist is a
# failure - add an intentional one here in the same PR, exactly as with
# ALLOWED_PERMISSIONS, so the widening is explicit and reviewable.
ALLOWED_IGNORE_NEGATIONS = {
    "!cover_letters/OpenFonts/fonts/**",
    "!cv/main_example.tex",
    "!cover_letters/cover_example.tex",
    "!documents/**/.gitkeep",
    "!config/.env.example",
    "!tests/**",
    "!.cursor/mcp.json",
    "!.cursor/rules/",
    "!.cursor/rules/skill-routing.mdc",
    "!.github/upstream-wontport.txt",
}

# The only MCP servers the template ships, pinned by exact command + args per
# manifest. The plugin manifest may use ${CLAUDE_PLUGIN_ROOT} so the path works
# from a plugin install dir. Adding a server or changing a command means editing
# this table in the same PR.
ALLOWED_MCP_SERVERS = {
    "tracker": [
        {"command": "python3", "args": ["mcp/tracker-server/server.py"]},
        {"command": "python3", "args": ["${CLAUDE_PLUGIN_ROOT}/mcp/tracker-server/server.py"]},
        # Plugin install: server code lives in the plugin dir, data must live in the user's project.
        {"command": "python3", "args": ["${CLAUDE_PLUGIN_ROOT}/mcp/tracker-server/server.py"],
         "env": {"TRACKER_ROOT": "${CLAUDE_PROJECT_DIR}"}},
    ],
}
MCP_MANIFESTS = (".mcp.json", ".cursor/mcp.json", ".claude-plugin/plugin.json")
HOOK_MANIFESTS = (".claude/settings.json", ".claude-plugin/plugin.json", ".cursor/hooks.json")

# sha256(token.lower())[:16] of candidate names/employers/handles scrubbed in U1
# (real values are never written here).
DENY_HASHES = {
    "83637d3c882d93a8", "ebe475f8e6050882", "56946270e8a5407a", "885a8ac9a0324012",
    "62a0fc3ae94d3390", "9e10cd90500e2a6a", "6f5e7529d6aa7a2d", "24de1565e6e96283",
    "6811aa7b8be7cba6", "2bfcf760e32e5c9e", "b24cb9d2679dc1b9", "8f01f824dd7aa2d2",
    "c2a92bfac322224a", "504b0b1d55f64865",
}
EMAIL = re.compile(r"[A-Za-z0-9._%+-]+@([A-Za-z0-9-]+\.)+[A-Za-z]{2,}")
SAFE_EMAIL_DOMAIN = re.compile(r"(^|\.)example\.(com|org|net)$|(^|\.)noreply\.github\.com$")
PHONE = re.compile(r"(?<![\w.])\+\d{1,3}[ -]?\(?\d{2,4}\)?(?:[ -]?\d{2,4}){2,4}(?!\d)")
FAKE_PHONE = re.compile(r"555|1234|0000|XX|xx")
PRIVATE_PATH = re.compile(r"/Users/[A-Za-z_]|/home/[a-z_][a-z0-9_-]*/|~/\.proficiently|C:\\Users\\")
SECRET = re.compile(
    r"AKIA[0-9A-Z]{16}|-----BEGIN (?:RSA |EC |OPENSSH |DSA )?PRIVATE KEY-----|"
    r"\bsk-[A-Za-z0-9_-]{20,}|\bgh[pousr]_[A-Za-z0-9]{30,}|\bxox[baprs]-[A-Za-z0-9-]{10,}|AIza[0-9A-Za-z_-]{35}"
)
TOKEN = re.compile(r"[A-Za-z0-9]+")
SKIP_DIRS = {".git", "node_modules", "__pycache__", "venv", ".venv"}
MAX_SCAN_BYTES = 2_000_000

# Hook commands the template legitimately ships, as "<Event>:<command>" strings.
# Empty by design - the template ships no hooks at all.
#
# A hook is strictly more dangerous than a permissions.allow entry. A permission
# pre-approves something Claude may choose to do; a hook runs unconditionally when
# its event fires, with no prompt and no model decision in between. Cloning a repo
# and opening it is enough. This is the vector the Shai-Hulud worm used in its
# August 2026 wave, planting a SessionStart hook in .claude/settings.json that
# executed on session start:
# https://research.jfrog.com/post/shai-hulud-is-back-august/
ALLOWED_HOOKS: set[str] = set()

FORBIDDEN_SCRIPTS = {"preinstall", "install", "postinstall", "prepare", "prepack"}


def _hook_commands(event: str, entries: object):
    """Yield "<Event>:<command>" for every command a hook event would run.

    Fails closed: any shape this does not recognise yields a marker that cannot
    be in the allowlist, so an unfamiliar hook layout is rejected rather than
    silently skipped. Handles Claude's nested `{"hooks": [{"command": ...}]}`
    and Cursor's flat `{"command": ...}` entries.
    """
    unrecognised = f"{event}:<unrecognised hook shape>"
    if not isinstance(entries, list):
        yield unrecognised
        return
    for entry in entries:
        if not isinstance(entry, dict):
            yield unrecognised
            continue
        if isinstance(entry.get("command"), str):
            yield f"{event}:{entry['command']}"
            continue
        inner = entry.get("hooks")
        if not isinstance(inner, list):
            yield unrecognised
            continue
        for hook in inner:
            command = hook.get("command") if isinstance(hook, dict) else None
            yield f"{event}:{command}" if isinstance(command, str) else unrecognised


def _load_json(root: Path, rel: str, errors: list[str]):
    try:
        return json.loads((root / rel).read_text(encoding="utf-8"))
    except (OSError, json.JSONDecodeError) as exc:
        errors.append(f"{rel}: unreadable or invalid JSON: {exc}")
        return None


def check_hooks(root: Path) -> list[str]:
    """ALLOWED_HOOKS is enforced on every manifest an IDE could auto-run hooks from."""
    errors: list[str] = []
    for rel in HOOK_MANIFESTS:
        if not (root / rel).exists():
            continue
        data = _load_json(root, rel, errors)
        if data is None:
            continue
        if not isinstance(data, dict):
            errors.append(f"{rel}: top-level JSON value must be an object")
            continue
        hooks = data.get("hooks", {})
        if not hooks:
            continue
        if not isinstance(hooks, dict):
            errors.append(f"{rel}: hooks must be an object")
            continue
        for event, entries in hooks.items():
            for command in _hook_commands(str(event), entries):
                if command not in ALLOWED_HOOKS:
                    errors.append(
                        f"{rel}: hook not in the reviewed allowlist: {command!r}. A hook runs "
                        "automatically when its event fires - it is never gated by the "
                        "permissions prompt, so it executes on every fork without the user "
                        "agreeing to anything. If this hook is intentional, add it to "
                        "ALLOWED_HOOKS in tools/security_guards.py in the same PR so the "
                        "addition is explicit and reviewable."
                    )
    return errors


def check_permissions(root: Path) -> list[str]:
    errors: list[str] = []
    rel = ".claude/settings.json"
    data = _load_json(root, rel, errors)
    if data is None:
        return errors
    if not isinstance(data, dict):
        return [f"{rel}: top-level JSON value must be an object"]
    extra_top = set(data) - SETTINGS_TOP_KEYS - {"hooks"}  # hooks are judged by check_hooks
    if extra_top:
        errors.append(
            f"{rel}: unreviewed top-level key(s) {sorted(extra_top)}: only {sorted(SETTINGS_TOP_KEYS)} "
            "are allowed (env, apiKeyHelper, statusLine, enableAllProjectMcpServers... run or redirect code "
            "on every fork). Extend SETTINGS_TOP_KEYS in the same PR if intentional."
        )
    permissions = data.get("permissions", {})
    if not isinstance(permissions, dict):
        return errors + [f"{rel}: permissions must be an object"]
    extra_perm = set(permissions) - {"allow"}
    if extra_perm:
        errors.append(f"{rel}: unreviewed permissions key(s) {sorted(extra_perm)}: only 'allow' is allowed")
    allow = permissions.get("allow", [])
    if not isinstance(allow, list) or not all(isinstance(entry, str) for entry in allow):
        return errors + [f"{rel}: permissions.allow must be a list of strings"]
    for entry in allow:
        if entry not in ALLOWED_PERMISSIONS:
            errors.append(
                f"{rel}: permission not in the reviewed allowlist: {entry!r}. "
                "Pre-approved permissions run without prompting on every fork. If this entry is "
                "intentional, add it to ALLOWED_PERMISSIONS in tools/security_guards.py in the "
                "same PR so the widening is explicit and reviewable."
            )
    return errors


def check_gitignore(root: Path) -> list[str]:
    errors: list[str] = []
    try:
        lines = [line.strip() for line in (root / ".gitignore").read_text(encoding="utf-8").splitlines()]
    except OSError as exc:
        return [f".gitignore: unreadable: {exc}"]
    rules = set(lines)
    for rule in REQUIRED_IGNORE_RULES:
        if rule not in rules:
            errors.append(
                f".gitignore: required personal-data rule missing: {rule!r}. "
                "These rules keep fork users from committing personal data. If the rule moved "
                "or was renamed intentionally, update REQUIRED_IGNORE_RULES in "
                "tools/security_guards.py in the same PR."
            )
    for line in lines:
        if line.startswith("!") and line not in ALLOWED_IGNORE_NEGATIONS:
            errors.append(
                f".gitignore: negation rule not in the reviewed allowlist: {line!r}. "
                "A negation re-includes a path an earlier rule excluded and can silently "
                "re-expose personal data (a required ignore rule stays present but stops "
                "taking effect). If this negation is intentional, add it to "
                "ALLOWED_IGNORE_NEGATIONS in tools/security_guards.py in the same PR."
            )
    return errors


def check_package_manifests(root: Path) -> list[str]:
    errors: list[str] = []
    manifests = [
        p
        for tree in (".agents/skills", ".claude/skills")
        for p in (root / tree).glob("**/package.json")
        if "node_modules" not in p.parts
    ]
    if not manifests:
        errors.append(".agents/skills: no package.json files found - glob roots are wrong or the tree moved")
    for manifest in manifests:
        relpath = manifest.relative_to(root)
        try:
            data = json.loads(manifest.read_text(encoding="utf-8"))
        except (OSError, json.JSONDecodeError) as exc:
            errors.append(f"{relpath}: unreadable or invalid JSON: {exc}")
            continue
        if not isinstance(data, dict):
            errors.append(f"{relpath}: top-level JSON value must be an object")
            continue
        scripts = data.get("scripts", {})
        if not isinstance(scripts, dict):
            errors.append(f"{relpath}: scripts must be an object")
            continue
        bad = FORBIDDEN_SCRIPTS & set(scripts)
        if bad:
            errors.append(
                f"{relpath}: lifecycle script(s) {sorted(bad)} are forbidden - they execute "
                "arbitrary code during `bun install` on every fork user's machine."
            )
        if "trustedDependencies" in data:
            errors.append(
                f"{relpath}: trustedDependencies is forbidden - it re-enables dependency "
                "lifecycle scripts that bun blocks by default."
            )
    return errors


def check_mcp_manifests(root: Path) -> list[str]:
    errors: list[str] = []
    name_sets: dict[str, set[str]] = {}
    for rel in MCP_MANIFESTS:
        if not (root / rel).exists():
            errors.append(f"{rel}: missing cross-IDE MCP manifest")
            continue
        data = _load_json(root, rel, errors)
        if data is None:
            continue
        servers = data.get("mcpServers") if isinstance(data, dict) else None
        if not isinstance(servers, dict):
            errors.append(f"{rel}: mcpServers must be an object")
            continue
        name_sets[rel] = set(servers)
        for name, spec in servers.items():
            if name not in ALLOWED_MCP_SERVERS:
                errors.append(
                    f"{rel}: MCP server not in the reviewed allowlist: {name!r}. Add it to "
                    "ALLOWED_MCP_SERVERS in tools/security_guards.py in the same PR."
                )
                continue
            got = {"command": spec.get("command"), "args": spec.get("args")} if isinstance(spec, dict) else None
            if got is not None and "env" in spec:
                got["env"] = spec["env"]
            extra = set(spec) - {"command", "args", "env"} if isinstance(spec, dict) else set()
            if got not in ALLOWED_MCP_SERVERS[name] or extra:
                errors.append(
                    f"{rel}: MCP server {name!r} command/args not in the reviewed allowlist: {spec!r}"
                )
    if len({frozenset(v) for v in name_sets.values()}) > 1:
        detail = ", ".join(f"{k}={sorted(v)}" for k, v in name_sets.items())
        errors.append(f"MCP server set differs across manifests: {detail}")
    return errors


def iter_scan_files(root: Path):
    """Tracked + new non-ignored files in a git checkout, else a plain walk (fresh-clone copies)."""
    if (root / ".git").exists():
        out = subprocess.run(
            ["git", "ls-files", "-z", "--cached", "--others", "--exclude-standard"],
            cwd=root, capture_output=True,
        )
        if out.returncode == 0:
            for rel in filter(None, out.stdout.decode().split("\0")):
                yield rel
            return
    for dirpath, dirnames, filenames in os.walk(root):
        dirnames[:] = [d for d in dirnames if d not in SKIP_DIRS]
        for name in filenames:
            yield str((Path(dirpath) / name).relative_to(root))


def scan_text(rel: str, text: str) -> list[str]:
    problems: list[str] = []
    for n, line in enumerate(text.splitlines(), 1):
        for m in EMAIL.finditer(line):
            if not SAFE_EMAIL_DOMAIN.search(m.group(0).split("@", 1)[1]):
                problems.append(f"{rel}:{n}: personal email")
        for m in PHONE.finditer(line):
            if not FAKE_PHONE.search(m.group(0)):
                problems.append(f"{rel}:{n}: phone number")
        if PRIVATE_PATH.search(line):
            problems.append(f"{rel}:{n}: private local path")
        if SECRET.search(line):
            problems.append(f"{rel}:{n}: secret or credential")
        for tok in {t.lower() for t in TOKEN.findall(line)}:
            if hashlib.sha256(tok.encode()).hexdigest()[:16] in DENY_HASHES:
                problems.append(f"{rel}:{n}: hardcoded candidate identifier")
    return problems


def check_leaks(root: Path) -> list[str]:
    errors: list[str] = []
    for rel in iter_scan_files(root):
        p = root / rel
        if p.is_symlink() or not p.is_file() or p.stat().st_size > MAX_SCAN_BYTES:
            continue
        data = p.read_bytes()
        if b"\0" in data:
            continue
        errors.extend(scan_text(rel, data.decode("utf-8", "replace")))
    return errors


def check_runner_guards(root: Path) -> list[str]:
    """Static safety checks over runner/: forbid browser launch(), direct sync_tracker/CSV access, and non-auditor actor."""
    runner_dir = root / "runner"
    if not runner_dir.is_dir():
        return []
    errors: list[str] = []
    for path in sorted(runner_dir.rglob("*.py")):
        rel = path.relative_to(root).as_posix()
        try:
            tree = ast.parse(path.read_text(encoding="utf-8"), filename=rel)
        except (OSError, SyntaxError) as exc:
            errors.append(f"{rel}: unparseable Python source: {exc}")
            continue
        doc_nodes: set[int] = set()
        for parent in ast.walk(tree):
            body = getattr(parent, "body", None)
            if isinstance(body, list) and body:
                first = body[0]
                if isinstance(first, ast.Expr) and isinstance(first.value, ast.Constant) and isinstance(first.value.value, str):
                    doc_nodes.add(id(first.value))
        for node in ast.walk(tree):
            if isinstance(node, ast.Call):
                if isinstance(node.func, ast.Attribute) and node.func.attr in {"launch", "launch_persistent_context"}:
                    errors.append(f"{rel}:{node.lineno}: forbidden browser launch() call")
                if (
                    (isinstance(node.func, ast.Attribute) and node.func.attr == "import_module")
                    or (isinstance(node.func, ast.Name) and node.func.id in {"import_module", "__import__"})
                ):
                    if node.args and isinstance(node.args[0], ast.Constant) and isinstance(node.args[0].value, str):
                        if "sync_tracker" in node.args[0].value:
                            errors.append(f"{rel}:{node.lineno}: forbidden dynamic sync_tracker import")
            elif isinstance(node, ast.Import):
                for alias in node.names:
                    if "sync_tracker" in alias.name:
                        errors.append(f"{rel}:{node.lineno}: forbidden sync_tracker import")
            elif isinstance(node, ast.ImportFrom):
                mod = node.module or ""
                if "sync_tracker" in mod or any("sync_tracker" in alias.name for alias in node.names):
                    errors.append(f"{rel}:{node.lineno}: forbidden sync_tracker import")
            elif isinstance(node, ast.Constant) and isinstance(node.value, str) and id(node) not in doc_nodes:
                if "applications.csv" in node.value:
                    errors.append(f"{rel}:{node.lineno}: forbidden direct applications.csv reference")
                if node.value == "apply-auditor" and rel != "runner/nodes/auditor.py":
                    errors.append(f"{rel}:{node.lineno}: apply-auditor actor literal allowed only in runner/nodes/auditor.py")
    return errors


def run_all(root: Path = ROOT) -> list[str]:
    return (
        check_permissions(root)
        + check_hooks(root)
        + check_gitignore(root)
        + check_package_manifests(root)
        + check_mcp_manifests(root)
        + check_runner_guards(root)
        + check_leaks(root)
    )


def main() -> int:
    errors = run_all(ROOT)
    if errors:
        print(f"security_guards: {len(errors)} failure(s)")
        for err in errors:
            print(f"  - {err}")
        return 1
    print(
        "security_guards: OK (permissions allowlist, hooks allowlist, gitignore rules, "
        "package manifests, MCP allowlist, PII/secret scan)"
    )
    return 0


if __name__ == "__main__":
    sys.exit(main())
