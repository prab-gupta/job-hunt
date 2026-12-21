# Autonomous AI Job Search Framework

*A production-grade, multi-agent autonomous job search and application engine.*

---

## Overview

This repository turns a coding agent (Claude Code, Cursor, Codex, Antigravity) into a job
application pipeline: portal search, fit evaluation, tailored LaTeX CVs and cover letters,
form filling through the Chrome you already run (CDP), and confirmation audits through a
Gmail MCP you install. Deterministic Python gates sit between the steps and a tracker MCP
server refuses state changes that skipped them. Full flow, trust boundaries and failure
modes: [ARCHITECTURE.md](ARCHITECTURE.md). Onboarding a fresh clone with an agent:
[SETUP-PROMPT.md](SETUP-PROMPT.md).

```
+---------------+    +-------------------------+    +------------------------------+
|  /scrape      | -> | posting_guard sanitize  | -> | tailored CV (tectonic) and   |
|  portal CLIs  |    | hard_gates              |    | cover letter (xelatex)       |
+---------------+    +-------------------------+    | -> doc_gate receipts         |
                                                    +------------------------------+
                                                                   |
                                                                   v
+---------------+    +-------------------------+    +------------------------------+
| apply-auditor | <- | tracker MCP server      | <- | browser_guard lease, stage,  |
| Gmail receipt |    | no_confirm needs gate   |    | validate; submit in the      |
| -> submitted  |    | receipts                |    | Chrome at CDP_URL            |
+---------------+    +-------------------------+    +------------------------------+
```

---

## Key Features

1. **Skills with one job each** (`.agents/skills/`):
   - `sweeper`: finds matching roles and adds them to the tracker without applying.
   - `needs-you-drainer`: works the `needs_you` queue, creates portal accounts with the one shared `JOBS_ACCOUNT_PASSWORD`, fills and submits forms.
   - `apply-auditor`: the only actor that sets `submitted`, from a structured Gmail `email_receipt`.
   - `tracker-keeper`: dedupe and repair of the tracker, the only skill that commits.
   - `coordinator`: routes a pass across the four.
2. **Tracker MCP server** (`mcp/tracker-server/server.py`, standard-library Python, stdio JSON-RPC, no dependencies):
   - Per-operation lock (`loop/.applications.lock`), claim leases with TTL and attempt cooldown, validated status transitions.
   - `no_confirm` requires `doc_gate`, `validate_form_payload` and `stage_verified_upload` receipts; `submitted` requires an email receipt from the company's or a listed ATS domain.
3. **Browser through CDP**: attaches only to the Chrome already running at `CDP_URL` (default `127.0.0.1:9222`), one session at a time under a lease (`tools/browser_guard.py`).
4. **Gated documents**: CVs hydrated from `config/profile.json` (employers, titles and dates frozen), compiled with `tectonic`; page count must be in `cv_expected_pages` (default 1 or 2 pages). Cover letters compile with `xelatex` and must be 1 page. `tools/doc_gate.py` checks forbidden claims, TeX file I/O and fonts.
5. **Repo hygiene**: `.gitignore` rules for personal data and `tools/security_guards.py` (tracked-file PII scan, pinned permissions, MCP servers and hooks).

---

## 5-Minute Quickstart

### 1. Prerequisites

- **Python 3.11+** and **git**
- **Bun** (portal CLIs; `npm` also works for installs) and **Node.js** (one test)
- **Tectonic** (CVs), **XeLaTeX** (cover letters) and **poppler** (`pdfinfo` / `pdftotext`):
  ```bash
  brew install tectonic poppler && brew install --cask mactex-no-gui
  ```

### 2. Setup

Clone the repository and run the setup script:

```bash
git clone https://github.com/<owner>/job-hunt.git
cd job-hunt
./setup.sh            # stdlib skill-only setup
./bootstrap.sh        # optional: one-shot cross-harness doctor + uv sync for runner/
```

`bootstrap.sh` checks Python 3.11+ and `uv`, syncs `pyproject.toml` (`runner` and `dev` groups), runs `setup.sh`, hardens `.env` to `0600`, optionally merges `tracker` MCP into Codex/Antigravity user configs (`--apply-mcp`), emits a neutral `zcode` snippet, runs `scripts/verify_readiness.py`, and prints any remaining human-only checklist items.

`setup.sh` will:
- Check required system binaries (python3, tectonic, xelatex, pdfinfo).
- Initialize `.env` from `config/.env.example`.
- Initialize `config/profile.json` from `config/profile.example.json`.
- Initialize `applications.csv` (plus the `data/csvs/` and `loop/` copies) from `templates/applications_template.csv`.
- Install search CLI dependencies with bun or npm (exits non-zero if an install fails).

### 3. Configure Candidate Profile & Secrets

