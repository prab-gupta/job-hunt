#!/usr/bin/env python3
"""Browser-side gates for one application (R7, R11, R12; KTD2, KTD6).

    python3 tools/browser_guard.py acquire  --holder NAME [--ttl S]   # CDP preflight, then lease
    python3 tools/browser_guard.py renew    --token T [--ttl S]
    python3 tools/browser_guard.py release  --token T
    python3 tools/browser_guard.py status
    python3 tools/browser_guard.py preflight [--cdp-url URL]
    python3 tools/browser_guard.py stage    PDF --url URL --company CO --role ROLE [--kind cv|cover]
    python3 tools/browser_guard.py validate PAYLOAD.json --url URL --company CO --role ROLE

CDP lease (loop/.cdp.lock): one browser session at a time. The holder gets a random
token; only that token renews or releases. There is no dead-PID reclamation (each CLI
call is a short-lived process, so PID liveness says nothing); a lease ends by release
or by TTL expiry. Expiry is wall-clock (persisted expires_at, so it works across
processes). If the clock jumps back past the last renewal, any reader rebases the lease
to one TTL from now, so a backwards jump extends a lease by at most one TTL. A forward
jump can expire a lease early; holders renew well inside the TTL.

preflight: GET <CDP_URL>/json/version on a loopback CDP_URL (default 127.0.0.1:9222).
Unreachable => error cdp_unreachable, blocker other: park the row, never launch Chrome.

validate: a pre-submit payload (schema below) must have every required field filled,
LinkedIn/GitHub URLs with https://, no one-time code in answer_bank, and captcha
"none" or "human_cleared". Mints a validate_form_payload receipt holding only the
payload's sha256, never its values.

    {"fields": [{"name": "...", "label": "...", "required": true, "value": "..."}],
     "answer_bank": {"<question>": "<answer to reuse>"},     # optional
     "captcha": "none" | "human_cleared" | "pending" | ...}

stage: copies a PDF whose sha256 matches a passing, fresh doc_gate receipt for this row
into the upload dir (BROWSER_UPLOAD_DIR, default browser_sandbox/uploads/, must resolve
inside the repo so the tracker can re-hash it) as <kind>_<company>_<role>_<sha8>.pdf,
and mints a stage_verified_upload receipt carrying the doc_gate receipt's `kind` (a --kind
that disagrees with it is refused). Then verify the ATS file input shows that
filename before submit.

Exit 0 = ok, 1 = refused/failed, 2 = bad usage. Receipts: mcp/tracker-server/README.md.
"""
from __future__ import annotations

import argparse
import functools
import hashlib
import hmac
import importlib.util
import json
import os
import re
import secrets
import sys
import time
import urllib.parse
import urllib.request
from datetime import datetime, timezone
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))
import doc_gate  # noqa: E402

REPO = doc_gate.REPO
LOCK_REL = Path("loop/.cdp.lock")
DEFAULT_TTL = 900
MAX_TTL = 3600
CLOCK_SKEW = 5
DEFAULT_CDP_URL = "http://127.0.0.1:9222"
LOOPBACK = {"127.0.0.1", "localhost", "::1"}
DEFAULT_UPLOAD_DIR = "browser_sandbox/uploads"
CAPTCHA_OK = {"none", "human_cleared"}
PROFILE_URL_RE = re.compile(r"(?i)linkedin|github")
OTP_KEY_RE = re.compile(
    r"(?i)\b(?:otp|one time|passcode|verification|security code|confirmation code|"
    r"auth(?:entication)? code|2fa|mfa|pin)\b"
)
GENERIC_RE = re.compile(r"(?i)(?:^|[_\-. ])(?:example|default|generic|fallback|template|master|baseline|sample)(?:[_\-. ]|$)")


@functools.cache
def _server():
    """The tracker server module: its dedupe key, OTP pattern and receipt limits are the contract."""
    spec = importlib.util.spec_from_file_location("tracker_server_guard", REPO / "mcp/tracker-server/server.py")
    module = importlib.util.module_from_spec(spec)
    assert spec.loader is not None
    spec.loader.exec_module(module)
    return module


def _root(root) -> Path:
    return Path(root or doc_gate.default_root()).resolve()


# --- CDP lease ----------------------------------------------------------------


def _hash_token(token: str) -> str:
    return hashlib.sha256(token.encode()).hexdigest()


