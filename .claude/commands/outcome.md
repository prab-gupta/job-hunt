# /outcome - Record the Result of an Application

You are recording what happened to a job application after it was sent: interview invitations, stages completed, offers, rejections, withdrawals. The data lands in two places:

- The tracker row (via the `tracker` MCP server: `search_rows`, `update_row`; shell fallback `python3 mcp/tracker-server/server.py call <tool> '<json>'`). Never edit `applications.csv` by hand.
- Optionally, a local archive `documents/applications/<company>_<role>/` (gitignored personal data) holding `posting.md` and `outcome.md`.

Outcomes are **not tracker statuses**. The tracker statuses are only `needs_you`, `submitted`, `skipped`, `failed`. A post-submission result is recorded as a notes line on the row:

`outcome YYYY-MM-DD: <signal> (<email subject or the user's words>)`

The command also owns the stretch *before* there is an outcome to record: the **follow-up branch** (Step 2b) surfaces submitted applications that have gone quiet, writes a brief follow-up note in the user's voice, and logs it.

Follow these steps **in order**.

---

## Step 0: Parse Input

`$ARGUMENTS` may contain:

- Nothing - list submitted applications and ask which one to update
- A company name (optionally with a role), e.g. `/outcome acme` or `/outcome acme ml engineer`
- `followup` - follow-up branch (Step 2b) over every quiet submitted application, default threshold **10 days**
- `followup <N>`, e.g. `/outcome followup 14` - N-day threshold
- `followup <company>` - write a follow-up for that application now, regardless of threshold

---

## Step 1: Load State and Identify the Application

1. Call `search_rows` (by company, and role if given). One match - proceed. Several - list them and ask. None - the application is not tracked: tell the user to run `/apply` for a new posting; this command never creates rows.
2. **Without an argument:** `search_rows` for `submitted` rows and show a numbered table (company, role, `date_applied`, latest `outcome` note, days quiet, follow-ups sent, `deadline` if the notes carry one). **Days quiet** counts from `date_applied` or the latest dated `outcome`/`followed up` note, whichever is more recent; **follow-ups sent** counts the `followed up YYYY-MM-DD` notes. If any row is 10+ days quiet with fewer than two follow-ups, add one line: "Some of these have gone quiet - want a follow-up draft? (Step 2b)". If nothing is submitted, say so and stop.
3. **Row state decides what is possible:**
   - `submitted` - record outcomes as notes (Step 4).
   - `needs_you` / `failed` (not yet submitted) - an outcome cannot be recorded. If the user **says "I submitted it"**, that does not make it submitted: only the `apply-auditor` skill sets `submitted`, after a verified confirmation email. Point them to `/gmail-sync` (or the apply-auditor skill) to audit the confirmation. If the user is **withdrawing or the posting closed** before submission, move the row to `skipped` with a reason (Step 4).
   - `skipped` - nothing to record; say so.
4. Archive folder (optional): `documents/applications/<company>_<role>/`, where `<company>_<role>` is the company and role lowercased, every run of characters outside `[a-z0-9]` replaced by `_`, leading/trailing `_` trimmed. Note whether it and an `outcome.md` already exist.

---

## Step 2: Collect What Happened

Ask the user what happened, then classify the signal:

- **interview** - invitation, or a stage scheduled/completed (phone screen, technical, case, final round)
- **assessment** - online assessment or take-home
- **offer** - received, not yet decided
- **rejection** - explicit rejection at any stage
- **withdrawn** - the user withdrew
- **offer declined** / **hired** - the user's decision after an offer
- **no response** - only if the user says so; note how long it has been since the last contact and let them decide, no imposed cutoff

Also collect, without interrogating (one or two open questions): dates for the stages reached, feedback received (verbatim where remembered), and what they would do differently or what the company valued. Concrete beats polished.

---

## Step 2b: Follow-Up Branch (chase a quiet application)

Enter from the `followup` argument or the offer under the Step 1 table. A brief, polite follow-up one to two weeks after applying, at most twice.

**Candidates.** A `submitted` row qualifies when the threshold has passed since `date_applied` (or since the last `followed up` note) and it has fewer than **two** follow-ups logged. Parse dates defensively - skip rows whose dates do not parse and say so. Present qualifying rows (company, role, days quiet, follow-ups sent) and write only for the ones the user picks.

**Threshold.** The 10-day default is deliberately earlier than `/gmail-sync`'s 30-day staleness flag: that is a read-only alarm for a forgotten row; this is the proactive nudge while a reply is still plausible.

**Writing.** For each selected application:

1. Source of **every claim** the note may make: the archive (`posting.md`) if present, the tracker row, and the CV/cover letter that were submitted (`cv/main_<company>_<role>.tex`, `cover_letters/cover_<company>_<role>.tex`). A follow-up that introduces skills or experience those do not contain is a fabrication vector.
2. Apply `.agents/skills/job-application-assistant/03-writing-style.md` (no cliches, no em-dashes, warm but direct) and match the application's language.
3. Roughly **60 to 120 words**: address the contact person if known (otherwise the team); one sentence restating interest in the specific role; one concrete value-reminder from the submitted materials; one polite question about the timeline. No pressure, no "just checking in" filler.
4. Shape it for the channel: email (with subject line), LinkedIn message (shorter, no subject), or portal message (plain text).
5. Present the draft and iterate until the user is happy.

