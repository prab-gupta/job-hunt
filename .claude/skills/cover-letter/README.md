# Cover Letter Skill

Write natural, persuasive cover letters tailored to specific job postings. Works alongside `tailor-resume`, `job-search` and `apply`.

## Features

- Authentic voice: sounds like a real professional, not AI
- Achievement-focused: 2-3 measurable results tied to the employer's needs
- Strict honesty: never fabricates or exaggerates; checked by `tools/doc_gate.py`
- Uses the tailored CV when available

## Prerequisites

`config/profile.json` (run `/setup` if missing). Fetching a posting needs Chrome at `CDP_URL`.

## Usage

```
cover-letter https://example.com/jobs/solutions-engineer
cover-letter last
cover-letter
```

## How It Works

1. Reads `config/profile.json` and `cv/main_example.tex`
2. Gets the posting (sanitized with `tools/posting_guard.py`, gated by `tools/hard_gates.py`)
3. Picks 2-3 achievements that address the employer's needs
4. Writes a 250-350 word letter, renders `cover_letters/cover_<company>_<role>.tex`
5. Gates it with `python3 tools/doc_gate.py cover ...` (exactly 1 page) and saves a copy under `documents/applications/<company>_<role>/`

## Tips

- Run `tailor-resume` first, then `cover-letter last`
- Every claim is verified against `config/profile.json` experience
