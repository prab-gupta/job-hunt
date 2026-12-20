---
name: ats_clean
extension: tex
compile_cmd: python3 tools/doc_gate.py cv {source} --url <posting url>
page_limit: 2
engine: tectonic
---

# ATS Clean Template

A clean ATS-optimized LaTeX CV template.
- Never filled by hand: `python3 scripts/generate_canonical_cv.py --tailoring <file>.json` hydrates every placeholder from `config/profile.json` plus the AI-written tailoring JSON (3 summary bullets + skills), escaping `\ { } ~ ^ % & $ # _`.
- Compiled with `tectonic --untrusted` by `tools/doc_gate.py`, which also checks frozen employers/titles/dates, forbidden claims, placeholders, banned TeX primitives and missing fonts.
- Allowed page counts come from `cv_expected_pages` in `config/profile.json` (default `[1, 2]`; `page_limit` above is the maximum).
- Optional photo: when `photo_path` exists, the header is a `0.78\textwidth` + `0.18\textwidth` minipage pair with no blank line between them.
- Uses `fontspec` (Latin Modern OpenType) so non-ASCII names and the euro sign render; T1/lmodern drops them under XeTeX.
