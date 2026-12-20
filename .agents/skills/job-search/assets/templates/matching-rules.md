# Job Matching Rules

Matching preferences are not kept in a separate file. They live in `config/profile.json`:

- Target roles: `target_tracks`
- Dealbreakers: `hard_gates.excluded_terms`, `hard_gates.excluded_stack`, `hard_gates.max_years`
- Location preferences: `geo_preferences.{tier1,tier2,tier3,open_to_relocation}`
- Salary: `candidate.salary_expectation` (policy in `AGENT-INSTRUCTIONS.md`)

Schema: `config/profile.example.json`. Edit via `/setup`.
