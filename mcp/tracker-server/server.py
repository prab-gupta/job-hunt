#!/usr/bin/env python3
"""Stdio MCP server for the job-application tracker.

applications.csv is the stored data. This process is the only access layer
agents should use. It never reads or stores JOBS_ACCOUNT_PASSWORD.
"""

from __future__ import annotations

import hashlib
import importlib.util
import json
import os
import re
import sys
import traceback
from datetime import datetime, timezone
from email.utils import parseaddr
from pathlib import Path

REPO = Path(__file__).resolve().parents[2]
_SPEC = importlib.util.spec_from_file_location(
    "sync_tracker",
    REPO / ".agents/skills/tracker-keeper/sync_tracker.py",
)
tracker = importlib.util.module_from_spec(_SPEC)
assert _SPEC.loader is not None
_SPEC.loader.exec_module(tracker)

CSV_REL = (
    Path("applications.csv"),
    Path("data/csvs/applications.csv"),
    Path("loop/applications.csv"),
)
LOCK_REL = tracker.LOCK_REL
CLAIMS_REL = Path("loop/.needs-you-claims.json")
GATE_DIR_REL = Path("loop/.gate-receipts")
LEDGER_REL = Path("loop/.tracker-receipts.json")
SECRET_RE = re.compile(
    r"(?i)(password\s*[:=]|jobs_account_password\s*=|api[_-]?key\s*[:=]|"
    r"secret\s*[:=]|begin [a-z ]*private key)"
)
FORBIDDEN_FIELDS = {"password", "secret", "token", "jobs_account_password"}
# A 4-8 digit run labelled as a one-time code, either order. Dates such as
# 2026-10-02 are not codes: the digit run may not touch '-' or '/'.
_OTP_LABEL = (
    r"(?:otp|one[- ]time(?:[- ](?:pass)?(?:code|word|pin))?|passcode|verification code|"
    r"security code|confirmation code|auth(?:entication)? code|pin|code)"
)
_OTP_DIGITS = r"(?<![\d/-])\d{4,8}(?![\d/-])"
OTP_RE = re.compile(
    rf"(?i)\b{_OTP_LABEL}\b\W{{0,4}}(?:is\W{{0,3}})?{_OTP_DIGITS}"
    rf"|{_OTP_DIGITS}\W{{0,3}}(?:is\s+)?(?:your\s+)?(?:\w+\s+)?{_OTP_LABEL}\b"
)

# Claim/attempt defaults. Override per checkout with top-level `ttl_seconds` and
# `attempt_cooldown_seconds` keys in loop/.needs-you-claims.json.
DEFAULT_CLAIM_TTL = 3600
DEFAULT_ATTEMPT_COOLDOWN = 12 * 3600

# Gate receipts (see README "Gate receipts").
RECEIPT_SCHEMA = "gate-receipt/v1"
REQUIRED_GATES = ("doc_gate", "validate_form_payload", "stage_verified_upload")
RECEIPT_MAX_AGE = 24 * 3600
CLOCK_SKEW = 300
HEX64_RE = re.compile(r"[0-9a-f]{64}")
EMAIL_FIELDS = ("message_id", "thread_id", "sender", "subject", "received_at", "company", "role")
MAIL_ID_RE = re.compile(r"[A-Za-z0-9<>@._+=-]{6,200}")
SENDER_RE = re.compile(r"[^@\s<>]+@[^@\s<>]+\.[^@\s<>]+")
# Confirmation senders (see README "Email receipt"). Matched on the registrable suffix:
# the sender domain equals the entry or ends with "." + entry.
FREE_MAIL_DOMAINS = (
    "gmail.com", "googlemail.com", "outlook.com", "hotmail.com", "live.com", "yahoo.com", "icloud.com",
    "me.com", "proton.me", "protonmail.com", "aol.com",
)
ATS_DOMAINS = (
    "greenhouse.io", "lever.co", "ashbyhq.com", "workable.com", "myworkday.com", "myworkdayjobs.com",
    "smartrecruiters.com", "recruitee.com", "teamtailor.com", "bamboohr.com", "jobvite.com", "icims.com",
    "successfactors.com", "successfactors.eu", "personio.de", "personio.com", "breezy.hr", "welcomekit.co",
    "welcometothejungle.com",
)
RECEIPT_KINDS = ("cv", "cover")
COMPANY_SUFFIXES = {
    "inc", "ltd", "llc", "gmbh", "srl", "spa", "sa", "ag", "bv", "nv", "plc", "corp",
    "corporation", "group", "limited", "as", "aps", "ab", "oy", "co", "company",
}

TrackerError = tracker.TrackerError
tracker_lock = tracker.tracker_lock


def repo_root() -> Path:
    override = os.environ.get("TRACKER_ROOT")
    if override:
        return Path(override).resolve()
    return REPO


def _reject_secrets(payload: object) -> None:
    if isinstance(payload, dict):
        for key, value in payload.items():
            if str(key).strip().lower() in FORBIDDEN_FIELDS:
                raise TrackerError("refused: credential fields are not accepted")
            _reject_secrets(value)
        return
    if isinstance(payload, list):
        for item in payload:
            _reject_secrets(item)
        return
    if isinstance(payload, str) and SECRET_RE.search(payload):
        raise TrackerError("refused: a value looked like a credential")


def _reject_otp(payload: object) -> None:
    """One-time codes are ephemeral. Never store them in notes or any other cell."""
    values = payload.values() if isinstance(payload, dict) else payload if isinstance(payload, list) else [payload]
    for value in values:
        if isinstance(value, (dict, list)):
            _reject_otp(value)
        elif isinstance(value, str) and OTP_RE.search(value):
            raise TrackerError("refused: a value looked like a one-time/verification code; do not store codes")


def _now() -> datetime:
    return datetime.now(timezone.utc)


def _parse_ts(value: object) -> datetime | None:
    """ISO 8601 with an explicit timezone, else None."""
    if not isinstance(value, str) or not value.strip():
        return None
    try:
        parsed = datetime.fromisoformat(value.strip().replace("Z", "+00:00"))
    except ValueError:
        return None
    return parsed if parsed.tzinfo else None


def _write_json(path: Path, data: dict) -> None:
    tracker.atomic_write(path, (json.dumps(data, indent=2) + "\n").encode("utf-8"))


