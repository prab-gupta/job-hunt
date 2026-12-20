"""R1/R2/AE1: tracked files must carry no personal data.

Scans every `git ls-files` text file for personal emails, phone numbers,
street addresses, private local paths and hardcoded candidate identifiers.
Real names are never written here: tokens are matched by truncated SHA-256,
plus the live name from gitignored config/profile.json when it exists.
"""
from __future__ import annotations

import hashlib
import json
import re
import subprocess
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
SELF = Path(__file__).resolve().relative_to(ROOT).as_posix()

# sha256(token.lower())[:16] of names / employers / handles / referral codes scrubbed in U1.
DENY_HASHES = {
    "83637d3c882d93a8",
    "ebe475f8e6050882",
    "56946270e8a5407a",
    "885a8ac9a0324012",
    "62a0fc3ae94d3390",
    "9e10cd90500e2a6a",
    "6f5e7529d6aa7a2d",
    "24de1565e6e96283",
    "6811aa7b8be7cba6",
    "2bfcf760e32e5c9e",
    "b24cb9d2679dc1b9",
    "8f01f824dd7aa2d2",
    "c2a92bfac322224a",
    "504b0b1d55f64865",
}

EMAIL = re.compile(r"[A-Za-z0-9._%+-]+@([A-Za-z0-9-]+\.)+[A-Za-z]{2,}")
SAFE_EMAIL_DOMAIN = re.compile(r"(^|\.)example\.(com|org|net)$|(^|\.)noreply\.github\.com$")
PHONE = re.compile(r"(?<![\w.])\+\d{1,3}[ -]?\(?\d{2,4}\)?(?:[ -]?\d{2,4}){2,4}(?!\d)")
FAKE_PHONE = re.compile(r"555|1234|0000|XX|xx")
STREET = re.compile(r"\b(Via|Viale|Piazza|Strada|Rue|Calle)\s+[A-Z][a-z]+(\s+\d+)?|\b\d{1,5}\s+[A-Z][a-z]+\s+(Street|St\.|Avenue|Ave\.|Road)\b")
PRIVATE_PATH = re.compile(r"/Users/[A-Za-z_]|/home/[a-z_][a-z0-9_-]*/|~/\.proficiently|C:\\Users\\")
LOOM = re.compile(r"loom\.com/share/")
TOKEN = re.compile(r"[A-Za-z0-9]+")


def tracked_text_files():
    out = subprocess.run(["git", "ls-files", "-z"], cwd=ROOT, capture_output=True, check=True).stdout
    for rel in filter(None, out.decode().split("\0")):
        p = ROOT / rel
        if rel == SELF or not p.is_file() or p.is_symlink():
            continue
        data = p.read_bytes()
        if b"\0" in data:
            continue
        yield rel, data.decode("utf-8", "replace")


def live_name_tokens():
    try:
        name = json.loads((ROOT / "config/profile.json").read_text())["candidate"]["name"]
    except (OSError, KeyError, ValueError, TypeError):
        return set()
    return {t.lower() for t in TOKEN.findall(name) if len(t) > 2}


class PlaceholderIntegrity(unittest.TestCase):
    def test_no_personal_data_in_tracked_files(self):
        live = live_name_tokens()
        problems = []
        for rel, text in tracked_text_files():
            for n, line in enumerate(text.splitlines(), 1):
                def hit(kind):
                    problems.append(f"{rel}:{n}: {kind}")
                for m in EMAIL.finditer(line):
                    if not SAFE_EMAIL_DOMAIN.search(m.group(0).split("@", 1)[1]):
                        hit("personal email")
                for m in PHONE.finditer(line):
                    if not FAKE_PHONE.search(m.group(0)):
                        hit("phone number")
                if STREET.search(line):
                    hit("street address")
                if PRIVATE_PATH.search(line):
                    hit("private local path")
                if LOOM.search(line):
                    hit("personal video link")
                for tok in {t.lower() for t in TOKEN.findall(line)}:
                    if tok in live or hashlib.sha256(tok.encode()).hexdigest()[:16] in DENY_HASHES:
                        hit("hardcoded candidate identifier")
        self.assertEqual(problems, [], "\n" + "\n".join(problems[:80]) + f"\n({len(problems)} total)")


if __name__ == "__main__":
    unittest.main()
