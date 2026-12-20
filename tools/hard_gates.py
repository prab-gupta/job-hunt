#!/usr/bin/env python3
"""Deterministic role hard gates against config/profile.json (R14, AE5).

Run on the posting_guard-sanitized posting text BEFORE any tailoring. Checks:

- language: a spoken language the posting explicitly requires (fluent / native /
  C1 / required ...) that is not in `candidate.languages`. The language the ad is
  written in does not count: a German ad whose duties need English passes.
  "nice to have" / "a plus" / "preferred" mentions never fail.
- years: a required minimum above `hard_gates.max_years`: "5+ years", "at least 5 years",
  "minimum (of) 5 years", "3-5 years" (-> 3), "5 years of", number words ("seven",
  "a decade"), with or without the word "experience". Optional phrasing (nice to have /
  a plus / preferred / bonus ...) suppresses only its own clause (split on , ; and / but);
  company-age clauses ("founded 15 years ago", "for over 10 years we have") are ignored.
- excluded: any `hard_gates.excluded_terms` / `hard_gates.excluded_stack` phrase as a whole
  word, case-insensitive ("Java" does not hit "JavaScript"; "C++" and ".NET" work).
- fail closed: text under MIN_TEXT_CHARS (40) non-space characters fails with
  "posting text empty/too short to evaluate" (exit 1), so a sanitizer that hid everything
  or a login wall never passes.
- degree: a required (not preferred) degree level above the highest level in
  `education[]` (bachelor < master < phd).
- geography: with `--location` and `geo_preferences.open_to_relocation` false, the
  location must match a tier1/tier2/tier3 entry (case-insensitive substring either way,
  "Remote" matches a remote tier).

Usage: python3 tools/hard_gates.py <posting.txt|-> [--location "..."] [--profile config/profile.json]
Prints {"passed": bool, "reasons": [...]}; exit 0 pass, 1 fail (incl. empty/too-short text),
2 bad input (unreadable profile or posting file).
"""
from __future__ import annotations

import argparse
import json
import re
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent

# Canonical language -> regex alternatives (English name, native name, inflected stems).
# ponytail: keyword heuristics for the common EU languages; extend the table as needed.
LANGUAGES = {
    "English": r"english|englisch\w*|anglais|ingl[eé]s\w*|inglese|angielsk\w*|engels",
    "German": r"german|deutsch(?!land)\w*|allemand|alem[aá]n|tedesco|niemieck\w*|duits",
    "French": r"french|franz[oö]sisch\w*|fran[cç]ais\w*|franc[eé]s|francese|francusk\w*|frans",
    "Spanish": r"spanish|spanisch\w*|espagnol|espa[nñ]ol|spagnolo|hiszpa[nń]sk\w*",
    "Italian": r"italian|italienisch\w*|italien|italiano|wło?sk\w*",
    "Portuguese": r"portuguese|portugiesisch\w*|portugu[eê]s",
    "Dutch": r"dutch|niederl[aä]ndisch\w*|nederlands|n[eé]erlandais",
    "Polish": r"polish|polnisch\w*|polonais|polski\w*|polsk\w*|polacco",
    "Danish": r"danish|d[aä]nisch\w*|dansk",
    "Swedish": r"swedish|schwedisch\w*|svenska",
    "Norwegian": r"norwegian|norwegisch\w*|norsk",
    "Finnish": r"finnish|finnisch\w*|suomi",
    "Czech": r"czech|tschechisch\w*|česk\w*",
    "Hungarian": r"hungarian|ungarisch\w*|magyar",
    "Romanian": r"romanian|rum[aä]nisch\w*|român\w*",
    "Greek": r"greek|griechisch\w*",
    "Turkish": r"turkish|t[uü]rkisch\w*",
    "Russian": r"russian|russisch\w*",
    "Ukrainian": r"ukrainian|ukrainisch\w*",
    "Japanese": r"japanese|japanisch\w*",
    "Mandarin": r"mandarin|chinese|chinesisch\w*",
    "Korean": r"korean|koreanisch\w*",
    "Arabic": r"arabic|arabisch\w*",
    "Hebrew": r"hebrew",
    "Hindi": r"hindi",
}
LANG_RE = {name: re.compile(rf"(?<!\w)(?:{alts})(?!\w)", re.I) for name, alts in LANGUAGES.items()}
REQUIRE = re.compile(
    r"fluen\w*|native|mother tongue|proficien\w*|business[- ]level|professional working|"
    r"\b[bc][12]\b|required|must|mandatory|essential|excellent|strong|written and spoken|"
    r"spoken and written|speak\w*|flie(?:ß|ss)end\w*|verhandlungssicher\w*|muttersprach\w*|"
    r"erforderlich|courant|fluide|fluente|fluido|biegł\w*|znajomo\w*|vloeiend|flydende|"
    r"anforderung\w*|wymag\w*|requis|requisit\w*",
    re.I,
)
OPTIONAL = re.compile(
    r"nice[- ]to[- ]have|a plus|is a plus|an advantage|advantageous|bonus|preferred|"
    r"desirable|would be great|von vorteil|wünschenswert|atout|mile widziane|optional",
    re.I,
)
EXPERIENCE = re.compile(r"experience|erfahrung|esperienza|exp[eé]rience|experiencia|doświadcz\w*|ervaring", re.I)
YEARS = re.compile(
    r"(\d{1,2})\s*(?:\+|plus)?\s*(?:(?:-|–|to|bis)\s*\d{1,2}\s*)?\+?\s*"
    r"(?:years?|yrs?|jahre?n?|anni|ans|años|lat|jaar)\b",
    re.I,
)
# Fail closed below this many non-space characters: about one short sentence; no real posting
# is shorter, while an all-hidden page, login wall or fetch error usually is.
MIN_TEXT_CHARS = 40
_UNIT = r"(?:years?|yrs?|jahre?n?|anni|ans|años|lat|jaar)\b"
YEARS_REQ = re.compile(
    rf"(\d{{1,2}})\s*(?:\+|plus\b)\s*{_UNIT}"
    rf"|(?:at least|minimum(?: of)?|min\.|no less than|no fewer than)\s+(\d{{1,2}})\s*\+?\s*{_UNIT}"
    rf"|(\d{{1,2}})\s*(?:-|–|to)\s*\d{{1,2}}\s*{_UNIT}"
    rf"|(\d{{1,2}})\s*{_UNIT}\s+of\b",
    re.I,
)
_NUM_WORDS = {w: str(i) for i, w in enumerate(
    "zero one two three four five six seven eight nine ten eleven twelve".split()) if i}
