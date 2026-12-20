# Autonomous AI Job Search Framework

*A production-grade, multi-agent autonomous job search and application engine.*

---

## Overview

This repository turns AI agents into an end-to-end autonomous job application engine. It handles role discovery across global and local portals, evaluates fit, generates tailored ATS-compliant LaTeX CVs and cover letters, automates browser submissions via Chrome DevTools Protocol (CDP), and audits confirmation emails via Gmail MCP.

```
+-------------+     +-------------------+     +-------------------------+
|   /scrape   | --> |     Evaluation    | --> |    Tailored LaTeX CV    |
| (Portal CLI)|     | (Fit Score 0-100) |     |  (Tectonic, 2-page ATS) |
+-------------+     +-------------------+     +-------------------------+
                                                           |
                                                           v
+-------------+     +-------------------+     +-------------------------+
| Gmail Audit | <-- |  Tracker FastMCP  | <-- |    Browser Submissions  |
| (Gmail MCP) |     | (Dedupe & Claims) |     | (CDP Port 9222 / 9223)  |
+-------------+     +-------------------+     +-------------------------+
```

---

## Key Features

1. **Autonomous Multi-Agent Architecture**:
   - `sweeper`: Discovers matching roles and stages them into the tracker without applying.
   - `needs-you-drainer`: Works through login/account-required portals, registers with a secure shared password, and navigates complex ATS forms.
   - `apply-auditor`: Verifies submitted status exclusively through official Gmail confirmation receipts.
   - `tracker-keeper`: Guarantees atomic deduplication, URL normalization, and CSV sync.
   - `coordinator`: Orchestrates agents to prevent collision.
2. **Deterministic FastMCP Tracker Server**:
   - Built on standard library Python (`mcp/tracker-server/server.py`) with 0 external dependencies.
   - Automated locking (`loop/.applications.lock`), session claim leasing, and status transitions.
3. **CDP & Chrome Automation**:
   - Native integration with existing running Chrome via Chrome DevTools Protocol (`127.0.0.1:9222`).
   - Automated handling of file upload dialogs, multi-step ATS flows (Workday, Greenhouse, Lever, Ashby, LinkedIn EasyApply).
4. **Bespoke LaTeX CV Generation**:
   - 100% hallucination-free tailoring using baseline templates (`tectonic` compiler).
   - Strict 2-page constraint enforcement via `pdfinfo`.
   - Automated negative checks for forbidden claims and facts.
5. **Zero Data Leakage & Supply-Chain Guards**:
   - Strict `.gitignore` prevents committing personal data, generated PDFs, or credentials.
   - Built-in supply-chain guard verification (`tools/security_guards.py`).

---

## 5-Minute Quickstart

### 1. Prerequisites

- **Python 3.11+**
- **Node.js** (or **Bun**)
- **Tectonic** (LaTeX engine):
  ```bash
  brew install tectonic poppler
  ```

### 2. Setup

Clone the repository and run the setup script:

```bash
git clone https://github.com/<owner>/job-hunt.git
cd job-hunt
./setup.sh
```

`setup.sh` will:
- Check required system binaries (python3, tectonic, xelatex, pdfinfo).
- Initialize `.env` from `config/.env.example`.
- Initialize `config/profile.json` from `config/profile.example.json`.
- Initialize `applications.csv` (plus the `data/csvs/` and `loop/` copies) from `templates/applications_template.csv`.
- Install search CLI dependencies.

### 3. Configure Candidate Profile & Secrets

1. Edit `.env` with your settings:
   ```bash
   CDP_URL=http://127.0.0.1:9222
   JOBS_ACCOUNT_PASSWORD=YourSecureSharedPassword123!
   CANDIDATE_EMAIL=you@example.com
   ```
2. Edit `config/profile.json` (or run `/setup` inside Claude Code) with your personal work history, target roles, education, and salary bounds.

### 4. Start Remote Chrome

Launch your daily Chrome browser with remote debugging enabled:

```bash
# macOS
/Applications/Google\ Chrome.app/Contents/MacOS/Google\ Chrome --remote-debugging-port=9222

# Linux
google-chrome --remote-debugging-port=9222
```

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

### Autonomous Daemon Pipeline

Run the tracker MCP server:

```bash
python3 mcp/tracker-server/server.py
```

The server exposes tools for agents (`stats`, `search_rows`, `next_needs_you`, `add_row`, `update_row`, `release_claim`, `regenerate_needs_you`, `sync_paths`).