def _read(path: Path):
    """(text, parsed-or-None, mtime) or None when there is no lock."""
    try:
        text, mtime = path.read_text(encoding="utf-8"), path.stat().st_mtime
    except FileNotFoundError:
        return None
    try:
        data = json.loads(text)
        ok = isinstance(data, dict) and all(
            isinstance(data.get(k), (int, float)) for k in ("ttl", "renewed_at", "expires_at")
        ) and isinstance(data.get("token_sha256"), str)
    except json.JSONDecodeError:
        ok = False
    return text, (data if ok else None), mtime


def _body(holder: str, token_sha: str, ttl: float, now: float) -> str:
    return json.dumps({"schema": "cdp-lease/v1", "holder": holder, "token_sha256": token_sha,
                       "ttl": ttl, "renewed_at": now, "expires_at": now + ttl}, indent=2)


def _replace(path: Path, text: str) -> None:
    tmp = path.with_name(f"{path.name}.tmp{os.getpid()}")
    tmp.write_text(text, encoding="utf-8")
    os.replace(tmp, path)


def _held(path: Path, lease, now: float):
    """(held, data, expires_at). Rebases a lease whose renewal lies in the future (clock went back)."""
    text, data, mtime = lease
    if data is None:  # unreadable: treat as held for one default TTL from its last write
        return -DEFAULT_TTL < now - mtime < DEFAULT_TTL, None, mtime + DEFAULT_TTL
    if now < data["renewed_at"] - CLOCK_SKEW:
        text = _body(data.get("holder", ""), data["token_sha256"], data["ttl"], now)
        data = json.loads(text)
        # ponytail: rebase write races a concurrent release (ms window); fine for a cooperative lease
        _replace(path, text)
    return now < data["expires_at"], data, data["expires_at"]


def _move_aside(path: Path, judged: str) -> bool:
    """Atomically take the lock file away if it still holds `judged`; else put it back."""
    aside = path.with_name(f"{path.name}.aside.{os.getpid()}")
    try:
        os.rename(path, aside)
    except FileNotFoundError:
        return False
    if aside.read_text(encoding="utf-8") != judged:
        try:
            os.link(aside, path)
        except FileExistsError:
            pass  # ponytail: a third party re-locked meanwhile; the restored lock is dropped, ms window
        aside.unlink(missing_ok=True)
        return False
    aside.unlink(missing_ok=True)
    return True


def _held_error(data, expires_at: float, now: float) -> dict:
    return {"ok": False, "error": "cdp_lease_held", "holder": (data or {}).get("holder", "unknown"),
            "expires_in": round(max(0.0, expires_at - now), 1),
            "note": "another browser session holds the CDP lease; run strictly sequentially, never launch a second browser"}


def acquire_lease(root=None, holder: str = "", ttl: float = DEFAULT_TTL, clock=time.time) -> dict:
    holder = (holder or "").strip()
    if not holder or len(holder) > 80 or not (0 < ttl <= MAX_TTL):
        return {"ok": False, "error": "bad_request", "note": f"holder (1-80 chars) and 0 < ttl <= {MAX_TTL} required"}
    path = _root(root) / LOCK_REL
    path.parent.mkdir(parents=True, exist_ok=True)
    token = secrets.token_hex(16)
    for _ in range(3):
        now = clock()
        tmp = path.with_name(f"{path.name}.new{os.getpid()}")
        tmp.write_text(_body(holder, _hash_token(token), ttl, now), encoding="utf-8")
        try:
            os.link(tmp, path)  # atomic create-if-absent with full content
            return {"ok": True, "token": token, "holder": holder, "expires_at": now + ttl}
        except FileExistsError:
            pass
        finally:
            tmp.unlink(missing_ok=True)
        lease = _read(path)
        if lease is None:
            continue
        held, data, expires_at = _held(path, lease, now)
        if held:
            return _held_error(data, expires_at, now)
        _move_aside(path, lease[0])  # expired: take it over unless someone renewed meanwhile
    return {"ok": False, "error": "cdp_lease_held", "note": "lease contended; retry once"}


def _own(path: Path, token: str):
    lease = _read(path)
    if lease is None:
        return None, {"ok": False, "error": "cdp_lease_not_held"}
    if lease[1] is None or not hmac.compare_digest(lease[1]["token_sha256"], _hash_token(token or "")):
        return None, {"ok": False, "error": "cdp_lease_token_mismatch",
                      "note": "only the holder's token renews or releases the lease"}
    return lease, None


