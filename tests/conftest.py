"""Shared pytest fixtures and DeepEval privacy defaults."""
from __future__ import annotations

import copy
import os
import sys
from pathlib import Path

os.environ["DEEPEVAL_TELEMETRY_OPT_OUT"] = "1"
os.environ["DEEPEVAL_DISABLE_DOTENV"] = "1"
os.environ.setdefault("CONFIDENT_OPEN_BROWSER", "0")

import pytest

ROOT = Path(__file__).resolve().parent.parent
HARNESS_DIR = ROOT / "tests" / "harness"
for _path in (ROOT / "tools", ROOT / "scripts", ROOT / "tests", HARNESS_DIR, ROOT):
    if str(_path) not in sys.path:
        sys.path.insert(0, str(_path))

import mock_ats_server  # noqa: E402
import run_trials  # noqa: E402
import verify_pdf  # noqa: E402
from unittest import mock  # noqa: E402


@pytest.fixture()
def synthetic_profile() -> dict:
    return copy.deepcopy(run_trials.PROFILE)


@pytest.fixture()
def tracker_root(tmp_path: Path) -> Path:
    root = tmp_path / "repo"
    run_trials.seed_root(root)
    return root


@pytest.fixture()
def tracker_client(tracker_root: Path):
    with run_trials.Tracker(tracker_root) as client:
        yield client


@pytest.fixture()
def mock_ats():
    with mock_ats_server.MockATS() as ats:
        yield ats


@pytest.fixture()
def fake_compile():
    with mock.patch.object(verify_pdf, "run_tool", run_trials._run_tool):
        yield run_trials.fake_compile
