"""StateGraph orchestration, SqliteSaver 0o600 persistence, and redacted local update streaming."""
from __future__ import annotations

import os
import re
import uuid
from contextlib import contextmanager
from pathlib import Path
from typing import Any, Iterator

from langgraph.checkpoint.sqlite import SqliteSaver
from langgraph.types import Command

from runner import config
from runner.env import ROOT, disable_langsmith_tracing, load_env_config
from runner.mcp_clients import ChromeDevtoolsMcpClient, GmailMcpClient, TrackerMcpClient
from runner.nodes import auditor, coordinator, drainer, sweeper

_SENSITIVE_VALUE_RE = re.compile(
    r"(?i)(\bsk-[A-Za-z0-9_-]{12,}|\bgh[pousr]_[A-Za-z0-9]{20,}|"
    r"(?:code|otp|pin|passcode|verification)[^0-9]{0,20}\b\d{4,8}\b|"
    r"(?:password|secret|api[_-]?key)\s*[:=]\s*\S+)"
)


def redact_sensitive(obj: Any) -> Any:
    """Recursively mask credential tokens and OTP snippets from stream/log structures."""
    if isinstance(obj, str):
        return _SENSITIVE_VALUE_RE.sub("[REDACTED]", obj)
    if isinstance(obj, dict):
        out = {}
        for k, v in obj.items():
            if any(tok in str(k).lower() for tok in ("password", "secret", "api_key", "otp")):
                out[k] = "[REDACTED]"
            else:
                out[k] = redact_sensitive(v)
        return out
    if isinstance(obj, (list, tuple)):
        return [redact_sensitive(x) for x in obj]
    if hasattr(obj, "value"):
        return {"id": getattr(obj, "id", ""), "value": redact_sensitive(obj.value)}
    return obj


@contextmanager
def open_checkpointer(db_path: Path) -> Iterator[SqliteSaver]:
    """Open `SqliteSaver` at `db_path`, ensuring parent exists and file permissions are `0o600`."""
    db_path = Path(db_path)
    db_path.parent.mkdir(parents=True, exist_ok=True)
    fd = os.open(db_path, os.O_CREAT | os.O_RDWR, 0o600)
    os.close(fd)
    with SqliteSaver.from_conn_string(str(db_path)) as saver:
        os.chmod(db_path, 0o600)
        yield saver


def run_pass(
    *,
    root: Path = ROOT,
    stages: list[str] | None = None,
    db_path: Path | None = None,
    home: Path | None = None,
) -> dict[str, Any]:
    """Execute one coordinator pass (`sweep`, sequential per-row `drain`, `audit`, `sync_paths`)."""
    root = Path(root).resolve()
    disable_langsmith_tracing()
    env_cfg = load_env_config(root)
    selected_stages = stages or list(coordinator.DEFAULT_STAGES)
    checkpoint_db = db_path or (root / "loop/runner_checkpoints.sqlite")

    tracker = TrackerMcpClient(root=root)
    auditor_tracker = TrackerMcpClient(root=root, allow_auditor=True)
    gmail_cache: list[GmailMcpClient] = []

    def _get_gmail() -> GmailMcpClient:
        if not gmail_cache:
            gmail_cache.append(GmailMcpClient.from_env(root=root, home=home, env_cfg=env_cfg))
        return gmail_cache[0]

    def _sweep() -> dict[str, Any]:
        llm = config.build_chat_model("sweeper", env_cfg)
        return sweeper.run_sweep(tracker=tracker, llm=llm, root=root)

    def _drain() -> dict[str, Any]:
        cdp = ChromeDevtoolsMcpClient.from_env(root=root, home=home, env_cfg=env_cfg)
        llm = config.build_chat_model("drainer", env_cfg)
        pauses: list[dict[str, Any]] = []
        completed: list[str] = []
        processed = 0

        with open_checkpointer(checkpoint_db) as saver:
            d_graph = drainer.build_drainer_graph(
                tracker=tracker,
                cdp=cdp,
                gmail=_get_gmail(),
                llm=llm,
                env_cfg=env_cfg,
                root=root,
                checkpointer=saver,
            )
            while True:
                tid = f"row-{uuid.uuid4().hex[:10]}"
                agent_name = f"runner-{tid}"
                last_state: dict[str, Any] = {}
                for chunk in d_graph.stream(
                    {"thread_id": tid, "agent_name": agent_name},
                    config={"configurable": {"thread_id": tid}},
                    stream_mode="updates",
                ):
                    if "__interrupt__" in chunk:
                        intr = chunk["__interrupt__"]
                        pauses.append({"thread_id": tid, "interrupt": redact_sensitive(intr)})
                        last_state["__interrupt__"] = intr
                        break
                    for _node, upd in chunk.items():
                        if isinstance(upd, dict):
                            last_state.update(upd)
                outcome = last_state.get("outcome")
                if outcome == "empty":
                    break
                processed += 1
                if outcome == "no_confirm":
                    completed.append(str((last_state.get("row") or {}).get("url") or tid))
                if "__interrupt__" not in last_state and outcome not in {"no_confirm", "skipped"}:
                    break
        return {"processed": processed, "completed": completed, "pauses": pauses}

    def _audit() -> dict[str, Any]:
        llm = config.build_chat_model("auditor", env_cfg)
        return auditor.run_audit(
            tracker=auditor_tracker,
            gmail=_get_gmail(),
            llm=llm,
            candidate_email=env_cfg.get("CANDIDATE_EMAIL"),
            root=root,
            home=home,
            env_cfg=env_cfg,
        )

    coord = coordinator.build_coordinator_graph(
        tracker=tracker,
        sweep_fn=_sweep if "sweep" in selected_stages else None,
        drain_fn=_drain if "drain" in selected_stages else None,
        audit_fn=_audit if "audit" in selected_stages else None,
    )
    out = coord.invoke({"stages": selected_stages})
    return redact_sensitive(out)


def resume_thread(
    *,
    thread_id: str,
    payload: dict[str, Any],
    root: Path = ROOT,
    db_path: Path | None = None,
    home: Path | None = None,
) -> dict[str, Any]:
    """Resume an `interrupt()`-paused drainer thread via `Command(resume=payload)`."""
    root = Path(root).resolve()
    disable_langsmith_tracing()
    env_cfg = load_env_config(root)
    checkpoint_db = db_path or (root / "loop/runner_checkpoints.sqlite")
    tracker = TrackerMcpClient(root=root)
    cdp = ChromeDevtoolsMcpClient.from_env(root=root, home=home, env_cfg=env_cfg)
    gmail = GmailMcpClient.from_env(root=root, home=home, env_cfg=env_cfg)
    llm = config.build_chat_model("drainer", env_cfg)

    with open_checkpointer(checkpoint_db) as saver:
        d_graph = drainer.build_drainer_graph(
            tracker=tracker,
            cdp=cdp,
            gmail=gmail,
            llm=llm,
            env_cfg=env_cfg,
            root=root,
            checkpointer=saver,
        )
        res = d_graph.invoke(Command(resume=payload), config={"configurable": {"thread_id": thread_id}})
    return redact_sensitive(res)