def _key_str(row: dict) -> str:
    kind, value = tracker.dedupe_key(row)
    return kind + "\n" + value


def row_key(row: dict) -> str:
    """Sweeper dedupe key: `url:<norm url>`, else `cr:<company>\n<role>`. Same source as dedupe_key."""
    kind, value = tracker.dedupe_key(row)
    return f"{kind}:{value}"


def _sha256(path: Path) -> str:
    return tracker.sha256(path)


def _read_rows(root: Path) -> list[dict]:
    header, rows = tracker.read_csv(root / CSV_REL[0])
    if header != tracker.HEADER:
        raise TrackerError(f"bad header: {header}")
    return rows


def _write_root(root: Path, rows: list[dict]) -> None:
    tracker.write_csv(root / CSV_REL[0], rows)


def sync_paths(root: Path | None = None) -> dict:
    """Copy the root CSV onto the other two paths and require identical sha256."""
    root = root or repo_root()
    source = root / CSV_REL[0]
    if not source.is_file():
        raise TrackerError("applications.csv is missing")
    data = source.read_bytes()
    for rel in CSV_REL[1:]:
        tracker.atomic_write(root / rel, data)
    hashes = {str(rel): _sha256(root / rel) for rel in CSV_REL}
    if len(set(hashes.values())) != 1:
        raise TrackerError(f"sha256 mismatch after copy: {hashes}")
    return {"sha256": next(iter(hashes.values())), "paths": hashes}


def regenerate_needs_you(root: Path | None = None) -> dict:
    root = root or repo_root()
    rows = _read_rows(root)
    text = tracker.render_view(rows)
    tracker.atomic_write(root / tracker.VIEW_REL, text.encode("utf-8"))
    count = sum(1 for row in rows if row.get("status") == "needs_you")
    return {"path": str(tracker.VIEW_REL), "needs_you": count}


def _blank_row() -> dict:
    return {column: "" for column in tracker.HEADER}


def _clean_row(raw: dict) -> dict:
    _reject_secrets(raw)
    unknown = set(raw) - set(tracker.HEADER) - {"actor"}
    if unknown:
        raise TrackerError(f"unknown columns: {sorted(unknown)}")
    row = _blank_row()
    for column in tracker.HEADER:
        if column in raw and raw[column] is not None:
            row[column] = str(raw[column])
    status = row["status"].strip()
    if status not in tracker.ALLOWED:
        raise TrackerError(f"status {status!r} is not one of {tracker.ALLOWED}")
    row["status"] = status
    if not (row["url"].strip() or (row["company"].strip() and row["role"].strip())):
        raise TrackerError("a row needs a url, or both company and role")
    if status == "needs_you" and row["blocker"].strip() not in tracker.BLOCKER_TYPES:
        raise TrackerError(
            "needs_you blocker must be one of " + ", ".join(tracker.BLOCKER_TYPES)
        )
    if status == "skipped" and not (row["blocker"].strip() or row["notes"].strip()):
        raise TrackerError("skipped needs a reason in blocker or notes")
    return row


def _check_transition(current: str, new: str, notes: str, actor: str) -> None:
    if new not in tracker.ALLOWED:
        raise TrackerError(f"status {new!r} is not allowed")
    if new == "submitted":
        if actor != "apply-auditor":
            raise TrackerError("submitted is only set by the apply-auditor flow")
        if current not in {"needs_you", "submitted"}:
            raise TrackerError(f"a {current} row cannot become submitted; do not reapply it")
        return
    if current == "skipped" and new != "skipped":
        raise TrackerError("do not reapply a skipped row")
    if current == "submitted" and new == "needs_you":
        if actor != "apply-auditor":
            raise TrackerError("only apply-auditor can move submitted back to needs_you")
        return
    if current == "submitted" and new not in {"submitted", "needs_you"}:
        raise TrackerError("a submitted row cannot be reapplied")
    if new == "needs_you" and current == "needs_you":
        return
    if current == "needs_you" and new in {"failed", "skipped", "needs_you"}:
        if new == "skipped" and not (notes or "").strip():
            raise TrackerError("skipped needs a reason in notes")
        return
    if current == "failed" and new in {"failed", "needs_you", "skipped"}:
        return
    if new == current:
        return
    raise TrackerError(f"cannot move {current} to {new}")


def stats(root: Path | None = None) -> dict:
    root = root or repo_root()
    rows = _read_rows(root)
    counts = {status: 0 for status in tracker.ALLOWED}
    blockers = {kind: 0 for kind in tracker.BLOCKER_TYPES}
    other_blockers: dict[str, int] = {}
    for row in rows:
        status = row.get("status", "")
        if status in counts:
            counts[status] += 1
        if status == "needs_you":
            kind = (row.get("blocker") or "").strip()
            if kind in blockers:
                blockers[kind] += 1
            else:
                other_blockers[kind] = other_blockers.get(kind, 0) + 1
    return {
        "rows": len(rows),
        "status": counts,
        "needs_you_blockers": blockers,
        "unclassified_blockers": other_blockers,
    }


def search_rows(
    root: Path | None = None,
    status: str = "",
    blocker: str = "",
    company: str = "",
    text: str = "",
    limit: int = 20,
    offset: int = 0,
    compact: bool = False,
    keys_only: bool = False,
) -> dict:
    root = root or repo_root()
    _reject_secrets({"status": status, "blocker": blocker, "company": company, "text": text})
    if status and status not in tracker.ALLOWED:
        raise TrackerError(f"status {status!r} is not allowed")
    if not isinstance(compact, bool) or not isinstance(keys_only, bool):
        raise TrackerError("compact and keys_only must be true or false")
    limit = max(1, min(int(limit or 20), 50))
    if isinstance(offset, bool):
        raise TrackerError("offset must be a non-negative integer")
    try:
        offset_int = int(offset) if offset not in (None, "") else 0
    except (TypeError, ValueError):
        raise TrackerError("offset must be a non-negative integer") from None
    if offset_int < 0:
        raise TrackerError("offset must be a non-negative integer")
    needle = (text or "").casefold()
    company_needle = (company or "").casefold()
    matched = []
    for index, row in enumerate(_read_rows(root), start=2):
        if status and row.get("status") != status:
            continue
        if blocker and (row.get("blocker") or "") != blocker:
            continue
        if company_needle and company_needle not in (row.get("company") or "").casefold():
            continue
        if needle:
            blob = " ".join(row.get(column) or "" for column in tracker.HEADER).casefold()
            if needle not in blob:
                continue
        item = dict(row)
        notes = item.get("notes") or ""
        if len(notes) > 400:
            item["notes"] = notes[:400] + "..."
        item["line"] = index
        item["claim_id"] = _key_str(row)
        matched.append(item)
    if keys_only:
        return {"total": len(matched), "keys": [row_key(item) for item in matched]}
    page = matched[offset_int : offset_int + limit]
    if compact:
        lean = [
            {
                "claim_id": item["claim_id"],
                **{column: item.get(column) or "" for column in ("company", "role", "url", "status", "blocker")},
            }
            for item in page
        ]
        return {"total": len(matched), "offset": offset_int, "rows": lean}
    return {"total": len(matched), "offset": offset_int, "rows": page}