1. Edit `.env` with your settings:
   ```bash
   CDP_URL=http://127.0.0.1:9222
   JOBS_ACCOUNT_PASSWORD=YourSecureSharedPassword123!
   CANDIDATE_EMAIL=you@example.com
   ```
2. Fill `config/profile.json` with `/setup` (Claude Code) or `.agents/skills/setup/SKILL.md` in any agent: work history, target roles, education, salary bounds, hard gates. Never commit it; it is gitignored.

### 4. Start Remote Chrome

Start Chrome yourself with remote debugging on the `CDP_URL` port (recent Chrome versions need a non-default profile directory for this); agents never launch a browser:

```bash
# macOS
/Applications/Google\ Chrome.app/Contents/MacOS/Google\ Chrome --remote-debugging-port=9222 --remote-debugging-address=127.0.0.1 --user-data-dir="$HOME/.chrome-job-agent"

# Linux
google-chrome --remote-debugging-port=9222 --remote-debugging-address=127.0.0.1 --user-data-dir="$HOME/.chrome-job-agent"
```

The debugging port gives any local process full, unauthenticated control of that browser. Use
`~/.chrome-job-agent` for this repo only (no personal Google, Gmail or bank sign-ins) and quit
it when you are not applying.

Check it with `python3 tools/browser_guard.py preflight`.

### 5. Verify Readiness

Run the automated readiness suite:

```bash
python3 scripts/verify_readiness.py
```

---

## Core Commands & Workflows

### Manual / Interactive Commands

- `/setup`: Run the conversational onboarding wizard to build or update your profile.
- `/scrape`: Search configured job boards and deduplicate against existing tracker records.
- `/apply <url>`: Evaluate a target posting, generate a tailored CV and cover letter, and submit.
- `/rank`: Rank pending candidate leads by fit score.
- `/upskill`: Analyze skill gaps across tracked postings.

### Tracker server

Your IDE starts the tracker from `.mcp.json` / `.cursor/mcp.json` / `.claude-plugin/plugin.json` (stdio). Without an MCP client, call the same tools from a shell:

```bash
python3 mcp/tracker-server/server.py call stats '{}'
```

Tools: `stats`, `search_rows`, `next_needs_you`, `add_row`, `update_row`, `release_claim`, `regenerate_needs_you`, `sync_paths`. Contract: [mcp/tracker-server/README.md](mcp/tracker-server/README.md).

---

## Directory Structure

```
├── .agents/skills/          # Canonical skills (edit here): workflow skills + six *-search portal CLIs
├── .claude/
│   ├── commands/            # Slash commands / runbooks (/apply, /setup, /rank, /gmail-sync, ...)
│   ├── skills/              # Parity copy of .agents/skills (tools/sync_skills.py)
│   ├── agents/              # Optional Claude Code subagent definition
│   └── settings.json        # Pinned permission allowlist
├── .claude-plugin/plugin.json # Claude Code plugin manifest (skills, commands, tracker MCP)
├── .cursor/                 # mcp.json + rules/skill-routing.mdc for Cursor
├── .github/                 # CI workflow, LaTeX smoke Dockerfile, upstream won't-port list
├── .mcp.json                # Project MCP manifest (tracker)
├── assets/mascot/           # README art
├── config/
│   ├── .env.example         # CDP_URL, JOBS_ACCOUNT_PASSWORD, CANDIDATE_EMAIL template
│   └── profile.example.json # Candidate profile schema with placeholder data
├── cover_letters/           # cover.cls, cover_example.tex, bundled OpenFonts
├── cv/main_example.tex      # Standalone moderncv example (CI smoke)
├── job_scraper/             # Scraper state folder (contents gitignored)
├── mcp/tracker-server/      # server.py, test_tracker.py, README.md
├── runner/                  # Optional LangGraph second runner + cross-harness bootstrap.py
├── scripts/
│   ├── apply_easy_apply.js  # LinkedIn Easy Apply upload helper
│   ├── generate_canonical_cv.py # Tailoring JSON + profile -> CV .tex -> doc_gate
│   └── verify_readiness.py  # One-pass readiness check
├── templates/               # applications_template.csv, templates/cv/ats_clean/ (CV template), README.md
├── tests/                   # Root unittest suite + apply_easy_apply.test.js; tests/harness/ = offline trials;
│                            # tests/runner/ = pytest runner suite; tests/evals/ = opt-in DeepEval suite
├── tools/                   # posting_guard, hard_gates, doc_gate, verify_pdf, browser_guard,
│                            # security_guards, lint_skills, sync_skills, check_framework_version,
│                            # check_upstream_updates, upstream_triage, robots_check,
│                            # convert_salary_excel (+ README_SALARY_TOOL.md)
├── pyproject.toml           # Python 3.11+ packaging and optional runner/dev/evals groups (uv.lock)
├── salary_lookup.py         # Salary lookup CLI
├── bootstrap.sh             # Cross-harness one-shot bootstrap and doctor entrypoint
├── setup.sh                 # Bootstrap: .env, profile, tracker CSVs, CLI deps
├── AGENTS.md                # Agent operating rules (entry point for every IDE)
├── AGENT-INSTRUCTIONS.md    # Policy: tracker router, status contract, standing rules
├── AGENT-PROMPTS.md         # Saved sweep prompts
├── ARCHITECTURE.md          # End-to-end flow, receipts, trust boundaries
├── SETUP-PROMPT.md          # Paste-in onboarding prompt for any agent
├── CHANGELOG.md, CONTRIBUTING.md, SECURITY.md, LICENSE
└── README.md
```

