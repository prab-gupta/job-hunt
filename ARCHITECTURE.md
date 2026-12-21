# Architecture

How one job posting travels from a search result to a `submitted` tracker row, which
code enforces each step, and what is only a written rule. Every path, flag and exit code
below is in the shipped code. `tests/test_docs_fresh.py` checks only that the named paths,
gate flags and tracker vocabulary still exist; behaviour is covered by the tests in
section 8.

## 1. Purpose and overview

The repo turns a coding agent (Claude Code, Cursor, Codex, Antigravity) into a job-application
pipeline. The model does the judgement work (fit, tailoring, form answers). Deterministic
Python tools gate each risky step and write hash-named receipts. A stdio MCP server
(`mcp/tracker-server/server.py`) owns the application list and refuses state changes that
lack the right receipts. Receipts gate the `no_confirm` tracker state, not the ATS submit:
nothing in code stops the browser agent from clicking Submit without them (section 6).

```mermaid
flowchart LR
  S[Portal search skills] --> PG[posting_guard sanitize]
  PG -->|exit 0| HG[hard_gates]
  PG -->|exit 3 fail_closed| H1[read it in the browser yourself, or park needs_you / other]
  HG -->|exit 1| SK[tracker: skipped, notes not_a_fit: reason]
  HG -->|exit 0| T[tailor: generate_canonical_cv + cover letter]
  T --> DG[doc_gate cv / cover]
  DG -->|receipt kind cv/cover| BG[browser_guard acquire, stage, validate]
  BG -->|receipts| ATS[ATS submit by browser agent]
  ATS -->|accepted| NC[tracker: needs_you / no_confirm + gate_receipts]
  NC --> AU[apply-auditor: Gmail email_receipt]
  AU --> SUB[tracker: submitted]
```

Text fallback:

```
search -> posting_guard sanitize --(exit 3)--> read it in the browser yourself,
                 | exit 0                       or park needs_you / other
                 v
           hard_gates --(exit 1)--> skipped, notes `not_a_fit: <reason>`
                 | exit 0
                 v
   tailor (generate_canonical_cv.py, cover letter .tex)
                 v
   doc_gate cv | cover  -> receipt (gate doc_gate, kind cv|cover)
                 v
   browser_guard acquire (CDP lease) -> stage (receipt stage_verified_upload, same kind)
                 -> validate (receipt validate_form_payload) -> release
                 v
   browser agent clicks Submit; ATS accepts
                 v
   tracker update_row/add_row: needs_you + blocker no_confirm + gate_receipts
                 v
   apply-auditor: Gmail confirmation -> update_row(status submitted, email_receipt)
                 v
   submitted
```

## 2. Actors and roles

| Actor | Defined in | May do | May not do |
| --- | --- | --- | --- |
| coordinator | `.agents/skills/coordinator/SKILL.md` | Route a pass across the other skills, in order | Scrape, apply or audit itself |
| sweeper | `.agents/skills/sweeper/SKILL.md` | Search, sanitize, hard-gate, `add_row` as `needs_you` or `skipped` | Open forms, submit, commit |
| needs-you-drainer | `.agents/skills/needs-you-drainer/SKILL.md` | `next_needs_you` claims, account creation with `JOBS_ACCOUNT_PASSWORD`, tailor, stage, fill, submit, move a row to `needs_you` / `no_confirm` with receipts, `failed`, park | Set `submitted`; solve a captcha |
| apply (skill) | `.agents/skills/apply/SKILL.md` | One interactive application, same gates as the drainer | Set `submitted` |
| apply-auditor | `.agents/skills/apply-auditor/SKILL.md` | The only actor that sets `submitted` (with an `email_receipt`), or moves `submitted` back to `needs_you` | Submit forms; accept a thanks page as proof |
| tracker-keeper | `.agents/skills/tracker-keeper/SKILL.md` | Dedupe/streamline with `sync_tracker.py`, regenerate the view, the only skill that commits | Hand-edit `applications.csv` |
| portal search skills | `.agents/skills/*-search/` (+ `job-scraper`) | Run the bun CLIs (`search`, `detail`) and hand hits onward | Write the tracker directly |
| human | you | Solve captchas, human sign-ins, parked questions, own-words answers; launch Chrome; set the password | (nothing is gated against you) |

