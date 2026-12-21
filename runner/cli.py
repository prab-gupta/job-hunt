"""CLI entrypoint (`python -m runner.cli run|resume|status`)."""
from __future__ import annotations

import argparse
import json
import sqlite3
import sys
from pathlib import Path

from runner import graph
from runner.env import ROOT
from runner.mcp_clients import TrackerMcpClient
from runner.nodes.coordinator import DEFAULT_STAGES


def _checkpoint_threads(db_path: Path) -> list[str]:
    if not db_path.is_file():
        return []
    with sqlite3.connect(str(db_path)) as conn:
        tables = {r[0] for r in conn.execute("SELECT name FROM sqlite_master WHERE type='table'")}
        if "checkpoints" not in tables:
            return []
        rows = conn.execute("SELECT DISTINCT thread_id FROM checkpoints ORDER BY thread_id").fetchall()
        return [str(r[0]) for r in rows]


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(description="LangGraph second runner CLI")
    sub = ap.add_subparsers(dest="cmd", required=True)

    p_run = sub.add_parser("run", help="Run a coordinator pass")
    p_run.add_argument("--root", type=Path, default=ROOT)
    p_run.add_argument("--stage", choices=DEFAULT_STAGES, action="append", default=None)
    p_run.add_argument("--db", type=Path, default=None)

    p_res = sub.add_parser("resume", help="Resume an interrupted drainer thread")
    p_res.add_argument("thread_id")
    p_res.add_argument("--payload", default="{}")
    p_res.add_argument("--root", type=Path, default=ROOT)
    p_res.add_argument("--db", type=Path, default=None)

    p_stat = sub.add_parser("status", help="Show tracker stats and SQLite checkpoint threads")
    p_stat.add_argument("--root", type=Path, default=ROOT)
    p_stat.add_argument("--db", type=Path, default=None)

    args = ap.parse_args(argv)
    root = Path(args.root).resolve()
    db_path = args.db or (root / "loop/runner_checkpoints.sqlite")

    if args.cmd == "run":
        out = graph.run_pass(root=root, stages=args.stage, db_path=db_path)
        print(json.dumps(out, indent=2, default=str))
        return 0
    if args.cmd == "resume":
        payload = json.loads(args.payload)
        out = graph.resume_thread(thread_id=args.thread_id, payload=payload, root=root, db_path=db_path)
        print(json.dumps(out, indent=2, default=str))
        return 0
    if args.cmd == "status":
        tracker = TrackerMcpClient(root=root)
        stats = tracker.call("stats")
        print(json.dumps({"stats": stats, "checkpoint_threads": _checkpoint_threads(db_path)}, indent=2))
        return 0
    return 2


if __name__ == "__main__":
    sys.exit(main())
