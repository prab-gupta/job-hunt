---
framework_version: 1.2.0
---

# Candidate Profile

<!-- Candidate facts live in the gitignored config/profile.json (written by /setup or setup.sh). -->
<!-- This tracked file holds placeholders and rules only. Never write real personal data here. -->

## Identity
- **Name:** (see `config/profile.json` -> `candidate.name`)
- **Location:** (see `candidate.location`)
- **Phone:** (see `candidate.phone`)
- **Email:** (see `candidate.email`)
- **LinkedIn:** (see `candidate.linkedin`, always with `https://`)
- **GitHub:** (see `candidate.github`, always with `https://`)
- **Status:** (see `config/profile.json`)
- **Constraints:** (see `geo_preferences` in `config/profile.json`)

### Languages
<!-- Every language you can work in professionally, with your honest level. Used by the
Language Gate in 04-job-evaluation.md and by job-scraper/search-queries.md's query-language
generation. Omit any language you don't actually work in - an undeclared language is treated as
a hard no, not a gap to smooth over. -->

| Language | Level | Notes |
|----------|-------|-------|
| [LANGUAGE] | [LEVEL, e.g. "Native" / "C2" / "B1/B2 (conversational)"] | [optional] |

## Education

| Degree | Period | Institution | Key Topics |
|--------|--------|-------------|------------|
| [DEGREE] | [YEARS] | [INSTITUTION] | [TOPICS] |

## Professional Experience

### [JOB_TITLE] - [COMPANY] ([START] - [END])
[LOCATION]
- [RESPONSIBILITY_OR_ACHIEVEMENT_1]
- [RESPONSIBILITY_OR_ACHIEVEMENT_2]
- [RESPONSIBILITY_OR_ACHIEVEMENT_3]

<!-- Add more roles as needed -->

## Independent Projects
<!-- Projects outside of employment: freelance, open source, personal -->
- **[PROJECT_NAME]**: [DESCRIPTION]

## Technical Skills

### Programming & ML
- **[LANGUAGE]** ([PROFICIENCY]): [FRAMEWORKS_AND_LIBRARIES]
- [OTHER_SKILLS]

### Domain Expertise
- [DOMAIN_1]
- [DOMAIN_2]

### Software & Tools
- [TOOL_LIST]

## Publications
<!-- List peer-reviewed publications, if any -->
1. [AUTHOR_LIST] ([YEAR]). [TITLE]. [JOURNAL]. [DOI_LINK]

## Awards
- [AWARD] - [EVENT] ([YEAR])

## References
- [NAME], [TITLE], [COMPANY] ([EMAIL], [PHONE])

More references available upon request.

### Form Auto-Fill Directives for AI Agents
When applying via web forms or using the `browser` subagent, you MUST follow these strict directives:
1. **LinkedIn URL Format**: Always enter the LinkedIn URL with the `https://` prefix exactly as stored in `candidate.linkedin` (it must start with `https://`). Many ATS systems (like YC, Workday) will reject the form if it does not begin with `https://`.
2. **Never Leave Required Fields Blank**: If a text area or field is marked as "Required" (e.g., "What interests you about [Company]?"), you MUST fill it out. Do not leave it blank. You can extract a relevant sentence from the tailored Cover Letter for that company to fill it.
3. **CAPTCHAs**: If a form has a CAPTCHA (like hCaptcha "I am human" or reCAPTCHA), pause immediately and notify the user to solve it manually, then wait for their go-ahead to click Submit.

4. **Referral / partner codes**: Only use a referral or tracking code if `config/profile.json` provides one. Otherwise leave the field empty or park the row.
