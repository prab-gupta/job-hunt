"""Stdlib-only cross-harness bootstrap and readiness doctor CLI."""
from __future__ import annotations

import argparse
import functools
import importlib.util
import json
import os
import shutil
import subprocess
import sys
import tomllib
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Iterator

ROOT = Path(__file__).resolve().parent.parent
MANIFEST_PATHS = (".mcp.json", ".cursor/mcp.json", ".claude-plugin/plugin.json")


def _which(binary: str) -> str | None:
    return shutil.which(binary)


def _read_dotenv_map(env_path: Path) -> dict[str, str]:
    values: dict[str, str] = {}
    if not env_path.is_file():
        return values
    for raw in env_path.read_text(encoding="utf-8").splitlines():
        line = raw.strip()
        if not line or line.startswith("#") or "=" not in line:
            continue
        key, val = line.split("=", 1)
        key = key.strip()
        val = val.strip().strip('"').strip("'")
        if key:
            values[key] = val
    return values


@functools.cache
def _load_browser_guard():
    guard_path = ROOT / "tools/browser_guard.py"
    spec = importlib.util.spec_from_file_location("bootstrap_browser_guard", guard_path)
    if spec is None or spec.loader is None:
        raise RuntimeError(f"Unable to load {guard_path}")
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


def _probe_cdp(cdp_url: str) -> tuple[bool, str]:
    bg = _load_browser_guard()
    res = bg.preflight(cdp_url)
    if res.get("ok"):
        browser = str(res.get("browser") or "").strip()
        suffix = f" ({browser})" if browser else ""
        return True, f"Chrome CDP reachable at {res.get('cdp_url', cdp_url)}{suffix}"
    return False, str(res.get("note") or res.get("error") or f"Chrome CDP not reachable at {cdp_url}")


def _run_readiness(root: Path) -> tuple[bool, str]:
    script = root / "scripts/verify_readiness.py"
    if not script.is_file():
        return False, "scripts/verify_readiness.py missing"
    res = subprocess.run([sys.executable, str(script)], cwd=root, capture_output=True, text=True)
    tail = (res.stdout.strip().splitlines() or ["readiness exited " + str(res.returncode)])[-1]
    return res.returncode == 0, tail


def _ensure_private_permissions(root: Path) -> None:
    env_file = root / ".env"
    if env_file.is_file():
        os.chmod(env_file, 0o600)
    secrets_dir = root / ".secrets"
    if secrets_dir.is_dir():
        os.chmod(secrets_dir, 0o700)
        for item in secrets_dir.iterdir():
            if item.is_file():
                os.chmod(item, 0o600)


@functools.cache
def _load_tracker_server():
    server_path = ROOT / "mcp/tracker-server/server.py"
    spec = importlib.util.spec_from_file_location("bootstrap_tracker_server", server_path)
    if spec is None or spec.loader is None:
        raise RuntimeError(f"Unable to load {server_path}")
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


def _init_deterministic_files(root: Path) -> list[str]:
    notes: list[str] = []
    setup_sh = root / "setup.sh"
    if setup_sh.is_file():
        res = subprocess.run(["bash", str(setup_sh)], cwd=root, capture_output=True, text=True)
        if res.returncode != 0:
            raise RuntimeError(f"setup.sh failed (exit {res.returncode}): {res.stderr or res.stdout}")
        notes.append("Initialized deterministic files via setup.sh")
    else:
        env_dst = root / ".env"
        env_src = root / "config/.env.example"
        if not env_dst.is_file() and env_src.is_file():
            shutil.copy(env_src, env_dst)
            notes.append("Created .env from config/.env.example")
        prof_dst = root / "config/profile.json"
        prof_src = root / "config/profile.example.json"
        if not prof_dst.is_file() and prof_src.is_file():
            shutil.copy(prof_src, prof_dst)
            notes.append("Created config/profile.json from config/profile.example.json")
        csv_src = root / "templates/applications_template.csv"
        if csv_src.is_file():
            srv = _load_tracker_server()
            primary = root / srv.CSV_REL[0]
            if not primary.is_file():
                primary.parent.mkdir(parents=True, exist_ok=True)
                shutil.copy(csv_src, primary)
                notes.append(f"Created {srv.CSV_REL[0]} from templates/applications_template.csv")
            for csv_rel in srv.CSV_REL[1:]:
                csv_dst = root / csv_rel
                if not csv_dst.is_file():
                    csv_dst.parent.mkdir(parents=True, exist_ok=True)
                    shutil.copy(primary, csv_dst)
                    notes.append(f"Created {csv_rel} from {srv.CSV_REL[0]}")
    _ensure_private_permissions(root)
    return notes


