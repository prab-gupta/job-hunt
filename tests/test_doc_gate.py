"""U4 / R4, R5, R6, AE2: tools/doc_gate.py + scripts/generate_canonical_cv.py.

Everything except the *Real* classes runs with no TeX installed: compilation is
injected and poppler is faked through verify_pdf.run_tool.
"""
from __future__ import annotations

import contextlib
import hashlib
import importlib.util
import io
import json
import shutil
import subprocess
import sys
import tempfile
import unittest
from datetime import datetime, timedelta, timezone
from pathlib import Path
from unittest import mock

REPO = Path(__file__).resolve().parent.parent
for sub in ("tools", "scripts"):
    if str(REPO / sub) not in sys.path:
        sys.path.insert(0, str(REPO / sub))

import doc_gate  # noqa: E402
import generate_canonical_cv as gen  # noqa: E402
import verify_pdf  # noqa: E402

URL = "https://example.com/jobs/1"
EDGE = "Cut latency by 40% & saved €2M"
NAME = "Zoë Ångström"

PROFILE = {
    "candidate": {
        "name": NAME,
        "email": "zoe_a@example.com",
        "phone": "+39 000 000",
        "location": "Turin, Italy",
        "linkedin": "https://www.linkedin.com/in/zoe-a",
        "github": "https://github.com/zoe-a",
        "work_authorization": "EU citizen, no sponsorship needed",
        "languages": [{"language": "English", "level": "C2"}, {"language": "Italian", "level": "B2"}],
    },
    "photo_path": "",
    "cv_expected_pages": [1, 2],
    "experience": [
        {"title": "Software Engineer", "company": "Acme & Sons", "location": "Turin, Italy",
         "start": "2022-01", "end": "Present", "bullets": [EDGE + ".", "Built C# and Python_3 tooling."]},
        {"title": "Junior Developer", "company": "Startup Inc", "location": "Remote",
         "start": "2020-06", "end": "2021-12", "bullets": ["Delivered web features."]},
    ],
    "education": [{"degree": "BSc Computer Science", "institution": "Example University",
                   "start": "2016", "end": "2020", "topics": "Algorithms, Databases"}],
    "forbidden_claims": ["Kubernetes in production", "FastAPI"],
}

TAILORING = {
    "company": "Target Co",
    "role": "AI Engineer",
    "url": URL,
    "summary": [
        "Engineer shipping LLM tool-calling workflows for operations teams",
        "Builds Playwright automation with measurable wins: " + EDGE,
        "Works with product and support to deliver reliable integrations",
    ],
    "skills": {"AI & Automation": "MCP, Playwright, n8n", "Software": "Python, TypeScript, SQL"},
}

COVER_TEXT = f"{NAME} Dear Target Co Hiring Team, I am applying for the AI Engineer role."
CLEAN_LOG = "This is XeTeX\nOutput written on x.pdf (1 page).\n"


def fake_poppler(pages: int, text: str):
    def run_tool(command):
        if command[0] == "pdfinfo":
            return f"Title: x\nPages:          {pages}\n"
        return text
    return run_tool


def write_cover_tex(folder: Path, body: str = "I build reliable automation.") -> Path:
    shutil.copy(REPO / "cover_letters/cover.cls", folder / "cover.cls")
    tex = folder / "cover_Target_AIEngineer.tex"
    tex.write_text(
        "\\documentclass[]{cover}\n\\begin{document}\n"
        f"\\namesection{{}}{{{doc_gate.escape_latex(NAME)}}}{{zoe\\_a@example.com}}\n"
        "\\currentdate{\\today}\n\\lettercontent{Dear Target Co Hiring Team,}\n"
        "\\lettercontent{I am applying for the AI Engineer role.}\n"
        f"\\lettercontent{{{doc_gate.escape_latex(body)}}}\n"
        f"\\closing{{Kind regards,}}\n\\signature{{{doc_gate.escape_latex(NAME)}}}\n\\end{{document}}\n",
        encoding="utf-8",
    )
    return tex


