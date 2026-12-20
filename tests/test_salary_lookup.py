"""salary_lookup.py: name normalization, fuzzy matching, data validation (R15; CHANGELOG #356)."""
from __future__ import annotations

import contextlib
import io
import json
import sys
import tempfile
import unittest
from pathlib import Path
from unittest import mock

REPO = Path(__file__).resolve().parent.parent
if str(REPO) not in sys.path:
    sys.path.insert(0, str(REPO))

import salary_lookup as sl  # noqa: E402

DATA = {
    "metadata": {"index_baseline": 100, "index_label": "Index"},
    "companies": [
        {"company": "Novo Nordisk A/S", "city": "Bagsværd",
         "categories": {"all_employees": {"count": 500, "index": 108.5}}},
        {"company": "Ørsted A/S", "city": "Fredericia", "categories": {"engineering": {"count": 40, "index": 104}}},
        {"company": "Arla Foods A.M.B.A.", "city": "Viby J", "categories": {}},
        {"company": "Netcompany Group", "city": "København", "categories": {}},
    ],
}


class Normalize(unittest.TestCase):
    def test_dotted_amba_suffix_is_stripped(self):  # #356: the trailing-dot pattern used to be dead code
        self.assertEqual(sl.normalize("Arla Foods A.M.B.A."), sl.normalize("Arla Foods amba"))
        self.assertEqual(sl.normalize("Arla Foods A.M.B.A"), "arlafoods")
        self.assertEqual(sl.match_score("Arla Foods amba", "Arla Foods A.M.B.A."), 100)

    def test_legal_suffixes_and_noise(self):
        for raw in ("Novo Nordisk A/S", "Novo Nordisk ApS", "Novo Nordisk (VG)", "Novo Nordisk Denmark",
                    "Novo Nordisk, Kalundborg site"):
            self.assertEqual(sl.normalize(raw), "novonordisk", raw)

    def test_nordic_spelling_variants_match(self):
        self.assertEqual(sl.anglicize("Ørsted"), "orsted")
        self.assertEqual(sl.match_score("Orsted", "Ørsted A/S"), 85)


class Search(unittest.TestCase):
    def test_exact_and_partial_ranking(self):
        names = [e["company"] for e in sl.search_company(DATA, "Novo Nordisk")]
        self.assertEqual(names[0], "Novo Nordisk A/S")
        self.assertEqual([e["company"] for e in sl.search_company(DATA, "Netcompany")], ["Netcompany Group"])

    def test_city_filter_is_accent_insensitive(self):
        self.assertEqual(len(sl.search_company(DATA, "Netcompany", city="Kobenhavn")), 1)
        self.assertEqual(sl.search_company(DATA, "Netcompany", city="Aarhus"), [])

    def test_short_query_does_not_match_inside_unrelated_names(self):
        self.assertEqual(sl.search_company(DATA, "ost"), [])

    def test_no_match(self):
        self.assertEqual(sl.search_company(DATA, "Totally Unknown Corp"), [])


class Validation(unittest.TestCase):
    def test_clean_data_has_no_issues(self):
        self.assertEqual(sl.collect_validation_issues(DATA), ([], []))

    def test_shape_errors_and_duplicate_warning(self):
        bad = {"companies": [{"company": ""}, {"company": "X", "categories": {"a": 5}},
                             {"company": "Y", "categories": {"a": {"count": "many"}}},
                             {"company": "Dup"}, {"company": "dup"}]}
        errors, warnings = sl.collect_validation_issues(bad)
        self.assertEqual(len(errors), 3, errors)
        self.assertTrue(any("Duplicate company name" in w for w in warnings))
        self.assertEqual(sl.collect_validation_issues([])[0], ["top-level JSON value must be an object"])

    def test_format_entry_survives_zero_baseline(self):
        text = sl.format_entry(DATA["companies"][0], {"index_baseline": 0})
        self.assertIn("108.5", text)


class Cli(unittest.TestCase):
    def run_cli(self, data_file: Path, *argv):
        out, err = io.StringIO(), io.StringIO()
        with mock.patch.object(sl, "DATA_FILE", data_file), mock.patch.object(sys, "argv", ["salary_lookup.py", *argv]), \
                contextlib.redirect_stdout(out), contextlib.redirect_stderr(err):
            try:
                sl.main()
                code = 0
            except SystemExit as exc:
                code = exc.code
        return code, out.getvalue(), err.getvalue()

    def test_missing_data_file_explains_setup(self):
        with tempfile.TemporaryDirectory() as tmp:
            code, _, err = self.run_cli(Path(tmp) / "salary_data.json", "Novo")
        self.assertEqual(code, 1)
        self.assertIn("salary_data.json not found", err)
        self.assertIn("tools/README_SALARY_TOOL.md", err)

    def test_json_lookup_and_validate(self):
        with tempfile.TemporaryDirectory() as tmp:
            path = Path(tmp) / "salary_data.json"
            path.write_text(json.dumps(DATA), encoding="utf-8")
            code, out, _ = self.run_cli(path, "Ørsted", "--json")
            self.assertEqual(code, 0)
            self.assertEqual(json.loads(out)[0]["company"], "Ørsted A/S")
            code, out, _ = self.run_cli(path, "--validate")
            self.assertEqual(code, 0)
            self.assertIn("OK - no issues found.", out)
            path.write_text("{not json", encoding="utf-8")
            code, _, err = self.run_cli(path, "Novo")
            self.assertEqual(code, 1)
            self.assertIn("invalid JSON", err)


if __name__ == "__main__":
    unittest.main()