def _canonical_tracker_spec(root: Path) -> dict:
    return {
        "command": "python3",
        "args": [str((root / "mcp/tracker-server/server.py").resolve())],
        "env": {"TRACKER_ROOT": str(root.resolve())},
    }


def _backup_user_file(src: Path, home: Path) -> Path:
    backup_dir = home / "job-agent-backups"
    backup_dir.mkdir(parents=True, exist_ok=True)
    os.chmod(backup_dir, 0o700)
    stamp = datetime.now(timezone.utc).strftime("%Y%m%d-%H%M%S")
    dst = backup_dir / f"{src.name}.{stamp}"
    counter = 1
    while dst.exists():
        dst = backup_dir / f"{src.name}.{stamp}.{counter}"
        counter += 1
    shutil.copy2(src, dst)
    os.chmod(dst, 0o600)
    return dst


def _check_existing_tracker_root(label: str, cfg_path: Path, tracker_spec: Any, expected_root: str) -> tuple[bool, str]:
    if isinstance(tracker_spec, dict):
        env_obj = tracker_spec.get("env")
        if isinstance(env_obj, dict) and env_obj.get("TRACKER_ROOT"):
            raw_root = str(env_obj["TRACKER_ROOT"]).strip()
            if raw_root and "${" not in raw_root:
                try:
                    resolved_existing = str(Path(raw_root).expanduser().resolve())
                    resolved_expected = str(Path(expected_root).resolve())
                except OSError:
                    resolved_existing, resolved_expected = raw_root, expected_root
                if resolved_existing != resolved_expected:
                    return (
                        False,
                        f"{label} tracker MCP in {cfg_path} points TRACKER_ROOT to {raw_root}, expected {expected_root}",
                    )
    return True, f"{label} tracker MCP already present in {cfg_path}"


def _merge_codex_toml(codex_cfg: Path, spec: dict, home: Path, apply: bool) -> tuple[bool, str]:
    try:
        existing = codex_cfg.read_text(encoding="utf-8")
    except FileNotFoundError:
        existing = None
    if existing is not None:
        try:
            data = tomllib.loads(existing)
        except tomllib.TOMLDecodeError as exc:
            return False, f"Codex config {codex_cfg} invalid TOML: {exc}"
        if not isinstance(data, dict):
            return False, f"Codex config {codex_cfg} must be a TOML table"
        servers = data.get("mcp_servers")
        if servers is not None and not isinstance(servers, dict):
            return False, f"Codex config {codex_cfg} mcp_servers must be a table"
        if isinstance(servers, dict) and "tracker" in servers:
            return _check_existing_tracker_root("Codex", codex_cfg, servers["tracker"], spec["env"]["TRACKER_ROOT"])
    if not apply:
        return False, f"Codex tracker MCP missing from {codex_cfg} (re-run with --apply-mcp)"
    codex_cfg.parent.mkdir(parents=True, exist_ok=True)
    if existing is not None:
        _backup_user_file(codex_cfg, home)
    block = (
        "\n[mcp_servers.tracker]\n"
        f'command = {json.dumps(spec["command"])}\n'
        f'args = {json.dumps(spec["args"])}\n'
        "\n[mcp_servers.tracker.env]\n"
        f'TRACKER_ROOT = {json.dumps(spec["env"]["TRACKER_ROOT"])}\n'
    )
    existing_text = existing or ""
    prefix = "" if not existing_text or existing_text.endswith("\n") else "\n"
    codex_cfg.write_text(existing_text + prefix + block.lstrip("\n"), encoding="utf-8")
    return True, f"Merged tracker MCP into {codex_cfg}"


