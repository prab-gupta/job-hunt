---
framework_version: 2.0.0
---

# CV Templates and Tailoring Guide

**CRITICAL DIRECTIVE**: You tailor the CV for one specific posting; a script renders it and a deterministic gate checks it. You never write the LaTeX preamble or header by hand, and you never use `moderncv` or any other template. The only layout is `templates/cv/ats_clean/template.tex`.

## 1. What you write: the tailoring JSON

Read the job description, then write `cv/tailoring_<company>_<role>.json`:

```json
{
  "company": "Acme",
  "role": "AI Engineer",
  "url": "https://jobs.example.com/123",
  "summary": [
    "Bullet 1, 1-2 lines, written for THIS posting",
    "Bullet 2",
    "Bullet 3"
  ],
  "skills": {
    "AI & Automation": "skills from technical_skills_groups, reordered toward the posting",
    "Software Development": "..."
  }
}
```

- `summary`: exactly 3 bullets, tailored to the job description. No stock text: the script has no default content and fails without this file.
- `skills`: only skills present in `config/profile.json` (`technical_skills_groups`). Never add a skill, tool or language level the profile does not list.
- Write plain text. Do not escape LaTeX yourself; the script escapes `\ { } ~ ^ % & $ # _` everywhere (so `cut latency by 40% & saved €2M` renders intact).
- `url` is the tracker row's URL; the gate receipt is bound to it.

## 2. Render, compile and gate

```bash
python3 scripts/generate_canonical_cv.py --tailoring cv/tailoring_<company>_<role>.json
```

This writes `cv/main_<Company>_<Role>.tex`, compiles it with `tectonic --untrusted`, and runs `tools/doc_gate.py cv`. Exit 0 means it passed and a `gate-receipt/v1` file was written to `loop/.gate-receipts/` (pass its id to the tracker, see `mcp/tracker-server/README.md`). Exit 1 prints the exact violations; fix the tailoring JSON (or the profile, with the user) and run it again. Never edit the PDF or upload a CV that did not pass.

Everything except `summary` and `skills` comes from `config/profile.json`: name, contact links, `work_authorization`, `languages`, every `experience` entry (title, company, dates, location, bullets) and `education`. Experience is frozen: `doc_gate` rejects any employer, job title or date that differs from the profile, a missing role, or roles out of order.

## 3. What the gate rejects

- Any `forbidden_claims` entry from the profile, in the source or the PDF text.
- A modified, added or missing employer / title / date.
- An unreplaced `[PLACEHOLDER]`.
- An unescaped `%` (it silently truncates the rest of the line in LaTeX).
- TeX file-I/O and definition primitives anywhere in the file: `\input`, `\include`, `\openin`, `\openout`, `\read`, `\write`, `\immediate`, `\catcode`, `\def`, `\let` (plus `\csname`, `\edef`/`\gdef`/`\xdef`, `\makeatletter`, `^^` escapes).
- Missing-font or missing-character warnings in the TeX log.
- A page count not listed in `cv_expected_pages` (profile setting, default `[1, 2]`; set `[2]` to require exactly two). A CV is never padded with invented history to reach a page count.
- A text layer that lost the candidate name or an employer (UTF-8 extraction, so non-ASCII names are checked as written).

## 4. Photo

If `photo_path` in `config/profile.json` points at an existing image, the header becomes two `minipage`s: `0.78\textwidth` (name + contacts) and `0.18\textwidth` (photo), with no blank line between them (a blank line drops the photo under the name). No `photo_path`, no photo, full-width header. The gate fails a CV that drops a configured photo.

## 5. Content rules

- Include ALL roles listed under `experience`; do not prune roles to save space.
- Preserve the most recent role's bullets as written in the profile. To change a bullet, change it in `config/profile.json` with the user, not in the CV.
- Education comes from `education` in the profile.
