# Resume Tailoring Skill

Create tailored CVs that make you the obvious candidate for a specific job posting, from `config/profile.json` and `cv/main_example.tex`.

## Features

- Job posting analysis (sanitized with `tools/posting_guard.py`)
- Hard gates (`tools/hard_gates.py`) before any tailoring
- Intelligent tailoring: reorders, rewrites and emphasizes real experience
- PDF through `scripts/generate_canonical_cv.py` and `tools/doc_gate.py`

## Prerequisites

`config/profile.json` (run `/setup` if missing). Fetching a posting needs Chrome at `CDP_URL`.

## Usage

```
tailor-resume https://example.com/jobs/solutions-engineer
tailor-resume
```

## File Structure

```
tailor-resume/
├── SKILL.md
├── README.md
└── scripts/
    └── tailor-resume.md
```

Working files (gitignored): `documents/applications/<company>_<role>/` (`<company>_<role>` lowercased, each run of non `[a-z0-9]` characters replaced by `_`, trimmed) holding `posting.md` and the tailoring JSON.

## How It Works

1. Sanitize and gate the posting
2. Map your experience to the requirements
3. Write a tailoring JSON (3 summary bullets, skills)
4. `python3 scripts/generate_canonical_cv.py --tailoring <file>.json`, then `python3 tools/doc_gate.py cv <tex> --url ... --company ... --role ...`

## Tips

- The skill never fabricates experience: it reorders and reframes what is in `config/profile.json`.
- A richer `experience[]` in `config/profile.json` gives better tailored CVs.