---

## Directory Structure

```
├── .github/                 # CI workflow, LaTeX smoke Dockerfile, upstream won't-port list
├── .agents/skills/          # Portable search CLI skills (jobindex, freehire, linkedin, etc.)
├── .claude/
│   ├── commands/            # Slash command definitions (/apply, /scrape, /setup, etc.)
│   └── skills/              # Agent skills and methodology
├── config/
│   ├── .env.example         # Environment template (CDP, passwords, email)
│   └── profile.example.json # Structured candidate facts and forbidden claim rules
├── cv/
│   └── main_example.tex     # Baseline ATS moderncv template
├── cover_letters/
│   ├── cover.cls            # XeLaTeX cover letter document class
│   └── cover_example.tex    # Baseline cover letter template
├── mcp/
│   └── tracker-server/      # FastMCP stdlib Python application tracker server
├── scripts/
│   ├── apply_easy_apply.js  # LinkedIn EasyApply automation via CDP
│   ├── generate_canonical_cv.py # Renders an AI-tailored CV from config/profile.json, then runs doc_gate
│   └── verify_readiness.py  # Health check & test runner
├── templates/
│   ├── applications_template.csv # Empty tracker schema
│   └── cv/ats_clean/        # ATS CV skeleton (tectonic, optional photo)
├── tests/                   # Root unittest suite; tests/harness/ = offline headless trials
├── tools/
│   ├── doc_gate.py          # CV/cover-letter fact, LaTeX, font and page gate; mints gate receipts
│   ├── verify_pdf.py        # Page count + UTF-8 text-layer check
│   └── security_guards.py   # Supply-chain and personal data leak guards
├── AGENTS.md                # Multi-agent operating guidelines
├── AGENT-INSTRUCTIONS.md    # Agent instruction contract & status specifications
├── setup.sh                 # 1-step installation script
└── README.md                # Documentation
```

---

## Testing & Quality Assurance

One offline suite gates every release, locally and in CI (`.github/workflows/ci.yml`).
It needs no API keys, no LLM and no network: the ATS and the mailbox are local mocks.

```bash
python3 tools/security_guards.py                 # tracked-file PII/secret scan, hooks, MCP + .gitignore rules
python3 tools/lint_skills.py                     # skill frontmatter, .agents/.claude copy parity, markdown links
python3 tools/check_framework_version.py         # methodology edits bump framework_version
python3 -m unittest discover -s mcp/tracker-server -p 'test_*.py'   # tracker MCP rules and receipts
python3 -m unittest discover -s tests            # root tests, doc/browser/posting gates, harness tests
node --test tests/apply_easy_apply.test.js       # Easy Apply upload guard
python3 tests/harness/run_trials.py --trials 3   # headless trials (below)
(cd .agents/skills/linkedin-search/cli && bun run typecheck && bun run test)   # repeat for each *-search CLI
python3 scripts/verify_readiness.py              # all of the Python gates above in one pass, with tool checks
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
  unescaped `%`, 1-page CV, 2-page cover letter, missing `https://`, saved OTP, held CDP lease,
  broken hidden-text guard); the run must then fail.
- Documents compile with `tectonic` when it and poppler are installed (the cover letter uses
  `tectonic` as an `xelatex` stand-in when `xelatex` is missing). Without them, or with
  `--compile injected`, an injected compiler writes marked stand-in PDFs and the summary says
  `injected`.
- `--live-smoke` is opt-in and does nothing here: live trials need an LLM agent, a real Chrome on
  `CDP_URL` and a real mailbox, so they never run in CI. The offline harness cannot see live ATS
  DOM changes or whether a model follows the prompts.

### Fresh clone checklist

1. `./setup.sh` (creates the gitignored `config/profile.json`, `.env` and tracker CSVs from the
   templates; no tracked file needs editing).
2. Install `tectonic` and poppler (`brew install tectonic poppler`); `xelatex` for cover letters.
3. `python3 scripts/verify_readiness.py` must end with `Framework is ready.`

CI also compiles `cv/main_example.tex` (lualatex) and `cover_letters/cover_example.tex` (xelatex)
in `.github/docker/latex-smoke.Dockerfile` on `texlive/texlive:latest` and `debian:bookworm`, and
runs a `tectonic --only-cached` smoke on a hydrated synthetic `ats_clean` CV.

---

## License

MIT License.
