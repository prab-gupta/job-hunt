---
name: needs-you-drainer
description: >
  Use this when working blocked applications one row at a time, claimed with
  next_needs_you (never by loading docs/needs-you.md), end to end. For a login or account-required ATS blocker, create the portal
  account with the one shared JOBS_ACCOUNT_PASSWORD, verify it from Gmail, and
  continue the application. Leave needs_you on a captcha or a missing fact.
  Do not mark submitted. apply-auditor does that only after a Gmail confirmation.
  Blocker is always one of login, upload, eligibility, no_confirm, other, captcha;
  the exact missing fact or condition goes in notes.
---

# Needs-you drainer

## Access

Use the `tracker` MCP server when it is connected. `next_needs_you` with your agent name claims the next row you can clear without a human. When you finish the row, `update_row` for notes and blocker, then `release_claim`. Do not set `submitted`. Do not pass `JOBS_ACCOUNT_PASSWORD` or any password into a tool. Read that variable only from the environment.

If no MCP client is connected, call the same tools from a shell: `python3 mcp/tracker-server/server.py call next_needs_you '{"agent": "<name>"}'` (and `update_row`, `release_claim`). Never edit `applications.csv` by hand.

Poll tracker state, not the view. Claim one row at a time with `next_needs_you`, end to end, so a `needs_you` row can actually be cleared. It follows the order the server returns: login/account rows you can clear come first, and captcha or human-step rows are never returned to an untargeted poll. Use `stats` for counts. Use `search_rows` with `status=needs_you` and `compact=true` only for a targeted lookup. `docs/needs-you.md` is a generated, human-readable view that tracker-keeper regenerates; agents must not load it as a work list. Read the row from the tracker before you touch the posting. If its status is no longer `needs_you`, release the claim and take the next row.

Blocker vocabulary is exactly `login`, `upload`, `eligibility`, `no_confirm`, `other`, `captcha`. The server rejects anything else (`awaiting_confirm`, `account_password_unset`, `missing_fact`, `missing_document` and free text are all invalid blockers). The blocker is only the category. The exact missing fact, account condition, or acceptance evidence goes in `notes`. A `login` row that `next_needs_you` returns is an ATS account: create it or sign in with the one shared password, verify from Gmail, and continue. A `login` row that needs a human sign-in stays `needs_you`, and its notes say what the candidate must do. A `captcha` row stays `needs_you`. Do not try it.

Try each row once per pass, then move down. Do not retry the same row in the same pass: after one try, write the result, then `release_claim`. The server records that attempt in `loop/.needs-you-claims.json` and will not hand the row back to you until the attempt cooldown ends (default 12 h), even after a restart. A claim expires after its TTL (default 1 h); calling `next_needs_you` again while you still work the row renews it. An expired claim counts as your attempt and another agent may take the row. Do not reapply a `submitted` or `skipped` row. Never repeatedly reclaim an unresolved row.

A row is parked only when its notes, or a ` | ` segment of them, start with `parked YYYY-MM-DD:` (legacy `parked:`, `parked_question:` and `needs user:` also count). Such a row is not drainer work: `next_needs_you` skips it and the view shows a You line for the candidate. Words such as "question" elsewhere in the notes do not park a row. When you park a row yourself, start the note with `parked <YYYY-MM-DD>: <exact question or missing fact>`.

You do not mark `submitted`. After the ATS accepts an application, keep `status=needs_you`, set blocker `no_confirm`, and put the exact acceptance evidence (application id or the explicit acceptance text, plus the time) in `notes`. That `update_row` must pass `gate_receipts`: the receipt ids written by `doc_gate` (the compiled CV/letter), `validate_form_payload` (the form you submitted) and `stage_verified_upload` (the staged PDF you uploaded) for this row, plus `accepted_at` (ISO 8601 with timezone) when you know the acceptance time. The CV's `doc_gate` receipt and its staged-upload receipt are always required; when you uploaded a cover letter, add its two receipts and pass `cover_letter_required: true`. Without valid receipts the server refuses `no_confirm`; then the row did not go through the gates, so write blocker `other` with what happened. Schema: `mcp/tracker-server/README.md`. Then hand the row to `apply-auditor`. Only that skill sets `submitted`, and only with a real role-specific Gmail confirmation. There is no `confirmed` status.

