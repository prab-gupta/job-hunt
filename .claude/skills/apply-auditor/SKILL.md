---
name: apply-auditor
description: >
  Use this only after an ATS accept. Check Gmail for that company's application
  confirmation. You are the only skill that sets submitted, and only when that
  mail is present. If it is not, set needs_you with blocker no_confirm. Never
  mark submitted from a thanks page.
---

# Apply auditor

## Access

Use the `tracker` MCP server when it is connected. You are the only caller that may set `submitted`. Call `update_row` with `actor` `apply-auditor`, `status` `submitted`, and a structured `email_receipt` built from the Gmail message (see Gmail below). The server checks the receipt, then writes the `gmail: <subject> @ <time> [message_id=... thread_id=...]` note, `date_applied`, and clears `blocker` itself. A `gmail:` line typed into `notes` is not a receipt and is refused. If the mail is missing, leave the row at `needs_you` / `no_confirm` and add a note. Do not pass a password or a verification code into a tool.

If no MCP client is connected, call the same tool from a shell: `python3 mcp/tracker-server/server.py call update_row '<json>'`. Never edit `applications.csv` by hand.

## Retrieval route for `no_confirm` rows

`next_needs_you` never returns `no_confirm` rows, so the drainer will not hand them to you. After each application batch, fetch them yourself: `search_rows` with `status=needs_you` and `blocker=no_confirm`. Read the ATS-acceptance evidence in each row's `notes`. Then run the Gmail check below for each row. Do not resubmit a role merely because its email is missing. Match account-verification mail and application-confirmation mail separately, using the role or requisition and a time window that starts at the acceptance time.

Run only for rows that `needs-you-drainer` left at `needs_you` / `no_confirm` after an ATS accept. An already `submitted` row is never re-audited: the server refuses `email_receipt` on any transition other than `needs_you` / `no_confirm` to `submitted`.

Rows finished by hand (the candidate submitted outside the guarded flow) cannot reach `submitted`: the server requires a `no_confirm` acceptance backed by `gate_receipts` (`doc_gate`, `validate_form_payload`, `stage_verified_upload`) and then an `email_receipt`. The real path is to move the row to `needs_you` / `no_confirm` with those receipts, which only exist if the application went through the gate tools. Without receipts, record the manual completion in `notes` only and keep the row `needs_you` with blocker `other`; never fake receipts or type a `gmail:` note. A thanks page, a redirect, or an agent saying "submitted" is not a confirmation.

Read the tracker first and find the row by dedupe key (normalized URL, or company + role when there is no URL).

If the row is `skipped`, stop. Do not reapply it. Do not promote a `needs_you` row that is still a captcha, a login, or a missing fact. Those stay with the drainer.

You are the only skill that sets `submitted`. Set it only when the Gmail confirmation is present.

## Gmail

The mailbox is `candidate.email` in `config/profile.json` (top-level `candidate_email` when present; `CANDIDATE_EMAIL` in the root `.env` is the fallback). This is the application confirmation, not the account-verification mail the drainer already used. Query the company name plus application words. Example shape:

`to:<candidate email> newer_than:14d "<company>" (application OR applied OR thank OR received OR candidature)`

### Gmail tools: same job, two naming schemes

Gmail MCP servers name their tools differently. Use whichever set is connected; they are the same two steps.

| Step | Claude.ai Gmail connector (`mcp__claude_ai_Gmail__*`) | Standalone `gmail` MCP server (`call_mcp_tool(ServerName="gmail", ...)`) |
| --- | --- | --- |
| Search | `search_threads` with `query`, `pageSize` | `list_messages` with `q`, `maxResults` |
| Read | `get_thread` with `messageFormat: FULL_CONTENT` | `get_message` with the message `id` (format `full`) |

Map the message you read onto `email_receipt`. Do not retype or guess any of these values:

| `email_receipt` | From the message |
| --- | --- |
| `message_id` | message `id` |
| `thread_id` | `threadId` |
| `sender` | `From` header, with the address |
| `subject` | `Subject` header |
| `received_at` | `internalDate` (epoch ms) as ISO 8601 UTC, e.g. `2026-10-02T12:00:00+00:00` |
| `company`, `role` | the tracker row's `company` and `role` |
| `snippet` | the body line that names the role or requisition (needed when the subject does not name the role) |

The server refuses the receipt when the mail predates the recorded ATS acceptance, the sender is free mail (`gmail.com`, `outlook.com`, ...), the sender domain is neither the company's own (the company name is one label of the domain) nor a listed ATS notifier (`greenhouse.io`, `lever.co`, `ashbyhq.com`, `myworkday.com`, ...; full list in `mcp/tracker-server/README.md`), the company is not in the sender or subject, the role is not in the subject or snippet, the same `message_id` already confirmed another row, or a value looks like a one-time code. Each refusal means: not this application's confirmation, leave `no_confirm`.

### When Gmail tools fail

Report the exact error to the candidate and leave the row at `needs_you` / `no_confirm`. Never fall back to IMAP, a browser login to Gmail, or asking the candidate for the mail contents, and never mark `submitted` without the receipt.

| Error | Remediation |
| --- | --- |
| Tool missing, `connection refused`, or the server's port not listening | The Gmail MCP server is not running. Claude Code: reconnect the Gmail connector (claude.ai Settings, Connectors, Gmail) and restart the session. Standalone server: start it and check the host/port in the MCP config. Add note `gmail unavailable: <error> <date>`. |
| Timeout | Retry once with a narrower query (company + `newer_than:7d`) and a page size of 10. If it still times out, add note `gmail timeout <date>`. |
| `401`, `invalid_grant`, token expired or revoked | OAuth needs the candidate: re-authorize the Gmail connector or rerun the server's OAuth login. Add note `gmail oauth expired <date>`. |

Read the matching message. A confirmation is role-specific mail: its subject or body is about this application, this role, or this requisition. An unrelated message that merely contains the company name is not a confirmation. An account-verification mail is not an application confirmation. If the match is ambiguous, treat it as missing.

## Result

| Mail | CSV |
| --- | --- |
| Application confirmation present | `update_row` with `status=submitted`, `actor=apply-auditor` and the `email_receipt`. The server writes the gmail note, `date_applied` and clears `blocker`. |
| Not present, or ambiguous | Set `status=needs_you` and `blocker=no_confirm`. In `notes`, say that Gmail had no application confirmation for this company. |

Do not invent a subject, a timestamp, or a salary. Do not mark `submitted` because a thanks page was visible. Do not write a password or a verification code into `notes`.

## Write

Do not commit. Write only through `update_row` (MCP or the `server.py call` CLI). The server syncs the three CSV paths, regenerates `docs/needs-you.md`, and owns `loop/.applications.lock`; never create or delete that file. `tracker-keeper` commits.

## Do not touch

`.agents/skills/job-application-assistant/01-candidate-profile.md`, `loop/outreach.csv`, `loop/queue.csv`, `scripts/apply_easy_apply.js`, and untracked CVs under `cv/`.