_NUM_WORD_RE = re.compile(r"\b(?:(?:a|one) (decade)|(" + "|".join(_NUM_WORDS) + r"))\b", re.I)
# Clauses about the company's age or the future, not the candidate's experience.
# ponytail: keyword heuristic; "we have" also drops a rare "we have a 8+ years requirement".
NOT_REQUIREMENT = re.compile(
    r"\bago\b|\bfounded\b|\bestablished\b|\bin business\b|\b(?:in|on) the market\b|\bwe have\b|"
    r"\bwe've\b|\bour (?:company|team|firm|business)\b|\bhistory\b|\btrack record\b|\banniversary\b|\bwithin\b",
    re.I,
)
CLAUSE_SPLIT = re.compile(r"[,;]|\s(?:and|but|while|whereas)\s", re.I)
DEGREE_LEVELS = (
    (3, re.compile(r"ph\.?\s?d|doctor(?:ate|al)|promotion|dottorato", re.I)),
    (2, re.compile(r"master'?s?|\bm\.?sc\b|\bm\.?eng\b|\bmba\b|\bm\.?a\.?\b|\bms\b", re.I)),
    (1, re.compile(r"bachelor'?s?|\bb\.?sc\b|\bb\.?eng\b|\bb\.?a\.?\b|\bbs\b|undergraduate", re.I)),
)
DEGREE_REQUIRED = re.compile(r"required|must|mandatory|minimum|essential|erforderlich", re.I)
DEGREE_SOFT = re.compile(r"preferred|or equivalent|equivalent experience|a plus|nice[- ]to[- ]have|ideally", re.I)


def _sentences(text: str) -> list[str]:
    return [s for s in re.split(r"(?<=[.!?;])\s+|\n+|•", text or "") if s.strip()]


def _declared_languages(profile: dict) -> set[str]:
    entries = (profile.get("candidate") or {}).get("languages") or profile.get("languages") or []
    names = set()
    for e in entries:
        raw = e.get("language", "") if isinstance(e, dict) else str(e)
        for canon, rx in LANG_RE.items():
            if rx.search(raw):
                names.add(canon)
    return names


def _degree_level(text: str) -> int:
    for level, rx in DEGREE_LEVELS:
        if rx.search(text):
            return level
    return 0


def check_languages(text: str, profile: dict) -> list[str]:
    declared = _declared_languages(profile)
    missing: dict[str, str] = {}
    for sent in _sentences(text):
        if not REQUIRE.search(sent) or OPTIONAL.search(sent):
            continue
        for name, rx in LANG_RE.items():
            if name not in declared and rx.search(sent):
                missing.setdefault(name, sent.strip()[:120])
    return [f"language: requires {n} (not in candidate.languages): \"{s}\"" for n, s in missing.items()]


