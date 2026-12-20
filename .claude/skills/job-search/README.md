# Job Search Skill

Searches [hiring.cafe](https://hiring.cafe) through the existing Chrome, scores listings, and records worthwhile roles in the tracker.

## Features

- Search terms from `target_tracks` in `config/profile.json`, or from your keywords
- Hard gates (`tools/hard_gates.py`) and fit scoring (`.agents/skills/job-application-assistant/04-job-evaluation.md`)
- Dedup through the tracker MCP `search_rows` / `add_row`
- Posting text sanitized with `tools/posting_guard.py` before any evaluation

## Prerequisites

1. `config/profile.json` (run `/setup` if missing)
2. Chrome running with remote debugging at `CDP_URL` (default `127.0.0.1:9222`); one session at a time via `tools/browser_guard.py`

## Usage

```
job-search
job-search AI infrastructure
```

## Files

```
job-search/
├── SKILL.md
├── README.md
├── assets/templates/
│   ├── job-entry.md          # Result table format
│   └── matching-rules.md     # Where matching preferences live
└── scripts/
    └── evaluate-jobs.md      # Job evaluation subagent
```

Per-job working files go in the gitignored `documents/applications/<company>_<role>/` (`<company>_<role>` lowercased, each run of non `[a-z0-9]` characters replaced by `_`, trimmed).

## Preferences

Matching preferences live in `config/profile.json`: `target_tracks`, `geo_preferences`, `hard_gates`, and the salary expectation. Policy and salary rules are in `AGENT-INSTRUCTIONS.md`.

## Tracker rows

Worthwhile roles are added as `needs_you` / `other`; rejected roles as `skipped` with a factual `not_a_fit: ...` note. Only the `apply-auditor` skill ever sets `submitted`.

## Troubleshooting

- Browser not responding: confirm Chrome is up at `CDP_URL`; do not launch a second one.
- No jobs found: try different terms and check the hard gates are not too strict.