def renew_lease(root=None, token: str = "", ttl: float | None = None, clock=time.time) -> dict:
    path = _root(root) / LOCK_REL
    lease, err = _own(path, token)
    if err:
        return err
    now = clock()
    held, data, _ = _held(path, lease, now)
    if not held:
        return {"ok": False, "error": "cdp_lease_expired", "note": "the lease expired; acquire a new one"}
    ttl = data["ttl"] if ttl is None else ttl
    if not (0 < ttl <= MAX_TTL):
        return {"ok": False, "error": "bad_request", "note": f"0 < ttl <= {MAX_TTL}"}
    _replace(path, _body(data.get("holder", ""), data["token_sha256"], ttl, now))
    return {"ok": True, "expires_at": now + ttl}


def release_lease(root=None, token: str = "") -> dict:
    path = _root(root) / LOCK_REL
    lease, err = _own(path, token)
    if err:
        return err
    return {"ok": True, "released": _move_aside(path, lease[0])}


def lease_status(root=None, clock=time.time) -> dict:
    path = _root(root) / LOCK_REL
    lease = _read(path)
    if lease is None:
        return {"held": False}
    now = clock()
    held, data, expires_at = _held(path, lease, now)
    out = {"held": held, "holder": (data or {}).get("holder", "unknown")}
    if held:
        out["expires_in"] = round(expires_at - now, 1)
    return out


# --- CDP preflight ------------------------------------------------------------


def _fetch(url: str) -> bytes:
    opener = urllib.request.build_opener(urllib.request.ProxyHandler({}))  # loopback: never via a proxy
    with opener.open(url, timeout=3) as resp:
        return resp.read(65536)


def preflight(cdp_url: str | None = None, fetch=_fetch) -> dict:
    raw = (cdp_url or os.environ.get("CDP_URL") or DEFAULT_CDP_URL).strip()
    parts = urllib.parse.urlsplit(raw if "://" in raw else "http://" + raw)
    if parts.scheme != "http" or parts.hostname not in LOOPBACK:
        return {"ok": False, "error": "cdp_url_not_local", "blocker": "other",
                "note": f"CDP_URL {raw!r} must be http:// on 127.0.0.1/localhost; attach only to the local Chrome"}
    endpoint = f"http://{parts.netloc}/json/version"
    try:
        data = json.loads(fetch(endpoint))
        if not isinstance(data, dict) or not data.get("webSocketDebuggerUrl"):
            raise ValueError("no webSocketDebuggerUrl in /json/version")
    except Exception as exc:  # any failure fails closed
        return {"ok": False, "error": "cdp_unreachable", "blocker": "other",
                "note": f"Chrome at {parts.netloc} was not available ({type(exc).__name__}); "
                        "park needs_you/other, do not launch a browser"}
    return {"ok": True, "cdp_url": f"http://{parts.netloc}", "browser": data.get("Browser", "")}


# --- validate_form_payload ----------------------------------------------------


def _empty(value) -> bool:
    return value is None or value is False or (isinstance(value, str) and not value.strip()) or (
        isinstance(value, (list, dict)) and not value)


def _url_problem(label: str, value) -> str | None:
    if not isinstance(value, str) or not value.strip():
        return None
    text = value.strip()
    looks_url = "://" in text or re.fullmatch(r"\S+\.\S+/\S*", text)
    if (re.search(r"(?i)(linkedin|github)\.com", text) or (PROFILE_URL_RE.search(label) and looks_url)) \
            and not text.lower().startswith("https://"):
        return f"{label!r}: LinkedIn/GitHub URLs must start with https://"
    return None


def validate_form_payload(payload, url: str = "", company: str = "", role: str = "", root=None) -> dict:
    if not (url or (company and role)):
        raise ValueError("give url (or company and role) so the receipt binds to the tracker row")
    root = _root(root)
    violations = []
    fields = payload.get("fields") if isinstance(payload, dict) else None
    if not isinstance(fields, list) or not fields or not all(isinstance(f, dict) for f in fields):
        violations.append("payload fields must be a non-empty list of {name, label, required, value}")
        fields = []
    for i, field in enumerate(fields):
        label = str(field.get("label") or field.get("name") or f"field {i + 1}")
        if field.get("required") is True and _empty(field.get("value")):
            violations.append(f"required field {label!r} is empty")
        problem = _url_problem(f"{label} {field.get('name') or ''}", field.get("value"))
        if problem:
            violations.append(problem)
    bank = payload.get("answer_bank", {}) if isinstance(payload, dict) else {}
    if not isinstance(bank, dict):
        violations.append("answer_bank must be an object")
        bank = {}
    otp_re = _server().OTP_RE
    for key, value in bank.items():
        text = value if isinstance(value, str) else json.dumps(value)
        name = re.sub(r"[_\-]+", " ", str(key))
        if otp_re.search(text) or (OTP_KEY_RE.search(name) and re.search(r"(?<![\d/-])\d{4,8}(?![\d/-])", text)):
            violations.append(f"answer_bank {key!r} holds a one-time/verification code; "
                              "codes are single use, type them and drop them")
        problem = _url_problem(str(key), value)
        if problem:
            violations.append(problem)
    captcha = payload.get("captcha") if isinstance(payload, dict) else None
    if captcha not in CAPTCHA_OK:
        violations.append(f"captcha state {captcha!r} is not ready: the human must clear it "
                          "(captcha=human_cleared) or park needs_you/captcha")
    sha = hashlib.sha256(json.dumps(payload, sort_keys=True, ensure_ascii=False, default=str).encode()).hexdigest()
    ok = not violations
    rid = doc_gate.write_receipt(root, ok, None, url, company, role, violations,
                                 gate="validate_form_payload", artifact_sha256=sha)
    return {"ok": ok, "violations": violations, "receipt_id": rid}