class Escaping(unittest.TestCase):
    def test_every_special_character(self):
        cases = {
            "\\": "\\textbackslash{}", "{": "\\{", "}": "\\}", "~": "\\textasciitilde{}",
            "^": "\\textasciicircum{}", "%": "\\%", "&": "\\&", "$": "\\$", "#": "\\#", "_": "\\_",
        }
        for raw, want in cases.items():
            self.assertEqual(doc_gate.escape_latex(raw), want, raw)

    def test_edge_bullet_and_non_ascii(self):
        self.assertEqual(doc_gate.escape_latex(EDGE), "Cut latency by 40\\% \\& saved €2M")
        self.assertEqual(doc_gate.escape_latex(NAME), NAME)
        self.assertEqual(doc_gate.escape_latex("a\\b{c}"), "a\\textbackslash{}b\\{c\\}")


class Render(unittest.TestCase):
    def test_happy_path_hydrates_everything_and_passes_source_checks(self):
        tex = gen.render_cv(PROFILE, TAILORING)
        self.assertEqual(doc_gate.check_source(tex, PROFILE, "cv"), [])
        self.assertNotRegex(tex, r"\[[A-Z_]{3,}\]")
        for needle in (NAME, "Acme \\& Sons", "40\\% \\& saved €2M", "zoe\\_a@example.com",
                       "C\\# and Python\\_3", "EU citizen", "English (C2)", "Example University",
                       "\\textbf{AI \\& Automation} -- MCP, Playwright, n8n"):
            self.assertIn(needle, tex)
        self.assertNotIn("includegraphics", tex)
        self.assertIn("\\begin{minipage}[t]{0.98\\textwidth}", tex)

    def test_photo_minipages_only_when_photo_exists(self):
        with tempfile.TemporaryDirectory() as tmp:
            photo = Path(tmp) / "head shot.png"
            photo.write_bytes(b"png")
            profile = dict(PROFILE, photo_path=str(photo))
            tex = gen.render_cv(profile, TAILORING)
            self.assertIn("\\begin{minipage}[t]{0.78\\textwidth}", tex)
            self.assertIn("\\begin{minipage}[t]{0.18\\textwidth}", tex)
            self.assertIn(str(photo), tex)
            self.assertIn("\\end{minipage}%\n\\hfill\n\\begin{minipage}[t]{0.18\\textwidth}", tex)
            self.assertEqual(doc_gate.check_source(tex, profile, "cv"), [])
        missing = dict(PROFILE, photo_path="/nonexistent/photo.png")
        self.assertNotIn("includegraphics", gen.render_cv(missing, TAILORING))

    def test_unsafe_photo_path_is_refused(self):
        with tempfile.TemporaryDirectory() as tmp:
            photo = Path(tmp) / "a%b.png"
            photo.write_bytes(b"png")
            with self.assertRaises(ValueError):
                gen.render_cv(dict(PROFILE, photo_path=str(photo)), TAILORING)

    def test_tailoring_inputs_are_required(self):
        for bad in ({}, dict(TAILORING, summary=["one"]), dict(TAILORING, skills={}),
                    {k: v for k, v in TAILORING.items() if k != "role"}):
            with self.assertRaises(ValueError):
                gen.render_cv(PROFILE, bad)


