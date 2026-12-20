#!/usr/bin/env python3
"""Hydrate templates/cv/ats_clean/template.tex from config/profile.json plus
AI-written tailoring, then run tools/doc_gate.py on the result (R4, R5).

    python3 scripts/generate_canonical_cv.py --tailoring tailoring.json

There is no default content: the AI writes tailoring.json for one posting
(summary + skills, tailored to that job description). Identity, work
authorization, languages, experience, education and photo always come from
config/profile.json and are escaped; employers/titles/dates are frozen and
re-checked by doc_gate. tailoring.json:

    {"company": "Acme", "role": "AI Engineer", "url": "https://...",
     "summary": ["three", "tailored", "bullets"],
     "skills": {"Group name": "Skill, Skill, Skill", ...}}
"""
from __future__ import annotations

import argparse
import json
import re
import sys
from pathlib import Path

REPO = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(REPO / "tools"))
import doc_gate  # noqa: E402
from doc_gate import escape_latex as esc  # noqa: E402

TEMPLATE = REPO / "templates/cv/ats_clean/template.tex"
_UNSAFE_PATH = re.compile(r'[\\{}%#~^&$"]')


def _url(value: str) -> str:
    if re.search(r"[\\{}\s]", value):
        raise ValueError(f"URL contains characters LaTeX cannot carry: {value!r}")
    return value.replace("%", r"\%").replace("#", r"\#")


def _validate(tailoring: dict) -> None:
    if not isinstance(tailoring, dict):
        raise ValueError("tailoring must be a JSON object")
    for key in ("company", "role"):
        if not isinstance(tailoring.get(key), str) or not tailoring[key].strip():
            raise ValueError(f"tailoring.{key} is required")
    summary = tailoring.get("summary")
    if not isinstance(summary, list) or len(summary) != 3 or not all(isinstance(b, str) and b.strip() for b in summary):
        raise ValueError("tailoring.summary must be exactly 3 non-empty bullets written for this posting")
    skills = tailoring.get("skills")
    if not isinstance(skills, dict) or not skills or not all(
        isinstance(k, str) and k.strip() and isinstance(v, str) and v.strip() for k, v in skills.items()
    ):
        raise ValueError("tailoring.skills must be a non-empty {group: skills} object")


def _contact(c: dict) -> str:
    parts = []
    if c.get("phone"):
        parts.append(r"\faPhone\ " + esc(c["phone"]))
    if c.get("email"):
        parts.append(r"\faEnvelope\ \href{mailto:" + _url(c["email"]) + "}{" + esc(c["email"]) + "}")
    if c.get("linkedin"):
        parts.append(r"\faLinkedin\ \href{" + _url(c["linkedin"]) + "}{LinkedIn}")
    if c.get("github"):
        parts.append(r"\faGithub\ \href{" + _url(c["github"]) + "}{GitHub}")
    if c.get("location"):
        parts.append(r"\faMapMarker*\ " + esc(c["location"]))
    return r" \quad ".join(parts)


def _languages(value) -> str:
    if isinstance(value, str):
        return esc(value)
    items = []
    for lang in value or []:
        if isinstance(lang, dict):
            level = lang.get("level")
            items.append(esc(lang.get("language", "")) + (f" ({esc(level)})" if level else ""))
        else:
            items.append(esc(lang))
    return ", ".join(items)


def _experience(entries: list) -> str:
    blocks = []
    for e in entries or []:
        block = "\\role{%s}{%s}{%s}{%s}" % (esc(e.get("title", "")), esc(e.get("company", "")),
                                            doc_gate.role_dates(e), esc(e.get("location", "")))
        bullets = [b for b in e.get("bullets") or [] if str(b).strip()]
        if bullets:
            block += "\n\\begin{itemize}\n" + "\n".join("\\item " + esc(b) for b in bullets) + "\n\\end{itemize}"
        blocks.append(block)
    return "\n\n".join(blocks)


def _education(entries: list) -> str:
    blocks = []
    for e in entries or []:
        line = "\\textbf{%s}\\hfill %s\\\\\n%s" % (esc(e.get("degree", "")), doc_gate.role_dates(e),
                                                 esc(e.get("institution", "")))
        if e.get("topics"):
            line += " -- \\textit{%s}" % esc(e["topics"])
        blocks.append(line + "\\par\\vspace{4pt}")
    return "\n".join(blocks)