# --- stage_verified_upload ----------------------------------------------------


def _slug(text: str) -> str:
    return re.sub(r"[^A-Za-z0-9]+", "-", text or "").strip("-")[:40]


def _doc_gate_receipt(root: Path, sha: str, row: dict, now: datetime):
    """(id, kind) of a passing, fresh doc_gate receipt for this row whose artifact still hashes
    to sha, or (None, reason). A receipt without `kind` is a cv (legacy, as in the tracker)."""
    server = _server()
    want = server.tracker.dedupe_key(row)
    reason = "no doc_gate receipt matches this PDF's sha256 (run tools/doc_gate.py on it first)"
    for path in sorted((root / doc_gate.GATE_DIR_REL).glob("*.json")):
        data = path.read_bytes()
        try:
            body = json.loads(data)
        except json.JSONDecodeError:
            continue
        if not isinstance(body, dict) or body.get("gate") != "doc_gate" or body.get("artifact_sha256") != sha:
            continue
        if hashlib.sha256(data).hexdigest() != path.stem or body.get("schema") != server.RECEIPT_SCHEMA:
            reason = "the matching doc_gate receipt is corrupt"
        elif body.get("ok") is not True:
            reason = "the matching doc_gate receipt did not pass"
        elif server.tracker.dedupe_key({k: str(body.get(k) or "") for k in ("url", "company", "role")}) != want:
            reason = "the matching doc_gate receipt is for a different row"
        else:
            created = server._parse_ts(body.get("created_at"))
            artifact = (root / str(body.get("artifact_path") or "")).resolve()
            if created is None or not (-server.CLOCK_SKEW <= (now - created).total_seconds() <= server.RECEIPT_MAX_AGE):
                reason = "the matching doc_gate receipt is stale (older than 24 h) or in the future; re-run doc_gate"
            elif not artifact.is_relative_to(root) or not artifact.is_file() or \
                    hashlib.sha256(artifact.read_bytes()).hexdigest() != sha:
                reason = "the gated PDF changed since doc_gate ran"
            elif body.get("kind", "cv") not in doc_gate.KINDS:
                reason = "the matching doc_gate receipt has an unknown kind"
            else:
                return path.stem, body.get("kind", "cv")
    return None, reason