def check_years(text: str, profile: dict) -> list[str]:
    max_years = (profile.get("hard_gates") or {}).get("max_years")
    if max_years is None:
        return []
    for sent in _sentences(text):
        sent = _NUM_WORD_RE.sub(lambda m: "10 years" if m.group(1) else _NUM_WORDS[m.group(2).lower()], sent)
        experience = EXPERIENCE.search(sent)
        for clause in CLAUSE_SPLIT.split(sent):
            if OPTIONAL.search(clause) or NOT_REQUIREMENT.search(clause):
                continue
            found = [int(next(g for g in m.groups() if g)) for m in YEARS_REQ.finditer(clause)]
            if experience:
                found += [int(m.group(1)) for m in YEARS.finditer(clause)]
            if any(n > max_years for n in found):
                n = max(found)
                return [f"years: requires {n}+ years of experience (max_years {max_years}): \"{sent.strip()[:120]}\""]
    return []


def check_excluded(text: str, profile: dict) -> list[str]:
    gates = profile.get("hard_gates") or {}
    terms = list(gates.get("excluded_terms") or []) + list(gates.get("excluded_stack") or [])
    out = []
    for t in terms:
        t = str(t or "").strip()
        if not t:
            continue
        # Word boundary only on a side that is a word character, so "C++" / ".NET" still match.
        rx = ((r"(?<!\w)" if re.match(r"\w", t) else "") + r"\s+".join(map(re.escape, t.split()))
              + (r"(?!\w)" if re.search(r"\w$", t) else ""))
        if re.search(rx, text or "", re.I):
            out.append(f"excluded: posting mentions '{t}'")
    return out


def check_degree(text: str, profile: dict) -> list[str]:
    have = max((_degree_level(str(e.get("degree", ""))) for e in profile.get("education") or []
                if isinstance(e, dict)), default=0)
    for sent in _sentences(text):
        if not re.search(r"degree|ph\.?\s?d|master|bachelor|m\.?sc|b\.?sc|doctor|abschluss|laurea", sent, re.I):
            continue
        if not DEGREE_REQUIRED.search(sent) or DEGREE_SOFT.search(sent):
            continue
        need = _degree_level(sent)
        if need > have:
            return [f"degree: requires a degree above the candidate's highest: \"{sent.strip()[:120]}\""]
    return []


def check_geography(location: str | None, profile: dict) -> list[str]:
    geo = profile.get("geo_preferences") or {}
    if not location or geo.get("open_to_relocation", True):
        return []
    loc = location.lower()
    tiers = [t.lower() for k in ("tier1", "tier2", "tier3") for t in geo.get(k) or []]
    for tier in tiers:
        core = re.sub(r"\(.*?\)", "", tier).strip()
        if (core and (core in loc or loc in tier)) or ("remote" in loc and "remote" in tier):
            return []
    return [f"geography: '{location}' is outside geo_preferences and open_to_relocation is false"]


def evaluate(text: str, profile: dict, location: str | None = None) -> dict:
    if len("".join((text or "").split())) < MIN_TEXT_CHARS:
        return {"passed": False, "reasons": [
            f"posting text empty/too short to evaluate (< {MIN_TEXT_CHARS} non-space chars); "
            "re-fetch the posting and check posting_guard hidden_blocks"]}
    reasons = (check_languages(text, profile) + check_years(text, profile) + check_excluded(text, profile)
               + check_degree(text, profile) + check_geography(location, profile))
    return {"passed": not reasons, "reasons": reasons}


def main(argv=None) -> int:
    ap = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    ap.add_argument("path", nargs="?", default="-", help="sanitized posting text, or - for stdin")
    ap.add_argument("--location", default=None)
    ap.add_argument("--profile", default=str(ROOT / "config/profile.json"))
    args = ap.parse_args(argv)
    try:
        profile = json.loads(Path(args.profile).read_text(encoding="utf-8"))
    except (OSError, json.JSONDecodeError) as exc:
        print(f"hard_gates: cannot read profile {args.profile}: {exc}. Run /setup first.", file=sys.stderr)
        return 2
    try:
        text = sys.stdin.read() if args.path == "-" else Path(args.path).read_text(encoding="utf-8", errors="replace")
    except OSError as exc:
        print(f"hard_gates: {exc}", file=sys.stderr)
        return 2
    result = evaluate(text, profile, args.location)
    print(json.dumps(result, indent=2, ensure_ascii=False))
    return 0 if result["passed"] else 1


if __name__ == "__main__":
    sys.exit(main())
