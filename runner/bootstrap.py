"""Stdlib-only cross-harness bootstrap and readiness doctor CLI."""
from __future__ import annotations

import argparse
import json
import os
import shutil
import subprocess
import sys
import tomllib
import urllib.error
import urllib.parse
import urllib.request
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


def _is_loopback_url(url: str) -> bool:
    parsed = urllib.parse.urlparse(url)
    return parsed.scheme in {"http", "https"} and parsed.hostname in {"127.0.0.1", "localhost", "::1"}


def _probe_cdp(cdp_url: str) -> tuple[bool, str]:
    if not _is_loopback_url(cdp_url):
        return False, f"CDP_URL must be loopback http(s), got {cdp_url!r}"
    target = cdp_url.rstrip("/") + "/json/version"
    try:
        with urllib.request.urlopen(target, timeout=1.5) as resp:
            if resp.status == 200:
                return True, f"Chrome CDP reachable at {cdp_url}"
            return False, f"Chrome CDP returned HTTP {resp.status} at {target}"
    except (OSError, urllib.error.URLError) as exc:
        return False, f"Chrome CDP not reachable at {cdp_url} ({exc})"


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
        if "tracker" in data.get("mcp_servers", {}):
            return True, f"Codex tracker MCP already present in {codex_cfg}"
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
            data = json.loads(raw_text)
        except json.JSONDecodeError as exc:
            return False, f"Antigravity config {ag_cfg} invalid JSON: {exc}"
        if "tracker" in data.get("mcpServers", {}):
            return True, f"Antigravity tracker MCP already present in {ag_cfg}"
    if not apply:
        return False, f"Antigravity tracker MCP missing from {ag_cfg} (re-run with --apply-mcp)"
    ag_cfg.parent.mkdir(parents=True, exist_ok=True)
    if raw_text is not None:
        _backup_user_file(ag_cfg, home)
    servers = data.setdefault("mcpServers", {})
    servers["tracker"] = spec
    ag_cfg.write_text(json.dumps(data, indent=2) + "\n", encoding="utf-8")
    return True, f"Merged tracker MCP into {ag_cfg}"


def iter_harness_mcp_servers(root: Path, home: Path) -> Iterator[tuple[Path, str, dict[str, Any]]]:
    """Yield `(config_path, server_name, server_spec)` pairs across JSON and Codex harness configs."""
    sources: list[tuple[Path, Any, str]] = [
        (home / ".gemini/antigravity/mcp_config.json", json.loads, "mcpServers"),
        (root / ".cursor/mcp.json", json.loads, "mcpServers"),
        (root / ".mcp.json", json.loads, "mcpServers"),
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

    manifests_ok = all((root / rel).is_file() for rel in MANIFEST_PATHS)
    checks.append(("Repo MCP manifests", manifests_ok, "all 3 manifests present" if manifests_ok else "missing repo MCP manifest"))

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

    llm_ok = bool(
        env_map.get("ANTHROPIC_API_KEY")
        or env_map.get("OPENAI_API_KEY")
        or os.environ.get("ANTHROPIC_API_KEY")
        or os.environ.get("OPENAI_API_KEY")
    )
    checks.append(("Runner LLM API key", llm_ok, "configured in .env or env" if llm_ok else "set ANTHROPIC_API_KEY or OPENAI_API_KEY in .env"))
    if not llm_ok:
        checklist.append("Set ANTHROPIC_API_KEY or OPENAI_API_KEY and RUNNER_MODEL in .env.")

    cdp_url = env_map.get("CDP_URL") or os.environ.get("CDP_URL") or "http://127.0.0.1:9222"
    if probe_cdp:
        cdp_ok, cdp_msg = _probe_cdp(cdp_url)
    else:
        cdp_ok, cdp_msg = False, f"Chrome CDP probe skipped or offline ({cdp_url})"
    checks.append(("Chrome CDP", cdp_ok, cdp_msg))
    if not cdp_ok:
        checklist.append(f"Launch Chrome manually with remote debugging on {cdp_url} (agent never launches Chrome).")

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