def _load_claims_doc(root: Path) -> dict:
    """Claims file: {"claims": [...], "attempts": [...], optional ttl_seconds / attempt_cooldown_seconds}."""
    path = root / CLAIMS_REL
    if not path.is_file():
        return {"claims": [], "attempts": []}
    unreadable = (
        f"{CLAIMS_REL} is corrupt (not a JSON object with claims/attempts lists). It holds only "
        "claims and attempts, no applications: fix it or delete it and retry"
    )
    try:
        data = json.loads(path.read_text(encoding="utf-8"))
    except (json.JSONDecodeError, UnicodeDecodeError) as exc:
        raise TrackerError(unreadable) from exc
    if not isinstance(data, dict):
        raise TrackerError(unreadable)
    for key in ("claims", "attempts"):
        data.setdefault(key, [])
        if not isinstance(data[key], list):
            raise TrackerError(unreadable)
    return data


def _save_claims_doc(root: Path, doc: dict) -> None:
    _write_json(root / CLAIMS_REL, doc)


def _setting(doc: dict, key: str, default: float) -> float:
    value = doc.get(key)
    if isinstance(value, (int, float)) and not isinstance(value, bool) and value > 0:
        return float(value)
    return float(default)


def _age(stamp: object, now: datetime) -> float:
    """Seconds since an ISO timestamp; missing or naive stamps count as infinitely old."""
    parsed = _parse_ts(stamp)
    return (now - parsed).total_seconds() if parsed else float("inf")


def _mark_attempt(doc: dict, agent: str, claim_id: str, now: datetime) -> None:
    doc["attempts"] = [
        item for item in doc["attempts"] if not (item.get("agent") == agent and item.get("id") == claim_id)
    ]
    doc["attempts"].append({"agent": agent, "id": claim_id, "at": now.isoformat()})


def _claim_id(row: dict) -> dict:
    kind, value = tracker.dedupe_key(row)
    return {"kind": kind, "value": value}


def _autonomous_queue(rows: list[dict]) -> list[dict]:
    queued = []
    for _key, _title, items in tracker.view_sections(rows):
        for row in items:
            if tracker.human_line(row):
                continue
            queued.append(row)
    return queued


def next_needs_you(
    agent: str,
    root: Path | None = None,
    include_attempted: bool = False,
    claim_id: str = "",
    include_parked: bool = False,
) -> dict:
    """Claim the next autonomous row, or re-claim a targeted `needs_you` row by `claim_id`.

    Rows with a parked human question or missing fact (see
    `sync_tracker.is_parked` / `human_line`) are excluded from the autonomous
    queue unless `claim_id` and `include_parked=True` are passed for resuming a
    paused run (still refusing `skipped`, `submitted`, and `no_confirm` rows).
    A claim older than the TTL is expired (and counted as an attempt by its
    holder) so a crashed agent cannot deadlock a row.
    """
    root = root or repo_root()
    agent = (agent or "").strip()
    if not agent:
        raise TrackerError("agent is required")
    claim_id = (claim_id or "").strip()
    if include_parked and not claim_id:
        raise TrackerError("include_parked requires claim_id (kind\\nvalue format)")
    _reject_secrets({"agent": agent, "claim_id": claim_id})
    with tracker_lock(root):
        rows = _read_rows(root)
        queue = _autonomous_queue(rows)
        doc = _load_claims_doc(root)
        now = _now()
        ttl = _setting(doc, "ttl_seconds", DEFAULT_CLAIM_TTL)
        cooldown = _setting(doc, "attempt_cooldown_seconds", DEFAULT_ATTEMPT_COOLDOWN)
        eligible_keys = {
            _key_str(row)
            for row in rows
            if row.get("status") == "needs_you"
            and row.get("blocker") != "no_confirm"
            and (include_parked or not tracker.human_line(row))
        }
        queue_keys = {_key_str(row) for row in queue}
        live_keys = {
            _key_str(row)
            for row in rows
            if row.get("status") == "needs_you" and row.get("blocker") != "no_confirm"
        }
        claims = []
        for claim in doc["claims"]:
            if claim.get("id") not in live_keys:
                continue
            if _age(claim.get("claimed_at"), now) > ttl:
                _mark_attempt(doc, str(claim.get("agent", "")), str(claim.get("id")), now)
                continue
            claims.append(claim)
        doc["claims"] = claims
        doc["attempts"] = [item for item in doc["attempts"] if _age(item.get("at"), now) <= cooldown]
        held = next(
            (
                claim
                for claim in claims
                if claim.get("agent") == agent and (not claim_id or claim.get("id") == claim_id)
            ),
            None,
        )
        if held:
            held_allowed = eligible_keys if claim_id else queue_keys
            for row in rows:
                row_key = _key_str(row)
                if row_key == held["id"] and row_key in held_allowed:
                    held["claimed_at"] = now.isoformat()  # calling again renews the lease
                    _save_claims_doc(root, doc)
                    return {"row": row, "claim": held, "already_held": True}
        taken = {claim.get("id") for claim in claims}
        tried = set() if include_attempted else {
            item.get("id") for item in doc["attempts"] if item.get("agent") == agent
        }
        candidates = (
            [row for row in rows if _key_str(row) == claim_id and _key_str(row) in eligible_keys]
            if claim_id
            else queue
        )
        for row in candidates:
            ident = _claim_id(row)
            row_claim_id = ident["kind"] + "\n" + ident["value"]
            if row_claim_id in taken or row_claim_id in tried:
                continue
            claim = {
                "id": row_claim_id,
                "kind": ident["kind"],
                "value": ident["value"],
                "agent": agent,
                "company": row.get("company", ""),
                "role": row.get("role", ""),
                "claimed_at": now.isoformat(),
            }
            claims.append(claim)
            _save_claims_doc(root, doc)
            return {"row": row, "claim": claim, "already_held": False}
        _save_claims_doc(root, doc)
        return {"row": None, "claim": None, "already_held": False}