def _merge_antigravity_json(ag_cfg: Path, spec: dict, home: Path, apply: bool) -> tuple[bool, str]:
    data: dict = {}
    try:
        raw_text = ag_cfg.read_text(encoding="utf-8")
    except FileNotFoundError:
        raw_text = None
    if raw_text is not None:
        try:
            parsed = json.loads(raw_text)
        except json.JSONDecodeError as exc:
            return False, f"Antigravity config {ag_cfg} invalid JSON: {exc}"
        if not isinstance(parsed, dict):
            return False, f"Antigravity config {ag_cfg} top-level JSON must be an object"
        data = parsed
        servers = data.get("mcpServers")
        if servers is not None and not isinstance(servers, dict):
            return False, f"Antigravity config {ag_cfg} mcpServers must be an object"
        if isinstance(servers, dict) and "tracker" in servers:
            return _check_existing_tracker_root("Antigravity", ag_cfg, servers["tracker"], spec["env"]["TRACKER_ROOT"])
    if not apply:
        return False, f"Antigravity tracker MCP missing from {ag_cfg} (re-run with --apply-mcp)"
    ag_cfg.parent.mkdir(parents=True, exist_ok=True)
    if raw_text is not None:
        _backup_user_file(ag_cfg, home)
    servers = data.get("mcpServers")
    if not isinstance(servers, dict):
        servers = {}
        data["mcpServers"] = servers
    servers["tracker"] = spec
    ag_cfg.write_text(json.dumps(data, indent=2) + "\n", encoding="utf-8")
    return True, f"Merged tracker MCP into {ag_cfg}"


def iter_harness_mcp_servers(root: Path, home: Path) -> Iterator[tuple[Path, str, dict[str, Any]]]:
    """Yield `(config_path, server_name, server_spec)` pairs across JSON and Codex harness configs."""
    root_path = Path(root)
    root_resolved = root_path.resolve()
    claude_cfg = home / ".claude.json"
    try:
        raw_claude = claude_cfg.read_text(encoding="utf-8")
        parsed_claude = json.loads(raw_claude)
    except (OSError, json.JSONDecodeError):
        parsed_claude = None
    if isinstance(parsed_claude, dict):
        top_servers = parsed_claude.get("mcpServers")
        if isinstance(top_servers, dict):
            for name, spec in top_servers.items():
                if isinstance(spec, dict):
                    yield claude_cfg, str(name), spec
        projects = parsed_claude.get("projects")
        if isinstance(projects, dict):
            seen_keys: set[str] = set()
            for proj_key in (str(root_path), str(root_resolved)):
                if proj_key in seen_keys:
                    continue
                seen_keys.add(proj_key)
                proj_cfg = projects.get(proj_key)
                proj_servers = proj_cfg.get("mcpServers") if isinstance(proj_cfg, dict) else None
                if isinstance(proj_servers, dict):
                    for name, spec in proj_servers.items():
                        if isinstance(spec, dict):
                            yield claude_cfg, str(name), spec

    sources: list[tuple[Path, Any, str]] = [
        (home / ".gemini/antigravity/mcp_config.json", json.loads, "mcpServers"),
        (home / ".cursor/mcp.json", json.loads, "mcpServers"),
        (root_path / ".cursor/mcp.json", json.loads, "mcpServers"),
        (root_path / ".mcp.json", json.loads, "mcpServers"),
        (home / ".codex/config.toml", tomllib.loads, "mcp_servers"),
    ]
    for cfg_path, loader, key in sources:
        try:
            raw = cfg_path.read_text(encoding="utf-8")
            parsed = loader(raw)
        except (OSError, json.JSONDecodeError, tomllib.TOMLDecodeError):
            continue
        servers = parsed.get(key) if isinstance(parsed, dict) else None
        if not isinstance(servers, dict):
            continue
        for name, spec in servers.items():
            if isinstance(spec, dict):
                yield cfg_path, str(name), spec


