# Agent Instructions - Job Search Automation

You are operating an autonomous AI job search and application system. This document tells you everything you need to operate. Read it fully before taking any action.

## Tracker router

`applications.csv` is the only application tracker. `data/csvs/applications.csv` and `loop/applications.csv` are byte copies of that file, not separate lists. Do not start another tracker, CSV, or spreadsheet. `docs/needs-you.md` is a view of `status=needs_you`, regenerated from the CSV.

When the `tracker` MCP server in `mcp/tracker-server` is connected, agents use its tools (`stats`, `search_rows`, `next_needs_you`, `add_row`, `update_row`, `release_claim`, `regenerate_needs_you`, `sync_paths`) and do not edit the CSV themselves. If that server is not connected, read `applications.csv` directly but write only through the same tools from a shell: `python3 mcp/tracker-server/server.py call <tool> '<json>'`. Tool args (required in bold): `stats` (none), `search_rows` (filters: status, blocker, company, text, limit), `next_needs_you` (**agent**), `release_claim` (**agent**), `add_row` (**status**), `update_row` (match_url or match_company + match_role, plus fields), `regenerate_needs_you` (none), `sync_paths` (none); full schemas in `mcp/tracker-server/README.md`. The tracker server writes the three CSV paths (and regenerates `docs/needs-you.md`) on every `add_row` / `update_row`; only `tracker-keeper` runs dedupe/streamline (`sync_tracker.py`), bulk-regenerates `docs/needs-you.md`, and commits. The server does not commit. Passwords are never a tool argument.

| Skill | Use when |
| --- | --- |
| `tracker-keeper` | Dedupe, map status, copy the three CSV paths, regenerate the needs-you view, commit |
| `sweeper` | Find new matching roles and add them. Does not apply |
| `needs-you-drainer` | Claim one row at a time with `next_needs_you` (never load `docs/needs-you.md`, a generated view), end to end. On a login or account-required ATS, create the account with the one shared `JOBS_ACCOUNT_PASSWORD`, verify via Gmail, and continue. A captcha stays `needs_you`. |
| `apply-auditor` | After an ATS accept, check Gmail. This skill is the only one that sets `submitted`, and only when a role-specific application confirmation is in Gmail. It also runs the separate `no_confirm` retrieval route (see "Status contract"). |
| `coordinator` | Route those four. One writer at a time. |

Status is only `needs_you`, `submitted`, `skipped`, or `failed`. Never reapply a `submitted` or `skipped` row. Never add a second row for the same dedupe key: normalized URL (lowercase, drop the fragment and a trailing slash, drop tracking/language query params such as `utm_*`, `ref`, `source`, `lang`, `language`, but KEEP job-identifying params such as `gh_jid`, `jid`, `id`, `job`, `requisition`, `jk`). Also compare company + role + location before applying, because the same role can sit on two hosts, or company + role when there is no URL (case-insensitive, whitespace collapsed).

Portal accounts reuse the one password in `JOBS_ACCOUNT_PASSWORD` (or gitignored `.secrets/job-accounts.env`, which only sets that variable). Do not generate a password per portal. Never write that password, or any other credential, into a tracked file, the CSV, `notes`, `blocker`, `docs/needs-you.md`, a commit, or a PR. An account is logged as one line in the row's `notes`. There is no accounts CSV.

## 1. Start here

Read these files in order:
1. `config/profile.json` (gitignored; created by `setup.sh` or `/setup`) - active candidate identity and facts
2. `README.md` - architecture, quickstart, and operational workflow
3. Root `.env` (gitignored; template at `config/.env.example`) or environment variables - `CDP_URL`, `JOBS_ACCOUNT_PASSWORD`, `CANDIDATE_EMAIL`

## 2. Candidate Profile (Single Source of Truth)

All personal facts are resolved from the active candidate configuration:
- Primary file: `config/profile.json` (gitignored). Run `./setup.sh` or `/setup` to create it.
- A reference template is at `config/profile.example.json`.
- Essential profile fields:
  - **Identity:** Full Name, Application Email, Phone, Location.
  - **Online Profiles:** LinkedIn URL, GitHub URL, Portfolio.
  - **Work Authorization:** Stated work rights, visa status, country restrictions.
  - **Education & Experience:** Degrees, institutions, employment history, dates.
  - **Languages:** Declared languages and honest proficiencies.

