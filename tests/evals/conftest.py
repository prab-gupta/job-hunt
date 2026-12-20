"""Opt-in DeepEval configuration: enforces local Ollama judge and disables telemetry/.env autoload."""
from __future__ import annotations

import os
import sys
import urllib.error
import urllib.request
from pathlib import Path

# Must run before importing deepeval to block PostHog telemetry, .env autoload, and Confident AI egress.
os.environ.pop("CONFIDENT_API_KEY", None)
os.environ["DEEPEVAL_TELEMETRY_OPT_OUT"] = "1"
os.environ["DEEPEVAL_DISABLE_DOTENV"] = "1"
os.environ["CONFIDENT_OPEN_BROWSER"] = "0"

import pytest

_ROOT = Path(__file__).resolve().parent.parent.parent
if str(_ROOT) not in sys.path:
    sys.path.insert(0, str(_ROOT))


def pytest_addoption(parser: pytest.Parser) -> None:
    parser.addoption(
        "--eval-hosted-sut",
        action="store_true",
        default=False,
        help="Evaluate runner prompts against hosted RUNNER_MODEL instead of local OLLAMA_MODEL.",
    )


def _ollama_reachable(base_url: str) -> bool:
    url = base_url.rstrip("/") + "/api/tags"
    try:
        with urllib.request.urlopen(url, timeout=1.5) as resp:
            return resp.status == 200
    except (OSError, urllib.error.URLError):
        return False


@pytest.fixture(scope="session")
def ollama_config() -> tuple[str, str]:
    from runner import env as runner_env

    cfg = runner_env.load_env_config()
    model = cfg.get("OLLAMA_MODEL", "llama3.1:8b")
    base_url = cfg.get("OLLAMA_BASE_URL", "http://127.0.0.1:11434")
    if not _ollama_reachable(base_url):
        pytest.skip(f"Local Ollama daemon unreachable at {base_url}")
    return model, base_url


@pytest.fixture(scope="session")
def ollama_judge(ollama_config: tuple[str, str]):
    deepeval = pytest.importorskip("deepeval")
    _ = deepeval
    from deepeval.models import OllamaModel

    model_name, base_url = ollama_config
    return OllamaModel(model=model_name, base_url=base_url, temperature=0)


@pytest.fixture(scope="session")
def eval_sut_llm(request: pytest.FixtureRequest, ollama_config: tuple[str, str]):
    from runner import config
    from runner import env as runner_env

    cfg = runner_env.load_env_config()
    if request.config.getoption("--eval-hosted-sut"):
        return config.build_chat_model("eval_sut", cfg)
    model_name, _base_url = ollama_config
    pytest.importorskip("langchain_ollama")
    return config.build_chat_model("eval_sut", cfg, model_override=f"ollama:{model_name}")
