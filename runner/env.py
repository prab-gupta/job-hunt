"""Environment loading and allowlisted subprocess scrubbing for the runner."""
from __future__ import annotations

import os
from dataclasses import dataclass
from pathlib import Path

from dotenv import dotenv_values

ROOT = Path(__file__).resolve().parent.parent

# Explicit non-secret environment allowlist inherited by TeX, portal CLIs, and MCP children.
SAFE_ENV_KEYS = (
    "PATH",
    "HOME",
    "USER",
    "LOGNAME",
    "SHELL",
    "LANG",
    "LC_ALL",
    "LC_CTYPE",
    "TERM",
    "TMPDIR",
    "TEMP",
    "TMP",
    "SSL_CERT_FILE",
    "SSL_CERT_DIR",
    "REQUESTS_CA_BUNDLE",
    "CURL_CA_BUNDLE",
    "SYSTEMROOT",
    "COMSPEC",
    "OPENIN_ANY",
    "TEXMFHOME",
    "TEXMFVAR",
    "TEXINPUTS",
    "PYTHONDONTWRITEBYTECODE",
    "PYTHONUTF8",
    "NODE_EXTRA_CA_CERTS",
    "BUN_INSTALL",
    "XDG_CONFIG_HOME",
    "XDG_CACHE_HOME",
    "XDG_DATA_HOME",
)

SECRET_ENV_KEYS = frozenset(
    {
        "JOBS_ACCOUNT_PASSWORD",
        "ANTHROPIC_API_KEY",
        "OPENAI_API_KEY",
        "LANGSMITH_API_KEY",
        "LANGCHAIN_API_KEY",
        "CONFIDENT_API_KEY",
        "GITHUB_TOKEN",
        "GH_TOKEN",
    }
)


@dataclass(frozen=True)
class RunnerEnvConfig:
    """In-memory runner configuration read from `.env` and `.secrets/job-accounts.env` without mutating `os.environ`."""

    root: Path
    values: dict[str, str]
    jobs_account_password: str

    def get(self, key: str, default: str = "") -> str:
        val = self.values.get(key)
        if val is not None and val != "":
            return val
        env_val = os.environ.get(key)
        return env_val if env_val is not None and env_val != "" else default


def load_env_config(root: Path = ROOT) -> RunnerEnvConfig:
    """Load `.env` and optional `.secrets/job-accounts.env` into memory without mutating `os.environ`."""
    root = Path(root).resolve()
    merged: dict[str, str] = {}
    env_path = root / ".env"
    if env_path.is_file():
        for k, v in dotenv_values(env_path).items():
            if k and v is not None:
                merged[k] = v

    secrets_pw = ""
    secrets_file = root / ".secrets" / "job-accounts.env"
    if secrets_file.is_file():
        sec_vals = dotenv_values(secrets_file)
        secrets_pw = str(sec_vals.get("JOBS_ACCOUNT_PASSWORD") or "")

    password = str(merged.get("JOBS_ACCOUNT_PASSWORD") or secrets_pw or os.environ.get("JOBS_ACCOUNT_PASSWORD") or "")
    return RunnerEnvConfig(root=root, values=merged, jobs_account_password=password)


def disable_langsmith_tracing() -> None:
    """Force LangSmith cloud tracing off regardless of inherited shell variables."""
    os.environ["LANGSMITH_TRACING"] = "false"
    os.environ["LANGCHAIN_TRACING_V2"] = "false"
    os.environ.pop("LANGSMITH_API_KEY", None)
    os.environ.pop("LANGCHAIN_API_KEY", None)


def scrubbed_env(extra: dict[str, str] | None = None) -> dict[str, str]:
    """Build a child process environment from `SAFE_ENV_KEYS` plus explicit non-secret overrides."""
    clean = {k: os.environ[k] for k in SAFE_ENV_KEYS if k in os.environ}
    clean.setdefault("PYTHONDONTWRITEBYTECODE", "1")
    if extra:
        for k, v in extra.items():
            if k in SECRET_ENV_KEYS:
                raise ValueError(f"refusing to forward secret env key {k!r} into subprocess")
            clean[k] = str(v)
    return clean