Never fabricate personal biographical details, credentials, or past employers.

## 3. Standing rules (NEVER break these)

### Salary
- Resolve salary figures from `config/profile.json` (`salary_expectation` block).
- Single-number fields: use the low end of the candidate's declared range.
- Never negotiate UP or DOWN on the candidate's behalf. State figures plainly.

### CV and cover letters
- Attach a tailored CV to every application.
- CV pipeline: LaTeX template compiled with `tectonic`. Start from the declared baseline (e.g. `templates/cv/ats_clean/template.tex` or active template).
- Edit ONLY the dynamic blocks: HEADLINE, SUMMARY, and matching TECHNICAL SKILLS. All underlying historical facts remain frozen.
- Check forbidden patterns declared in the profile (`forbidden_claims`).
- Never leave a cover-letter field blank, even when optional.
- Compilers: CV templates compile with `tectonic --untrusted`, cover letters with locked-down `xelatex` (using `cover_letters/cover.cls`), both inside `python3 tools/doc_gate.py cv|cover <tex> --url <posting url> --company <co> --role <role>` (`scripts/generate_canonical_cv.py` runs the CV gate for you).
- Verification before uploading is `doc_gate`'s job: the CV page count must be listed in `cv_expected_pages` (default `[1, 2]`), a cover letter is exactly 1 page and must name the row's company and role. Upload only the copy staged by `python3 tools/browser_guard.py stage`.

### Forms and applications
- Experience fields: populate based on verified candidate history in `profile.json`.
- Anti-AI screening questions = ALWAYS hand back to the candidate via `needs_you`. Never answer on their behalf.
- Never solve CAPTCHAs, enter payment or ID details, or invent biographical details.
- `needs-you-drainer` may create or sign into an ATS account when the blocker is login or account required. Reuse the shared `JOBS_ACCOUNT_PASSWORD`.
- Answer every question from candidate materials. Never fabricate.
- Privacy defaults: decline non-essential cookies, leave optional consents unchecked.
- Phone: type the full number from `candidate.phone` with the country code to avoid country auto-detect issues.

### Browser policy
- Browser work is strictly sequential: one browser agent at a time, reusing one existing tab.
- Attach only to the Chrome already running at `127.0.0.1:9222` (Chrome DevTools MCP). Never launch a new Chrome process, window, or headless session.
- Parallel work is allowed only for research and drafting (JD reading, LaTeX drafts), never for browser steps.
- Take the CDP lease first: `python3 tools/browser_guard.py acquire --holder <agent>`. `cdp_unreachable` (Chrome not reachable) => stop and park the row (`needs_you`, blocker `other`, exact condition in notes). `cdp_lease_held` => another session is driving Chrome; wait or move on.

### Status contract (single source)
- Allowed statuses: `needs_you`, `submitted`, `skipped`, `failed`. There is no `confirmed` status.
- ATS acceptance (application id, explicit acceptance text, or a successful create call) => keep `needs_you` with blocker `no_confirm`, and write the acceptance evidence in `notes`.
- Only `apply-auditor` writes `submitted`, and only with a real, role-specific Gmail confirmation passed to `update_row` as a structured `email_receipt` (message_id, thread_id, sender, subject, received_at, company, role); the server writes the `gmail:` note and `date_applied`. A typed `gmail:` note is refused. Entering `no_confirm` needs gate receipts from `doc_gate`, `validate_form_payload` and `stage_verified_upload` (`mcp/tracker-server/README.md`). A thanks page, a redirect, or an agent saying "submitted" is not a confirmation. Account-verification mail is not an application confirmation.
- `needs_you` blockers are only `login`, `upload`, `eligibility`, `no_confirm`, `other`, `captcha`. The exact missing fact, account condition, or acceptance evidence goes in `notes`. Never write `awaiting_confirm`, `account_password_unset`, `missing_fact`, `missing_document` or free text as a blocker.
- Parked human questions (required answer not in this file, anti-AI/own-words questions, missing documents, identity/payment steps, unavailable secure login or browser): keep `needs_you`, start the note with `parked <date>: <exact question or fact>`. These rows are not drainer work and `next_needs_you` skips them.
- Failure: if the ATS explicitly rejects the attempt use `failed` with the real error. Skip closed or out-of-scope roles with a factual reason.
- Auditor pass (separate route): `next_needs_you` never returns `no_confirm` rows. After each application batch, `search_rows` with `status=needs_you` and `blocker=no_confirm`, read the acceptance evidence, search Gmail for the role/requisition confirmation within the time window since acceptance, and run `apply-auditor`. If no confirmation exists the row stays `needs_you` / `no_confirm`. Never resubmit a role just because its email is missing.
- Locking: the tracker server owns its per-operation lock (`loop/.applications.lock`); do not create or delete it. Never edit `applications.csv` by hand: without an MCP client use `python3 mcp/tracker-server/server.py call <tool> '<json>'`.
- One-time and verification codes are typed into the form and dropped. Never store them in notes, answers, or `config/profile.json`; the tracker refuses them.