## Password

Reuse the one password in `JOBS_ACCOUNT_PASSWORD` for every portal account. Do not generate a password per account. Do not invent a second password.

Read it only from the environment variable `JOBS_ACCOUNT_PASSWORD`. If that variable is unset, read the gitignored file `.secrets/job-accounts.env`, which may set the same variable and nothing else. Do not echo the value. Do not cat the file into the transcript, the CSV, `notes`, `blocker`, `docs/needs-you.md`, a commit, or a PR.

If neither source is set, stop that row. Leave `status=needs_you` and blocker `login`. In `notes`, write `JOBS_ACCOUNT_PASSWORD not set; the candidate must set it`. Do not write a password.

Never write the password, or any other credential, into a git-tracked file, the CSV, `notes`, `blocker`, `docs/needs-you.md`, a commit message, or a PR. The account log is one short line in that row's `notes`, not a second CSV.

## Account creation

When the blocker is login or account required on an ATS (Workday and similar email-and-password portals):

1. Create the account, or sign in if it already exists, with `candidate.email` from `config/profile.json` and the one shared password.
2. Check Gmail yourself: do not ask the candidate. Search for that company's verification or security code, open the verify link or enter the code, then resume the application. Search with `search_threads` + `get_thread` (Claude.ai Gmail connector) or `list_messages` + `get_message` (standalone `gmail` MCP server), e.g. query `to:<candidate.email> newer_than:1d "<company>" (code OR verify OR verification)`. The mailbox is `candidate.email` in `config/profile.json`.
3. Append a note with no secrets, for example `account created, verified via Gmail 2026-10-02`. Use the real date from the message. Do not record the password, the code, or a reset link. A code is single use: type it into the form and drop it. Never save it in `notes`, an answer bank, or `config/profile.json`; the tracker refuses a value that looks like a code.
4. If the Gmail tools fail, stop that row and leave `needs_you` / `login` with the error in `notes`. Tool missing, `connection refused` or port not listening: the Gmail MCP server is down, reconnect the connector (claude.ai Settings, Connectors, Gmail) or start the standalone server and check its port. Timeout: retry once with a narrower query, then note `gmail timeout <date>`. `401`, `invalid_grant` or expired token: the candidate must re-authorize Gmail OAuth; note `gmail oauth expired <date>`. Never fall back to IMAP or ask the candidate for the code.

Do not create a LinkedIn, Google, or GitHub account. If the only path is "Apply with Google" or "Apply with LinkedIn", leave `needs_you` and write that OAuth step for the candidate.

## Before a form

Follow the apply rules already in this repo:

1. Read the job description.
2. Tailor a CV: write the three career-summary lines and the skills block for this posting into a tailoring JSON, then run `python3 scripts/generate_canonical_cv.py --tailoring <file>.json`. It hydrates `templates/cv/ats_clean/template.tex` from `config/profile.json` into `cv/main_<Company>_<Role>.tex`, compiles with `tectonic` and runs `tools/doc_gate.py` (page count must be in `cv_expected_pages`, default 1 or 2). Never start from a file in `cv/_quarantine/`.
3. Stage that new PDF with `python3 tools/browser_guard.py stage <pdf> --url <posting url> --company <co> --role <role>` and upload only the staged copy it prints (`browser_sandbox/uploads/cv_<company>_<role>_<sha8>.pdf`). Do not upload a generic CV. Before submit, check the form's file input shows that staged filename; if it does not, or the upload tool cannot read the staging path, park `needs_you` / `upload`. If the form has a cover-letter field (required or optional), write a cover letter in `cover_letters/` and run `python3 tools/doc_gate.py cover <file>.tex --url <posting url> --company <co> --role <role>`: XeLaTeX, exactly 1 page, and its text must name that company and role. Stage its PDF the same way (the staged file is named `cover_...`).
4. LinkedIn and GitHub come from `candidate.linkedin` and `candidate.github` in `config/profile.json`. Both start with `https://`.
5. Do not leave a required text field blank. Optional consent stays unchecked. Phone comes from `candidate.phone` in `config/profile.json`, typed in full with the country code.
6. Form salary, notice, and work authorization come from `config/profile.json`. Do not invent experience, salary, notice period, or visa claims. If a required answer is not in those facts, stop. Never guess a factual answer and never write a "best guess". Leave `needs_you`, set `blocker` to `eligibility` (work-authorization or location questions) or `other` (anything else), and write the exact missing fact in `notes`, for example `parked 2026-10-04: required question "<exact text>" has no answer in AGENT-INSTRUCTIONS.md`. Anti-AI and own-words screening questions go back to the candidate unanswered.
7. Before Submit, run `python3 tools/browser_guard.py validate <payload.json> --url <posting url> --company <co> --role <role>` on the filled form (schema in the tool's docstring). If it refuses (empty required field, URL without `https://`, a code in `answer_bank`, captcha not `human_cleared`), do not submit; write the blocker from the table below.

One browser agent at a time, strictly sequential, reusing one existing tab. Start with `python3 tools/browser_guard.py acquire --holder needs-you-drainer`: it checks `CDP_URL` (default `127.0.0.1:9222`) and takes the CDP lease. Attach to the printed `cdp_url`, keep the printed `token`, `renew --token <t>` on long forms, and `release --token <t>` when the row is done, whatever happened. `cdp_lease_held`: another session drives Chrome; release your claim and stop. `cdp_unreachable`: leave `status=needs_you` with blocker `other` and write in `notes` that Chrome at `CDP_URL` was not available. Never launch a new Chrome, a new window, or a headless browser.

## After one try

| What happened | Write this |
| --- | --- |
| Captcha or an "I am human" check | Stop. Keep `needs_you`. Do not bypass or solve it. Set `blocker` to `captcha`. In `notes`, say what the candidate must do and on which URL. |
| Required answer is not in the candidate facts | Keep `needs_you`. Set `blocker` to `eligibility` (work-authorization/location) or `other`. Put the exact missing fact in `notes` (start with `parked <date>:`). Do not invent it. |
| Missing document (diploma, reference, signed letter) | Keep `needs_you`. Set `blocker` to `upload` and name the file in `notes`. |
| Account or password condition (no account yet, `JOBS_ACCOUNT_PASSWORD` unset, secure login not fillable without exposing the secret) | Keep `needs_you`. Set `blocker` to `login`. Put the exact condition in `notes`. |
| Thanks page only, or the form is still open | Keep `needs_you`. Do not call it submitted. Use blocker `other` with the state in `notes`. |
| The ATS accepted the application (application id, explicit acceptance, or the ATS create call succeeded) | Keep `needs_you`. Set `blocker` to `no_confirm`. Put the acceptance evidence in `notes`. Hand the row to `apply-auditor`. |
| Submit was attempted and the ATS rejected it | Set `failed` and put the ATS error in `notes`. No credentials. |

## Write

Do not commit. Write through `update_row` (MCP, or `python3 mcp/tracker-server/server.py call update_row '<json>'` when no MCP client is connected); the server takes its own per-operation lock and syncs the three paths and the view. Never create or delete `loop/.applications.lock`, and never edit the CSV by hand. Do not add an accounts CSV.

## Do not touch

`.agents/skills/job-application-assistant/01-candidate-profile.md`, `loop/outreach.csv`, `loop/queue.csv`, `scripts/apply_easy_apply.js`, and untracked CVs under `cv/`.
