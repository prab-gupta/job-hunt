#!/usr/bin/env python3
"""Deterministic CV / cover-letter gate (R4, R5, R6; KTD2, KTD5).

    python3 tools/doc_gate.py cv    cv/main_<Co>_<Role>.tex            --url URL --company CO --role ROLE
    python3 tools/doc_gate.py cover cover_letters/cover_<Co>_<Role>.tex --url URL --company CO --role ROLE

Checks the .tex source (banned TeX primitives, unreplaced [placeholders],
unescaped %, forbidden_claims, frozen employer/title/dates, photo layout),
compiles it (CV: tectonic --untrusted; cover letter: xelatex -no-shell-escape with
openin_any=p from the folder holding cover.cls), scans the log for missing fonts,
checks page count and the UTF-8 text layer (a cover letter must name --company and
--role when given; CVs are exempt), then writes a gate-receipt/v1 file with
"kind": "cv" | "cover" to loop/.gate-receipts/<sha256>.json (schema: mcp/tracker-server/README.md).
Exit 0 = passed (receipt ok:true), 1 = failed (receipt ok:false), 2 = bad usage.
"""
from __future__ import annotations

import argparse
import hashlib
import json
import os
import re
import shutil
import subprocess
import sys
from datetime import datetime, timezone
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))
import verify_pdf  # noqa: E402

REPO = Path(__file__).resolve().parent.parent
GATE_DIR_REL = Path("loop/.gate-receipts")
KINDS = ("cv", "cover")
COVER_PAGES = [1]
DEFAULT_CV_PAGES = [1, 2]

_ESCAPES = {
    "\\": r"\textbackslash{}", "{": r"\{", "}": r"\}", "~": r"\textasciitilde{}",
    "^": r"\textasciicircum{}", "%": r"\%", "&": r"\&", "$": r"\$", "#": r"\#", "_": r"\_",
}
_ESCAPE_RE = re.compile("|".join(re.escape(c) for c in _ESCAPES))

# File I/O, execution and catcode/definition tricks. The whole file is scanned:
# the shipped template, cover.cls and cover_example.tex use none of these.
# Package file I/O: catchfile, filecontents, pdfpages, csvsimple, datatool, attachfile,
# embedfile, import (\import/\subimport/\includefrom; \inputfrom hits "input"), subfiles.
_BANNED_SUBSTRINGS = ("input", "openin", "openout", "write", "immediate", "catcode", "csname",
                      "scantokens", "makeatletter", "iffileexists", "catchfile", "filecontents",
                      "includepdf", "csv", "dtlload", "dtlread", "attachfile", "embedfile",
                      "import", "includefrom", "subfile")
_BANNED_EXACT = {"include", "read", "def", "edef", "gdef", "xdef", "let"}
# ponytail: blocklist, not allowlist; an unlisted package with file I/O still gets through,
# cover.cls is scanned at compile time by the same list. Switch to a package
# allowlist if new templates ever need arbitrary packages. `import` itself stays loadable
# (cv/main_example.tex has \usepackage{import}); its commands are banned above.
_BANNED_PACKAGES = {"catchfile", "filecontents", "csvsimple", "csvsimple-l3", "csvsimple-legacy",
                    "datatool", "datatool-base", "pdfpages", "attachfile", "attachfile2", "embedfile",
                    "subfiles"}
_PACKAGE_RE = re.compile(r"\\(?:usepackage|RequirePackage|RequirePackageWithOptions)\s*(?:\[[^\]]*\])?\s*\{([^}]*)\}")
_BANNED_ENV_RE = re.compile(r"\\begin\s*\{\s*(filecontents\*?)\s*\}")
_CONTROL_WORD_RE = re.compile(r"\\([A-Za-z@]+)")
# A bracketed run with a letter, opened at line start or after whitespace / { / (.
# Optional args (\usepackage[T1], \\[8pt], minipage}[t]) follow a letter, \ or } and are skipped.
# ponytail: plain-text "[Python]" in a bullet is also flagged; reword it.
_PLACEHOLDER_RE = re.compile(r"(?:^|(?<=[\s{(]))\[[^\[\]\n]*[A-Za-z][^\[\]\n]*\]", re.MULTILINE)
_MINIPAGE_GAP_RE = re.compile(r"\\end\{minipage\}((?:\s|%|\\hfill)*)\\begin\{minipage\}")
_LOG_FONT_RE = re.compile(
    r"^.*(?:cannot be found|Missing character: There is no|not loadable|"
    r"Font shape .* undefined|! Font ).*$",
    re.MULTILINE,
)