### Source authority
- `config/profile.json` is the authority for candidate facts and salary; this file is the authority for policy. Older local material under `answers/` or `data/` is historical; where it disagrees, these two win.

### Git and attribution
- No Claude/Anthropic/AI attribution in any git output. No Co-Authored-By trailers. No "Generated with Claude Code" anywhere.

### Deduplication
- Check every new lead against `applications.csv` only. The dedupe key is a normalized URL (lowercase, drop the fragment and a trailing slash, drop tracking/language query params such as `utm_*`, `ref`, `source`, `lang`, `language`, but KEEP job-identifying params such as `gh_jid`, `jid`, `id`, `job`, `requisition`, `jk`). Also compare company + role + location before applying, because the same role can sit on two hosts. If the row has no URL, use company + role, case-insensitive, with whitespace collapsed.
- Never add a second row for an existing key. Never reapply a `submitted` or `skipped` row.

## 4. Target roles, gates and geography

All of these come from `config/profile.json`; none are hardcoded in this file.

- **Target roles:** `target_tracks` (ordered by priority).
- **Hard gates (auto-reject):** `hard_gates.max_years` (reject postings requiring more years than the candidate honestly has), `hard_gates.excluded_terms` (stack, language, or role terms to skip), and any language not listed in `candidate.languages`. Also reject staffing agencies or aggregator reposts with no named end client, and unpaid or talent-pool listings.
- **Geography:** `geo_preferences` (tiers of preferred locations, remote/on-site/relocation openness).
- **What NOT to claim:** every entry in `forbidden_claims`, plus any skill or language not in the profile.

## 5. Files in this repo

| File | Purpose |
|------|---------|
| `applications.csv` | The only application tracker. `data/csvs/applications.csv` and `loop/applications.csv` must match it byte for byte. Created from `templates/applications_template.csv` by `setup.sh`. |
| `docs/needs-you.md` | View of `status=needs_you`. Regenerated from the CSV. Not a second database. |
| `config/profile.json` | Gitignored candidate facts. Template: `config/profile.example.json`. |
| `.env` | Gitignored secrets and ports. Template: `config/.env.example`. |
| `cv/`, `cover_letters/` | Generated per-role CV and cover letter sources (gitignored outputs). |
| `README.md` | Architecture, quickstart, and operational workflow. |

## 6. Workflow for a new session

1. Read `config/profile.json` and `applications.csv` row count and last entry.
2. Ask what's needed: sweep (find new roles), apply (submit to known roles), or both.
3. For sweeps: dedupe against `applications.csv` before presenting. Do not add a second row for an existing key.
4. Log every action through the tracker server (MCP, or `python3 mcp/tracker-server/server.py call <tool> '<json>'`).

## 7. Personal data stays local

Name, phone, address, personal email, referral codes, video links, and employer-specific notes belong only in gitignored files (`config/profile.json`, `.env`, `.secrets/`, `data/`). Never write them into a tracked file.

### Auto-Invoke Skills
When the user makes a request, ALWAYS evaluate if it matches one of the workflows in `.agents/skills/` (the canonical skill root; including `tracker-keeper`, `sweeper`, `needs-you-drainer`, `apply-auditor`, `coordinator`, `apply`, `cover-letter`, `job-search`, `network-scan`, `setup`, `tailor-resume`, and `job-application-assistant`). If relevant, silently use your file reading tool to read the corresponding `SKILL.md` and follow its instructions immediately. Do not ask for permission to use the skill. The application list those skills share is `applications.csv` only.