class SourceViolations(unittest.TestCase):
    def setUp(self):
        self.tex = gen.render_cv(PROFILE, TAILORING)

    def assertRejected(self, tex, needle, profile=PROFILE, kind="cv"):
        errs = doc_gate.check_source(tex, profile, kind)
        self.assertTrue(any(needle in e for e in errs), f"expected {needle!r} in {errs}")

    def test_forbidden_claim(self):
        self.assertRejected(self.tex.replace("MCP, Playwright", "Kubernetes in\nproduction, MCP"), "forbidden claim")
        self.assertRejected(self.tex.replace("MCP, Playwright", "FastAPI, MCP"), "FastAPI")

    def test_modified_or_synthetic_employer(self):
        self.assertRejected(self.tex.replace("Acme \\& Sons", "Acme Corp"), "Acme Corp")
        self.assertRejected(self.tex.replace("Acme \\& Sons", "Acme Corp"), "missing")

    def test_title_and_date_drift(self):
        self.assertRejected(self.tex.replace("Junior Developer", "Senior Developer"), "Senior Developer")
        self.assertRejected(self.tex.replace("2020-06", "2019-06"), "2019-06")

    def test_unreplaced_placeholders(self):
        self.assertRejected(self.tex.replace("Example University", "[UNIVERSITY]"), "[UNIVERSITY]")
        self.assertRejected(self.tex.replace("Example University", "{[Your Name]}"), "placeholder")

    def test_banned_primitives(self):
        for snippet in ("\\input{/etc/passwd}", "\\include{x}", "\\openin5=x", "\\openout1=y", "\\read5 to\\x",
                        "\\write18{id}", "\\immediate", "\\catcode`\\@=11", "\\def\\x{1}", "\\let\\a\\b",
                        "\\csname input\\endcsname", "\\edef\\x{}", "^^5cinput"):
            self.assertRejected(self.tex.replace("\\end{document}", snippet + "\n\\end{document}"), "primitive")

    def test_package_file_io_is_banned(self):
        snippets = (
            "\\CatchFileDef{\\x}{/etc/passwd}{}", "\\CatchFileEdef\\x{a}{}",
            "\\begin{filecontents}{x.tex}\nhi\n\\end{filecontents}", "\\begin { filecontents* }[overwrite]{x}",
            "\\filecontents{x}", "\\includepdf[pages=-]{secret.pdf}", "\\includepdfmerge{a.pdf}",
            "\\csvreader{data.csv}{}{}", "\\csvautotabular{x.csv}", "\\DTLloaddb{db}{x.csv}",
            "\\DTLloadrawdb{db}{x.csv}", "\\DTLread{x}", "\\attachfile{~/.ssh/id_rsa}", "\\textattachfile{x}{y}",
            "\\embedfile{/etc/hosts}", "\\import{/etc/}{passwd}", "\\subimport{a/}{b}", "\\includefrom{a/}{b}",
            "\\subfile{x}", "\\subfileinclude{x}", "\\verbatiminput{/etc/passwd}",
        )
        for pkg in ("catchfile", "filecontents", "csvsimple", "csvsimple-l3", "datatool", "pdfpages",
                    "attachfile", "attachfile2", "embedfile", "subfiles"):
            snippets += (f"\\usepackage{{{pkg}}}", f"\\usepackage[opt]{{xcolor, {pkg}}}",
                         f"\\RequirePackage {{ {pkg} }}")
        for snippet in snippets:
            with self.subTest(snippet=snippet):
                self.assertTrue(doc_gate.find_banned_primitives(snippet), snippet)
                self.assertRejected(self.tex.replace("\\end{document}", snippet + "\n\\end{document}"), "primitive")

    def test_lookalikes_are_not_banned(self):
        tex = self.tex.replace("\\end{document}", "\\includegraphics{x}\\letterspace\\definecolor\n"
                               "\\usepackage{xcolor,graphicx,datetime2}\\usepackage[utf8]{inputenc}\\usepackage{import}\n"
                               "\\begin{itemize}\\end{itemize}\n\\end{document}")
        self.assertEqual([e for e in doc_gate.check_source(tex, PROFILE, "cv") if "primitive" in e], [])

    def test_unescaped_percent(self):
        self.assertRejected(self.tex.replace("40\\%", "40%"), "unescaped %")
        ok = "% a comment line\n\\end{minipage}%\n" + self.tex
        self.assertEqual([e for e in doc_gate.check_source(ok, PROFILE, "cv") if "%" in e], [])

    def test_photo_drop_and_blank_line(self):
        with tempfile.TemporaryDirectory() as tmp:
            photo = Path(tmp) / "p.png"
            photo.write_bytes(b"png")
            profile = dict(PROFILE, photo_path=str(photo))
            self.assertRejected(gen.render_cv(PROFILE, TAILORING), "photo", profile=profile)
            tex = gen.render_cv(profile, TAILORING)
            self.assertRejected(tex.replace("\\end{minipage}%\n\\hfill\n", "\\end{minipage}\n\n\\hfill\n"),
                                "blank line", profile=profile)

    def test_cover_letter_skips_frozen_roles_but_keeps_other_checks(self):
        with tempfile.TemporaryDirectory() as tmp:
            tex = write_cover_tex(Path(tmp)).read_text(encoding="utf-8")
        self.assertEqual(doc_gate.check_source(tex, PROFILE, "cover"), [])
        self.assertRejected(tex.replace("Dear", "[Hiring Manager] Dear"), "placeholder", kind="cover")
        self.assertRejected(tex.replace("automation", "FastAPI"), "FastAPI", kind="cover")

    def test_shipped_templates_use_no_banned_primitive(self):
        for rel in ("templates/cv/ats_clean/template.tex", "cover_letters/cover.cls", "cover_letters/cover_example.tex"):
            text = (REPO / rel).read_text(encoding="utf-8")
            self.assertEqual(doc_gate.find_banned_primitives(text), [], rel)


