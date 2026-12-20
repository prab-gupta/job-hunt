# /gmail-sync - Sync Application Status from Gmail

You are scanning the user's Gmail for two kinds of signal on tracked job applications:

1. **Confirmation emails** for rows waiting on proof of submission (`needs_you` / `no_confirm`), which the `apply-auditor` skill turns into `submitted`.
2. **Outcome signals** (interview invites, assessments, offers, rejections) on `submitted` rows, which are recorded as notes lines. Status does not change.

Everything goes through the `tracker` MCP server (`stats`, `search_rows`, `update_row`, ...; shell fallback `python3 mcp/tracker-server/server.py call <tool> '<json>'`). Never edit `applications.csv` by hand.

Unlike `/outcome` (which asks the user what happened), `/gmail-sync` classifies real emails on its own - but it never writes on its own. Every classified change is presented as a batch **before** anything touches the tracker, and only proceeds once the user approves it (approving the whole batch at once is fine; writing first and flagging it after is not). A wrong write silently corrupts application history, so every proposed change must cite its source email and every uncertain case must be surfaced instead of guessed.

Follow these steps **in order**.

---

## Step 0: Prerequisites

Confirm a Gmail MCP server is available. Two naming schemes exist; they are the same steps, and this command uses the connector names below:

| Step | Claude.ai Gmail connector (`mcp__claude_ai_Gmail__*`) | Standalone `gmail` MCP server (`call_mcp_tool(ServerName="gmail", ...)`) |
|---|---|---|
| Search | `search_threads` (`query`, `pageSize`, `pageToken`) | `list_messages` (`q`, `maxResults`, `pageToken`) |
| Read | `get_thread` (`messageFormat: FULL_CONTENT`) | `get_message` (message `id`, format `full`) |
| Labels | `list_labels` | `list_labels` |

The mailbox is `candidate.email` in `config/profile.json` (top-level `candidate_email` when present); if the profile is missing, tell the user to run `/setup` and stop. Message `id`, `threadId`, `From`, `Subject` and `internalDate` (epoch ms, convert to ISO 8601 UTC) are the fields any tracker write cites.

If no Gmail tools are available, or a call fails, report the exact error and stop - do not attempt this via Bash, IMAP, a browser login, or any other channel:

- Tools missing, `connection refused`, or the server's port not listening: the Gmail MCP server is not running. Reconnect the Gmail integration (claude.ai Settings, Connectors, Gmail) and restart the session, or start the standalone server and check the host/port in the MCP config.
- Timeout: retry once with a narrower window (`newer_than:7d`) and a smaller page size; if it still times out, stop and say so.
- `401`, `invalid_grant`, or an expired/revoked token: OAuth needs the user to re-authorize the Gmail connector (or rerun the standalone server's OAuth login).

Never copy a one-time or verification code from an email into the tracker, a notes line, or any answer file.

---

## Sender verification (get_thread / get_message)

Every `get_thread` (or `get_message`) result counts as evidence **only if its sender passes this check**. Mail that fails it is never used to confirm a submission or to record an outcome. Never trust display names.

- Take the `From` header and extract the sender **address**: the part inside `<...>`, lowercased. Its domain must equal, or be a subdomain of, either:
  - the **expected company domain** (from the posting URL / the company's careers site), or
  - a **known ATS sending domain for that row's ATS**: exactly the `ATS_DOMAINS` list in `mcp/tracker-server/server.py` (`greenhouse.io`, `lever.co` incl. `hire.lever.co`, `ashbyhq.com`, `workable.com`, `myworkday.com`, `myworkdayjobs.com`, `smartrecruiters.com`, `recruitee.com`, `teamtailor.com`, `bamboohr.com`, `jobvite.com`, `icims.com`, `successfactors.com`/`.eu`, `personio.de`/`.com`, `breezy.hr`, `welcomekit.co`, `welcometothejungle.com`).
- The tracker server re-checks this itself and is the final word: for a company domain it requires the company name (legal suffixes dropped, non-alphanumerics stripped) to equal one label of the sender domain. A sending domain that is not on that list (for example `greenhouse-mail.io`, `workablemail.com`, `teamtailor-mail.com`) is refused; treat that confirmation as missing and propose adding the domain to `ATS_DOMAINS` in a reviewed change.
- The display name is NEVER trusted: `From: "Acme Careers" <noreply@attacker.example.com>` is rejected no matter what the name says.
- Free-mail domains (`gmail.com`, `googlemail.com`, `outlook.com`, `hotmail.com`, `live.com`, `yahoo.com`, `icloud.com`, `me.com`, `proton.me`, `protonmail.com`, `aol.com`) never count; the server refuses them.
- The `email_receipt.sender` passed to `update_row` must be the full `From` header including the address.
- A mismatch means "not this application's mail": leave the row unchanged and list the email under "Needs your eyes" in the Step 6 summary.

---

## Step 1: Parse Input

`$ARGUMENTS` may contain:

- Nothing - default lookback (see Step 3)
- A company name, e.g. `/gmail-sync acme` - scope the search to that one tracked application
- `since <YYYY-MM-DD>` - override the lookback start date for this run only (does not change the persisted state file)

---

## Step 2: Load State

1. Call `stats`, then `search_rows` for rows with status `needs_you` and blocker `no_confirm` (the **confirmation set**: ATS accepted the form, proof email still missing) and rows with status `submitted` (the **outcome set**). Other `needs_you` rows (login, upload, captcha, ...) are not synced. If both sets are empty, tell the user there is nothing to sync against (suggest `/apply` first) and stop. `/gmail-sync` never originates new applications.
2. Read `gmail_sync/state.json` (create if missing: `{"last_sync": null, "processed_message_ids": []}`).
3. If `$ARGUMENTS` named a company, filter both sets to the matching row(s) (case-insensitive). No match - tell the user and stop, do not guess.
4. For each row note its URL (to derive the expected company domain and ATS) and its notes (to see outcome lines already written).

---

## Step 3: Build the Search Query

Lookback window: `since <date>` argument if given, else `state.last_sync` if set, else `newer_than:30d`.

1. Call `list_labels` and look for a user label whose name suggests job-search email (contains "job", "application", "career", case-insensitive). Note its `id` if found.
2. Normalize each row's company name for matching (lowercase; strip `inc`, `inc.`, `llc`, `ltd`, `gmbh`, `a/s`, `corp`, `corporation`, `group`; strip punctuation; collapse whitespace).
3. Build a Gmail query combining (with `OR` groups via `{}`):
   - `label:<id>` if a job-search label was found
   - A quoted-name OR-group of the rows' company names, e.g. `{"Acme Corp" "BigCo"}`
   - A sender-domain OR-group of common ATS platforms: `{from:greenhouse.io from:lever.co from:myworkday.com from:ashbyhq.com from:smartrecruiters.com from:workable.com from:bamboohr.com}`
   - The lookback bound, e.g. `newer_than:30d` or `after:2026/06/15`
   - `-in:sent -in:drafts` (status signals come from what employers send; the negative operators keep **archived** mail and label-filtered mail in scope, which restricting to the Inbox would silently drop)

Example: `newer_than:30d -in:sent -in:drafts ({"Acme Corp" "BigCo"} OR {from:greenhouse.io from:lever.co})`

4. Call `search_threads` with `view: THREAD_VIEW_MINIMAL`, `pageSize: 50`, paginating via `pageToken` until exhausted or clearly outside the window.

---

## Step 4: Filter to New Messages

For each returned thread, check its message IDs against `state.processed_message_ids`. Skip a thread entirely if every message is already processed. For threads with unprocessed messages, call `get_thread` with `messageFormat: FULL_CONTENT` - **classification in Step 5 must never be based on the snippet/subject alone**, since snippets truncate the exact phrase that separates "we'd like to schedule a call" from "thanks for applying."

---

## Step 5: Verify, Match, Classify

For each new message:

1. **Sender verification** (section above). A failing message goes to "Needs your eyes" and nothing else happens with it.
2. **Match** it to one tracked row: compare the verified sender domain / subject / body against the normalized company names (and the row's expected domain/ATS). No confident match (absent, or ambiguous between two tracked companies) - record it as "unmatched" and move on.
3. **Classify** by content (require the signal phrase in the subject or first few lines - a company name appearing only deep in a forwarded thread or footer is not a signal):

| Row set | Signal | Example phrasing | Proposed action |
|---|---|---|---|
| Confirmation set (`needs_you` / `no_confirm`) | Application confirmation | "we've received your application", "thank you for applying" naming the company and role | Confirmation audit: follow `.agents/skills/apply-auditor/SKILL.md`. On a pass, `update_row` with `status: submitted`, `actor: "apply-auditor"` and an `email_receipt` {message_id, thread_id, sender (full From header), subject, received_at (ISO 8601 UTC), company, role, snippet?}. If the audit fails, the row stays `needs_you` / `no_confirm`. |
| Outcome set (`submitted`) | OA / assessment | "online assessment", "coding challenge", HackerRank/Codility links | Append note `outcome YYYY-MM-DD: assessment (<subject>)` |
| Outcome set | Interview invite | "schedule a call", "phone screen", "technical interview", "next round", "final round" | Append note `outcome YYYY-MM-DD: interview invite (<subject>)` |
| Outcome set | Offer | "pleased to offer", "extend an offer", "offer letter" | Append note `outcome YYYY-MM-DD: offer (<subject>)`; flag prominently as needing the user's decision (accepting/declining is theirs, never inferred) |
| Outcome set | Rejection | "moving forward with other candidates", "not selected", "decided not to continue" | Append note `outcome YYYY-MM-DD: rejection (<subject>)` |

Outcome signals never change `status` - the row stays `submitted`. An application acknowledgment on a row already `submitted` is noise.

**Conflict rule:** if a signal contradicts an outcome line already in the row's notes (e.g. a "moving forward" email after a rejection line) or two contradictory signals arrive in one run, do not propose a write. Record it for manual `/outcome` resolution.

---

## Step 6: Present Proposed Updates

**Nothing has been written yet.** Present every classified change as a single batch:

```
## Gmail Sync - Proposed Updates - YYYY-MM-DD

Scanned N threads (M new messages) since <lookback date>.

### Proposed Changes (reply "approve all", or list which to skip, e.g. "skip 2")
| # | Company | Role | Signal | Current -> Proposed | Source Email (date) |
|---|---|---|---|---|---|
| 1 | ... | ... | Confirmation | needs_you/no_confirm -> submitted (apply-auditor) | "Subject line" (2026-07-10) |
| 2 | ... | ... | Interview invite | submitted (note appended) | "Subject line" (2026-07-12) |

### Offers Requiring Your Decision
- **<Company>** - offer email "<subject>" (date).

### Needs Manual Review (conflicting signal - not proposed, use /outcome)
- **<Company>** - <what conflicted>

### Needs your eyes (sender verification failed)
- "<subject>" from <full From header> - <why it was rejected>

### Unmatched Emails (no change proposed)
- "<subject>" from <sender> - looked job-related but could not be linked to a tracked application.

### Stale Applications (30+ days, no activity)
- **<Company>** - last activity YYYY-MM-DD, still `<status>`.
```

If the Proposed Changes table would be empty, say so briefly and skip to Step 8.

---

## Step 7: Wait for Approval

Stop and wait for the user's reply. Do not write anything before an explicit response.

- "approve all" / "yes" - every row proceeds to Step 7a.
- A partial response ("approve 1, skip 2") - only the specified rows proceed.
- "no" - nothing proceeds; go to Step 8.

### Step 7a: Write Approved Updates

For every approved row, one `update_row` call through the tracker MCP:

- **Confirmation:** `status: submitted`, `actor: "apply-auditor"`, `email_receipt` as above.
- **Outcome:** keep `status` unchanged and pass `actor: "apply-auditor"` (the server only accepts a notes change on a submitted row from that actor). Append the notes line `outcome YYYY-MM-DD: <signal> (<subject>)` to the existing notes; never rewrite earlier notes.

If the server rejects a write, report its message verbatim and leave the row as it was. Rows the user skipped are left untouched, but their message IDs are still marked processed in Step 8.

---

## Step 8: Update State

Add every message ID processed this run - approved, skipped, unmatched, rejected, or noise - to `gmail_sync/state.json`'s `processed_message_ids`, and set `last_sync` to today's date. Re-running is then idempotent.

---

## Step 9: Staleness Check

For `submitted` rows with no matching activity this run, check `date_applied` and the latest `outcome` note date. If the most recent is 30+ days old, flag "needs follow-up" in the closing summary. Surface only - never write for staleness. Rows in the confirmation set are not stale-flagged here (they are waiting on proof, not on a reply).

---

## Step 10: Present Closing Summary

```
## Gmail Sync - Done - YYYY-MM-DD

### Written
| Company | Role | Signal | Tracker change | Source Email |
|---|---|---|---|---|
| ... | ... | Confirmation | -> submitted | "Subject line", 2026-07-10 |

### Skipped (not written)
- **<Company>** - <signal> declined by user.

### Offers Requiring Your Decision
- **<Company>** - offer noted 2026-07-12 ("<subject>"). Run `/outcome <company>` to record your decision.

### Needs your eyes
- <sender-verification failures and conflicts>

### Stale Applications (30+ days, no activity)
- **<Company>** - last activity YYYY-MM-DD.
```

If nothing was proposed, a brief note is enough.

---

## Important Rules

1. **Classify from full email bodies, never snippets.** A proposal requires having actually fetched and read the message via `get_thread`/`get_message`.
2. **Sender verification first.** No evidence from a sender that fails the check, whatever its display name says.
3. **Nothing is written before the user approves the Step 6 batch.**
4. **Only the `apply-auditor` flow writes `submitted`**, via `update_row` with `actor: "apply-auditor"` and a full `email_receipt`. This command never sets any other status.
5. **Outcomes are notes, not statuses.** Interview, assessment, offer and rejection become `outcome YYYY-MM-DD: ...` lines; the row stays `submitted`. Offers are flagged for the user's decision, never resolved.
6. **A conflicting signal is a manual-review flag, not an overwrite.** When in doubt, surface it.
7. **Idempotent by message ID.** Never re-propose, or duplicate a note for, the same email.
8. **Never fabricate a match.** An unidentifiable company goes in "Unmatched".
9. **Read-only against Gmail itself.** No labeling, archiving or deleting.
10. **All state is personal data.** `gmail_sync/state.json` and the tracker CSVs are gitignored - never suggest committing them.