---

## Testing & Quality Assurance

One offline suite gates every release, locally and in CI (`.github/workflows/ci.yml`).
It needs no API keys, no LLM and no network: the ATS and the mailbox are local mocks.

```bash
python3 tools/security_guards.py                 # tracked-file PII/secret scan, hooks, MCP + .gitignore rules
python3 tools/lint_skills.py                     # skill frontmatter, .agents vs .claude skill parity, markdown links
python3 tools/check_framework_version.py         # methodology edits bump framework_version (--base REF or CHECK_BASE_REF)
python3 -m unittest discover -s mcp/tracker-server -p 'test_*.py'   # tracker MCP rules and receipts
python3 -m unittest discover -s tests            # root tests: gates, browser guard, packaging, docs freshness, harness
uv run --group dev --group runner pytest         # full pytest suite including runner/ and HITL tests (-m "not eval")
uv run --group evals --group runner pytest -m eval   # opt-in local Ollama DeepEval suite (never in CI)
node --test tests/apply_easy_apply.test.js       # Easy Apply upload guard
python3 tests/harness/run_trials.py --trials 3   # headless trials (below)
(cd .agents/skills/linkedin-search/cli && bun run typecheck && bun run test)   # repeat for each *-search CLI
python3 scripts/verify_readiness.py              # the Python checks above in one pass, plus tool checks
```

### Headless trial harness

`tests/harness/run_trials.py` runs repeated trials against a synthetic candidate
(`tests/harness/synthetic_profile.json`), a local mock ATS (`mock_ats_server.py`: multi-step
form with `https://` checks, upload and email OTP; a CAPTCHA portal; an explicit rejection; a
hidden-text prompt-injection posting) and a mock inbox (`mock_email_fixture.py`: a genuine
confirmation plus spoofed ones). Each trial uses its own temp `TRACKER_ROOT` and a real tracker
MCP stdio process, drives `posting_guard` -> `hard_gates` -> `doc_gate` -> `browser_guard`
(lease, stage, validate) -> mock ATS -> `no_confirm` with gate receipts -> email audit ->
`submitted`, and deletes everything it wrote when it ends.

- `--inject <name>` plants one known regression (tracked PII, skill-copy drift, forbidden claim,
  unescaped `%`, 1-page CV (the synthetic profile sets `cv_expected_pages` to `[2]`, so a
  1-page CV fails there; the shipped default `[1, 2]` accepts 1 page), 2-page cover letter, missing `https://`, saved OTP, held CDP lease,
  broken hidden-text guard); the run must then fail.
- Documents compile with `tectonic` when it and poppler are installed (the cover letter uses
  `tectonic` as an `xelatex` stand-in when `xelatex` is missing). Without them, or with
  `--compile injected`, an injected compiler writes marked stand-in PDFs and the summary says
  `injected`.
- `--live-smoke` is opt-in and does nothing here: live trials need an LLM agent, a real Chrome on
  `CDP_URL` and a real mailbox, so they never run in CI. The offline harness cannot see live ATS
  DOM changes or whether a model follows the prompts.

### Fresh clone checklist

1. Install the prerequisites first: `tectonic` and poppler (`brew install tectonic poppler`),
   `xelatex` for cover letters, bun for the portal CLIs (same order as the Quickstart and
   [SETUP-PROMPT.md](SETUP-PROMPT.md)).
2. `./setup.sh` (creates the gitignored `config/profile.json`, `.env` and tracker CSVs from the
   templates; no tracked file needs editing).
3. Fill `config/profile.json` with `/setup`, then `python3 scripts/verify_readiness.py` must end
   with `Framework is ready.` (its `Profile completeness` line fails while example placeholders
   remain; it only warns when the profile does not exist yet).

CI also compiles `cv/main_example.tex` (lualatex) and `cover_letters/cover_example.tex` (xelatex)
in `.github/docker/latex-smoke.Dockerfile` on `texlive/texlive:latest` and `debian:bookworm`, and
runs a `tectonic --only-cached` smoke on a hydrated synthetic `ats_clean` CV.

---

## License

MIT License.
