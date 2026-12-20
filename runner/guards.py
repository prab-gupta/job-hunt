"""Typed subprocess wrappers over the repository's deterministic gate tools."""
from __future__ import annotations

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


def _run_json_cmd(cmd: list[str], *, root: Path, stdin_text: str | None = None, ok_codes: tuple[int, ...] = (0,)) -> tuple[int, dict[str, Any], str]:
    res = subprocess.run(
        cmd,
        cwd=root,
        input=stdin_text,
        capture_output=True,
        text=True,
        env=scrubbed_env({"TRACKER_ROOT": str(root)}),
    )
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
    """Read a receipt file under `loop/.gate-receipts/` and return it if passing and within `max_age_seconds`."""
    if not receipt_id:
        return None
    path = Path(root) / "loop/.gate-receipts" / f"{receipt_id}.json"
    if not path.is_file():
        return None
    try:
        data = json.loads(path.read_text(encoding="utf-8"))
        ts = datetime.fromisoformat(str(data.get("created_at", "")))
    except (OSError, ValueError):
        return None
    if ts.tzinfo is None or not data.get("ok"):
        return None
    age = (datetime.now(timezone.utc) - ts.astimezone(timezone.utc)).total_seconds()
    if age < -300 or age > max_age_seconds:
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
    """Verify locally that fresh passing doc_gate, stage_verified_upload, and validate_form_payload receipts exist."""
    loaded: list[dict[str, Any]] = []
    for rid in receipt_ids:
        rec = receipt_is_fresh(root, rid)
        if rec is None:
            raise GateRefusedError(f"Missing or expired gate receipt: {rid!r}")
        if url and rec.get("url") and rec.get("url") != url:
            raise GateRefusedError(f"Receipt URL mismatch: {rec.get('url')!r} != {url!r}")
        if company and rec.get("company") and rec.get("company").lower() != company.lower():
            raise GateRefusedError(f"Receipt company mismatch: {rec.get('company')!r} != {company!r}")
        if role and rec.get("role") and rec.get("role").lower() != role.lower():
            raise GateRefusedError(f"Receipt role mismatch: {rec.get('role')!r} != {role!r}")
        loaded.append(rec)

    gates = {r.get("gate") for r in loaded}
    required_gates = {"doc_gate", "stage_verified_upload", "validate_form_payload"}
    if not required_gates.issubset(gates):
        raise GateRefusedError(f"Incomplete submit receipt bundle: have {sorted(gates)}, need {sorted(required_gates)}")

    doc_hashes = {(r.get("kind") or "cv", r.get("artifact_sha256")) for r in loaded if r.get("gate") == "doc_gate"}
    stage_hashes = {(r.get("kind") or "cv", r.get("artifact_sha256")) for r in loaded if r.get("gate") == "stage_verified_upload"}
    if not any(k == "cv" and (k, h) in doc_hashes for k, h in stage_hashes):
        raise GateRefusedError("Submit requires a paired cv doc_gate + stage_verified_upload receipt")
    if cover_letter_required and not any(k == "cover" and (k, h) in doc_hashes for k, h in stage_hashes):
        raise GateRefusedError("cover_letter_required=True requires a paired cover doc_gate + stage_verified_upload receipt")
    return loaded
