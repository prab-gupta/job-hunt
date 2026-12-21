"""Model initialization, runtime skill prompt loading, and untrusted-text framing."""
from __future__ import annotations

import json
import re
import sys
import urllib.request
from pathlib import Path
from typing import Any

from langchain.chat_models import init_chat_model
from pydantic import BaseModel

from runner.env import RunnerEnvConfig, disable_langsmith_tracing

ROOT = Path(__file__).resolve().parent.parent

_TOOLS_DIR = ROOT / "tools"
if str(_TOOLS_DIR) not in sys.path:
    sys.path.insert(0, str(_TOOLS_DIR))
import posting_guard  # noqa: E402


def _extract_policy_sections(agent_instructions: str) -> str:
    """Extract sections 2-5 from AGENT-INSTRUCTIONS.md when present, else return the whole doc."""
    matches = list(re.finditer(r"(?m)^##\s+([2-5])\b", agent_instructions))
    if not matches:
        return agent_instructions.strip()
    start = matches[0].start()
    end_match = re.search(r"(?m)^##\s+6\b", agent_instructions[start:])
    end = start + end_match.start() if end_match else len(agent_instructions)
    return agent_instructions[start:end].strip()


def load_skill_prompt(skill_name: str, root: Path = ROOT) -> str:
    """Load `.agents/skills/<skill_name>/SKILL.md` and `AGENT-INSTRUCTIONS.md` sections 2-5 at runtime."""
    root = Path(root).resolve()
    skill_path = root / ".agents/skills" / skill_name / "SKILL.md"
    if not skill_path.is_file():
        raise FileNotFoundError(f"Canonical skill prompt missing: {skill_path}")
    skill_text = skill_path.read_text(encoding="utf-8")

    policy_path = root / "AGENT-INSTRUCTIONS.md"
    if policy_path.is_file():
        policy_text = _extract_policy_sections(policy_path.read_text(encoding="utf-8"))
        return f"{skill_text.strip()}\n\n---\n\n## Canonical Policy (AGENT-INSTRUCTIONS.md)\n\n{policy_text}\n"
    return skill_text


def frame_untrusted(text: str, source: str = "external") -> str:
    """Strip hidden blocks/invisible characters and wrap untrusted text in data-only delimiters."""
    visible, _blocks = posting_guard.sanitize(text or "")
    return posting_guard.frame(visible, source)


def resolve_model_spec(node_name: str, env_cfg: RunnerEnvConfig, override: str | None = None) -> str:
    """Resolve `provider:model` from override, node-specific env, `RUNNER_MODEL`, or available API key."""
    if override:
        return override
    node_key = f"RUNNER_MODEL_{re.sub(r'[^A-Z0-9]+', '_', node_name.upper()).strip('_')}"
    node_val = env_cfg.get(node_key)
    if node_val:
        return node_val
    shared = env_cfg.get("RUNNER_MODEL")
    if shared:
        return shared
    if env_cfg.get("ANTHROPIC_API_KEY"):
        return "anthropic:claude-sonnet-4-5"
    if env_cfg.get("OPENAI_API_KEY"):
        return "openai:gpt-4.1"
    raise RuntimeError("No runner LLM configured: set RUNNER_MODEL and ANTHROPIC_API_KEY or OPENAI_API_KEY in .env")


def build_chat_model(
    node_name: str,
    env_cfg: RunnerEnvConfig,
    *,
    model_override: str | None = None,
    temperature: float = 0.0,
) -> Any:
    """Instantiate a LangChain chat model with LangSmith tracing disabled and explicit in-memory API keys."""
    disable_langsmith_tracing()
    spec = resolve_model_spec(node_name, env_cfg, override=model_override)
    kwargs: dict[str, Any] = {"temperature": temperature}
    provider = spec.split(":", 1)[0].lower() if ":" in spec else ""
    if provider == "anthropic" and env_cfg.get("ANTHROPIC_API_KEY"):
        kwargs["api_key"] = env_cfg.get("ANTHROPIC_API_KEY")
    elif provider == "openai" and env_cfg.get("OPENAI_API_KEY"):
        kwargs["api_key"] = env_cfg.get("OPENAI_API_KEY")
    elif provider == "ollama" and env_cfg.get("OLLAMA_BASE_URL"):
        kwargs["base_url"] = env_cfg.get("OLLAMA_BASE_URL")
    return init_chat_model(spec, **kwargs)


def fetch_url(url: str) -> str:
    """Fetch a posting HTML/text URL with a standard timeout and UTF-8 replacement decoding."""
    req = urllib.request.Request(url, headers={"User-Agent": "Mozilla/5.0 (compatible; JobSearchRunner/1.0)"})
    with urllib.request.urlopen(req, timeout=15) as resp:
        return resp.read().decode("utf-8", errors="replace")


def invoke_structured(llm: Any, schema: type[BaseModel], system_msg: str, user_msg: str) -> dict[str, Any]:
    """Invoke an LLM with structured output when supported and return a plain dict."""
    runner = llm.with_structured_output(schema) if hasattr(llm, "with_structured_output") else llm
    res = runner.invoke([{"role": "system", "content": system_msg}, {"role": "user", "content": user_msg}])
    if isinstance(res, BaseModel):
        return res.model_dump()
    if isinstance(res, dict):
        return res
    return json.loads(getattr(res, "content", str(res)))