def _photo(profile: dict) -> tuple[str, str]:
    photo = doc_gate.photo_file(profile)
    if photo is None:
        return "0.98", ""
    if _UNSAFE_PATH.search(str(photo)):
        raise ValueError(f"photo_path has characters LaTeX cannot load ({_UNSAFE_PATH.pattern}): {photo}")
    # No blank line between the minipages, or the photo drops below the name.
    return "0.78", (
        "%\n\\hfill\n\\begin{minipage}[t]{0.18\\textwidth}\n"
        "\\vspace{0pt}\\raggedleft\\includegraphics[width=2.3cm,height=2.3cm,keepaspectratio]{"
        + str(photo) + "}\n\\end{minipage}"
    )


def render_cv(profile: dict, tailoring: dict) -> str:
    _validate(tailoring)
    candidate = profile.get("candidate") or {}
    if not str(candidate.get("name") or "").strip():
        raise ValueError("config/profile.json candidate.name is required")
    width, photo_block = _photo(profile)
    values = {
        "HEADER_WIDTH": width,
        "CANDIDATE_NAME": esc(candidate["name"]),
        "CONTACT_LINE": _contact(candidate),
        "PHOTO_BLOCK": photo_block,
        "CAREER_SUMMARY_BULLETS": "\n".join("\\item " + esc(b.strip()) for b in tailoring["summary"]),
        "TECHNICAL_SKILLS_ITEMS": "\n".join(
            "\\item \\textbf{%s} -- %s" % (esc(k.strip()), esc(v.strip())) for k, v in tailoring["skills"].items()
        ),
        "WORK_AUTHORIZATION": esc(candidate.get("work_authorization", "")),
        "LANGUAGES": _languages(candidate.get("languages")),
        "EXPERIENCE_ITEMS": _experience(profile.get("experience")),
        "EDUCATION_ITEMS": _education(profile.get("education")),
    }
    template = TEMPLATE.read_text(encoding="utf-8")
    # One pass, so a value that happens to contain "[NAME]" is never re-substituted.
    return re.sub(r"\[([A-Z_]+)\]", lambda m: values.get(m.group(1), m.group(0)), template)


def out_name(tailoring: dict) -> str:
    """main_<Company>_<Role>: ASCII letters/digits only (no '.', '/', NUL), 60 chars per part."""
    parts = [re.sub(r"[^A-Za-z0-9]", "", tailoring[k])[:60] for k in ("company", "role")]
    if not all(parts):
        raise ValueError("tailoring.company and tailoring.role need at least one ASCII letter or digit "
                         "(they name cv/main_<Company>_<Role>.tex)")
    return "main_{}_{}".format(*parts)


def main(argv=None) -> int:
    parser = argparse.ArgumentParser(description="Render and gate a tailored CV (no default content).")
    parser.add_argument("--tailoring", type=Path, required=True,
                        help="AI-written JSON for this posting: company, role, url, summary[3], skills{}")
    parser.add_argument("--profile", type=Path, default=REPO / "config/profile.json")
    parser.add_argument("--out-dir", type=Path, default=REPO / "cv")
    parser.add_argument("--root", type=Path, default=None, help="receipt root (default: TRACKER_ROOT or repo)")
    args = parser.parse_args(argv)
    if not args.profile.is_file():
        parser.error(f"profile not found: {args.profile} (run /setup; the example profile is never used)")
    try:
        profile = json.loads(args.profile.read_text(encoding="utf-8"))
        tailoring = json.loads(args.tailoring.read_text(encoding="utf-8"))
        tex = render_cv(profile, tailoring)
        name = out_name(tailoring)
    except (OSError, ValueError) as exc:
        parser.error(str(exc))
    args.out_dir.mkdir(parents=True, exist_ok=True)
    out = args.out_dir / f"{name}.tex"
    out.write_text(tex, encoding="utf-8")
    result = doc_gate.run_gate(out, "cv", profile, str(tailoring.get("url") or ""), tailoring["company"],
                               tailoring["role"], root=args.root)
    print(json.dumps({"tex": str(out), **result}, indent=2, ensure_ascii=False))
    return 0 if result["ok"] else 1


if __name__ == "__main__":
    sys.exit(main())