def release_claim(agent: str, claim_id: str = "", root: Path | None = None) -> dict:
    root = root or repo_root()
    agent = (agent or "").strip()
    if not agent:
        raise TrackerError("agent is required")
    _reject_secrets({"agent": agent, "claim_id": claim_id})
    with tracker_lock(root):
        doc = _load_claims_doc(root)
        now = _now()
        kept = []
        released = 0
        for claim in doc["claims"]:
            same_agent = claim.get("agent") == agent
            same_id = not claim_id or claim.get("id") == claim_id
            if same_agent and same_id:
                released += 1
                _mark_attempt(doc, agent, str(claim.get("id")), now)
                continue
            kept.append(claim)
        doc["claims"] = kept
        _save_claims_doc(root, doc)
        return {"released": released}


# --- receipts ---------------------------------------------------------------


def _load_ledger(root: Path) -> dict:
    path = root / LEDGER_REL
    data = {}
    if path.is_file():
        try:
            data = json.loads(path.read_text(encoding="utf-8"))
        except json.JSONDecodeError as exc:
            raise TrackerError("receipt ledger is unreadable") from exc
    if not isinstance(data, dict):
        raise TrackerError("receipt ledger is unreadable")
    data.setdefault("acceptances", {})
    data.setdefault("confirmations", {})
    return data


def _inside(root: Path, rel: object) -> Path:
    if not isinstance(rel, str) or not rel.strip():
        raise TrackerError("gate receipt artifact_path is missing")
    path = (root / rel).resolve()
    try:
        path.relative_to(root.resolve())
    except ValueError:
        raise TrackerError("gate receipt artifact_path is outside the repo") from None
    return path


def _verify_gate_receipts(root: Path, row: dict, receipt_ids: object, cover_required: bool = False) -> datetime:
    """Check doc_gate + validate_form_payload + stage_verified_upload receipts for this row.

    doc_gate / stage_verified_upload receipts may carry `kind` ('cv' | 'cover'); no kind
    means cv (legacy). A cv must be gated and staged; a cover only when cover_required.

    Returns the newest receipt created_at. Raises TrackerError on any gap.
    """
    if not isinstance(receipt_ids, list) or not receipt_ids:
        raise TrackerError(
            "no_confirm requires gate_receipts from " + ", ".join(REQUIRED_GATES)
        )
    want_key = tracker.dedupe_key(row)
    now = _now()
    found: dict[str, list[dict]] = {}
    newest = None
    for rid in receipt_ids:
        if not isinstance(rid, str) or not HEX64_RE.fullmatch(rid):
            raise TrackerError("a gate receipt id is the sha256 hex of the receipt file")
        path = root / GATE_DIR_REL / f"{rid}.json"
        if not path.is_file():
            raise TrackerError(f"gate receipt {rid[:12]} not found")
        data = path.read_bytes()
        if hashlib.sha256(data).hexdigest() != rid:
            raise TrackerError(f"gate receipt {rid[:12]} does not match its sha256")
        try:
            body = json.loads(data)
        except json.JSONDecodeError:
            raise TrackerError(f"gate receipt {rid[:12]} is not JSON") from None
        if not isinstance(body, dict) or body.get("schema") != RECEIPT_SCHEMA:
            raise TrackerError(f"gate receipt {rid[:12]} is not {RECEIPT_SCHEMA}")
        gate = body.get("gate")
        if gate not in REQUIRED_GATES:
            raise TrackerError(f"gate receipt {rid[:12]} names unknown gate {gate!r}")
        if body.get("ok") is not True:
            raise TrackerError(f"gate receipt {rid[:12]} ({gate}) did not pass")
        bound = {column: str(body.get(column) or "") for column in ("url", "company", "role")}
        if tracker.dedupe_key(bound) != want_key:
            raise TrackerError(f"gate receipt {rid[:12]} ({gate}) is for a different row")
        created = _parse_ts(body.get("created_at"))
        if created is None:
            raise TrackerError(f"gate receipt {rid[:12]} needs created_at with a timezone")
        if (now - created).total_seconds() > RECEIPT_MAX_AGE or (created - now).total_seconds() > CLOCK_SKEW:
            raise TrackerError(f"gate receipt {rid[:12]} ({gate}) is stale or in the future")
        sha = body.get("artifact_sha256")
        if not isinstance(sha, str) or not HEX64_RE.fullmatch(sha):
            raise TrackerError(f"gate receipt {rid[:12]} needs artifact_sha256")
        if gate != "validate_form_payload" or body.get("artifact_path"):
            artifact = _inside(root, body.get("artifact_path"))
            if not artifact.is_file() or tracker.sha256(artifact) != sha:
                raise TrackerError(f"gate receipt {rid[:12]} ({gate}): artifact changed since the gate ran")
        if gate in ("doc_gate", "stage_verified_upload"):
            kind = body.get("kind", "cv")
            if kind not in RECEIPT_KINDS:
                raise TrackerError(f"gate receipt {rid[:12]} ({gate}) kind must be one of {RECEIPT_KINDS}")
            body["kind"] = kind
        found.setdefault(gate, []).append(body)
        newest = created if newest is None or created > newest else newest
    missing = [gate for gate in REQUIRED_GATES if gate not in found]
    if missing:
        raise TrackerError("no_confirm is missing gate receipts: " + ", ".join(missing))
    gated = {body["artifact_sha256"] for body in found["doc_gate"]}
    if any(body["artifact_sha256"] not in gated for body in found["stage_verified_upload"]):
        raise TrackerError("the staged upload is not a document that passed doc_gate")
    for kind in ("cv", "cover") if cover_required else ("cv",):
        kind_gated = {body["artifact_sha256"] for body in found["doc_gate"] if body["kind"] == kind}
        if not kind_gated:
            raise TrackerError(f"no_confirm needs a doc_gate receipt of kind {kind!r}")
        if not any(body["artifact_sha256"] in kind_gated and body["kind"] == kind
                   for body in found["stage_verified_upload"]):
            raise TrackerError(f"no_confirm needs a stage_verified_upload of the gated {kind}")
    assert newest is not None
    return newest


