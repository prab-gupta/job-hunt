"""U4 / R4, R5, R6: skill docs, AGENTS.md and the CV template describe the one doc_gate contract."""
from __future__ import annotations

import unittest
from pathlib import Path

REPO = Path(__file__).resolve().parent.parent
SKILLS = REPO / ".agents/skills"
JAA = SKILLS / "job-application-assistant"


def read(rel):
    return (REPO / rel).read_text(encoding="utf-8") if not isinstance(rel, Path) else rel.read_text(encoding="utf-8")


class Guidance(unittest.TestCase):
    def test_no_strict_two_page_cv_rule_left(self):
        for path in (REPO / "AGENTS.md", JAA / "05-cv-templates.md", SKILLS / "needs-you-drainer/SKILL.md"):
            text = read(path).lower()
            self.assertNotIn("strictly 2 pages", text, path)
            self.assertNotIn("must show 2 pages", text, path)
        self.assertIn("cv_expected_pages", read(REPO / "AGENTS.md"))

    def test_cv_guide_uses_generator_and_gate(self):
        text = read(JAA / "05-cv-templates.md")
        for needle in ("generate_canonical_cv.py --tailoring", "tools/doc_gate.py", "cv_expected_pages",
                       "0.78", "0.18"):
            self.assertIn(needle, text)
        self.assertNotIn("\\usepackage{lmodern}", text)

    def test_cover_letter_guide_uses_locked_down_xelatex(self):
        text = read(JAA / "06-cover-letter-templates.md")
        for needle in ("-no-shell-escape", "openin_any=p", "tools/doc_gate.py cover", "Raleway-Medium"):
            self.assertIn(needle, text)

    def test_skills_point_at_doc_gate(self):
        for rel in ("tailor-resume/SKILL.md", "cover-letter/SKILL.md"):
            self.assertIn("tools/doc_gate.py", read(SKILLS / rel), rel)
        self.assertIn("tools/doc_gate.py", read(JAA / "10-ats-tailored-resume.md"))

    def test_cover_letter_whenever_a_field_exists(self):
        text = read(SKILLS / "apply/SKILL.md")
        self.assertNotIn("only if the form requires one", text)
        self.assertIn("required or optional", text)
        self.assertIn("required or optional", read(JAA / "06-cover-letter-templates.md"))

    def test_apply_command_compiles_cv_with_tectonic(self):
        text = read(REPO / ".claude/commands/apply.md")
        self.assertNotIn("lualatex -interaction", text)
        self.assertIn("tools/doc_gate.py", text)

    def test_template_is_unicode_and_photo_ready(self):
        text = read(REPO / "templates/cv/ats_clean/template.tex")
        self.assertIn("\\usepackage{fontspec}", text)
        self.assertNotIn("[T1]{fontenc}", text)  # T1 + lmodern drops the euro sign under tectonic
        for needle in ("[PHOTO_BLOCK]", "[HEADER_WIDTH]", "[CONTACT_LINE]", "[EXPERIENCE_ITEMS]"):
            self.assertIn(needle, text)


if __name__ == "__main__":
    unittest.main()