class LogScan(unittest.TestCase):
    def test_missing_fonts(self):
        raleway = '! Package fontspec Error: The font "Raleway-Medium" cannot be found.\n'
        self.assertTrue(any("Raleway-Medium" in e for e in doc_gate.check_log(raleway)))
        lost = 'Missing character: There is no € ("20AC) in font ec-lmr10!\n'
        self.assertTrue(doc_gate.check_log(lost))
        self.assertEqual(doc_gate.check_log(CLEAN_LOG), [])


class Gate(unittest.TestCase):
    def setUp(self):
        self._tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self._tmp.cleanup)
        self.root = Path(self._tmp.name)
        (self.root / "cv").mkdir()
        (self.root / "cover_letters").mkdir()

    def fake_compile(self, log=CLEAN_LOG):
        def compile_doc(tex_path, kind):
            pdf = Path(tex_path).with_suffix(".pdf")
            pdf.write_bytes(b"%PDF-1.7 " + Path(tex_path).read_bytes())
            return pdf, log
        return compile_doc

    def gate(self, tex_path, kind, pages, text, log=CLEAN_LOG, profile=PROFILE):
        with mock.patch.object(verify_pdf, "run_tool", fake_poppler(pages, text)):
            return doc_gate.run_gate(tex_path, kind, profile, url=URL, company="Target Co", role="AI Engineer",
                                     root=self.root, compiler=self.fake_compile(log))

    def write_cv(self):
        tex = self.root / "cv/main_TargetCo_AIEngineer.tex"
        tex.write_text(gen.render_cv(PROFILE, TAILORING), encoding="utf-8")
        return tex

    def cv_text(self):
        return f"{NAME} Acme & Sons Startup Inc {EDGE}"

    def test_happy_cv_mints_receipt(self):
        tex = self.write_cv()
        result = self.gate(tex, "cv", 2, self.cv_text())
        self.assertTrue(result["ok"], result["violations"])
        path = self.root / "loop/.gate-receipts" / f"{result['receipt_id']}.json"
        data = path.read_bytes()
        self.assertEqual(hashlib.sha256(data).hexdigest(), result["receipt_id"])
        body = json.loads(data)
        pdf = tex.with_suffix(".pdf")
        self.assertEqual(body["schema"], "gate-receipt/v1")
        self.assertEqual(body["gate"], "doc_gate")
        self.assertIs(body["ok"], True)
        self.assertEqual(body["artifact_path"], "cv/main_TargetCo_AIEngineer.pdf")
        self.assertEqual(body["artifact_sha256"], hashlib.sha256(pdf.read_bytes()).hexdigest())
        self.assertIsNotNone(datetime.fromisoformat(body["created_at"]).tzinfo)

    def test_page_rules(self):
        tex = self.write_cv()
        self.assertTrue(self.gate(tex, "cv", 1, self.cv_text())["ok"])  # default [1, 2]
        strict = dict(PROFILE, cv_expected_pages=[2])
        result = self.gate(tex, "cv", 1, self.cv_text(), profile=strict)
        self.assertFalse(result["ok"])
        self.assertTrue(any("page" in v for v in result["violations"]), result["violations"])
        self.assertFalse(self.gate(tex, "cv", 3, self.cv_text())["ok"])
        cover = write_cover_tex(self.root / "cover_letters")
        self.assertTrue(self.gate(cover, "cover", 1, COVER_TEXT)["ok"])
        two = self.gate(cover, "cover", 2, COVER_TEXT)
        self.assertFalse(two["ok"])
        self.assertTrue(any("page" in v for v in two["violations"]))

    def test_receipt_records_document_kind(self):
        cv = self.gate(self.write_cv(), "cv", 2, self.cv_text())
        cover = self.gate(write_cover_tex(self.root / "cover_letters"), "cover", 1, COVER_TEXT)
        for result, kind in ((cv, "cv"), (cover, "cover")):
            body = json.loads((self.root / "loop/.gate-receipts" / f"{result['receipt_id']}.json").read_text())
            self.assertEqual(body["kind"], kind)
        rid = doc_gate.write_receipt(self.root, True, None, URL, "Target Co", "AI Engineer", [],
                                     gate="validate_form_payload", artifact_sha256="0" * 64)
        self.assertNotIn("kind", json.loads((self.root / "loop/.gate-receipts" / f"{rid}.json").read_text()))

    def test_cover_letter_must_name_the_rows_company_and_role(self):
        cover = write_cover_tex(self.root / "cover_letters")
        wrong = self.gate(cover, "cover", 1, f"{NAME} Dear Other Corp Hiring Team, I am applying for the AI Engineer role.")
        self.assertFalse(wrong["ok"])
        self.assertTrue(any("company" in v and "Target Co" in v for v in wrong["violations"]), wrong["violations"])
        body = json.loads((self.root / "loop/.gate-receipts" / f"{wrong['receipt_id']}.json").read_text())
        self.assertIs(body["ok"], False)
        no_role = self.gate(cover, "cover", 1, f"{NAME} Dear Target Co Hiring Team, I am applying for this role.")
        self.assertFalse(no_role["ok"])
        self.assertTrue(any("role" in v and "AI Engineer" in v for v in no_role["violations"]), no_role["violations"])
        # A company that is only a substring of another word does not count.
        self.assertFalse(self.gate(cover, "cover", 1, f"{NAME} Target Corp AI Engineer")["ok"])

    def test_company_match_ignores_case_whitespace_and_escaping(self):
        cover = write_cover_tex(self.root / "cover_letters")
        with mock.patch.object(verify_pdf, "run_tool", fake_poppler(1, f"{NAME} Dear SMITH  \\&\nJONES team, A.I. engineer role")):
            result = doc_gate.run_gate(cover, "cover", PROFILE, url=URL, company="Smith & Jones", role="A.I. Engineer",
                                       root=self.root, compiler=self.fake_compile())
        self.assertTrue(result["ok"], result["violations"])

    def test_cv_need_not_name_the_company_and_no_row_keeps_old_behavior(self):
        self.assertTrue(self.gate(self.write_cv(), "cv", 2, self.cv_text())["ok"])  # no "Target Co" in the CV text
        cover = write_cover_tex(self.root / "cover_letters")
        with mock.patch.object(verify_pdf, "run_tool", fake_poppler(1, NAME)):
            result = doc_gate.run_gate(cover, "cover", PROFILE, url=URL, root=self.root, compiler=self.fake_compile())
        self.assertTrue(result["ok"], result["violations"])

    def test_truncated_text_layer_is_rejected(self):
        tex = self.write_cv()
        result = self.gate(tex, "cv", 2, f"{NAME} Acme")  # e.g. '%' swallowed the rest
        self.assertFalse(result["ok"])

    def test_missing_font_log_fails_and_receipt_says_false(self):
        cover = write_cover_tex(self.root / "cover_letters")
        log = CLEAN_LOG + 'The font "Raleway-Medium" cannot be found.\n'
        result = self.gate(cover, "cover", 1, COVER_TEXT, log=log)
        self.assertFalse(result["ok"])
        self.assertTrue(any("Raleway-Medium" in v for v in result["violations"]))
        body = json.loads((self.root / "loop/.gate-receipts" / f"{result['receipt_id']}.json").read_text())
        self.assertIs(body["ok"], False)

    def test_source_violation_stops_before_compiling(self):
        tex = self.write_cv()
        tex.write_text(tex.read_text(encoding="utf-8").replace("40\\%", "40%"), encoding="utf-8")
        compiler = mock.Mock()
        result = doc_gate.run_gate(tex, "cv", PROFILE, url=URL, company="Target Co", role="AI Engineer",
                                   root=self.root, compiler=compiler)
        self.assertFalse(result["ok"])
        compiler.assert_not_called()

    def test_cli_exit_codes(self):
        tex = self.write_cv()
        prof = self.root / "profile.json"
        prof.write_text(json.dumps(PROFILE), encoding="utf-8")
        args = ["cv", str(tex), "--profile", str(prof), "--url", URL, "--company", "Target Co",
                "--role", "AI Engineer", "--root", str(self.root)]
        with mock.patch.object(verify_pdf, "run_tool", fake_poppler(2, self.cv_text())), \
                mock.patch.object(doc_gate, "compile_doc", self.fake_compile()), \
                contextlib.redirect_stdout(io.StringIO()):
            self.assertEqual(doc_gate.main(args), 0)
            tex.write_text(tex.read_text(encoding="utf-8") + "\\input{x}\n", encoding="utf-8")
            self.assertEqual(doc_gate.main(args), 1)


