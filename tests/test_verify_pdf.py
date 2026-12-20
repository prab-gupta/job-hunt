"""U4 / R5: tools/verify_pdf.py reads UTF-8 text and accepts a set of allowed page counts."""
from __future__ import annotations

import shutil
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path
from unittest import mock

REPO = Path(__file__).resolve().parent.parent
if str(REPO / "tools") not in sys.path:
    sys.path.insert(0, str(REPO / "tools"))

import verify_pdf  # noqa: E402


class Commands(unittest.TestCase):
    def test_pdftotext_forces_utf8(self):
        calls = []

        def run(cmd, **kw):
            calls.append((cmd, kw))
            out = "Pages: 1\n" if cmd[0] == "pdfinfo" else "Zoë Ångström €2M"
            return subprocess.CompletedProcess(cmd, 0, out, "")

        with tempfile.NamedTemporaryFile(suffix=".pdf") as pdf, mock.patch.object(verify_pdf.subprocess, "run", run):
            verify_pdf.verify_pdf(pdf.name, 1, required_text=["Zoë Ångström"])
        text_cmd, kw = next(c for c in calls if c[0][0] == "pdftotext")
        self.assertEqual(text_cmd[text_cmd.index("-enc") + 1], "UTF-8")
        self.assertEqual(kw.get("encoding"), "utf-8")


class Pages(unittest.TestCase):
    def check(self, pages, expected):
        def run_tool(cmd):
            return f"Pages: {pages}\n" if cmd[0] == "pdfinfo" else "text"
        with tempfile.NamedTemporaryFile(suffix=".pdf") as pdf, mock.patch.object(verify_pdf, "run_tool", run_tool):
            verify_pdf.verify_pdf(pdf.name, expected)

    def test_int_and_collection(self):
        self.check(2, 2)
        self.check(1, [1, 2])
        self.check(2, {1, 2})
        for pages, expected in ((1, 2), (3, [1, 2]), (2, [1])):
            with self.assertRaises(verify_pdf.VerificationError):
                self.check(pages, expected)

    def test_cli_repeatable_pages(self):
        args = verify_pdf.build_parser().parse_args(["x.pdf", "--pages", "1", "--pages", "2"])
        self.assertEqual(args.pages, [1, 2])


@unittest.skipUnless(shutil.which("tectonic") and shutil.which("pdfinfo") and shutil.which("pdftotext"),
                     "tectonic and poppler are required to build a real PDF")
class RealPdf(unittest.TestCase):
    def test_non_ascii_text_survives(self):
        with tempfile.TemporaryDirectory() as tmp:
            tex = Path(tmp) / "n.tex"
            tex.write_text("\\documentclass{article}\\usepackage{fontspec}\\begin{document}"
                           "Zoë Ångström cut latency by 40\\% \\& saved €2M\\end{document}\n", encoding="utf-8")
            subprocess.run(["tectonic", "--untrusted", str(tex)], check=True, capture_output=True)
            verify_pdf.verify_pdf(tex.with_suffix(".pdf"), [1],
                                  required_text=["Zoë Ångström", "cut latency by 40% & saved €2M"])


if __name__ == "__main__":
    unittest.main()