def _accepted_at(value: str, newest_receipt: datetime) -> datetime:
    """ATS acceptance time: caller-supplied (never before the gates ran, never in the future) or now."""
    now = _now()
    if value is None:
        value = ""
    if not isinstance(value, str):
        raise TrackerError("accepted_at must be an ISO 8601 string with a timezone")
    if not value.strip():
        return now
    parsed = _parse_ts(value)
    if parsed is None:
        raise TrackerError("accepted_at must be ISO 8601 with a timezone")
    if parsed < newest_receipt or (parsed - now).total_seconds() > CLOCK_SKEW:
        raise TrackerError("accepted_at must fall between the gate receipts and now")
    return parsed


def _squash(text: str) -> str:
    return re.sub(r"[^a-z0-9]", "", (text or "").casefold())


def _company_token(company: str) -> str:
    words = re.findall(r"[a-z0-9]+", (company or "").casefold())
    while len(words) > 1 and words[-1] in COMPANY_SUFFIXES:
        words.pop()
    return "".join(words)


def _domain_in(domain: str, suffixes: tuple[str, ...]) -> bool:
    return any(domain == entry or domain.endswith("." + entry) for entry in suffixes)


def _check_sender(sender: str, token: str) -> None:
    """#974: the From address must be the company's own domain or a known ATS notifier."""
    _name, address = parseaddr(sender)
    if address.count("@") != 1:
        raise TrackerError("email_receipt sender must contain exactly one sender address")
    domain = address.rsplit("@", 1)[1].strip().lower().rstrip(".")
    if not SENDER_RE.fullmatch(address) or "." not in domain:
        raise TrackerError("email_receipt sender must contain the sender address")
    if _domain_in(domain, FREE_MAIL_DOMAINS):
        raise TrackerError(f"the confirmation came from free-mail domain {domain}; it is not the company or its ATS")
    labels = [_squash(label) for label in domain.split(".")[:-1]]
    if token not in labels and not _domain_in(domain, ATS_DOMAINS):
        raise TrackerError(
            f"sender domain {domain} is neither the company's domain nor a known ATS domain; treat as missing"
        )


def _verify_email_receipt(row: dict, receipt: object, accepted: datetime, ledger: dict) -> dict:
    if not isinstance(receipt, dict):
        raise TrackerError(
            "submitted requires a structured email_receipt (" + ", ".join(EMAIL_FIELDS)
            + "); a gmail: note is not a receipt"
        )
    missing = [field for field in EMAIL_FIELDS if not isinstance(receipt.get(field), str) or not receipt[field].strip()]
    if missing:
        raise TrackerError("email_receipt is missing " + ", ".join(missing))
    clean = {field: receipt[field].strip() for field in EMAIL_FIELDS}
    snippet = receipt.get("snippet") if isinstance(receipt.get("snippet"), str) else ""
    if not MAIL_ID_RE.fullmatch(clean["message_id"]) or not MAIL_ID_RE.fullmatch(clean["thread_id"]):
        raise TrackerError("email_receipt message_id/thread_id must be the mail provider ids")
    received = _parse_ts(clean["received_at"])
    if received is None:
        raise TrackerError("email_receipt received_at must be ISO 8601 with a timezone")
    if received < accepted:
        raise TrackerError("the email predates the recorded ATS acceptance; it is not this application's confirmation")
    if (received - _now()).total_seconds() > CLOCK_SKEW:
        raise TrackerError("email_receipt received_at is in the future")
    if _company_token(clean["company"]) != _company_token(row.get("company", "")) or tracker.collapse(
        clean["role"]
    ) != tracker.collapse(row.get("role", "")):
        raise TrackerError("email_receipt company/role do not match this row")
    token = _company_token(row.get("company", ""))
    if not token or token not in _squash(clean["subject"] + " " + clean["sender"]):
        raise TrackerError("the company does not appear in the email sender or subject")
    _check_sender(clean["sender"], token)
    role = tracker.collapse(row.get("role", ""))
    if role not in tracker.collapse(clean["subject"] + " " + snippet):
        raise TrackerError("the role does not appear in the email subject or snippet; treat as missing")
    used_by = ledger["confirmations"].get(clean["message_id"])
    if used_by and used_by != _key_str(row):
        raise TrackerError("this email already confirms another row")
    clean["received"] = received
    return clean


def _find_row(rows: list[dict], match_url: str, match_company: str, match_role: str) -> tuple[int, dict]:
    probe = _blank_row()
    probe["url"] = match_url or ""
    probe["company"] = match_company or ""
    probe["role"] = match_role or ""
    if not (probe["url"].strip() or (probe["company"].strip() and probe["role"].strip())):
        raise TrackerError("match_url or match_company and match_role is required")
    key = tracker.dedupe_key(probe)
    matches = [(index, row) for index, row in enumerate(rows) if tracker.dedupe_key(row) == key]
    if not matches:
        raise TrackerError("row not found")
    if len(matches) > 1:
        raise TrackerError("duplicate key; run tracker-keeper streamline before updating")
    return matches[0]


def _record_acceptance(
    root: Path, row: dict, receipt_ids: object, accepted_at: str, cover_required: bool = False
) -> tuple[str, dict]:
    newest = _verify_gate_receipts(root, row, receipt_ids, cover_required)
    accepted = _accepted_at(accepted_at, newest)
    return _key_str(row), {"accepted_at": accepted.isoformat(), "receipts": list(receipt_ids)}