def fake_engine(tex: Path, rc: int = 0):
    def run(cmd, **kw):
        tex.with_suffix(".log").write_text(CLEAN_LOG, encoding="utf-8")
        if rc == 0:
            tex.with_suffix(".pdf").write_bytes(b"%PDF")
        return subprocess.CompletedProcess(cmd, rc, "", "")
    return run


class CompileCommands(unittest.TestCase):
    def test_cover_letter_uses_locked_down_xelatex_in_its_folder(self):
        with tempfile.TemporaryDirectory() as tmp:
            tex = write_cover_tex(Path(tmp))
            with mock.patch.object(doc_gate.subprocess, "run", side_effect=fake_engine(tex)) as run, \
                    mock.patch.object(doc_gate.shutil, "which", return_value="/usr/bin/xelatex"):
                doc_gate.compile_doc(tex, "cover")
            cmd = run.call_args.args[0]
            kw = run.call_args.kwargs
            self.assertEqual(cmd[0], "xelatex")
            self.assertIn("-no-shell-escape", cmd)
            self.assertEqual(Path(kw["cwd"]).resolve(), Path(tmp).resolve())
            self.assertEqual(kw["env"]["openin_any"], "p")
            self.assertEqual(kw["env"]["openout_any"], "p")

    def test_cover_letter_must_sit_next_to_cover_cls(self):
        with tempfile.TemporaryDirectory() as tmp:
            tex = Path(tmp) / "cover_x.tex"
            tex.write_text("x", encoding="utf-8")
            with self.assertRaises(doc_gate.GateError):
                doc_gate.compile_doc(tex, "cover")

    def test_tampered_cover_cls_is_refused(self):
        with tempfile.TemporaryDirectory() as tmp:
            tex = Path(tmp) / "cover_x.tex"
            tex.write_text("x", encoding="utf-8")
            cls = (REPO / "cover_letters/cover.cls").read_text(encoding="utf-8")
            Path(tmp, "cover.cls").write_text(cls + "\n\\RequirePackage{catchfile}\n", encoding="utf-8")
            with mock.patch.object(doc_gate.subprocess, "run") as run, \
                    mock.patch.object(doc_gate.shutil, "which", return_value="/usr/bin/xelatex"):
                with self.assertRaisesRegex(doc_gate.GateError, "cover.cls"):
                    doc_gate.compile_doc(tex, "cover")
            run.assert_not_called()

    def test_cv_uses_untrusted_tectonic(self):
        with tempfile.TemporaryDirectory() as tmp:
            tex = Path(tmp) / "main_x.tex"
            tex.write_text("x", encoding="utf-8")
            tex.with_suffix(".pdf").write_bytes(b"%PDF stale")
            with mock.patch.object(doc_gate.subprocess, "run", side_effect=fake_engine(tex, rc=1)) as run, \
                    mock.patch.object(doc_gate.shutil, "which", return_value="/usr/bin/tectonic"):
                with self.assertRaises(doc_gate.GateError):  # a failed run never reuses the stale PDF
                    doc_gate.compile_doc(tex, "cv")
            cmd = run.call_args.args[0]
            self.assertEqual(cmd[0], "tectonic")
            self.assertIn("--untrusted", cmd)
            self.assertIn("--keep-logs", cmd)


