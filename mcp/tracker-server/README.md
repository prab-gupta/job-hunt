# Tracker MCP server

Stdio MCP server for this repo's job tracker. `applications.csv` stays the stored data. `data/csvs/applications.csv` and `loop/applications.csv` are byte copies. `docs/needs-you.md` is a view. The server is the access layer agents should use. It does not commit git, and it does not read or store `JOBS_ACCOUNT_PASSWORD`.

Python 3.11+ from the standard library. No extra packages.

```bash
python3 mcp/tracker-server/server.py
python3 mcp/tracker-server/server.py call stats '{}'     # same tools without an MCP client
python3 -m unittest discover -s mcp/tracker-server -p 'test_*.py'
```

## Tools

| Tool | What it does |
| --- | --- |
| `stats` | Counts per status and per `needs_you` blocker type |
| `search_rows` | Filter by `status`, `blocker`, `company`, or `text`; opt-in `compact` (six columns) and `keys_only` (dedupe keys for all matches) |
| `next_needs_you` | Claim the next row the autonomous drainer can work. Login/account rows with no human step come first, then other rows with no human step. Captcha, human sign-in, upload, eligibility, `no_confirm`, and parked rows are not returned. A row is parked only when its notes (or a ` \| ` segment of them) start with `parked YYYY-MM-DD:`; legacy `parked:`, `parked_question:` and `needs user:` also count. Prose such as "no question about salary" does not. One live claim per row; claims carry `claimed_at` and expire after the TTL; calling again renews a held claim. |
| `release_claim` | Drop claims held by that agent and record an attempt. That agent does not get the row again until the attempt cooldown ends (`include_attempted=true` overrides). |
| `add_row` | Validate columns and status. Reject a duplicate normalized URL (lowercase, fragment and tracking/language params removed, job-identifying params such as `gh_jid`, `jid`, `id`, `job`, `requisition` kept, trailing slash stripped). Never creates `submitted`. A `needs_you` / `no_confirm` row needs `gate_receipts`. |
| `update_row` | Validate the status change. Entering `needs_you` / `no_confirm` needs `gate_receipts` (below). `submitted` needs actor `apply-auditor`, a row already at `needs_you` / `no_confirm`, and a structured `email_receipt` (below). A `gmail:` note is not a receipt. A skipped or failed row cannot be reapplied or submitted. |
| `regenerate_needs_you` | Rewrite `docs/needs-you.md` from the CSV |
| `sync_paths` | Copy the root CSV onto the other two paths and check that all three sha256 hashes match |

The server owns its per-operation lock: each `next_needs_you`, `release_claim`, `add_row`, `update_row`, `sync_paths` and `regenerate_needs_you` call takes `loop/.applications.lock` and removes it again. `sync_tracker.py copy-paths`, `regenerate-view` and `streamline` take the same lock. The lock file records `pid`, `host`, `created` and a random `token`; a holder removes the lock only while it still carries its own token, so it never deletes a lock another process took after clearing a stale one. A lock whose pid is dead on this host, or older than 300 s, is stale and is cleared automatically; a live lock is retried for `TRACKER_LOCK_WAIT` seconds (default 2) and then the call is refused. Callers never create or delete that file.

Claims and attempts live in gitignored `loop/.needs-you-claims.json`. That file is not an application list:

```json
{
  "ttl_seconds": 3600,
  "attempt_cooldown_seconds": 43200,
  "claims": [{"id": "url\nhttps://...", "agent": "drainer-1", "claimed_at": "2026-12-20T10:00:00+00:00", "...": "..."}],
  "attempts": [{"agent": "drainer-1", "id": "url\nhttps://...", "at": "2026-12-20T10:20:00+00:00"}]
}
```

If this file is not valid JSON (or not an object with `claims`/`attempts` lists), claim calls refuse with an error naming it: fix it or delete it (it holds no applications). `ttl_seconds` and `attempt_cooldown_seconds` are optional overrides (defaults 3600 and 43200). A claim with no `claimed_at` (written by an older server) counts as expired. An expired claim is recorded as an attempt for its holder, then any other agent can claim the row. Attempts persist across server restarts.

