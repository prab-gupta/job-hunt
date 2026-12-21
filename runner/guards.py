"""Typed subprocess wrappers over the repository's deterministic gate tools."""
from __future__ import annotations

import functools
import hashlib
import importlib.util
import json
import subprocess
import sys
import tempfile
from datetime import datetime, timezone
from pathlib import Path
from typing import Any

from runner.env import ROOT, scrubbed_env

RECEIPT_MAX_AGE_SECONDS = 24 * 3600


class GateRefusedError(RuntimeError):
    """Raised when a deterministic gate or submit-bundle verification fails."""


SUBPROCESS_TIMEOUT_SECONDS = 360


@functools.cache
def _tracker_server():
    server_path = ROOT / "mcp/tracker-server/server.py"
    spec = importlib.util.spec_from_file_location("runner_tracker_server_guard", server_path)
    if spec is None or spec.loader is None:
        raise GateRefusedError(f"Unable to load canonical receipt verifier: {server_path}")
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


def _run_json_cmd(
    cmd: list[str],
    *,
    root: Path,
    stdin_text: str | None = None,
    ok_codes: tuple[int, ...] = (0,),
    timeout: float = SUBPROCESS_TIMEOUT_SECONDS,
) -> tuple[int, dict[str, Any], str]:
    try:
        res = subprocess.run(
            cmd,
            cwd=root,
            input=stdin_text,
            capture_output=True,
            text=True,
            env=scrubbed_env({"TRACKER_ROOT": str(root)}),
            timeout=timeout,
        )
    except subprocess.TimeoutExpired as exc:
        raise GateRefusedError(f"{' '.join(cmd)} timed out after {timeout}s") from exc
    parsed: dict[str, Any] = {}
    if res.stdout.strip():
        try:
            loaded = json.loads(res.stdout)
            if isinstance(loaded, dict):
                parsed = loaded
        except json.JSONDecodeError:
            pass
    if res.returncode not in ok_codes and not parsed:
        raise GateRefusedError(f"{' '.join(cmd)} failed (exit {res.returncode}): {res.stderr.strip() or res.stdout.strip()}")
    return res.returncode, parsed, res.stderr.strip()


def sanitize_posting(raw_text: str, *, source: str = "posting", root: Path = ROOT) -> dict[str, Any]:
    code, data, err = _run_json_cmd(
        [sys.executable, str(ROOT / "tools/posting_guard.py"), "sanitize", "-", "--json", "--source", source],
        root=root,
        stdin_text=raw_text,
        ok_codes=(0, 3),
    )
    return {"exit_code": code, "stderr": err, **data}


def check_hard_gates(text: str, *, location: str | None = None, profile_path: Path | None = None, root: Path = ROOT) -> dict[str, Any]:
    prof = profile_path or (root / "config/profile.json")
    cmd = [sys.executable, str(ROOT / "tools/hard_gates.py"), "-", "--profile", str(prof)]
    if location:
        cmd.extend(["--location", location])
    code, data, _err = _run_json_cmd(cmd, root=root, stdin_text=text, ok_codes=(0, 1))
    return {"exit_code": code, **data}


def generate_cv(tailoring: dict[str, Any], *, profile_path: Path | None = None, out_dir: Path | None = None, root: Path = ROOT) -> dict[str, Any]:
    prof = profile_path or (root / "config/profile.json")
    dest = out_dir or (root / "cv")
    with tempfile.NamedTemporaryFile("w", suffix=".json", encoding="utf-8", delete=False) as tf:
        json.dump(tailoring, tf, ensure_ascii=False, indent=2)
        tf_path = Path(tf.name)
    try:
        code, data, err = _run_json_cmd(
            [
                sys.executable,
                str(ROOT / "scripts/generate_canonical_cv.py"),
                "--tailoring",
                str(tf_path),
                "--profile",
                str(prof),
                "--out-dir",
                str(dest),
                "--root",
                str(root),
            ],
            root=root,
            ok_codes=(0, 1),
        )
    finally:
        tf_path.unlink(missing_ok=True)
    if code != 0 or not data.get("ok"):
        raise GateRefusedError(f"CV doc_gate failed: {data.get('violations') or err}")
    return data


def gate_cover(tex_path: Path, *, url: str, company: str, role: str, profile_path: Path | None = None, root: Path = ROOT) -> dict[str, Any]:
    prof = profile_path or (root / "config/profile.json")
    code, data, err = _run_json_cmd(
        [
            sys.executable,
            str(ROOT / "tools/doc_gate.py"),
            "cover",
            str(tex_path),
            "--url",
            url,
            "--company",
            company,
            "--role",
            role,
            "--root",
            str(root),
            "--profile",
            str(prof),
        ],
        root=root,
        ok_codes=(0, 1),
    )
    if code != 0 or not data.get("ok"):
        raise GateRefusedError(f"Cover doc_gate failed: {data.get('violations') or err}")
    return data