class Generator(unittest.TestCase):
    def test_cli_without_tailoring_fails(self):
        res = subprocess.run([sys.executable, str(REPO / "scripts/generate_canonical_cv.py"), "Acme", "AI Engineer"],
                             capture_output=True, text=True, cwd=REPO)
        self.assertNotEqual(res.returncode, 0)
        self.assertIn("--tailoring", res.stderr)
        res = subprocess.run([sys.executable, str(REPO / "scripts/generate_canonical_cv.py")],
                             capture_output=True, text=True, cwd=REPO)
        self.assertNotEqual(res.returncode, 0)

    def test_no_baseline_fallback_or_candidate_stubs(self):
        src = (REPO / "scripts/generate_canonical_cv.py").read_text(encoding="utf-8")
        for banned in ("data/cvs", "baseline.tex", "main_example.tex", "profile.example.json",
                       "AI Solutions & Software Engineer", "Default tailored summary"):
            self.assertNotIn(banned, src)

    def test_out_name_never_leaves_the_out_dir(self):
        for company, role in (("../../etc", "x/../y"), ("a\0b", ".hidden"), ("C:\\Win", "~/r")):
            name = gen.out_name({"company": company, "role": role})
            self.assertRegex(name, r"^main_[A-Za-z0-9]+_[A-Za-z0-9]+$")
        self.assertEqual(gen.out_name({"company": "Acme, Inc.", "role": "AI Engineer"}), "main_AcmeInc_AIEngineer")

    def test_out_name_caps_length_and_refuses_empty(self):
        self.assertLessEqual(len(gen.out_name({"company": "A" * 500, "role": "B" * 500})), 130)
        with self.assertRaises(ValueError):
            gen.out_name({"company": "株式会社", "role": "AI Engineer"})

    def test_missing_profile_fails(self):
        with tempfile.TemporaryDirectory() as tmp:
            t = Path(tmp) / "t.json"
            t.write_text(json.dumps(TAILORING), encoding="utf-8")
            with self.assertRaises(SystemExit) as caught:
                gen.main(["--tailoring", str(t), "--profile", str(Path(tmp) / "none.json")])
            self.assertNotEqual(caught.exception.code, 0)