def add_row(
    raw: dict,
    actor: str = "",
    root: Path | None = None,
    gate_receipts: list | None = None,
    accepted_at: str = "",
    cover_letter_required: bool = False,
) -> dict:
    root = root or repo_root()
    raw = dict(raw)
    embedded = str(raw.pop("actor", "") or "")
    actor = (actor or embedded).strip()
    _reject_otp(raw)
    row = _clean_row(raw)
    if row["status"] == "submitted":
        raise TrackerError(
            "add_row cannot create a submitted row; add it as needs_you / no_confirm with "
            "gate_receipts, then apply-auditor confirms it with update_row"
        )
    with tracker_lock(root):
        rows = _read_rows(root)
        key = tracker.dedupe_key(row)
        for existing in rows:
            if tracker.dedupe_key(existing) == key:
                raise TrackerError(
                    f"duplicate key; existing status is {existing.get('status')}"
                )
        acceptance = None
        if row["status"] == "needs_you" and row["blocker"].strip() == "no_confirm":
            acceptance = _record_acceptance(root, row, gate_receipts, accepted_at, cover_letter_required is True)
        rows.append(row)
        _write_root(root, rows)
        hashes = sync_paths(root)
        view = regenerate_needs_you(root)
        if acceptance:
            ledger = _load_ledger(root)
            ledger["acceptances"][acceptance[0]] = acceptance[1]
            _write_json(root / LEDGER_REL, ledger)
    return {"added": True, "key": {"kind": key[0], "value": key[1]}, "sync": hashes, "view": view}


def _legacy_acceptance(row: dict) -> datetime:
    """A no_confirm row from before receipts existed: date_added (UTC midnight) bounds the email."""
    try:
        day = datetime.strptime((row.get("date_added") or "").strip(), "%Y-%m-%d")
    except ValueError:
        raise TrackerError("no recorded ATS acceptance for this row; it cannot be confirmed") from None
    return day.replace(tzinfo=timezone.utc)


def update_row(
    match_url: str = "",
    match_company: str = "",
    match_role: str = "",
    patch: dict | None = None,
    actor: str = "",
    root: Path | None = None,
    gate_receipts: list | None = None,
    accepted_at: str = "",
    email_receipt: dict | None = None,
    cover_letter_required: bool = False,
) -> dict:
    root = root or repo_root()
    patch = dict(patch or {})
    actor = (actor or patch.pop("actor", "") or "").strip()
    _reject_secrets(patch)
    _reject_secrets(email_receipt)
    _reject_otp(patch)
    _reject_otp(email_receipt)
    unknown = set(patch) - set(tracker.HEADER)
    if unknown:
        raise TrackerError(f"unknown columns: {sorted(unknown)}")
    with tracker_lock(root):
        rows = _read_rows(root)
        index, current = _find_row(rows, match_url, match_company, match_role)
        updated = dict(current)
        for column, value in patch.items():
            if value is None:
                continue
            updated[column] = str(value)
        _reject_secrets(updated)
        new_status = updated.get("status", "")
        current_status = current.get("status", "")
        if new_status not in tracker.ALLOWED:
            raise TrackerError(f"status {new_status!r} is not allowed")
        if new_status == "needs_you" and updated.get("blocker", "").strip() not in tracker.BLOCKER_TYPES:
            raise TrackerError(
                "needs_you blocker must be one of " + ", ".join(tracker.BLOCKER_TYPES)
            )
        _check_transition(current_status, new_status, updated.get("notes", ""), actor)
        new_key = tracker.dedupe_key(updated)
        same_key = new_key == tracker.dedupe_key(current)
        if current_status == "submitted" and not same_key:
            raise TrackerError("a submitted row's url/company/role key cannot change")
        ledger = None
        acceptance = None
        if new_status == "submitted" and current_status != "submitted":
            if (current.get("blocker") or "").strip() != "no_confirm":
                raise TrackerError("submitted only follows a needs_you / no_confirm ATS acceptance")
            if not same_key:
                raise TrackerError("do not change the row key while confirming it")
            ledger = _load_ledger(root)
            record = ledger["acceptances"].get(_key_str(current))
            accepted = _parse_ts(record.get("accepted_at")) if isinstance(record, dict) else None
            mail = _verify_email_receipt(current, email_receipt, accepted or _legacy_acceptance(current), ledger)
            line = (
                f"gmail: {mail['subject']} @ {mail['received_at']} "
                f"[message_id={mail['message_id']} thread_id={mail['thread_id']}]"
            )
            notes = (updated.get("notes") or "").strip()
            updated["notes"] = f"{notes} | {line}" if notes else line
            updated["blocker"] = ""
            if not (updated.get("date_applied") or "").strip():
                updated["date_applied"] = mail["received"].date().isoformat()
            _reject_secrets(updated)
            ledger["confirmations"][mail["message_id"]] = _key_str(current)
        elif email_receipt is not None:
            raise TrackerError(
                "email_receipt applies only to the needs_you/no_confirm -> submitted transition (actor apply-auditor)"
            )
        entering_no_confirm = (
            new_status == "needs_you"
            and updated.get("blocker", "").strip() == "no_confirm"
            # A key change is a different application: its acceptance needs its own receipts.
            and not (
                current_status == "needs_you"
                and (current.get("blocker") or "").strip() == "no_confirm"
                and same_key
            )
        )
        if entering_no_confirm:
            acceptance = _record_acceptance(root, updated, gate_receipts, accepted_at, cover_letter_required is True)
        for other_index, other in enumerate(rows):
            if other_index != index and tracker.dedupe_key(other) == new_key:
                raise TrackerError("update would duplicate an existing key")
        rows[index] = updated
        _write_root(root, rows)
        hashes = sync_paths(root)
        view = regenerate_needs_you(root)
        if acceptance:
            ledger = ledger or _load_ledger(root)
            ledger["acceptances"][acceptance[0]] = acceptance[1]
        if ledger is not None:
            _write_json(root / LEDGER_REL, ledger)
        if new_status != "needs_you":
            doc = _load_claims_doc(root)
            claim_id = new_key[0] + "\n" + new_key[1]
            doc["claims"] = [claim for claim in doc["claims"] if claim.get("id") != claim_id]
            _save_claims_doc(root, doc)
    return {"updated": True, "status": new_status, "sync": hashes, "view": view}