class GateError(Exception):
    """A document could not be compiled or checked."""


def escape_latex(text: object) -> str:
    return _ESCAPE_RE.sub(lambda m: _ESCAPES[m.group()], str(text))


def role_dates(entry: dict) -> str:
    parts = [str(entry.get(key) or "").strip() for key in ("start", "end")]
    return " -- ".join(escape_latex(p) for p in parts if p)


def photo_file(profile: dict) -> Path | None:
    raw = str(profile.get("photo_path") or "").strip()
    if not raw:
        return None
    path = Path(raw).expanduser()
    path = path if path.is_absolute() else REPO / path
    return path if path.is_file() else None


def find_banned_primitives(tex: str) -> list[str]:
    hits = []
    for match in _CONTROL_WORD_RE.finditer(tex):
        word = match.group(1).lower()
        if word in _BANNED_EXACT or any(s in word for s in _BANNED_SUBSTRINGS):
            hits.append("\\" + match.group(1))
    for match in _PACKAGE_RE.finditer(tex):
        hits.extend(f"package {name}" for name in (n.strip() for n in match.group(1).split(","))
                    if name in _BANNED_PACKAGES)
    hits.extend(f"environment {env}" for env in _BANNED_ENV_RE.findall(tex))
    if "^^" in tex:
        hits.append("^^ (character-code escape)")
    return sorted(set(hits))


def _unescaped_percents(tex: str) -> list[int]:
    """Line numbers with a % that is neither a comment line nor a trailing }% / ]%."""
    bad = []
    for number, line in enumerate(tex.splitlines(), 1):
        for match in re.finditer("%", line):
            i = match.start()
            slashes = len(line[:i]) - len(line[:i].rstrip("\\"))
            if slashes % 2:
                continue  # \%
            before, after = line[:i], line[i + 1:]
            if not before.strip() or (before[-1:] in "{}[]" and not after.strip()):
                continue
            bad.append(number)
            break
    return bad


def strip_comments(tex: str) -> str:
    return re.sub(r"(?<!\\)((?:\\\\)*)%.*", r"\1", tex)


def _plain(tex: str) -> str:
    text = re.sub(r"\\([%&$#_{}])", r"\1", tex)
    return " ".join(text.split())


def _claim_hits(claims: list, text: str) -> list[str]:
    hits = []
    for claim in claims or []:
        claim = str(claim).strip()
        if not claim:
            continue
        if claim.startswith(r"\b"):  # legacy regex entries
            pattern = claim
        else:
            pattern = r"(?<!\w)" + r"\s+".join(re.escape(w) for w in claim.split()) + r"(?!\w)"
        if re.search(pattern, text, re.IGNORECASE):
            hits.append(claim)
    return hits


def _brace_args(tex: str, pos: int, count: int) -> list[str] | None:
    args = []
    for _ in range(count):
        while pos < len(tex) and tex[pos] in " \t\n":
            pos += 1
        if pos >= len(tex) or tex[pos] != "{":
            return None
        depth, start, pos = 0, pos + 1, pos
        while pos < len(tex):
            ch = tex[pos]
            if ch == "\\":
                pos += 2
                continue
            depth += ch == "{"
            depth -= ch == "}"
            pos += 1
            if depth == 0:
                break
        if depth:
            return None
        args.append(tex[start:pos - 1])
    return args


def _frozen_history(tex: str, profile: dict) -> list[str]:
    expected = [
        (escape_latex(e.get("title", "")), escape_latex(e.get("company", "")), role_dates(e))
        for e in profile.get("experience") or []
    ]
    found = []
    for match in re.finditer(r"\\role(?![A-Za-z])", tex):
        if match.start() and tex[match.start() - 1:match.start() + 1] == "\\\\":
            continue
        args = _brace_args(tex, match.end(), 4)
        if args is None:
            if tex[match.end():match.end() + 2] != "}[":  # the \newcommand{\role}[4] definition
                return ["a \\role entry is malformed; it needs {title}{company}{dates}{location}"]
            continue
        found.append(tuple(args[:3]))
    problems = []
    for item in found:
        if item not in expected:
            problems.append(
                "experience entry not in config/profile.json (employer/title/dates are frozen): "
                f"title={item[0]!r} company={item[1]!r} dates={item[2]!r}"
            )
    for item in expected:
        if item not in found:
            problems.append(f"profile experience missing from CV: title={item[0]!r} company={item[1]!r} dates={item[2]!r}")
    if not problems and found != expected:
        problems.append("experience entries are out of profile order")
    return problems


