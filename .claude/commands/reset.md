# /reset - Reset Local Candidate and Tracker State

You are resetting the local, gitignored state of the job search framework back to blank so the user can start fresh with `/setup`.

**This command is destructive.** Nothing is deleted until the user explicitly confirms. Never delete tracked files: before removing anything, check `git ls-files <path>`; if a path is tracked, leave it alone.

---

## Step 0: Parse Scope from Arguments

Check `$ARGUMENTS` for a scope keyword:

- `profile` - removes `config/profile.json` only
- `tracker` - resets the application tracker and the local run state
- `documents` - deletes the contents of `documents/` only
- `all` - all of the above

If `$ARGUMENTS` has no recognized keyword, ask:

> **What would you like to reset?** `profile`, `tracker`, `documents`, or `all`?

Wait for the answer before continuing.

---

## Step 1: Show Exactly What Will Be Cleared

List each path below that exists (Glob / `ls`) and whether it has content.

### `profile`
- `config/profile.json` (candidate facts; schema stays in `config/profile.example.json`)

### `tracker`
- `applications.csv`, `data/csvs/applications.csv`, `loop/applications.csv` - reset to the header row from `templates/applications_template.csv`
- `docs/needs-you.md` - regenerated afterwards with the tracker tool `regenerate_needs_you`
- `loop/.gate-receipts/`
- `loop/.tracker-receipts.json`
- `loop/.needs-you-claims.json`
- `job_scraper/seen_jobs.json`
- `gmail_sync/state.json`

### `documents`
- Everything inside `documents/` (CV PDFs, LinkedIn export, diplomas, references, pasted postings, `documents/applications/<company>_<role>/` archives). The folder itself stays.

Run `git ls-files` on every path above and drop tracked ones from the plan. If nothing exists for a scope, say "already empty" and skip it.

---

## Step 2: Require Explicit Confirmation

> **This cannot be undone.**
>
> Type **`RESET`** (all caps) to confirm, or anything else to cancel.

If the reply is not exactly `RESET`, say "Reset cancelled. Nothing was changed." and stop.

---

## Step 3: Execute the Reset

### profile
```bash
rm -f config/profile.json
```

### tracker
```bash
for f in applications.csv data/csvs/applications.csv loop/applications.csv; do
  mkdir -p "$(dirname "$f")" && cp templates/applications_template.csv "$f"
done
rm -rf loop/.gate-receipts
rm -f loop/.tracker-receipts.json loop/.needs-you-claims.json job_scraper/seen_jobs.json gmail_sync/state.json
```
Then call the `tracker` MCP tool `regenerate_needs_you` (shell fallback: `python3 mcp/tracker-server/server.py call regenerate_needs_you '{}'`) to rebuild `docs/needs-you.md`.

### documents
```bash
find documents -mindepth 1 -delete
```
Skip any file `git ls-files documents` reports as tracked.

---

## Step 4: Confirm and Next Steps

Report what was cleared and what was already empty or preserved. Then:

- If `profile` was reset: `config/profile.json` is gone; run `/setup` to recreate it (it can read files you place in `documents/`).
- If `documents` was reset: add your career documents to `documents/`, then run `/setup`.
- If `tracker` was reset: the tracker is empty; `/scrape` starts from a clean dedup state.
