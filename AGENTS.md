---
framework_version: 1.3.0
---

# Agent Guidelines: AI Job Search

This workspace is structured to manage job search activities, scraper tools, CVs, cover letters, and interview preparation.

## Thin-Pointer Design (Single Source of Truth)

To prevent duplication and configuration drift across different AI agent frameworks (Claude Code, Google Antigravity, Codex, Cursor, Gemini CLI, etc.), this workspace uses a unified thin-pointer design. All agent runtimes should load the canonical specifications and candidate profiles from the files and directories below:

1. **Personal Candidate Profile:**
   - Candidate facts live in the gitignored `config/profile.json` (written by `/setup` or `setup.sh`); policy, salary and availability rules are in [AGENT-INSTRUCTIONS.md](AGENT-INSTRUCTIONS.md). The methodology files `01-*.md` to `10-*.md` live under [.agents/skills/job-application-assistant/](.agents/skills/job-application-assistant/).
2. **Canonical Skill Root (`.agents/skills/`):**
   - [.agents/skills/](.agents/skills/) is the canonical, cross-IDE skill root (Claude Code, Antigravity, Cursor, Codex). Every skill and the six portal search CLIs are edited there and only there.
   - [.claude/skills/](.claude/skills/) holds parity-checked real copies (never symlinks, which break on Windows and zip downloads). After editing, run `python3 tools/sync_skills.py`; `python3 tools/lint_skills.py` fails on any drift.
   - Slash-command workflows live in [.claude/commands/](.claude/commands/). Do not duplicate these rules elsewhere.
3. **IDE Manifests:**
   - `.claude-plugin/plugin.json` (Claude Code plugin), `.mcp.json` (project MCP), `.cursor/mcp.json` and `.cursor/rules/skill-routing.mdc` (Cursor). MCP servers and hooks are pinned by `tools/security_guards.py`: add a server or command there in the same PR, and keep all three MCP manifests in sync.
4. **Portal Search Skills:**
   - Job-portal search CLIs live under `.agents/skills/*-search/` in the portable Agent Skills format (with a `SKILL.md` per portal). The `/scrape` workflow in [.agents/skills/job-scraper/](.agents/skills/job-scraper/) orchestrates them.
5. **Readiness:**
   - `python3 scripts/verify_readiness.py` runs the security guards, skill lint, framework-version check and tests in one pass.

## Browser Agent Execution Rules
When using browser subagents via `mcp_chrome_devtools` to automate application portals:
1. **Never run browser agents in parallel.** Attempting to spawn multiple browser subagents simultaneously triggers Chrome's CDP "Allow remote debugging?" popup multiple times and severely locks the websocket. They must be executed strictly **sequentially**.
2. **Form Autofill Reliability:** External systems like Workday and YC will reject forms unless exact constraints are met. Master profiles and agents must be instructed to:
   - Provide LinkedIn/GitHub URLs strictly with the `https://` prefix (e.g., `https://www.linkedin.com/in/...`).
   - Never leave required text-area fields blank.
   - Pause for CAPTCHAs ("I am human") and notify the user to resolve them before clicking Submit.
3. **Existing Chrome Server Only (CDP_URL / 127.0.0.1:9222)**: Always attach strictly to the existing running Chrome instance at configured `CDP_URL` (default `127.0.0.1:9222`) via Chrome DevTools MCP. Never launch a new Chrome process, open a new browser window, or spawn detached headless browser sessions.

## Parallel Generation and Robust Extraction
When generating multiple CVs/Cover Letters for a batch of jobs:
1. **Parallel Drafting:** Spawn `research` subagents in parallel to fetch job requirements, apply templates, and generate raw LaTeX code.
2. **Robust Extraction:** Do not use fragile `bash` or `awk` scripts to pull LaTeX from the `transcript_full.jsonl` logs. Since JSON encodes newlines as `\n`, use a robust `python` or Node script to `json.loads()` the transcript, locate the `PLANNER_RESPONSE` steps containing `send_message`, and extract the `Message` string using `re.findall()`.
3. **Mandatory PDF Compilation:** Always compile generated LaTeX CVs and Cover Letters to PDF immediately upon extraction: through `tools/doc_gate.py` (CVs: `tectonic --untrusted`; cover letters: `xelatex -no-shell-escape` with `openin_any=p` from `cover_letters/`, because `cover.cls` needs fontspec and its Raleway fonts). Do not use a blanket `pdflatex`. The gate enforces page counts: a CV must have a page count listed in `cv_expected_pages` in `config/profile.json` (default `[1, 2]`; never pad a CV with invented history to reach 2 pages), a cover letter exactly 1 page.

## Non-Negotiable AI-in-the-Loop Application Rule
Every single job application MUST follow this strict 4-step sequence:
1. **Read the JD**: Read and evaluate the target job description for its specific technical requirements, architecture, and responsibilities.
2. **AI Makes a Curated CV**: Curate a bespoke LaTeX CV using candidate instructions (tailoring 3 Career Summary bullets and emphasizing matching technical skills in `cv/main_<Company>_<Role>.tex`), by writing a tailoring JSON for this posting and running `python3 scripts/generate_canonical_cv.py --tailoring <file>.json`. It hydrates `templates/cv/ats_clean/template.tex` from `config/profile.json` (employers, titles and dates frozen), compiles with `tectonic`, and runs `tools/doc_gate.py`, which mints the gate receipt the tracker needs. If the form exposes a cover-letter field (required or optional), also write a 1-page cover letter and pass it through `python3 tools/doc_gate.py cover ...`.
3. **Uploads a New PDF**: Stage the freshly compiled bespoke PDF that passed `doc_gate` and upload it into the application form (never fall back to a generic default or uncurated CV).
4. **Applies & Audits**: Complete screening fields with domain understanding, submit the application, verify confirmation via Gmail MCP, and record into `loop/applications.csv` and `data/csvs/applications.csv`.



## Automated Email Verification & Final Confirmation (Gmail MCP)
The lazy-loaded Gmail MCP server (`ServerName: "gmail"`) is connected and must be used for email automation:
1. **Verification & Security Codes**: When any job portal sends a security code or verification PIN to the candidate email (`CANDIDATE_EMAIL` / `profile.json`), **never prompt the user**. Immediately call `call_mcp_tool(ServerName="gmail", ToolName="list_messages", Arguments={"q": "security code OR verification code", "maxResults": 3})`, retrieve the snippet with `get_message`, parse the code, and enter it into the form.
2. **Mandatory Final Step (Confirmation Audit)**: For every submitted application, the **mandatory final step** before marking the role complete is checking Gmail MCP for the official confirmation email (e.g. `q: "<Company>"`), extracting confirmation timestamp/subject, and recording in `loop/applications.csv` and `data/csvs/applications.csv`.