def check_source(tex: str, profile: dict, kind: str) -> list[str]:
    """Pure source checks; returns violation strings (empty = pass)."""
    errs = []
    raw, tex = tex, strip_comments(tex)
    banned = find_banned_primitives(raw)
    if banned:
        errs.append("banned TeX primitive(s): " + ", ".join(banned))
    for placeholder in sorted(set(_PLACEHOLDER_RE.findall(tex))):
        errs.append(f"unreplaced placeholder {placeholder}")
    for line in _unescaped_percents(raw):
        errs.append(f"unescaped % on line {line} (write \\% in text)")
    for claim in _claim_hits(profile.get("forbidden_claims"), _plain(tex)):
        errs.append(f"forbidden claim: {claim}")
    if any(re.search(r"\n[ \t]*\n", gap) for gap in _MINIPAGE_GAP_RE.findall(tex)):
        errs.append("blank line between header minipages (the photo drops below the name)")
    if kind == "cv":
        errs.extend(_frozen_history(tex, profile))
        if photo_file(profile) and not (
            "\\begin{minipage}[t]{0.78\\textwidth}" in tex
            and "\\begin{minipage}[t]{0.18\\textwidth}" in tex
            and "\\includegraphics" in tex
        ):
            errs.append("photo_path is set but the 0.78/0.18 photo minipage header is missing (photo dropped)")
    return errs


def _norm_words(text: str) -> str:
    """casefold, drop TeX escapes and punctuation, collapse whitespace; padded for word matching."""
    text = re.sub(r"\\([%&$#_{}])", r"\1", str(text or "")).casefold()
    return " " + " ".join(re.sub(r"[\W_]+", " ", text).split()) + " "


def check_row_names(text: str, kind: str, company: str, role: str) -> list[str]:
    """A cover letter must name the row's company and role (a wrong-company letter must not get a
    receipt). CVs are deliberately exempt: a tailored CV legitimately need not mention the target
    company or role title, so requiring it would force filler text into every CV."""
    if kind != "cover":
        return []
    hay = _norm_words(text)
    errs = []
    for field, value in (("company", company), ("role", role)):
        needle = _norm_words(value)
        if needle.strip() and needle not in hay:
            errs.append(f"cover letter does not name the row's {field} {value!r} (wrong company/role letter?)")
    return errs


def check_log(log: str) -> list[str]:
    return [f"missing font in TeX log: {line.strip()}" for line in dict.fromkeys(_LOG_FONT_RE.findall(log or ""))]


def compile_doc(tex_path: Path, kind: str) -> tuple[Path, str]:
    """Compile in the .tex folder; returns (pdf, log text). Raises GateError."""
    tex_path = Path(tex_path).resolve()
    env = dict(os.environ)
    if kind == "cover":
        cls = tex_path.parent / "cover.cls"
        if not cls.is_file():
            raise GateError("a cover letter must sit next to cover.cls (cover_letters/) so its fonts resolve")
        banned = find_banned_primitives(cls.read_text(encoding="utf-8", errors="replace"))
        if banned:
            raise GateError("cover.cls uses banned TeX primitive(s): " + ", ".join(banned))
        engine = "xelatex"
        cmd = ["xelatex", "-no-shell-escape", "-interaction=nonstopmode", "-halt-on-error", tex_path.name]
        env.update(openin_any="p", openout_any="p")
    else:
        engine = "tectonic"
        cmd = ["tectonic", "--untrusted", "--keep-logs", "--chatter", "minimal", tex_path.name]
    if not shutil.which(engine):
        raise GateError(f"{engine} is not installed")
    pdf, log_path = tex_path.with_suffix(".pdf"), tex_path.with_suffix(".log")
    pdf.unlink(missing_ok=True)  # never gate a stale PDF
    try:
        res = subprocess.run(cmd, cwd=tex_path.parent, env=env, capture_output=True, text=True,
                             errors="replace", timeout=300)
    except subprocess.TimeoutExpired:
        raise GateError(f"{engine} timed out") from None
    log = log_path.read_text(encoding="utf-8", errors="replace") if log_path.is_file() else ""
    log = log or (res.stdout or "") + (res.stderr or "")
    if res.returncode != 0 or not pdf.is_file():
        detail = check_log(log) or (log or "").strip().splitlines()[-5:]
        raise GateError(f"{engine} failed: " + " | ".join(detail))
    return pdf, log