The server checks `actor` only on transitions into, within and out of `submitted`: each one
requires `apply-auditor` (and `submitted` -> `failed` / `skipped` is refused for every actor).
The value is self-declared by the caller (see section 6).

## 3. Pipeline per posting

| # | Step | Command | Pass | Fail |
| --- | --- | --- | --- | --- |
| 1 | Search | e.g. `bun run .agents/skills/linkedin-search/cli/src/cli.ts search ...` (each `*-search` skill has the same CLI shape; `/scrape` runs them) | hits | - |
| 2 | Sanitize | `python3 tools/posting_guard.py sanitize <posting.html\|-> --json` | exit 0: use `framed` / `visible_text` only | exit 3 + `fail_closed`: under 40 visible non-space chars while 40+ were hidden; read it in the browser yourself, or park `needs_you` / `other`; exit 2: unreadable input |
| 3 | Hard gates | `python3 tools/hard_gates.py <text\|-> [--location ...] [--profile ...]` | exit 0 | exit 1: language, years, excluded term, degree, geography, or text under 40 non-space chars -> `skipped` with `not_a_fit: <reason>` in `notes` (short text: re-fetch first); exit 2: unreadable profile or file |
| 4 | Tailor CV | `python3 scripts/generate_canonical_cv.py --tailoring <file>.json` | writes `cv/main_<Company>_<Role>.tex` and runs `doc_gate cv` | exit 1 with violations |
| 5 | Gate documents | `python3 tools/doc_gate.py cv\|cover <tex> --url <url> --company <co> --role <role>` | exit 0, receipt `ok: true`, `kind` | exit 1 (receipt `ok: false`), exit 2 usage |
| 6 | CDP lease | `python3 tools/browser_guard.py acquire --holder <agent> [--ttl S] [--cdp-url URL]` | prints `token`, `cdp_url` | `cdp_unreachable`, `cdp_url_not_local`, `cdp_lease_held` (exit 1) |
| 7 | Stage uploads | `python3 tools/browser_guard.py stage <pdf> --url ... --company ... --role ... [--kind cv\|cover]` | copy in `browser_sandbox/uploads/<kind>_<co>_<role>_<sha8>.pdf` + receipt | exit 1: no matching fresh passing `doc_gate` receipt, kind mismatch, generic/symlinked/non-PDF file, upload dir outside the repo |
| 8 | Validate form | `python3 tools/browser_guard.py validate <payload.json> --url ... --company ... --role ...` | exit 0 + receipt | exit 1: empty required field, LinkedIn/GitHub URL without `https://`, a code in `answer_bank`, captcha not `none`/`human_cleared` |
| 9 | Submit | the browser agent (your IDE's CDP MCP) clicks Submit | ATS accepts | ATS error -> `failed`; captcha -> `needs_you` / `captcha` |
| 10 | Record acceptance | `search_rows` before filling the form; after the accept, tracker `update_row` / `add_row` with `status: needs_you`, `blocker: no_confirm`, `gate_receipts`, optional `accepted_at`, `cover_letter_required` | row at `no_confirm`, acceptance in `loop/.tracker-receipts.json` | refused: write blocker `other` with what happened |
| 11 | Release lease | `python3 tools/browser_guard.py release --token <t>` | lease gone | `cdp_lease_token_mismatch` |
| 12 | Audit | apply-auditor reads Gmail, `update_row(status: submitted, actor: apply-auditor, email_receipt)` | `submitted`, server writes `gmail:` note and `date_applied` | refused: row stays `needs_you` / `no_confirm` |

Details that matter:

- **posting_guard** moves text a human cannot see into `hidden_blocks`: `display:none`,
  `visibility:hidden`, the `hidden` attribute, `aria-hidden`, font-size <= 2px, `opacity:0`,
  `color:transparent` / rgba alpha 0, zero width/height with overflow hidden, `clip:rect(0...)`,
  `transform:scale(0)`, off-screen positioning, inline text/background contrast below 1.25:1,
  HTML comments, and invisible Unicode (tag characters, zero-width, bidi controls, BOM).
  Known miss: colours set by external or `<style>` stylesheets. `research <file>.json` does
  the same for cached `company_research/*.json`.
- **hard_gates** reads years as `5+ years`, `at least 5 years`, `3-5 years` (-> 3), `5 years of`,
  number words (`seven years`, `a decade`), with or without "experience"; optional wording
  suppresses only its own clause.
- **doc_gate** scans the `.tex` (and `cover.cls` at compile time) for banned primitives
  (`\input`, `\write`, `\catcode`, `\def`, ...) and banned packages (`catchfile`,
  `filecontents`, `csvsimple`, `datatool`, `pdfpages`, `attachfile`, `embedfile`, `subfiles`),
  placeholders, unescaped `%`, `forbidden_claims`, and for a CV the frozen
  employer/title/date list from `config/profile.json`. CVs compile with
  `tectonic --untrusted`; cover letters with `xelatex -no-shell-escape` and `openin_any=p`
  next to `cover_letters/cover.cls`. Page counts: CV in `cv_expected_pages` (default `[1, 2]`),
  cover letter exactly 1. A cover letter's PDF text must name the row's `--company` and `--role`.
- **cover_letter_required**: callers set it to `true` whenever the form exposes a cover-letter
  field, required or optional (such a field is never left blank, so a cover letter is
  uploaded and its `cover` pair exists). Nothing in code detects the field.
- **stage** takes `kind` from the matched `doc_gate` receipt and writes it into the
  `stage_verified_upload` receipt; `--kind` is only a cross-check.

## 4. Tracker state machine

Data: `applications.csv` (root) is the store; `data/csvs/applications.csv` and
`loop/applications.csv` are byte copies rewritten on every write; `docs/needs-you.md` is a
generated view. Header: `company, role, url, source, status, fit_score, date_added,
date_applied, salary_or_rate, notes, blocker`.

Statuses: `needs_you`, `submitted`, `skipped`, `failed`. Blockers (required on `needs_you`):
`login`, `upload`, `eligibility`, `no_confirm`, `other`, `captcha`.

| From | To | Allowed when |
| --- | --- | --- |
| (none) | `needs_you` / `skipped` / `failed` | `add_row`; never `submitted`; `skipped` is refused when `blocker` and `notes` are both empty; `needs_you` + `no_confirm` needs `gate_receipts` |
| `needs_you` | `needs_you` (other blocker) / `failed` / `skipped` | any actor; `skipped` is refused when the row's `notes` (after the patch) are empty |
| `needs_you` (any blocker) | `needs_you` / `no_confirm` | `gate_receipts` checked (section 5); a key change counts as entering anew |
| `needs_you` / `no_confirm` | `submitted` | actor `apply-auditor` + valid `email_receipt`; key may not change |
| `failed` | `failed` / `needs_you` / `skipped` | any actor |
| `submitted` | `submitted` | actor `apply-auditor` only, no `email_receipt`, key fixed |
| `submitted` | `needs_you` | actor `apply-auditor` only |
| `skipped` | `skipped` | anything else is refused ("do not reapply"), for every actor; there is no override |

Every other move is refused. The one rule for a skip reason: write it in `notes` as
`not_a_fit: <reason>` (or the factual reason, e.g. closed); that satisfies every path above,
including `failed` -> `skipped`, which the server does not check. A duplicate dedupe key is refused on add and on update. The key
is the normalized URL (lowercase, no fragment or trailing slash, tracking/language params
dropped, job-id params such as `gh_jid` kept) or company + role when there is no URL.

**Claims** (`next_needs_you`, `release_claim`; file `loop/.needs-you-claims.json`):

- Queue = `needs_you` rows in view order (login rows the drainer can clear first, captcha last)
  minus rows that need a human: `captcha`, human sign-in `login`, `upload`, `eligibility`,
  `no_confirm`, notes starting `parked YYYY-MM-DD:` (or legacy `parked:`, `parked_question:`,
  `needs user:`), own-words essays, cooldown notes.
- One live claim per row. TTL `ttl_seconds` (default 3600); calling again renews it. An
  expired claim becomes an attempt for its holder.
- `release_claim` records an attempt; the same agent does not get that row back for
  `attempt_cooldown_seconds` (default 43200, 12 h) unless `include_attempted: true`.
  Attempts survive restarts. Leaving `needs_you` drops the row's claim.

**Lock**: every mutating call takes `loop/.applications.lock` (records pid, host, created,
random token; removed only by its own token). Stale after 300 s or a dead pid on this host;
a live lock is retried for `TRACKER_LOCK_WAIT` seconds (default 2), then refused. All state
files are written tmp + fsync + rename.

**Server behaviour**: `serverInfo` version `2.0.0`, eight tools (`stats`, `search_rows`,
`next_needs_you`, `release_claim`, `add_row`, `update_row`, `regenerate_needs_you`,
`sync_paths`). A malformed message or a tool exception returns an error; the stdio loop keeps
running. Without an MCP client: `python3 mcp/tracker-server/server.py call <tool> '<json>'`
(exit 0 ok, 1 refused, 2 bad arguments).

### Token-lean modes (opt-in)

Defaults are unchanged; agents and the runner opt in:

- `tracker search_rows`: `compact=true` (six columns, no notes) and `keys_only=true` (dedupe keys for all matches in one call). The sweeper uses `keys_only`; agents claim work with `next_needs_you` and never load `docs/needs-you.md` (a generated human view).
- `tools/posting_guard.py sanitize --json --compact`: omits `visible_text`; `framed` carries the sanitized posting once.
- `freehire-search --no-description` for discovery passes.
- Runner browser snapshots are compacted to interactive controls plus alerts, captcha, upload and acceptance lines (`runner/nodes/browser.py: compact_snapshot`); the upload-filename check reads the full tree.
- Runner skill prompts carry a short must-keep policy excerpt instead of `AGENT-INSTRUCTIONS.md` sections 2-5; the auditor drops mail the tracker would refuse before any LLM call.
- `/apply` runs the reviewer subagent only on request or at fit 75+; `doc_gate` stays mandatory.

## 5. Receipt contracts

Full field tables: `mcp/tracker-server/README.md`. Summary:

**gate-receipt/v1** (`loop/.gate-receipts/<sha256 of the file bytes>.json`, written by
`tools/doc_gate.py` and `tools/browser_guard.py`; a caller passes ids only):

| Field | Rule checked by the server |
| --- | --- |
| `schema`, `gate`, `ok` | `gate-receipt/v1`; one of `doc_gate`, `validate_form_payload`, `stage_verified_upload`; `ok` is `true` |
| `url`, `company`, `role` | dedupe key equals the row's key |
| `created_at` | timezone-aware, at most 24 h old, at most 5 min in the future |
| `artifact_sha256`, `artifact_path` | path inside the repo and re-hashed now (`validate_form_payload` carries only the payload hash) |
| `kind` | `doc_gate` and `stage_verified_upload` only: `cv` or `cover`; missing means `cv` |

A `no_confirm` bundle needs at least one receipt from each of the three gates; every staged
upload's hash must equal a `doc_gate` hash; a `cv`-kind `doc_gate` receipt and a `cv`-kind
staged upload of that same file are always required. With `cover_letter_required: true` the
same pair is required for `cover`. `cover_letter_required` defaults to `false`, and the caller
decides it.

**email_receipt** (only `needs_you` / `no_confirm` -> `submitted`, actor `apply-auditor`):
`message_id`, `thread_id`, `sender`, `subject`, `received_at`, `company`, `role`, optional
`snippet`. The server refuses it when:

- `received_at` is before the recorded `accepted_at` (legacy rows: `date_added`, UTC midnight) or in the future;
- `company` / `role` differ from the row, the company is in neither sender nor subject, or the role is in neither subject nor snippet;
- the sender does not parse to exactly one address, is free mail (`gmail.com`, `outlook.com`, `yahoo.com`, `proton.me`, ...), or its domain is neither the company's (company token equals one domain label) nor a listed ATS domain (`greenhouse.io`, `lever.co`, `ashbyhq.com`, `myworkday.com`, ...; suffix match, so `greenhouse.io.evil.com` fails);
- the `message_id` already confirmed another row.

**Refused values everywhere**: credential-looking keys or values (`password`, `secret`,
`token`, `api_key=...`, private keys) and one-time codes (a 4-8 digit run next to `code`,
`OTP`, `PIN`, `passcode`, `verification code`, ...; dates are not codes).

## 6. Trust boundaries

| Control | Enforced in code | Limits (documented or not enforced) |
| --- | --- | --- |
| Status vocabulary, blockers, transitions, duplicate keys | tracker server | `actor` is a self-declared string; anything that can call the server can claim to be `apply-auditor` |
| Receipts for `no_confirm` | tracker server re-hashes artifacts, checks row, age, kind pairing | Receipts are not signed. Anything with shell access to `loop/` can write a well-formed receipt for any file |
| posting_guard, hard_gates | the CLIs | Not checked by the server: no receipt proves they ran. Both are heuristics (stylesheet colours, unusual wording slip through) |
| doc_gate | the CLI, and its receipt is required | A blocklist, not a sandbox; an unlisted package with file I/O would pass the source scan (tectonic `--untrusted` / xelatex `openin_any=p` still apply) |
| CDP lease | `browser_guard` lock file | Cooperative: Chrome does not know about it; a CDP MCP that skips `acquire` is not stopped. "Never launch Chrome" is a written rule |
| Staged upload | `stage` copies only a gated PDF; the server re-hashes the staged copy | Which file the browser actually attached is checked only by the agent reading the file input |
| Cover letter required | server pairs cover receipts when told | The caller sets `cover_letter_required` |
| Email receipt | server sender/time/company/role/reuse rules | A domain label match is not ownership proof (`acme.attacker.example` has an `acme` label) |
| Credentials and codes | server refuses them as arguments | Skills say "never paste a password"; nothing stops a model from typing one elsewhere |
| Submit click | nothing | Not enforced in code: nothing prevents clicking Submit without `validate` / `stage` receipts. The tracker checks receipts only afterwards, when the row enters `no_confirm`. It checks them against `accepted_at`, which is optional and self-declared (default: the time of the call; it may not precede the newest receipt or lie in the future), so it cannot prove the receipts predate the real submission |
| CDP debug port | `browser_guard` refuses a non-loopback `CDP_URL` | The port is unauthenticated full browser control for any local process. Loopback binding (`--remote-debugging-address=127.0.0.1`) and the dedicated `~/.chrome-job-agent` profile are conventions in the docs; nothing in the repo launches or restricts Chrome |
| Untrusted inputs outside posting_guard | nothing | The live ATS DOM, Gmail message bodies/snippets and portal search CLI results never pass through `posting_guard`. Treating them as data, never instructions, is a written rule only |
| Gmail MCP | not bundled; `tools/security_guards.py` keeps it out of the three pinned manifests | User-installed and unpinned: the repo does not review or version it. It has full mailbox read, is a source of untrusted text and of one-time codes (the server refuses codes as arguments, nothing stops a model from reading them) |
| Shared ATS password | server refuses credential-looking arguments | `JOBS_ACCOUNT_PASSWORD` is plaintext on disk (`.env` or `.secrets/job-accounts.env`, gitignored) and the same password is reused on every portal account the agent creates |
| Personal data in git | `tools/security_guards.py` (pattern scan of tracked and untracked non-ignored files; pins the `.gitignore` rules), `.gitignore` | The tracker (`applications.csv`, its two copies, `docs/needs-you.md`) is gitignored, so a plain `git add` skips it and the scan never reads it; a force-add (`git add -f`) would commit it and only the patterns would look at it. tracker-keeper's skill commits and pushes `main`; nothing in code checks whether the remote is public or blocks a push |

Net: the server makes accidental and lazy shortcuts fail loudly. It is not a defence against
a process that already controls the checkout.

## 7. Cross-IDE layout

| Piece | Where | Who reads it |
| --- | --- | --- |
| Canonical skills | `.agents/skills/<name>/SKILL.md` | Claude Code plugin (`.claude-plugin/plugin.json` `skills`), Codex and Antigravity per `AGENTS.md` (not exercised in CI) |
| Parity copies | `.claude/skills/` (real files, no symlinks) | Claude Code project skills; `python3 tools/sync_skills.py` writes them, `python3 tools/lint_skills.py` fails on drift |
| Slash commands / runbooks | `.claude/commands/*.md` | Claude Code commands; other agents read them as runbooks |
| Agent entry point | `AGENTS.md` | Codex, Cursor, Antigravity and other agents that read `AGENTS.md` |
| Cursor | `.cursor/rules/skill-routing.mdc` (`alwaysApply`), `.cursor/mcp.json` | Cursor |
| MCP manifests | `.mcp.json`, `.cursor/mcp.json`, `.claude-plugin/plugin.json` (sets `TRACKER_ROOT` to the project dir) | pinned by `tools/security_guards.py`; must agree |
| Permissions | `.claude/settings.json` | Claude Code; allowlist and allowed top-level keys pinned by `tools/security_guards.py` |

Gmail is not bundled. Install a Gmail MCP yourself; skills accept either tool naming
(`search_threads` / `get_thread` or `list_messages` / `get_message`).

## 8. Verification

| Layer | Command | Covers |
| --- | --- | --- |
| Root unit tests | `python3 -m unittest discover -s tests` | gates, browser guard, CV generator, lint, guards, packaging, docs freshness (skips `tests/runner/` and `tests/evals/`) |
| Tracker tests | `python3 -m unittest discover -s mcp/tracker-server -p 'test_*.py'` | transitions, claims, receipts, email rules, stdio robustness |
| Runner pytest suite | `uv run --group dev --group runner pytest` | migrated unittest suites + offline runner, MCP, and `interrupt()` HITL tests |
| Opt-in local evals | `uv run --group evals --group runner pytest -m eval` | local Ollama DeepEval grounding/injection/audit checks (never in CI) |
| Headless harness | `python3 tests/harness/run_trials.py --trials 3` | scenarios `hygiene`, `documents`, `happy_path`, `form_errors`, `captcha`, `rejection`, `injection`, `lease` against a mock ATS, mock inbox and a real tracker stdio process; `--inject <name>` must make it fail |
| Easy Apply guard | `node --test tests/apply_easy_apply.test.js` | upload guard in `scripts/apply_easy_apply.js` |
| Readiness | `python3 scripts/verify_readiness.py` | the Python checks above, tool presence, and `Profile completeness` (no example placeholders, required sections filled; a missing profile only warns; it cannot prove facts are true) |

CI (`.github/workflows/ci.yml`): `guards` (security guards, skill lint, framework version,
tracker tests), `tests` (root tests, tectonic smoke, node test, harness, readiness),
`discover-clis` + `cli-checks` (bun typecheck and tests per portal CLI), `latex-smoke`
(`cv/main_example.tex` and `cover_letters/cover_example.tex` in two TeX Live images).

Not covered anywhere offline: real ATS DOM changes, whether a model follows the skills, a
real Gmail account, a real Chrome on `CDP_URL`. Locally, `latex-smoke` needs Docker and
`cli-checks` needs bun; without tectonic/poppler the harness uses an injected compiler and
says so.

## 9. File map

| Path | What |
| --- | --- |
| `tools/posting_guard.py`, `tools/hard_gates.py` | untrusted-text sanitizer, profile hard gates |
| `tools/doc_gate.py`, `tools/verify_pdf.py` | document gate and receipts, PDF page/text check |
| `tools/browser_guard.py` | CDP lease, staged uploads, form validation |
| `tools/security_guards.py`, `tools/lint_skills.py`, `tools/sync_skills.py`, `tools/check_framework_version.py` | repo hygiene |
| `scripts/generate_canonical_cv.py`, `templates/cv/ats_clean/template.tex` | CV hydration |
| `cover_letters/cover.cls`, `cover_letters/cover_example.tex` | cover letter class and example |
| `mcp/tracker-server/server.py`, `.agents/skills/tracker-keeper/sync_tracker.py` | tracker server and its CSV library |
| `runner/`, `bootstrap.sh`, `pyproject.toml` | optional LangGraph second runner, cross-harness bootstrap, and `uv` dependency groups |
| `config/profile.example.json`, `config/.env.example` | templates for the gitignored `config/profile.json` and `.env` |
| `tests/`, `tests/harness/`, `tests/runner/`, `tests/evals/` | stdlib unit tests, offline harness, pytest runner tests, opt-in DeepEval evals |
| `loop/` (gitignored) | tracker copy, lock, claims, receipts, ledger, CDP lease |
| `browser_sandbox/uploads/` (gitignored) | staged upload copies |

## 10. Failure modes

| Signal | Meaning | Do this |
| --- | --- | --- |
| `cdp_lease_held` | another session holds `loop/.cdp.lock` | wait for `expires_in` or move on; never open a second browser |
| `cdp_unreachable` | `CDP_URL` `/json/version` did not answer | park `needs_you` / `other` ("Chrome at CDP_URL not available"); the human starts Chrome |
| `cdp_url_not_local` | `CDP_URL` is not http on loopback | fix `.env` |
| `cdp_lease_expired` / `cdp_lease_token_mismatch` | renew too late / wrong token | `acquire` again; only the holder's token releases |
| posting_guard exit 3 (`fail_closed`) | page shows almost nothing but hides a lot | do not run hard_gates on that text; read it in the browser yourself, or park `needs_you` / `other` |
| hard_gates exit 1 | a gate failed, or text under 40 chars | `skipped` with `not_a_fit: <reason>` in `notes`; for short text, re-fetch first |
| hard_gates exit 2 | profile or posting file unreadable | run `/setup`; check the path |
| doc_gate exit 1 | violations listed in JSON | fix the tailoring JSON or `.tex`; never upload that PDF |
| stage refused | no fresh passing `doc_gate` receipt for this exact PDF and row, or kind mismatch | re-run `doc_gate` (receipts expire after 24 h) |
| claim expired | TTL passed without renewal | the row counts as your attempt; another agent may take it |
| `no_confirm` refused | missing/stale/foreign receipt, artifact changed, missing cv or cover pair | do not retry with other files; write blocker `other` with what happened |
| `submitted` refused | email predates acceptance, wrong sender domain, free mail, role/company mismatch, reused message | leave `needs_you` / `no_confirm`; it is not this application's confirmation |
| tracker lock refused | another write held the lock longer than `TRACKER_LOCK_WAIT` | retry the call; never delete the lock file |
| `a value looked like a credential` / `credential fields are not accepted` | a note or field matched the credential pattern (`password`, `secret`, `token`, `api_key=...`, ...), possibly a false match | rephrase the note without that wording; never bypass the server or hand-edit the CSV |
| three CSV copies differ | `sync_tracker.py check` prints `byte_identical: False` (or the server reports a sha256 mismatch) | stop and report the three sha256 values; once a human confirms the root `applications.csv` is the one to keep, `python3 mcp/tracker-server/server.py call sync_paths '{}'` copies it onto the other two |
| a row was skipped by mistake | the server refuses every move out of `skipped`, for every actor | no override exists. `sync_tracker.py streamline` reopens only a skip whose own text says `account creation required`; any other case is a human-only edit of `applications.csv` followed by `sync_paths` |
| `duplicate key` after a submit | a row for this posting already existed | run `search_rows` (company / text) before filling any form; never add a second row, update the existing one |