def load_server():
    path = REPO / "mcp/tracker-server/server.py"
    spec = importlib.util.spec_from_file_location("tracker_server_u4", path)
    module = importlib.util.module_from_spec(spec)
    assert spec.loader is not None
    spec.loader.exec_module(module)
    return module


class ReceiptInterop(unittest.TestCase):
    """A doc_gate receipt must pass the tracker server's own verifier (U3 contract)."""

    def test_server_accepts_doc_gate_receipt(self):
        server = load_server()
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            header = ",".join(server.tracker.HEADER)
            row = "Target Co,AI Engineer,https://example.com/jobs/1/?lang=en,test,needs_you,80,2026-10-02,,,role,login"
            for rel in server.CSV_REL:
                (root / rel).parent.mkdir(parents=True, exist_ok=True)
                (root / rel).write_text(header + "\n" + row + "\n", encoding="utf-8")
            (root / "docs").mkdir()
            (root / "cv").mkdir()
            tex = root / "cv/main_TargetCo_AIEngineer.tex"
            tex.write_text(gen.render_cv(PROFILE, TAILORING), encoding="utf-8")
            with mock.patch.object(verify_pdf, "run_tool", fake_poppler(2, f"{NAME} Acme & Sons Startup Inc")):
                result = doc_gate.run_gate(tex, "cv", PROFILE, url=URL, company="Target Co", role="AI Engineer",
                                           root=root, compiler=Gate.fake_compile(None))
            self.assertTrue(result["ok"], result["violations"])
            doc_body = json.loads((root / "loop/.gate-receipts" / f"{result['receipt_id']}.json").read_text())

            def other(gate, **extra):  # U5 gates do not exist yet; mint their receipts by hand.
                body = {"schema": "gate-receipt/v1", "gate": gate, "ok": True, "url": URL, "company": "Target Co",
                        "role": "AI Engineer",
                        "created_at": (datetime.now(timezone.utc) - timedelta(seconds=5)).isoformat(), **extra}
                data = json.dumps(body, sort_keys=True).encode()
                rid = hashlib.sha256(data).hexdigest()
                (root / "loop/.gate-receipts" / f"{rid}.json").write_bytes(data)
                return rid

            ids = [result["receipt_id"],
                   other("validate_form_payload", artifact_sha256=hashlib.sha256(b"payload").hexdigest()),
                   other("stage_verified_upload", artifact_sha256=doc_body["artifact_sha256"],
                         artifact_path=doc_body["artifact_path"])]
            server._verify_gate_receipts(root, {"url": URL, "company": "Target Co", "role": "AI Engineer"}, ids)
            server.update_row(match_url=URL, patch={"blocker": "no_confirm"}, actor="needs-you-drainer",
                              root=root, gate_receipts=ids)
            # A PDF edited after the gate no longer matches its receipt.
            (root / doc_body["artifact_path"]).write_bytes(b"%PDF tampered")
            with self.assertRaises(server.TrackerError):
                server._verify_gate_receipts(root, {"url": URL}, ids)


