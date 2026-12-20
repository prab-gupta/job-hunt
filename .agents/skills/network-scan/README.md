# Network Scan Skill

Scan your LinkedIn contacts' companies for job openings that match your profile. Instead of waiting for jobs to appear on search engines, start from your network.

## Features

- Network-first: shows which contact to reach out to at each company
- Careers page cache: first run builds it, later runs are fast
- Hard gates (`tools/hard_gates.py`) and fit scoring (`.agents/skills/job-application-assistant/04-job-evaluation.md`)
- ATS support: Greenhouse, Lever, Workday, Ashby, SmartRecruiters, Workable and direct careers pages

## Prerequisites

1. `config/profile.json` (run `/setup` if missing)
2. `documents/linkedin-contacts.csv` (gitignored LinkedIn contacts export)
3. Chrome running with remote debugging at `CDP_URL`; one session at a time via `tools/browser_guard.py`

## Usage

```
network-scan
network-scan 50
network-scan all
```

## File Structure

```
network-scan/
├── SKILL.md
├── README.md
└── scripts/
    ├── resolve-careers.md
    └── evaluate-company.md
```

Local data (gitignored): `documents/linkedin-contacts.csv`, `documents/company-careers.json`, `documents/applications/<company>_<role>/`.

## How It Works

1. Parse contacts and extract unique companies
2. Resolve careers pages with WebSearch (cached 7 days)
3. Sequentially browse careers pages in the single existing Chrome
4. Sanitize postings, apply hard gates, score fit
5. Record matches in the tracker as `needs_you` / `other` and present them with your contact

## Careers Cache

`documents/company-careers.json` entries expire after 7 days. Types: `direct`, `greenhouse`, `lever`, `workday`, `ashby`, `smartrecruiters`, `workable`, `not_found`. Tell the agent to fix an entry ("careers page for Acme is acme.com/jobs") or skip a company ("skip Google").

## Troubleshooting

- "No LinkedIn contacts found": save your export as `documents/linkedin-contacts.csv`.
- Careers pages not resolving: some small companies have no public careers page.
- Too many companies: start smaller (`network-scan 10`).
- Stale results: delete `documents/company-careers.json` to force a refresh.