Do not pass a password, token, or `JOBS_ACCOUNT_PASSWORD=...` as a tool argument. The server rejects those values and does not write them. It also refuses any written value that looks like a one-time code: a 4-8 digit run next to a label such as `code`, `OTP`, `PIN`, `passcode`, `verification code` or `security code` (either order; dates such as `2026-10-02` are not codes). Use a verification code in the form, never in `notes`.

## Gate receipts (ATS accepted, `no_confirm`)

Moving a row into `needs_you` / `no_confirm` (with `update_row`, or creating one with `add_row`) means the ATS accepted an application. The call must pass `gate_receipts`: a list of receipt ids, one or more from each gate `doc_gate`, `validate_form_payload` and `stage_verified_upload`. Each id is the sha256 hex of the receipt file `loop/.gate-receipts/<id>.json` (gitignored). The gate tools write those files (`tools/doc_gate.py`; `tools/browser_guard.py stage` and `validate`); a caller passes ids only.

Receipt file, `gate-receipt/v1` (UTF-8 JSON; its bytes hash to the file name):

| Field | Rule |
| --- | --- |
| `schema` | `"gate-receipt/v1"` |
| `gate` | `doc_gate`, `validate_form_payload` or `stage_verified_upload` |
| `ok` | `true` (a failed gate writes `false`, which the server refuses) |
| `url`, `company`, `role` | The tracker row. Their dedupe key must equal the row's key (so pass the row's `url`; company + role only for a row with no URL) |
| `created_at` | ISO 8601 with timezone. Not older than 24 h, not more than 5 min in the future |
| `artifact_sha256` | sha256 hex of what the gate checked: the compiled PDF (`doc_gate`), the staged copy (`stage_verified_upload`), the form payload (`validate_form_payload`) |
| `kind` | `doc_gate` and `stage_verified_upload` only: `cv` or `cover`. `tools/doc_gate.py` writes it, and `tools/browser_guard.py stage` copies it from the matched `doc_gate` receipt. Missing means `cv` (older receipts). Any other value is refused |
| `artifact_path` | Repo-relative path of that file. Required for `doc_gate` and `stage_verified_upload`, optional for `validate_form_payload`. The server re-hashes it now, so an artifact changed after its gate fails |

Every `stage_verified_upload` `artifact_sha256` must equal a `doc_gate` `artifact_sha256`: the uploaded file is the gated file, not a default CV. The bundle must contain a `cv`-kind `doc_gate` receipt and a `cv`-kind `stage_verified_upload` of that same file, so a cover-only bundle is refused. A cover letter is required only when the call passes `cover_letter_required: true` (default `false`, since many ATS forms have no cover-letter field); then a `cover`-kind `doc_gate` receipt and a `cover`-kind staged upload of it are required too. Receipts without `kind` count as `cv`. Optional `accepted_at` (ISO 8601 with timezone) is the ATS acceptance time; it may not be earlier than the newest receipt or later than now, and defaults to now. The server records the acceptance and receipt ids in gitignored `loop/.tracker-receipts.json`.

## Email receipt (`submitted`)

Only actor `apply-auditor` sets `submitted`, only on a row at `needs_you` / `no_confirm`, with `email_receipt`:

| Field | Rule |
| --- | --- |
| `message_id`, `thread_id` | The mail provider ids (`id` / `threadId`). An id that already confirms another row is refused |
| `sender` | The From header; must parse to exactly one address. Its domain must not be free mail (`gmail.com`, `outlook.com`, `hotmail.com`, `yahoo.com`, `icloud.com`, `proton.me`, `protonmail.com`, `aol.com`, ...). The company token (lowercase, legal suffixes dropped, non-alphanumerics stripped) must equal one label of the domain (`careers.acme.com`, `acme-inc.example` -> `acmeinc`), or the domain must be a known ATS notifier: `greenhouse.io`, `lever.co`, `ashbyhq.com`, `workable.com`, `myworkday.com`, `myworkdayjobs.com`, `smartrecruiters.com`, `recruitee.com`, `teamtailor.com`, `bamboohr.com`, `jobvite.com`, `icims.com`, `successfactors.com`/`.eu`, `personio.de`, `personio.com`, `breezy.hr`, `welcomekit.co`, `welcometothejungle.com`. Matching is on the registrable suffix: the domain equals the entry or ends with `.` + entry, so `greenhouse.io.evil.com` and `evil-greenhouse.io.attacker.com` do not match, and neither does `acme-careers.example.net` |
| `subject` | The Subject header |
| `received_at` | ISO 8601 with timezone (Gmail `internalDate` converted to UTC). Must be at or after the recorded `accepted_at`, not in the future |
| `company`, `role` | Must equal the row's company (legal suffixes ignored) and role |
| `snippet` | Optional body line. The role must appear in `subject` or `snippet`; the company must appear in `sender` or `subject` (in addition to the sender-domain rule) |

Behavior change (server 2.0.0): the company in the subject alone no longer accepts a confirmation; the sender domain must be the company's or a listed ATS. An ATS that mails from a domain not listed here is refused: record it as missing and add the domain to `ATS_DOMAINS` in `server.py` in a reviewed change. A label match is not ownership proof (an attacker's `acme.evil.example` has an `acme` label); the check stops look-alike and free-mail senders, not a determined spoofer.

`email_receipt` applies only to the `needs_you` / `no_confirm` -> `submitted` transition (actor `apply-auditor`); passing it on any other update, including to an already-submitted row, is refused.

The server then appends `gmail: <subject> @ <received_at> [message_id=... thread_id=...]` to `notes`, clears `blocker`, and sets `date_applied` from `received_at` when it is blank. A row that was already `no_confirm` before receipts existed has no recorded acceptance; its `date_added` (UTC midnight) is used as `accepted_at`.

These checks bind the receipts to real artifacts, the right row and the right time window. They do not authenticate who wrote a receipt file: a process with shell access to `loop/` could forge one. The headless harness (U7) exercises the real gate tools.

## Claude Code

Commit this as `.mcp.json` in the repo root (already in this repo):

```json
{
  "mcpServers": {
    "tracker": {
      "command": "python3",
      "args": ["mcp/tracker-server/server.py"]
    }
  }
}
```

Restart Claude Code in this directory. The server is named `tracker`.

## Cursor

`.cursor/mcp.json` in this repo:

```json
{
  "mcpServers": {
    "tracker": {
      "command": "python3",
      "args": ["mcp/tracker-server/server.py"]
    }
  }
}
```

Reload the window. In Cursor Settings, MCP, `tracker` should list the eight tools.

If either client starts the process from another working directory, the server still finds the repo from its own file path. `TRACKER_ROOT` overrides that path: the tests and the harness use it for temp trackers, and the Claude Code plugin manifest (`.claude-plugin/plugin.json`) sets it to `${CLAUDE_PROJECT_DIR}` so a plugin install reads your project's tracker. Do not point it at a second copy of the tracker.

## Fallback

If no MCP client is connected, call the same validated tools from a shell. Never edit `applications.csv` by hand:

```bash
python3 mcp/tracker-server/server.py call search_rows '{"status": "needs_you", "blocker": "no_confirm"}'
python3 mcp/tracker-server/server.py call update_row '{"match_url": "https://...", "notes": "...", "actor": "needs-you-drainer"}'
```

Exit code 0 prints the JSON result; 1 means the server refused the change (the reason is on stderr); 2 means the arguments were not a JSON object.

On stdio, a malformed message (non-object JSON, non-object `params`) gets a JSON-RPC error, and an unexpected failure inside a tool (bad argument type, missing CSV, IO error) returns an `isError` result with a short message (traceback on stderr only). Neither ends the server. CSV, mirror, view and JSON state files are written tmp + fsync + rename, so a crash mid-write leaves the previous file intact.