def stage_verified_upload(pdf, url: str = "", company: str = "", role: str = "", root=None,
                          kind: str | None = None, upload_dir=None, now: datetime | None = None) -> dict:
    """kind defaults to the matched doc_gate receipt's kind; a different explicit kind is refused."""
    root = _root(root)
    now = now or datetime.now(timezone.utc)
    fail = lambda *v: {"ok": False, "violations": list(v), "receipt_id": None, "path": None}  # noqa: E731
    if kind is not None and kind not in doc_gate.KINDS:
        return fail(f"kind must be one of {doc_gate.KINDS}")
    if not (_slug(company) and _slug(role)):
        return fail("company and role are required (they name the staged file)")
    src = Path(pdf)
    if src.is_symlink():
        return fail(f"{src} is a symlink; stage the compiled PDF itself")
    src = src.resolve()
    if not src.is_file():
        return fail(f"{src} not found")
    if "_quarantine" in src.parts or GENERIC_RE.search(src.stem):
        return fail(f"{src.name} looks like a generic/fallback PDF; upload only the tailored PDF from doc_gate")
    data = src.read_bytes()
    if not data.startswith(b"%PDF-"):
        return fail(f"{src.name} is not a PDF")
    sha = hashlib.sha256(data).hexdigest()
    gate_id, gated_kind = _doc_gate_receipt(root, sha, {"url": url or "", "company": company or "", "role": role or ""}, now)
    if gate_id is None:
        return fail(gated_kind)
    if kind is not None and kind != gated_kind:
        return fail(f"--kind {kind} does not match the doc_gate receipt (kind {gated_kind}); "
                    f"stage the PDF that doc_gate passed as {kind}")
    kind = gated_kind
    raw = Path(upload_dir or os.environ.get("BROWSER_UPLOAD_DIR") or DEFAULT_UPLOAD_DIR).expanduser()
    target = (raw if raw.is_absolute() else root / raw).resolve()
    if not target.is_relative_to(root):
        return fail(f"upload dir {raw} resolves outside {root}; the tracker can only verify a staged file "
                    "inside the repo (set BROWSER_UPLOAD_DIR to a folder in the repo the browser can read)")
    target.mkdir(parents=True, exist_ok=True)
    if target.resolve() != target:
        return fail(f"upload dir {raw} changed while staging")
    name = f"{kind}_{_slug(company)}_{_slug(role)}_{sha[:8]}.pdf"
    dest = target / name
    tmp = target / f".{name}.{os.getpid()}.tmp"
    fd = os.open(tmp, os.O_CREAT | os.O_EXCL | os.O_WRONLY | getattr(os, "O_NOFOLLOW", 0), 0o600)
    with os.fdopen(fd, "wb") as fh:
        fh.write(data)
    os.replace(tmp, dest)  # replaces a symlink at dest, never writes through it
    rid = doc_gate.write_receipt(root, True, dest, url, company, role, [], gate="stage_verified_upload", kind=kind)
    if rid is None:
        return fail(f"{dest} is outside {root}; no receipt minted")
    return {"ok": True, "violations": [], "receipt_id": rid, "path": str(dest), "filename": name,
            "doc_gate_receipt": gate_id}


# --- CLI ----------------------------------------------------------------------


def main(argv=None) -> int:
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    sub = parser.add_subparsers(dest="cmd", required=True)

    def cmd(name, *, row=False):
        p = sub.add_parser(name)
        p.add_argument("--root", type=Path, default=None, help="repo root (default: TRACKER_ROOT or repo)")
        if row:
            p.add_argument("--url", default="")
            p.add_argument("--company", default="")
            p.add_argument("--role", default="")
        return p

    p = cmd("acquire")
    p.add_argument("--holder", required=True)
    p.add_argument("--ttl", type=float, default=DEFAULT_TTL)
    p.add_argument("--cdp-url", default=None)
    p = cmd("renew")
    p.add_argument("--token", required=True)
    p.add_argument("--ttl", type=float, default=None)
    cmd("release").add_argument("--token", required=True)
    cmd("status")
    cmd("preflight").add_argument("--cdp-url", default=None)
    p = cmd("stage", row=True)
    p.add_argument("pdf", type=Path)
    p.add_argument("--kind", choices=doc_gate.KINDS, default=None,
                   help="optional check; default: the kind on the matched doc_gate receipt")
    p.add_argument("--upload-dir", default=None)
    cmd("validate", row=True).add_argument("payload", type=Path)
    args = parser.parse_args(argv)

    if args.cmd == "acquire":
        pre = preflight(args.cdp_url)
        result = pre
        if pre["ok"]:
            result = acquire_lease(args.root, args.holder, args.ttl)
            if result.get("ok"):
                result = {**result, "cdp_url": pre["cdp_url"]}  # callers attach to the validated endpoint
    elif args.cmd == "renew":
        result = renew_lease(args.root, args.token, args.ttl)
    elif args.cmd == "release":
        result = release_lease(args.root, args.token)
    elif args.cmd == "status":
        result = lease_status(args.root)
        result["ok"] = True
    elif args.cmd == "preflight":
        result = preflight(args.cdp_url)
    else:
        if not args.url and not (args.company and args.role):
            parser.error("give --url (or --company and --role) so the receipt binds to the tracker row")
        if args.cmd == "stage":
            result = stage_verified_upload(args.pdf, args.url, args.company, args.role, args.root, args.kind,
                                           args.upload_dir)
        else:
            try:
                payload = json.loads(args.payload.read_text(encoding="utf-8"))
            except (OSError, json.JSONDecodeError) as exc:
                parser.error(f"cannot read payload: {exc}")
            result = validate_form_payload(payload, args.url, args.company, args.role, args.root)
    print(json.dumps(result, indent=2, ensure_ascii=False))
    return 0 if result.get("ok") else 1


if __name__ == "__main__":
    sys.exit(main())