def acquire_lease(holder: str, *, ttl: int = 900, cdp_url: str | None = None, root: Path = ROOT) -> dict[str, Any]:
    cmd = [sys.executable, str(ROOT / "tools/browser_guard.py"), "acquire", "--holder", holder, "--ttl", str(ttl)]
    if cdp_url:
        cmd.extend(["--cdp-url", cdp_url])
    code, data, err = _run_json_cmd(cmd, root=root, ok_codes=(0, 1))
    if code != 0 or not data.get("ok"):
        raise GateRefusedError(f"CDP acquire refused: {data.get('error') or err or data}")
    return data


def release_lease(token: str, *, root: Path = ROOT) -> dict[str, Any]:
    code, data, err = _run_json_cmd(
        [sys.executable, str(ROOT / "tools/browser_guard.py"), "release", "--token", token],
        root=root,
        ok_codes=(0, 1),
    )
    if code != 0 or not data.get("ok"):
        raise GateRefusedError(f"CDP release failed: {data.get('error') or err}")
    return data


def stage_upload(pdf_path: Path, *, url: str, company: str, role: str, kind: str, root: Path = ROOT) -> dict[str, Any]:
    code, data, err = _run_json_cmd(
        [
            sys.executable,
            str(ROOT / "tools/browser_guard.py"),
            "stage",
            str(pdf_path),
            "--url",
            url,
            "--company",
            company,
            "--role",
            role,
            "--kind",
            kind,
        ],
        root=root,
        ok_codes=(0, 1),
    )
    if code != 0 or not data.get("ok"):
        raise GateRefusedError(f"Stage failed: {data.get('error') or err}")
    return data


def validate_payload(payload: dict[str, Any], *, url: str, company: str, role: str, root: Path = ROOT) -> dict[str, Any]:
    with tempfile.NamedTemporaryFile("w", suffix=".json", encoding="utf-8", delete=False) as tf:
        json.dump(payload, tf, ensure_ascii=False)
        tf_path = Path(tf.name)
    try:
        code, data, err = _run_json_cmd(
            [
                sys.executable,
                str(ROOT / "tools/browser_guard.py"),
                "validate",
                str(tf_path),
                "--url",
                url,
                "--company",
                company,
                "--role",
                role,
            ],
            root=root,
            ok_codes=(0, 1),
        )
    finally:
        tf_path.unlink(missing_ok=True)
    if code != 0 or not data.get("ok"):
        raise GateRefusedError(f"Form payload validation failed: {data.get('violations') or err}")
    return data


def receipt_is_fresh(root: Path, receipt_id: str, *, max_age_seconds: int = RECEIPT_MAX_AGE_SECONDS) -> dict[str, Any] | None:
    """Validate receipt hash, schema, artifact integrity, and freshness against the canonical tracker contract."""
    if not isinstance(receipt_id, str) or not receipt_id:
        return None
    srv = _tracker_server()
    if not srv.HEX64_RE.fullmatch(receipt_id):
        return None
    root_path = Path(root).resolve()
    path = root_path / srv.GATE_DIR_REL / f"{receipt_id}.json"
    if not path.is_file():
        return None
    try:
        raw = path.read_bytes()
    except OSError:
        return None
    if hashlib.sha256(raw).hexdigest() != receipt_id:
        return None
    try:
        data = json.loads(raw)
    except json.JSONDecodeError:
        return None
    if not isinstance(data, dict) or data.get("schema") != srv.RECEIPT_SCHEMA:
        return None
    gate = data.get("gate")
    if gate not in srv.REQUIRED_GATES or data.get("ok") is not True:
        return None
    created = srv._parse_ts(data.get("created_at"))
    if created is None:
        return None
    age = (datetime.now(timezone.utc) - created.astimezone(timezone.utc)).total_seconds()
    if age < -srv.CLOCK_SKEW or age > max_age_seconds:
        return None
    sha = data.get("artifact_sha256")
    if not isinstance(sha, str) or not srv.HEX64_RE.fullmatch(sha):
        return None
    if gate != "validate_form_payload" or data.get("artifact_path"):
        try:
            artifact = srv._inside(root_path, data.get("artifact_path"))
        except srv.TrackerError:
            return None
        if not artifact.is_file() or srv.tracker.sha256(artifact) != sha:
            return None
    return data


def verify_submit_bundle(
    *,
    root: Path,
    url: str,
    company: str,
    role: str,
    receipt_ids: list[str],
    cover_letter_required: bool,
) -> list[dict[str, Any]]:
    """Verify submit receipts via the canonical tracker verifier so pre-submit and tracker checks never drift."""
    srv = _tracker_server()
    root_path = Path(root).resolve()
    row = {"url": url or "", "company": company or "", "role": role or ""}
    try:
        srv._verify_gate_receipts(root_path, row, receipt_ids, cover_required=cover_letter_required)
    except srv.TrackerError as exc:
        raise GateRefusedError(str(exc)) from exc
    loaded: list[dict[str, Any]] = []
    for rid in receipt_ids:
        path = root_path / srv.GATE_DIR_REL / f"{rid}.json"
        loaded.append(json.loads(path.read_text(encoding="utf-8")))
    return loaded
