"""Coordinator StateGraph routing sweep -> per-row drainer -> audit -> sync/view."""
from __future__ import annotations

from typing import Any, Callable, Literal, TypedDict

from langgraph.graph import END, START, StateGraph

from runner.mcp_clients import TrackerMcpClient

Stage = Literal["sweep", "drain", "audit"]
DEFAULT_STAGES: tuple[Stage, ...] = ("sweep", "drain", "audit")


class CoordinatorState(TypedDict, total=False):
    stages: list[str]
    sweep_summary: dict[str, Any]
    drain_summary: dict[str, Any]
    pauses: list[dict[str, Any]]
    audit_summary: dict[str, Any]
    sync_result: dict[str, Any]


def build_coordinator_graph(
    *,
    tracker: TrackerMcpClient,
    sweep_fn: Callable[[], dict[str, Any]] | None = None,
    drain_fn: Callable[[], dict[str, Any]] | None = None,
    audit_fn: Callable[[], dict[str, Any]] | None = None,
):
    """Build deterministic outer pass graph without automatic git commits or pushes."""

    def sweep_node(state: CoordinatorState) -> dict[str, Any]:
        stages = state.get("stages") or list(DEFAULT_STAGES)
        if "sweep" not in stages or sweep_fn is None:
            return {"sweep_summary": {"skipped_stage": True}}
        return {"sweep_summary": sweep_fn()}

    def drain_node(state: CoordinatorState) -> dict[str, Any]:
        stages = state.get("stages") or list(DEFAULT_STAGES)
        if "drain" not in stages or drain_fn is None:
            return {"drain_summary": {"skipped_stage": True}, "pauses": []}
        res = drain_fn()
        return {"drain_summary": res, "pauses": list(res.get("pauses") or [])}

    def audit_node(state: CoordinatorState) -> dict[str, Any]:
        stages = state.get("stages") or list(DEFAULT_STAGES)
        if "audit" not in stages or audit_fn is None:
            return {"audit_summary": {"skipped_stage": True}}
        return {"audit_summary": audit_fn()}

    def finalize_node(_state: CoordinatorState) -> dict[str, Any]:
        sync_res = tracker.call("sync_paths")
        view_res = tracker.call("regenerate_needs_you")
        return {"sync_result": {"synced": bool(sync_res.get("synced", True)), "sync": sync_res, "view": view_res}}

    builder = StateGraph(CoordinatorState)
    builder.add_node("sweep", sweep_node)
    builder.add_node("drain", drain_node)
    builder.add_node("audit", audit_node)
    builder.add_node("finalize", finalize_node)

    builder.add_edge(START, "sweep")
    builder.add_edge("sweep", "drain")
    builder.add_edge("drain", "audit")
    builder.add_edge("audit", "finalize")
    builder.add_edge("finalize", END)
    return builder.compile()