def write_receipt(root: Path, ok: bool, artifact: Path | None, url: str, company: str, role: str,
                  violations: list[str], gate: str = "doc_gate", artifact_sha256: str = "",
                  kind: str | None = None) -> str | None:
    """Write a gate-receipt/v1 file; returns its id (sha256 of the bytes), or None when the
    artifact sits outside root. artifact=None (validate_form_payload) records only artifact_sha256.
    kind ('cv' | 'cover') is recorded only when given; other gates' receipts stay unchanged."""
    body = {
        "schema": "gate-receipt/v1",
        "gate": gate,
        "ok": ok,
        "url": url,
        "company": company,
        "role": role,
        "created_at": datetime.now(timezone.utc).isoformat(timespec="seconds"),
        "artifact_sha256": artifact_sha256,
    }
    if artifact is not None:
        try:
            body["artifact_path"] = artifact.resolve().relative_to(root.resolve()).as_posix()
        except ValueError:
            return None
        body["artifact_sha256"] = hashlib.sha256(artifact.read_bytes()).hexdigest()
    if kind:
        body["kind"] = kind
    if violations:
        body["violations"] = violations
    data = json.dumps(body, sort_keys=True, ensure_ascii=False, indent=2).encode("utf-8")
    rid = hashlib.sha256(data).hexdigest()
    out = root / GATE_DIR_REL / f"{rid}.json"
    out.parent.mkdir(parents=True, exist_ok=True)
    out.write_bytes(data)
    return rid


def default_root() -> Path:
    override = os.environ.get("TRACKER_ROOT")
    return Path(override).resolve() if override else REPO


def run_gate(tex_path, kind: str, profile: dict, url: str = "", company: str = "", role: str = "",
             root: Path | None = None, compiler=None) -> dict:
    if kind not in KINDS:
        raise ValueError(f"kind must be one of {KINDS}")
    root = Path(root) if root else default_root()
    compiler = compiler or compile_doc
    tex_path = Path(tex_path)
    violations = check_source(tex_path.read_text(encoding="utf-8"), profile, kind)
    pdf = None
    if not violations:
        try:
            pdf, log = compiler(tex_path, kind)
            violations += check_log(log)
            required = [profile.get("candidate", {}).get("name", "")]
            if kind == "cv":
                allowed = profile.get("cv_expected_pages") or DEFAULT_CV_PAGES
                required += [e.get("company", "") for e in profile.get("experience") or []]
            else:
                allowed = COVER_PAGES
            text = verify_pdf.verify_pdf(pdf, allowed, required_text=[r for r in required if r])
            violations += [f"forbidden claim in PDF text: {c}" for c in _claim_hits(profile.get("forbidden_claims"), text)]
            violations += check_row_names(text, kind, company, role)
        except (GateError, verify_pdf.VerificationError) as exc:
            violations.append(str(exc))
    violations = list(dict.fromkeys(violations))
    ok = not violations
    artifact = pdf if pdf is not None and Path(pdf).is_file() else tex_path
    rid = write_receipt(root, ok, Path(artifact), url, company, role, violations, kind=kind)
    if rid is None and ok:
        ok = False
        violations.append(f"{artifact} is outside {root}; no receipt minted")
    return {"ok": ok, "violations": violations, "receipt_id": rid, "pdf": str(pdf) if pdf else None}


def load_profile(path: Path) -> dict:
    try:
        return json.loads(Path(path).read_text(encoding="utf-8"))
    except FileNotFoundError:
        raise SystemExit(f"error: profile not found: {path} (run /setup to create config/profile.json)") from None


def main(argv=None) -> int:
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    parser.add_argument("kind", choices=KINDS)
    parser.add_argument("tex", type=Path)
    parser.add_argument("--url", default="")
    parser.add_argument("--company", default="")
    parser.add_argument("--role", default="")
    parser.add_argument("--root", type=Path, default=None, help="repo root for receipts (default: TRACKER_ROOT or repo)")
    parser.add_argument("--profile", type=Path, default=None, help="default: <root>/config/profile.json")
    args = parser.parse_args(argv)
    if not args.url and not (args.company and args.role):
        parser.error("give --url (or --company and --role) so the receipt binds to the tracker row")
    root = args.root or default_root()
    profile = load_profile(args.profile or root / "config/profile.json")
    result = run_gate(args.tex, args.kind, profile, args.url, args.company, args.role, root=root,
                      compiler=compile_doc)
    print(json.dumps(result, indent=2, ensure_ascii=False))
    return 0 if result["ok"] else 1


if __name__ == "__main__":
    sys.exit(main())
