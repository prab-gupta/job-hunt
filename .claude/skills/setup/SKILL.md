---
name: setup
description: One-time onboarding. Creates the gitignored config/profile.json and .env, initializes the three applications.csv copies from the template, and checks xelatex
argument-hint: "'--section <name>' to update one section"
---

# Setup Skill

Same workflow as `/setup` (`.claude/commands/setup.md`). Onboarding writes only gitignored files.

You are onboarding a new candidate. **Write only gitignored files**: `config/profile.json`, root `.env`, `applications.csv` (+ its two copies), and `.secrets/`. Never write personal data into any tracked file (`AGENTS.md`, skills, `README.md`, templates, `cv/main_example.tex`). Schema reference: `config/profile.example.json`.

## Step 1: Bootstrap files

Run `./setup.sh` (idempotent). It creates, only when missing:

- `.env` from `config/.env.example`
- `config/profile.json` from `config/profile.example.json`
- `applications.csv`, `data/csvs/applications.csv`, `loop/applications.csv` from `templates/applications_template.csv` (header only)

It also checks `python3`, `tectonic`, `xelatex` and `pdfinfo`, and installs the portal CLI dependencies with bun (or npm); it exits non-zero when one of those installs fails (no bun/npm at all is only a warning). If `xelatex` is missing, tell the user cover letters will not compile until TeX Live/MacTeX is installed.

`$ARGUMENTS` may contain `--section <name>` (identity, experience, education, skills, preferences, env). Then skip to that section of Step 3.

## Step 2: Choose the source

Ask which path the user wants:

- **A. Named documents** - read only the files the user names one by one (cv, linkedin export, diplomas, references); no folder-wide reads or globs, and ignore unrelated files. Cross-check dates, titles and employer names across them; list every mismatch and let the user resolve each before writing.
- **B. Single CV import** - the user pastes or @-mentions one CV. Extract, then ask follow-ups for gaps.
- **C. Interview** - ask section by section, conversationally.

## Step 3: Fill `config/profile.json`

Edit with targeted edits (read the current file first; keep valid JSON). Collect and write:

| Section | Keys |
| --- | --- |
| Identity | `candidate.name`, `email`, `phone`, `location`, `linkedin`, `github` (both with `https://`), `work_authorization`, `languages` (honest levels only) |
| Compensation | `candidate.salary_expectation` |
| Experience | `experience[]`: `title`, `company`, `location`, `start`, `end`, `bullets[]`. Mirror `canonical_employers` from it. Frozen facts: never invent employers, titles or dates |
| Education | `education[]` |
| Skills | `technical_skills_groups`, `career_summary_defaults` (3 bullets) |
| Targets | `target_tracks`, `hard_gates.max_years`, `hard_gates.excluded_terms`, `geo_preferences` |
| Limits | `forbidden_claims` - anything the candidate must never be described as having done |
| CV | `photo_path` (optional local file), `cv_expected_pages` (default `[1, 2]`, i.e. 1 or 2 pages allowed; use `[2]` for exactly two) |
| Mailbox | `candidate_email` (same address as `CANDIDATE_EMAIL` in `.env`) |

Remove the placeholder example data (Jane Doe, Example Tech Co, Startup Inc) once real values are in.

## Step 4: Fill `.env`

Set `CANDIDATE_EMAIL`, confirm `CDP_URL` (default `http://127.0.0.1:9222`), and tell the user to set `JOBS_ACCOUNT_PASSWORD` themselves (or put it in `.secrets/job-accounts.env`). Never ask for the password in chat and never echo it.

## Step 5: Confirm

Report what was written (file names only, no values), then verify nothing tracked changed: run `git status --short` and confirm only gitignored files were touched. Suggest next: `python3 scripts/verify_readiness.py`, `/scrape`, `/apply <job URL>`.

## Rules

- Never fabricate. Leave a field empty and say so rather than guessing.
- Re-running is safe: show a diff-style summary of proposed changes and wait for confirmation before overwriting existing values.
