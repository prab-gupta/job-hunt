"""verify_readiness 'Profile completeness': placeholders and empty required sections fail."""
from __future__ import annotations

import copy
import importlib.util
import json
import tempfile
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
spec = importlib.util.spec_from_file_location("verify_readiness", ROOT / "scripts/verify_readiness.py")
vr = importlib.util.module_from_spec(spec)
spec.loader.exec_module(vr)
EXAMPLE = json.loads((ROOT / "config/profile.example.json").read_text(encoding="utf-8"))


def real_profile() -> dict:
    p = copy.deepcopy(EXAMPLE)
    p["candidate"].update(name="Avery Synthwell", email="avery@example.org", phone="+45 5550 0000",
                          location="Aarhus, Denmark", linkedin="https://www.linkedin.com/in/avery-s",
                          github="https://github.com/avery-s", work_authorization="EU citizen")
    p["candidate_email"] = "avery@example.org"
    p["career_summary_defaults"] = ["Builds things."]
    p["hard_gates"]["excluded_terms"] = ["COBOL"]
    p["forbidden_claims"] = ["Rust in production"]
    p["canonical_employers"] = ["Lumen Fixture Labs"]
    p["experience"] = [{"title": "Software Engineer", "company": "Lumen Fixture Labs", "location": "Aarhus",
                        "start": "2022-01", "end": "Present", "bullets": ["Shipped a router."]}]
    p["education"] = [{"degree": "BSc Computer Science", "institution": "Aarhus University",
                       "start": "2016", "end": "2020", "topics": "Compilers"}]
    return p


class ProfileCompleteness(unittest.TestCase):
    def check(self, profile):
        with tempfile.TemporaryDirectory() as tmp:
            path = Path(tmp) / "profile.json"
            if profile is not None:
                path.write_text(profile if isinstance(profile, str) else json.dumps(profile), encoding="utf-8")
            return vr.test_profile_completeness(path)

    def test_missing_profile_is_a_warning_not_a_failure(self):
        ok, msg = self.check(None)
        self.assertTrue(ok)
        self.assertIn("WARNING", msg)

    def test_example_copy_fails(self):
        ok, msg = self.check(copy.deepcopy(EXAMPLE))
        self.assertFalse(ok)
        self.assertIn("candidate.name", msg)

    def test_one_leftover_placeholder_fails(self):
        p = real_profile()
        p["experience"].append(copy.deepcopy(EXAMPLE["experience"][1]))
        ok, msg = self.check(p)
        self.assertFalse(ok)
        self.assertIn("experience[1].company", msg)

    def test_empty_required_sections_fail(self):
        for path in ("experience", "languages", "hard_gates", "geo_preferences"):
            p = real_profile()
            if path == "languages":
                p["candidate"]["languages"] = []
            else:
                p[path] = [] if path == "experience" else {}
            ok, msg = self.check(p)
            self.assertFalse(ok, path)
            self.assertIn("empty", msg)

    def test_invalid_json_fails(self):
        ok, _ = self.check("{not json")
        self.assertFalse(ok)

    def test_filled_profile_passes_even_with_shared_generic_values(self):
        ok, msg = self.check(real_profile())  # keeps example title, degree, languages, tracks, geo
        self.assertTrue(ok, msg)
        self.assertNotIn("WARNING", msg)

    def test_optional_runner_status_never_blocks_fresh_clone(self):
        with tempfile.TemporaryDirectory() as tmp:
            ok, msg = vr.test_runner_optional_status(Path(tmp))
            self.assertTrue(ok)
            self.assertIn("optional", msg)

    def test_no_hardcoded_test_counts_in_readiness_script(self):
        src = (ROOT / "scripts/verify_readiness.py").read_text(encoding="utf-8")
        self.assertNotRegex(src, r"\b\d+/\d+\s+tests?\b")


if __name__ == "__main__":
    unittest.main()
