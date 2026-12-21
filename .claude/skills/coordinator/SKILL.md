---
name: coordinator
description: >
  Use this to route a job-search pass end to end. Sweeper adds rows,
  needs-you-drainer clears blockers (including ATS account creation with the
  one shared JOBS_ACCOUNT_PASSWORD), apply-auditor checks Gmail before any
  row is submitted, and tracker-keeper is the only writer that commits.
---

# Coordinator

`applications.csv` is the only application tracker. Route work to the other four skills. Do not scrape, apply, or audit in this skill. Do not keep a second list of accounts or applications.

## Access

Every tracker read and write goes through the `tracker` server: MCP when connected, otherwise the same tools from a shell with `python3 mcp/tracker-server/server.py call <tool> '<json>'`. Nobody edits `applications.csv` by hand. `next_needs_you` is the claim that stops two drainers taking the same row; a claim expires after its TTL (default 1 h) so a crashed drainer cannot deadlock a row, and released or expired rows are persisted as attempts so a restart does not loop on them. The server owns its per-operation lock `loop/.applications.lock` (it also clears a dead-PID or aged lock itself). The coordinator never creates or deletes that file. `tracker-keeper` is still the only skill that commits git. Passwords and verification codes are not tool arguments.

| Step | Skill | Does |
| --- | --- | --- |
| 1 | `sweeper` | Finds roles, rejects existing keys, hands new `needs_you` or `skipped` rows onward. Does not apply. |
| 2 | `needs-you-drainer` | Claims rows one at a time with `next_needs_you` (server order), uses `stats` for counts, does not load `docs/needs-you.md` (a generated view). Works each row end to end. Creates or signs into an ATS account when the blocker is login or account required, then continues the application. |
| 3 | `apply-auditor` | Runs after an ATS accept. Sets `submitted` only when Gmail has the confirmation. |
| 4 | `tracker-keeper` | Dedupes, maps status, writes the three CSV paths, regenerates `docs/needs-you.md`, commits. |

`tracker-keeper` is the only writer that commits. The other skills use the `tracker` MCP server first and do not keep a side list. They read `applications.csv` only when that server is down.

## One writer

The server is the only CSV writer; `sync_tracker.py` maintenance commands (`copy-paths`, `regenerate-view`, `streamline`) take the same lock. No agent edits the CSV directly. Never commit `loop/.applications.lock`, `loop/.needs-you-claims.json`, `loop/.gate-receipts/`, `loop/.tracker-receipts.json`, or anything under `.secrets/`.

Browser work is one agent at a time under the CDP lease (`python3 tools/browser_guard.py acquire --holder <agent>`), attached to the Chrome already running at `CDP_URL` (default `127.0.0.1:9222`). Never launch a new Chrome.

## State machine

| From | To | Who | Requires |
| --- | --- | --- | --- |
| (new) | `needs_you` / `skipped` | sweeper | deduped key (`add_row`) |
| `needs_you` | `needs_you` (claimed) | drainer | `next_needs_you`; TTL claim |
| `needs_you` | `needs_you` (parked) | drainer | notes start `parked YYYY-MM-DD:`; captcha/upload/login/eligibility blocker |
| `needs_you` | `needs_you` / `no_confirm` | drainer | ATS accepted + `gate_receipts` from `doc_gate`, `validate_form_payload`, `stage_verified_upload` |
| `needs_you` | `failed` | drainer | explicit ATS rejection |
| `needs_you` / `no_confirm` | `submitted` | apply-auditor only | structured `email_receipt` (message_id, thread_id, sender, subject, `received_at >= accepted_at`, company/role match) |

`submitted` and `skipped` rows are never reapplied. `add_row` never creates `submitted`.

## Pass order

1. No outer lock. The server locks each operation.
2. Sweeper proposes rows. Drop any key already in the CSV. Do not reopen `submitted` or `skipped`.
3. Tracker-keeper appends the survivors, copies the three paths, regenerates `docs/needs-you.md`.
4. Drainer claims with `next_needs_you`, one try per row, and releases the claim. Parked-question rows are not in that queue. On a login or account-required ATS blocker, it creates or reuses the portal account with the one password in `JOBS_ACCOUNT_PASSWORD`, verifies via Gmail, and continues. It does not generate a password per portal.
5. Drainer does not set `submitted`. After a real ATS accept it keeps `needs_you` with blocker `no_confirm`, the acceptance evidence in `notes`, and the gate receipt ids in `gate_receipts` (CV `doc_gate` + its staged upload + `validate_form_payload`; plus the cover pair and `cover_letter_required: true` when a cover letter was uploaded).
6. After each batch, the auditor runs its own retrieval route: `search_rows` with `status=needs_you` and `blocker=no_confirm`, then Gmail for a role-specific confirmation. A confirmation goes to `update_row` as a structured `email_receipt`; the server sets `submitted`, `date_applied`, and the `gmail:` note. No confirmation leaves `needs_you` / `no_confirm`. A thanks page is not enough. Do not resubmit a role just because its email is missing. There is no `confirmed` status.
7. Tracker-keeper commits. On a cloud checkout that commit stays on the working branch and opens a pull request against `main`. Never force-push. Never push `main` from a cloud agent.
8. Call `sync_paths` and `regenerate_needs_you` once as the batch proof.

## Standing limits

Read `AGENT-INSTRUCTIONS.md` sections 2-5 before a form. Do not invent experience, salary, notice period, or visa claims. If a required answer is not in those facts, the drainer leaves `needs_you` with blocker `eligibility` or `other` and writes the exact missing fact in `notes`. Blockers are only `login`, `upload`, `eligibility`, `no_confirm`, `other`, `captcha`. LinkedIn and GitHub URLs start with `https://`. Required text fields stay filled.

On a captcha or an "I am human" check, stop and hand it to the candidate. Do not bypass or solve it.

The password is only the name `JOBS_ACCOUNT_PASSWORD` (or the gitignored file `.secrets/job-accounts.env` that sets it). The same value is reused for every portal. Never write it into the CSV, `notes`, `blocker`, `docs/needs-you.md`, a commit, or a PR.

## Do not touch

`.agents/skills/job-application-assistant/01-candidate-profile.md`, `loop/outreach.csv`, `loop/queue.csv`, `scripts/apply_easy_apply.js`, and untracked CVs under `cv/`.