TOOLS = [
    {
        "name": "stats",
        "description": "Counts per status and per needs_you blocker type. Reads applications.csv.",
        "inputSchema": {"type": "object", "properties": {}, "additionalProperties": False},
    },
    {
        "name": "search_rows",
        "description": (
            "Filter tracker rows by status, blocker type, company, or text. "
            "Returns total, offset, and up to limit (max 50) rows, each including line and claim_id (`kind\\nvalue`). "
            "compact=true returns only claim_id, company, role, url, status, blocker. "
            "keys_only=true returns {total, keys} for ALL matching rows (limit and offset ignored); keys are dedupe keys."
        ),
        "inputSchema": {
            "type": "object",
            "properties": {
                "status": {"type": "string"},
                "blocker": {"type": "string"},
                "company": {"type": "string"},
                "text": {"type": "string"},
                "limit": {"type": "integer", "minimum": 1, "maximum": 50},
                "offset": {"type": "integer", "minimum": 0},
                "compact": {"type": "boolean"},
                "keys_only": {"type": "boolean"},
            },
            "additionalProperties": False,
        },
    },
    {
        "name": "next_needs_you",
        "description": (
            "Claim the next needs_you row the autonomous drainer can work. "
            "Order matches the needs-you view: login/account rows with no human step, "
            "then other rows with no human step. Captcha, human sign-in, upload, "
            "eligibility, no_confirm, and rows whose notes record a parked question or "
            "missing fact (notes start with `parked YYYY-MM-DD:` or `needs user:`) are not "
            "returned by untargeted polls. To re-claim a specific paused row when resuming, "
            "pass claim_id (in `kind\\nvalue` format, as returned on search_rows items) together "
            "with include_parked=true (include_parked requires claim_id; skipped, submitted, and "
            "no_confirm rows are still refused). A row this agent released, or whose claim "
            "expired, is not claimed again by it within the attempt cooldown (persisted; "
            "include_attempted=true overrides). Claims expire after ttl_seconds (default 3600); "
            "calling again renews a held claim. Two agents cannot hold the same row."
        ),
        "inputSchema": {
            "type": "object",
            "properties": {
                "agent": {"type": "string"},
                "include_attempted": {"type": "boolean"},
                "claim_id": {
                    "type": "string",
                    "description": "Target row identifier in `kind\\nvalue` format (from search_rows).",
                },
                "include_parked": {
                    "type": "boolean",
                    "description": "Allow re-claiming a parked needs_you row; requires claim_id.",
                },
            },
            "required": ["agent"],
            "additionalProperties": False,
        },
    },
    {
        "name": "release_claim",
        "description": (
            "Release needs_you claims held by an agent, or one claim id. "
            "A released row is marked attempted for that agent until the attempt cooldown ends."
        ),
        "inputSchema": {
            "type": "object",
            "properties": {
                "agent": {"type": "string"},
                "claim_id": {"type": "string"},
            },
            "required": ["agent"],
            "additionalProperties": False,
        },
    },
    {
        "name": "add_row",
        "description": (
            "Add one row. Validates columns and status. Rejects a duplicate normalized key "
            "(lowercase URL, fragment and tracking/language params removed, job-identifying params such as gh_jid kept, trailing slash stripped). "
            "submitted is always rejected here. needs_you with blocker no_confirm requires "
            "gate_receipts (doc_gate, validate_form_payload, stage_verified_upload) with a gated and "
            "staged cv; cover_letter_required=true also requires a gated and staged cover. "
            "Notes must not contain one-time/verification codes."
        ),
        "inputSchema": {
            "type": "object",
            "properties": {
                "company": {"type": "string"},
                "role": {"type": "string"},
                "url": {"type": "string"},
                "source": {"type": "string"},
                "status": {"type": "string"},
                "fit_score": {"type": "string"},
                "date_added": {"type": "string"},
                "date_applied": {"type": "string"},
                "salary_or_rate": {"type": "string"},
                "notes": {"type": "string"},
                "blocker": {"type": "string"},
                "actor": {"type": "string"},
                "gate_receipts": {"type": "array", "items": {"type": "string"}},
                "accepted_at": {"type": "string"},
                "cover_letter_required": {"type": "boolean"},
            },
            "required": ["status"],
            "additionalProperties": False,
        },
    },
    {
        "name": "update_row",
        "description": (
            "Update one row by match_url or match_company plus match_role. "
            "Status transitions are validated. Moving into needs_you/no_confirm (ATS accepted) "
            "requires gate_receipts (sha256 ids of doc_gate, validate_form_payload and "
            "stage_verified_upload receipts for this row, including a gated and staged cv; "
            "cover_letter_required=true also requires a cover) and optional accepted_at. "
            "submitted is only set by actor apply-auditor on a needs_you/no_confirm row with a "
            "structured email_receipt (message_id, thread_id, sender, subject, received_at >= "
            "accepted_at, company, role, optional snippet) from the company's own domain or a known "
            "ATS domain (free mail refused); a gmail: note is not accepted. "
            "The server writes the gmail note, date_applied and clears blocker. "
            "A skipped or failed row cannot be submitted. One-time codes are refused."
        ),
        "inputSchema": {
            "type": "object",
            "properties": {
                "match_url": {"type": "string"},
                "match_company": {"type": "string"},
                "match_role": {"type": "string"},
                "company": {"type": "string"},
                "role": {"type": "string"},
                "url": {"type": "string"},
                "source": {"type": "string"},
                "status": {"type": "string"},
                "fit_score": {"type": "string"},
                "date_added": {"type": "string"},
                "date_applied": {"type": "string"},
                "salary_or_rate": {"type": "string"},
                "notes": {"type": "string"},
                "blocker": {"type": "string"},
                "actor": {"type": "string"},
                "gate_receipts": {"type": "array", "items": {"type": "string"}},
                "accepted_at": {"type": "string"},
                "cover_letter_required": {"type": "boolean"},
                "email_receipt": {
                    "type": "object",
                    "properties": {
                        "message_id": {"type": "string"},
                        "thread_id": {"type": "string"},
                        "sender": {"type": "string"},
                        "subject": {"type": "string"},
                        "received_at": {"type": "string"},
                        "company": {"type": "string"},
                        "role": {"type": "string"},
                        "snippet": {"type": "string"},
                    },
                    "required": ["message_id", "thread_id", "sender", "subject", "received_at", "company", "role"],
                    "additionalProperties": False,
                },
            },
            "additionalProperties": False,
        },
    },
    {
        "name": "regenerate_needs_you",
        "description": "Rewrite docs/needs-you.md from status=needs_you. The view is not a second database.",
        "inputSchema": {"type": "object", "properties": {}, "additionalProperties": False},
    },
    {
        "name": "sync_paths",
        "description": (
            "Copy applications.csv onto data/csvs/applications.csv and loop/applications.csv, "
            "then verify the three sha256 hashes match."
        ),
        "inputSchema": {"type": "object", "properties": {}, "additionalProperties": False},
    },
]


