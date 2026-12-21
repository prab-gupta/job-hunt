"""Verify tests/evals and tests/runner isolation from stdlib unittest and default pytest runs."""
from __future__ import annotations

import ast
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent


class EvalIsolationTests(unittest.TestCase):
    def test_optional_subdirs_omit_init_py_for_unittest_discover(self) -> None:
        self.assertFalse((ROOT / "tests/evals/__init__.py").exists())
        self.assertFalse((ROOT / "tests/runner/__init__.py").exists())

    def test_evals_conftest_sets_privacy_env_before_deepeval_import(self) -> None:
        src = (ROOT / "tests/evals/conftest.py").read_text(encoding="utf-8")
        tree = ast.parse(src)
        idx_opt_out = src.index('DEEPEVAL_TELEMETRY_OPT_OUT')
        idx_dotenv = src.index('DEEPEVAL_DISABLE_DOTENV')
        idx_confident = src.index('CONFIDENT_API_KEY')
        idx_import_pytest = src.index("import pytest")
        self.assertLess(idx_opt_out, idx_import_pytest)
        self.assertLess(idx_dotenv, idx_import_pytest)
        self.assertLess(idx_confident, idx_import_pytest)
        # Ensure deepeval is never imported at module top level.
        for node in tree.body:
            if isinstance(node, ast.Import):
                for alias in node.names:
                    self.assertNotIn("deepeval", alias.name)
            elif isinstance(node, ast.ImportFrom):
                self.assertNotIn("deepeval", node.module or "")


if __name__ == "__main__":
    unittest.main()