TECTONIC = shutil.which("tectonic")
POPPLER = shutil.which("pdfinfo") and shutil.which("pdftotext")


@unittest.skipUnless(TECTONIC and POPPLER, "tectonic and poppler (pdfinfo/pdftotext) are required for a real CV build")
class RealCvBuild(unittest.TestCase):
    def build(self, profile):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            (root / "cv").mkdir()
            tex = root / "cv/main_TargetCo_AIEngineer.tex"
            tex.write_text(gen.render_cv(profile, TAILORING), encoding="utf-8")
            result = doc_gate.run_gate(tex, "cv", profile, url=URL, company="Target Co", role="AI Engineer", root=root)
            self.assertTrue(result["ok"], result["violations"])
            text = verify_pdf.normalize_text(verify_pdf.run_tool(["pdftotext", "-enc", "UTF-8", str(tex.with_suffix(".pdf")), "-"]))
            pages = verify_pdf.parse_page_count(verify_pdf.run_tool(["pdfinfo", str(tex.with_suffix(".pdf"))]))
            return text, pages

    def test_hydrated_cv_without_photo(self):
        text, pages = self.build(PROFILE)
        self.assertIn(EDGE, text)
        self.assertIn(NAME, text)
        self.assertIn(pages, PROFILE["cv_expected_pages"])

    def test_hydrated_cv_with_photo(self):
        import struct
        import zlib

        def chunk(tag, data):
            return struct.pack(">I", len(data)) + tag + data + struct.pack(">I", zlib.crc32(tag + data) & 0xFFFFFFFF)
        raw = b"".join(b"\x00" + b"\x80\x40\x40" * 8 for _ in range(8))
        png = (b"\x89PNG\r\n\x1a\n" + chunk(b"IHDR", struct.pack(">IIBBBBB", 8, 8, 8, 2, 0, 0, 0))
               + chunk(b"IDAT", zlib.compress(raw)) + chunk(b"IEND", b""))
        with tempfile.TemporaryDirectory() as tmp:
            photo = Path(tmp) / "head shot.png"
            photo.write_bytes(png)
            text, pages = self.build(dict(PROFILE, photo_path=str(photo)))
        self.assertIn(NAME, text)
        self.assertIn(pages, PROFILE["cv_expected_pages"])


@unittest.skipUnless(shutil.which("xelatex") and POPPLER, "xelatex is not installed; the cover-letter compile cannot run here")
class RealCoverBuild(unittest.TestCase):
    def test_cover_letter_compiles_to_one_page(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            folder = root / "cover_letters"
            folder.mkdir()
            (folder / "OpenFonts").symlink_to(REPO / "cover_letters/OpenFonts")
            tex = write_cover_tex(folder, EDGE)
            result = doc_gate.run_gate(tex, "cover", PROFILE, url=URL, company="Target Co", role="AI Engineer", root=root)
            self.assertTrue(result["ok"], result["violations"])


if __name__ == "__main__":
    unittest.main()