def _call_tool(name: str, arguments: dict) -> dict:
    arguments = arguments or {}
    if not isinstance(arguments, dict):
        raise TrackerError("arguments must be a JSON object")
    _reject_secrets(arguments)
    if name == "stats":
        return stats()
    if name == "search_rows":
        return search_rows(
            status=arguments.get("status", ""),
            blocker=arguments.get("blocker", ""),
            company=arguments.get("company", ""),
            text=arguments.get("text", ""),
            limit=int(arguments.get("limit", 20)),
            offset=arguments.get("offset", 0),
            compact=arguments.get("compact", False),
            keys_only=arguments.get("keys_only", False),
        )
    if name == "next_needs_you":
        return next_needs_you(
            arguments.get("agent", ""),
            include_attempted=bool(arguments.get("include_attempted", False)),
            claim_id=arguments.get("claim_id", ""),
            include_parked=bool(arguments.get("include_parked", False)),
        )
    if name == "release_claim":
        return release_claim(arguments.get("agent", ""), arguments.get("claim_id", ""))
    receipt_args = {"gate_receipts", "accepted_at", "email_receipt", "cover_letter_required"}
    if name == "add_row":
        raw = {key: value for key, value in arguments.items() if key not in receipt_args}
        return add_row(
            raw,
            arguments.get("actor", ""),
            gate_receipts=arguments.get("gate_receipts"),
            accepted_at=arguments.get("accepted_at", ""),
            cover_letter_required=arguments.get("cover_letter_required") is True,
        )
    if name == "update_row":
        patch = {
            key: value
            for key, value in arguments.items()
            if key not in {"match_url", "match_company", "match_role", "actor"} | receipt_args
        }
        return update_row(
            match_url=arguments.get("match_url", ""),
            match_company=arguments.get("match_company", ""),
            match_role=arguments.get("match_role", ""),
            patch=patch,
            actor=arguments.get("actor", ""),
            gate_receipts=arguments.get("gate_receipts"),
            accepted_at=arguments.get("accepted_at", ""),
            email_receipt=arguments.get("email_receipt"),
            cover_letter_required=arguments.get("cover_letter_required") is True,
        )
    if name == "regenerate_needs_you":
        with tracker_lock(repo_root()):
            return regenerate_needs_you()
    if name == "sync_paths":
        with tracker_lock(repo_root()):
            return sync_paths()
    raise TrackerError(f"unknown tool {name}")


def _handle(message: dict) -> dict | None:
    if not isinstance(message, dict):
        return {"jsonrpc": "2.0", "id": None, "error": {"code": -32600, "message": "invalid request"}}
    method = message.get("method")
    msg_id = message.get("id")
    if method == "notifications/initialized":
        return None
    if method == "initialize":
        version = (message.get("params") or {}).get("protocolVersion") or "2024-11-05"
        return {
            "jsonrpc": "2.0",
            "id": msg_id,
            "result": {
                "protocolVersion": version,
                "capabilities": {"tools": {}},
                "serverInfo": {"name": "tracker", "version": "2.0.0"},
            },
        }
    if method == "ping":
        return {"jsonrpc": "2.0", "id": msg_id, "result": {}}
    if method == "tools/list":
        return {"jsonrpc": "2.0", "id": msg_id, "result": {"tools": TOOLS}}
    if method == "tools/call":
        params = message.get("params") or {}
        if not isinstance(params, dict):
            return {"jsonrpc": "2.0", "id": msg_id, "error": {"code": -32602, "message": "params must be an object"}}
        try:
            result = _call_tool(params.get("name", ""), params.get("arguments") or {})
            payload = {"content": [{"type": "text", "text": json.dumps(result)}], "isError": False}
        except TrackerError as exc:
            payload = {"content": [{"type": "text", "text": str(exc)}], "isError": True}
        except Exception as exc:  # a bad argument or IO error refuses this call, never the server
            traceback.print_exc(file=sys.stderr)
            text = f"refused: internal error ({type(exc).__name__}); nothing was written by this call"
            payload = {"content": [{"type": "text", "text": text}], "isError": True}
        return {"jsonrpc": "2.0", "id": msg_id, "result": payload}
    if msg_id is None:
        return None
    return {
        "jsonrpc": "2.0",
        "id": msg_id,
        "error": {"code": -32601, "message": f"method not found: {method}"},
    }


def cli_call(argv: list[str]) -> int:
    """`server.py call <tool> '<json arguments>'`: the same validated tools without an MCP client.

    This replaces hand-editing applications.csv when the MCP server is not connected.
    """
    if not argv:
        print("usage: server.py call <tool> '<json arguments>'", file=sys.stderr)
        return 2
    try:
        arguments = json.loads(argv[1]) if len(argv) > 1 else {}
    except json.JSONDecodeError as exc:
        print(f"refused: arguments are not JSON: {exc}", file=sys.stderr)
        return 2
    if not isinstance(arguments, dict):
        print("refused: arguments must be a JSON object", file=sys.stderr)
        return 2
    try:
        result = _call_tool(argv[0], arguments)
    except TrackerError as exc:
        print(f"refused: {exc}", file=sys.stderr)
        return 1
    except Exception as exc:
        print(f"refused: internal error ({type(exc).__name__}: {exc})", file=sys.stderr)
        return 1
    print(json.dumps(result, indent=2))
    return 0


def main(argv: list[str] | None = None) -> int:
    argv = sys.argv[1:] if argv is None else argv
    if argv[:1] == ["call"]:
        return cli_call(argv[1:])
    for line in sys.stdin:
        if not line.strip():
            continue
        try:
            message = json.loads(line)
        except json.JSONDecodeError:
            continue
        try:
            response = _handle(message)
        except Exception as exc:  # one bad message cannot end the server
            traceback.print_exc(file=sys.stderr)
            msg_id = message.get("id") if isinstance(message, dict) else None
            response = {"jsonrpc": "2.0", "id": msg_id,
                        "error": {"code": -32603, "message": f"internal error ({type(exc).__name__})"}}
        if response is not None:
            sys.stdout.write(json.dumps(response) + "\n")
            sys.stdout.flush()
    return 0


if __name__ == "__main__":
    sys.exit(main())