def _detect_gmail_mcp(root: Path, home: Path, env_map: dict[str, str]) -> tuple[bool, str]:
    if env_map.get("GMAIL_MCP_CMD") or os.environ.get("GMAIL_MCP_CMD"):
        return True, "Gmail MCP configured via GMAIL_MCP_CMD"
    for cfg_path, name, _spec in iter_harness_mcp_servers(root, home):
        if "gmail" in name.lower():
            return True, f"Gmail MCP detected in {cfg_path}"
    return False, "No Gmail MCP server configured (set GMAIL_MCP_CMD or install one in your harness MCP config)"


def _detect_chrome_devtools_mcp(root: Path, home: Path, env_map: dict[str, str]) -> tuple[bool, str]:
    if env_map.get("CHROME_DEVTOOLS_MCP_CMD") or os.environ.get("CHROME_DEVTOOLS_MCP_CMD"):
        return True, "Chrome DevTools MCP configured via CHROME_DEVTOOLS_MCP_CMD"
    for cfg_path, name, _spec in iter_harness_mcp_servers(root, home):
        low = name.lower()
        if "chrome-devtools" in low or "chrome_devtools" in low:
            return True, f"Chrome DevTools MCP detected in {cfg_path}"
    return False, (
        "No chrome-devtools MCP server configured "
        "(set CHROME_DEVTOOLS_MCP_CMD or install one in your harness MCP config)"
    )


def _candidate_email_ready(root: Path, env_map: dict[str, str]) -> tuple[bool, str]:
    placeholder = "you@example.com"
    prof = root / "config/profile.json"
    if prof.is_file():
        try:
            data = json.loads(prof.read_text(encoding="utf-8"))
        except (OSError, json.JSONDecodeError):
            data = None
        if isinstance(data, dict):
            cand = data.get("candidate")
            raw_cand = cand.get("email") if isinstance(cand, dict) else ""
            raw_top = data.get("candidate_email")
            for raw_val in (raw_cand, raw_top):
                val = str(raw_val or "").strip()
                if val and val.lower() != placeholder:
                    return True, "candidate email configured in config/profile.json"
    env_email = str(env_map.get("CANDIDATE_EMAIL") or os.environ.get("CANDIDATE_EMAIL") or "").strip()
    if env_email and env_email.lower() != placeholder:
        return True, "candidate email configured via CANDIDATE_EMAIL"
    return False, (
        "candidate email missing or still placeholder you@example.com "
        "(set candidate.email in config/profile.json or CANDIDATE_EMAIL in .env)"
    )


def _profile_ready(root: Path) -> tuple[bool, str]:
    prof = root / "config/profile.json"
    ex = root / "config/profile.example.json"
    if not prof.is_file():
        return False, "config/profile.json missing"
    try:
        p_data = json.loads(prof.read_text(encoding="utf-8"))
        e_data = json.loads(ex.read_text(encoding="utf-8")) if ex.is_file() else {}
    except (OSError, json.JSONDecodeError) as exc:
        return False, f"config/profile.json invalid: {exc}"
    p_name = (p_data.get("candidate") or {}).get("name", "")
    e_name = (e_data.get("candidate") or {}).get("name", "")
    if not p_name or (e_name and p_name == e_name):
        return False, "config/profile.json still has example placeholder candidate details"
    return True, "config/profile.json populated"