**Logging.** Once the user confirms they will send it (or have), log it in the same turn: `update_row` appending `followed up YYYY-MM-DD` to the notes (status stays `submitted`; pass `actor: "apply-auditor"`, the only actor the server accepts for notes changes on a submitted row, and do not change `status`). Optionally save the note as `followup_YYYY-MM-DD.md` in the archive folder. If the user decides not to send, log nothing.

**Termination.** After two silent follow-ups, do not offer a third; return to Step 2 and let the user decide whether to record `no response`. If the user mentions an actual response, drop out of the branch and record it normally.

---

## Step 3: Optional Local Archive

The archive is optional and local only (`documents/applications/**` is gitignored). If the user wants it, create or update `documents/applications/<company>_<role>/`:

1. **`posting.md`** - if it exists, leave it. Otherwise try WebFetch on the row's `url` and save the posting text (retry a 403 with browser headers per `.agents/skills/job-application-assistant/09-web-research.md`; run `python3 tools/posting_guard.py sanitize` on the fetched HTML and save only `visible_text`). If the URL is dead, ask the user to paste the posting or write a stub saying it is unavailable. **Never reconstruct a posting from memory.**
2. **`outcome.md`** - write or update it in this format:

```markdown
# Outcome: <Company> — <Role>

**Status:** in_progress | hired | offer_declined | rejected | no_response | interview_only

**Date resolved:** YYYY-MM-DD   <- only when resolved; omit while in_progress

## Interview stages reached
- [x] Phone screen (YYYY-MM-DD)
- [ ] Technical interview
- [ ] Case interview
- [ ] Final round
- [ ] Offer received

## Notes
<feedback received, what to do differently, signals about what they valued -
appended per update with a date, never overwritten>
```

Tick stage checkboxes as they are reached (date in parentheses), append dated entries to Notes, and only change `Status` from `in_progress` on resolution. This `Status:` enum describes the archive file only; it is never written to the tracker. Re-running is idempotent: new information is appended, history is never rewritten.

**Thank-you note trigger:** when this step ticks a newly completed interview stage, offer a short thank-you note for the interviewer, written under Step 2b's rules (same voice, no new claims).

---

## Step 4: Update the Tracker

Through the tracker MCP only:

- **Row is `submitted`:** `update_row` with `actor: "apply-auditor"`, **no `status` change**, appending a notes line `outcome YYYY-MM-DD: <signal> (<user's words>)`. Examples: `outcome 2026-07-12: interview invite (phone screen Tue)`, `outcome 2026-07-30: rejection (user reported, no feedback)`. Append to existing notes; never rewrite earlier ones.
- **Row is `needs_you` / `failed` and the user is withdrawing, or the posting closed:** `update_row` to `status: skipped` with a factual reason in notes (e.g. `withdrawn before submit: accepted another offer`, `posting closed`).
- **User says "I submitted it" on an un-submitted row:** make no tracker change; explain that only the confirmation audit can set `submitted` and point to `/gmail-sync`.

Never touch other rows. If the server rejects a write, show its message verbatim and leave the row as it was.

---

## Step 5: Calibration Handoff

If the archive holds 3 or more resolved applications (or 2+ share a pattern - same role type rejected twice, same sector going silent), suggest:
> "You now have <N> resolved applications on record. Run `/setup` to revisit your evaluation framework against what actually got interviews."

Do **not** edit `04-job-evaluation.md` or other skill files yourself.

---

## Step 6: Confirm

Summarize what was recorded:

> **Outcome recorded for <Role> at <Company>.**
>
> - Tracker: notes line `outcome YYYY-MM-DD: ...` (status stays `submitted`) / row moved to `skipped`
> - Archive (if used): `documents/applications/<company>_<role>/outcome.md` - status, what changed
>
> [Calibration suggestion from Step 5, if triggered]

If the update recorded an upcoming interview stage, also suggest:

> "Interview coming up? `/interview <company>` builds a prep pack for that stage from this application's posting, the documents you submitted, and any feedback recorded from earlier rounds."

If the outcome is `hired`, congratulate the user warmly - this is the moment the whole framework exists for.

---

## Important Rules

1. **Write data, don't interpret it.** The notes line and archive are the outputs; calibration belongs to `/setup`.
2. **Outcomes are notes, never statuses.** The tracker statuses are `needs_you`, `submitted`, `skipped`, `failed`. Never set `submitted` from the user's word alone.
3. **Never fabricate.** A dead posting URL gets a user-pasted copy or an "unavailable" stub. Feedback is recorded as the user reports it.
4. **Idempotent updates.** Re-running on the same application appends; it never duplicates folders, notes or history.
5. **Follow-ups: draft only, never send.** The follow-up branch produces text for the user to send. It never emails, messages or submits anything.
6. **Follow-ups: no new claims.** Every substantive statement comes from the submitted materials.
7. **Maximum two follow-ups per application.**
