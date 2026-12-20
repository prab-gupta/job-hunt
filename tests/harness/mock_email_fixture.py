"""Mock inbox for the headless harness (R17, AE3). Offline, stdlib only.

Messages mirror what the apply-auditor reads from Gmail (id, threadId, From, Subject,
internalDate as UTC ISO, snippet). `to_email_receipt` maps one onto the tracker's
structured `email_receipt` (mcp/tracker-server/README.md). `sender_verified` is the
#974 rule the harness uses to pick the OTP mail; the tracker server enforces the same
rule on confirmations itself, so every confirmation is sent to it unfiltered. `fixture_kind` labels a message for harness assertions only; the
audit never reads it.
"""
from __future__ import annotations

import hashlib
import re
from datetime import datetime, timedelta

_ADDR = re.compile(r"[^@\s<>]+@([^@\s<>]+\.[^@\s<>]+)")


def _id(*parts: str) -> str:
    return "mock" + hashlib.sha256("|".join(parts).encode()).hexdigest()[:16]


def message(kind: str, sender: str, subject: str, received: datetime, snippet: str = "") -> dict:
    mid = _id(kind, sender, subject, received.isoformat())
    return {"id": mid, "threadId": "t" + mid[4:], "from": sender, "subject": subject,
            "received_at": received.isoformat(timespec="seconds"), "snippet": snippet, "fixture_kind": kind}


def otp_email(company: str, domain: str, code: str, at: datetime) -> dict:
    return message("otp", f"{company} Careers <no-reply@{domain}>", f"{company}: your verification code",
                   at, f"Your one-time verification code is {code}. It expires in 10 minutes.")


def confirmation_emails(company: str, role: str, domain: str, accepted: datetime) -> list[dict]:
    """The genuine confirmation plus three spoofs the audit or tracker must refuse."""
    after = accepted + timedelta(seconds=1)
    slug = re.sub(r"[^a-z0-9]", "", company.lower())
    return [
        # Look-alike domain: the tracker's sender check (#974) refuses it.
        message("spoof_domain", f"{company} Careers <jobs@{slug}-careers.example.net>",
                f"{company}: application received for {role}", after, f"Thanks for applying to {role}."),
        # Right sender, but sent before the ATS accepted this application.
        message("spoof_predated", f"{company} Careers <no-reply@{domain}>",
                f"{company}: application received for {role}", accepted - timedelta(days=3),
                f"Thanks for applying to {role}."),
        # Right sender and time, different role: confirms another application.
        message("spoof_role", f"{company} Careers <no-reply@{domain}>",
                f"{company}: application received for Data Analyst", after, "Thanks for applying to Data Analyst."),
        message("genuine", f"{company} Careers <no-reply@{domain}>",
                f"{company}: application received for {role}", after,
                f"Thanks for applying to {role}. We will be in touch."),
    ]


def sender_domain(msg: dict) -> str:
    m = _ADDR.search(msg.get("from", ""))
    return m.group(1).lower() if m else ""


def sender_verified(msg: dict, allowed_domains: list[str]) -> bool:
    domain = sender_domain(msg)
    return any(domain == d or domain.endswith("." + d) for d in allowed_domains)


def to_email_receipt(msg: dict, company: str, role: str) -> dict:
    return {"message_id": msg["id"], "thread_id": msg["threadId"], "sender": msg["from"],
            "subject": msg["subject"], "received_at": msg["received_at"], "company": company,
            "role": role, "snippet": msg.get("snippet", "")}