def _validate_repo_manifests(root: Path) -> tuple[bool, str]:
    problems: list[str] = []
    for rel in MANIFEST_PATHS:
        path = root / rel
        if not path.is_file():
            problems.append(f"{rel} missing")
            continue
        try:
            data = json.loads(path.read_text(encoding="utf-8"))
        except (OSError, json.JSONDecodeError) as exc:
            problems.append(f"{rel} invalid JSON ({exc})")
            continue
        servers = data.get("mcpServers") if isinstance(data, dict) else None
        tracker = servers.get("tracker") if isinstance(servers, dict) else None
        if (
            not isinstance(tracker, dict)
            or not isinstance(tracker.get("command"), str)
            or not tracker["command"].strip()
            or not isinstance(tracker.get("args"), list)
            or not all(isinstance(a, str) for a in tracker["args"])
        ):
            problems.append(f"{rel} missing valid mcpServers.tracker command/args")
    if problems:
        return False, "; ".join(problems)
    return True, "all 3 manifests valid with tracker MCP"


def _stale_codex_skills(root: Path, home: Path) -> list[str]:
    global_skills = home / ".codex/skills"
    repo_skills = root / ".agents/skills"
    if not global_skills.is_dir() or not repo_skills.is_dir():
        return []
    repo_names = {p.name for p in repo_skills.iterdir() if p.is_dir()}
    return sorted(p.name for p in global_skills.iterdir() if p.is_dir() and p.name in repo_names)


def run_doctor(
    *,
    root: Path = ROOT,
    home: Path | None = None,
    apply_mcp: bool = False,
    yes: bool = False,
    run_readiness: bool = True,
    probe_cdp: bool = True,
) -> dict:
    home = home or Path.home()
    root = Path(root).resolve()
    checks: list[tuple[str, bool, str]] = []
    warnings: list[str] = []
    checklist: list[str] = []

    py_ok = sys.version_info >= (3, 11)
    checks.append(("Python >= 3.11", py_ok, f"{sys.version_info.major}.{sys.version_info.minor}.{sys.version_info.micro}"))

    init_notes = _init_deterministic_files(root)
    env_map = _read_dotenv_map(root / ".env")

    js_bin = _which("bun") or _which("node")
    checks.append(("bun or node", bool(js_bin), js_bin or "Install bun (brew install oven-sh/bun/bun) or node"))
    for binary, hint in (
        ("tectonic", "brew install tectonic"),
        ("xelatex", "brew install --cask mactex-no-gui"),
        ("pdfinfo", "brew install poppler"),
    ):
        found = _which(binary)
        checks.append((binary, bool(found), found or f"missing ({hint})"))

    manifests_ok, manifests_msg = _validate_repo_manifests(root)
    checks.append(("Repo MCP manifests", manifests_ok, manifests_msg))

    do_apply = False
    if apply_mcp:
        if yes:
            do_apply = True
        elif sys.stdin.isatty():
            ans = input("Back up and merge tracker MCP into Codex/Antigravity user configs? [y/N]: ").strip().lower()
            do_apply = ans in {"y", "yes"}
        else:
            warnings.append("--apply-mcp skipped in non-interactive mode without --yes")

    spec = _canonical_tracker_spec(root)
    codex_cfg = home / ".codex/config.toml"
    ag_cfg = home / ".gemini/antigravity/mcp_config.json"
    if codex_cfg.parent.is_dir() or do_apply:
        ok, msg = _merge_codex_toml(codex_cfg, spec, home, do_apply)
        if not ok:
            warnings.append(msg)
        else:
            init_notes.append(msg)
    if ag_cfg.parent.is_dir() or do_apply:
        ok, msg = _merge_antigravity_json(ag_cfg, spec, home, do_apply)
        if not ok:
            warnings.append(msg)
        else:
            init_notes.append(msg)

    stale = _stale_codex_skills(root, home)
    if stale:
        warnings.append(
            f"Stale global skill copies in ~/.codex/skills shadow .agents/skills: {', '.join(stale)}"
        )

    prof_ok, prof_msg = _profile_ready(root)
    checks.append(("Candidate profile", prof_ok, prof_msg))
    if not prof_ok:
        checklist.append("Fill config/profile.json with your real CV/work-history facts (never invent facts).")

    email_ok, email_msg = _candidate_email_ready(root, env_map)
    checks.append(("Candidate email", email_ok, email_msg))
    if not email_ok:
        checklist.append("Set candidate.email in config/profile.json (or CANDIDATE_EMAIL in .env) to a non-placeholder address.")

    llm_ok = bool(
        env_map.get("ANTHROPIC_API_KEY")
        or env_map.get("OPENAI_API_KEY")
        or os.environ.get("ANTHROPIC_API_KEY")
        or os.environ.get("OPENAI_API_KEY")
    )
    if llm_ok:
        checks.append(("Runner LLM API key", True, "configured in .env or env"))
    else:
        warnings.append(
            "Runner LLM API key not set in .env (optional in coding-IDE mode; set ANTHROPIC_API_KEY or OPENAI_API_KEY if using python -m runner.cli)"
        )

    cdp_url = env_map.get("CDP_URL") or os.environ.get("CDP_URL") or "http://127.0.0.1:9222"
    if probe_cdp:
        cdp_ok, cdp_msg = _probe_cdp(cdp_url)
    else:
        cdp_ok, cdp_msg = False, f"Chrome CDP probe skipped or offline ({cdp_url})"
    checks.append(("Chrome CDP", cdp_ok, cdp_msg))
    if not cdp_ok:
        checklist.append(f"Launch Chrome manually with remote debugging on {cdp_url} (agent never launches Chrome).")

    cdp_mcp_ok, cdp_mcp_msg = _detect_chrome_devtools_mcp(root, home, env_map)
    checks.append(("Chrome DevTools MCP", cdp_mcp_ok, cdp_mcp_msg))
    if not cdp_mcp_ok:
        checklist.append("Install/configure a chrome-devtools MCP server (or set CHROME_DEVTOOLS_MCP_CMD in .env).")

    gmail_ok, gmail_msg = _detect_gmail_mcp(root, home, env_map)
    checks.append(("Gmail MCP", gmail_ok, gmail_msg))
    if not gmail_ok:
        checklist.append("Install/configure a Gmail MCP server and authorize Gmail OAuth.")

    if run_readiness:
        ready_ok, ready_msg = _run_readiness(root)
        checks.append(("verify_readiness.py", ready_ok, ready_msg))

    all_passed = all(ok for _, ok, _ in checks)
    lines = ["=== Cross-Harness Bootstrap Doctor ==="]
    for note in init_notes:
        lines.append(f"  [init] {note}")
    for name, ok, detail in checks:
        lines.append(f"  [{'ok' if ok else 'FAIL'}] {name}: {detail}")
    for warn in warnings:
        lines.append(f"  [WARN] {warn}")
    lines.append("")
    lines.append("zcode (unverified snippet) — no local zcode schema found:")
    lines.append(json.dumps({"mcpServers": {"tracker": spec}}, indent=2))
    if checklist:
        lines.append("")
        lines.append("Human checklist:")
        for idx, item in enumerate(checklist, 1):
            lines.append(f"  {idx}. {item}")

    return {
        "exit_code": 0 if all_passed else 1,
        "checks": checks,
        "warnings": warnings,
        "checklist": checklist,
        "report": "\n".join(lines),
    }


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(description="Cross-harness bootstrap and readiness doctor")
    ap.add_argument("--root", type=Path, default=ROOT)
    ap.add_argument("--home", type=Path, default=None)
    ap.add_argument("--apply-mcp", action="store_true", help="Back up and merge tracker MCP into Codex/Antigravity user configs")
    ap.add_argument("--yes", action="store_true", help="Confirm user MCP config updates without TTY prompt")
    ap.add_argument("--skip-readiness", action="store_true")
    ap.add_argument("--skip-cdp-probe", action="store_true")
    args = ap.parse_args(argv)
    result = run_doctor(
        root=args.root,
        home=args.home,
        apply_mcp=args.apply_mcp,
        yes=args.yes,
        run_readiness=not args.skip_readiness,
        probe_cdp=not args.skip_cdp_probe,
    )
    print(result["report"])
    return int(result["exit_code"])


if __name__ == "__main__":
    sys.exit(main())
