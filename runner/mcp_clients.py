"""Pinned Python mcp SDK stdio clients for tracker, chrome-devtools, and gmail."""
from __future__ import annotations

import asyncio
import concurrent.futures
import json
import shlex
import sys
import time
from dataclasses import dataclass
from datetime import timedelta
from pathlib import Path
from typing import Any

from mcp import ClientSession
from mcp.client.stdio import StdioServerParameters, stdio_client

from runner.bootstrap import iter_harness_mcp_servers
from runner.env import ROOT, RunnerEnvConfig, load_env_config, scrubbed_env


class McpConfigError(RuntimeError):
    """Raised when a required MCP server is unconfigured."""


class McpUnavailableError(RuntimeError):
    """Raised when a configured MCP server fails to connect or execute."""


class TrackerToolError(RuntimeError):
    """Raised when the tracker MCP server refuses a tool call."""


@dataclass(frozen=True)
class StdioSpec:
    command: str
    args: list[str]
    env: dict[str, str]


def _run_coro(coro_fn):
    """Execute an async coroutine safely whether or not an event loop is already running."""
    try:
        asyncio.get_running_loop()
    except RuntimeError:
        return asyncio.run(coro_fn())
    with concurrent.futures.ThreadPoolExecutor(max_workers=1) as pool:
        return pool.submit(lambda: asyncio.run(coro_fn())).result()


def _parse_cmd_spec(raw: str) -> StdioSpec:
    raw = raw.strip()
    if raw.startswith("{"):
        data = json.loads(raw)
        if not isinstance(data, dict) or not isinstance(data.get("command"), str):
            raise McpConfigError(f"Invalid JSON MCP command spec: {raw!r}")
        args = [str(a) for a in data.get("args", [])]
        env = {str(k): str(v) for k, v in (data.get("env") or {}).items()}
        return StdioSpec(command=data["command"], args=args, env=env)
    parts = shlex.split(raw)
    if not parts:
        raise McpConfigError("Empty MCP command spec")
    return StdioSpec(command=parts[0], args=parts[1:], env={})


def _lookup_harness_mcp(name_tokens: tuple[str, ...], root: Path, home: Path) -> StdioSpec | None:
    for _cfg_path, key, spec in iter_harness_mcp_servers(root, home):
        if any(tok in key.lower() for tok in name_tokens) and spec.get("command"):
            return StdioSpec(
                command=str(spec["command"]),
                args=[str(a) for a in spec.get("args", [])],
                env={str(k): str(v) for k, v in (spec.get("env") or {}).items()},
            )
    return None


def _extract_result_text(result: Any) -> tuple[bool, str]:
    texts = [getattr(item, "text", "") for item in (getattr(result, "content", None) or []) if getattr(item, "text", None) is not None]
    joined = "\n".join(texts).strip()
    return bool(getattr(result, "isError", False)), joined


class BaseStdioMcpClient:
    """Short-lived stdio MCP session wrapper using allowlisted `scrubbed_env()`."""

    def __init__(
        self,
        spec: StdioSpec,
        *,
        extra_env: dict[str, str] | None = None,
        cwd: Path = ROOT,
        timeout_seconds: float = 60.0,
    ) -> None:
        self.spec = spec
        self.extra_env = extra_env or {}
        self.cwd = Path(cwd)
        self.timeout_seconds = float(timeout_seconds)

    def _params(self) -> StdioServerParameters:
        merged_extra = {**self.spec.env, **self.extra_env}
        return StdioServerParameters(
            command=self.spec.command,
            args=self.spec.args,
            env=scrubbed_env(merged_extra),
            cwd=str(self.cwd),
        )

    def list_tools(self) -> list[str]:
        timeout = self.timeout_seconds

        async def _run() -> list[str]:
            async with stdio_client(self._params()) as (read, write):
                async with ClientSession(read, write) as session:
                    await session.initialize()
                    listed = await session.list_tools()
                    return [t.name for t in listed.tools]

        async def _run_bounded() -> list[str]:
            return await asyncio.wait_for(_run(), timeout=timeout)

        try:
            return _run_coro(_run_bounded)
        except (TimeoutError, asyncio.TimeoutError) as exc:
            raise McpUnavailableError(f"MCP list_tools timed out after {timeout}s for {self.spec.command}") from exc
        except Exception as exc:
            raise McpUnavailableError(f"MCP list_tools failed for {self.spec.command}: {exc}") from exc

    def call_tool_raw(self, name: str, arguments: dict[str, Any] | None = None) -> tuple[bool, str]:
        timeout = self.timeout_seconds

        async def _run() -> tuple[bool, str]:
            async with stdio_client(self._params()) as (read, write):
                async with ClientSession(read, write) as session:
                    await session.initialize()
                    result = await session.call_tool(
                        name,
                        arguments or {},
                        read_timeout_seconds=timedelta(seconds=timeout),
                    )
                    return _extract_result_text(result)

        async def _run_bounded() -> tuple[bool, str]:
            return await asyncio.wait_for(_run(), timeout=timeout)

        try:
            return _run_coro(_run_bounded)
        except (TimeoutError, asyncio.TimeoutError) as exc:
            raise McpUnavailableError(f"MCP call {name!r} timed out after {timeout}s for {self.spec.command}") from exc
        except Exception as exc:
            raise McpUnavailableError(f"MCP call {name!r} failed for {self.spec.command}: {exc}") from exc


class TrackerMcpClient:
    """Tracker MCP client with lock-contention backoff and actor boundary enforcement."""

    def __init__(
        self,
        root: Path = ROOT,
        *,
        allow_auditor: bool = False,
        max_lock_retries: int = 5,
        base_backoff: float = 0.25,
        timeout_seconds: float = 60.0,
    ) -> None:
        self.root = Path(root).resolve()
        self.allow_auditor = allow_auditor
        self.max_lock_retries = max_lock_retries
        self.base_backoff = base_backoff
        spec = StdioSpec(
            command=sys.executable,
            args=[str(ROOT / "mcp/tracker-server/server.py")],
            env={"TRACKER_ROOT": str(self.root)},
        )
        self._client = BaseStdioMcpClient(spec, cwd=self.root, timeout_seconds=timeout_seconds)

    def _call_once(self, tool: str, arguments: dict[str, Any]) -> dict[str, Any]:
        is_error, text = self._client.call_tool_raw(tool, arguments)
        if is_error:
            raise TrackerToolError(text or f"tracker tool {tool!r} failed")
        if not text:
            return {}
        try:
            data = json.loads(text)
        except json.JSONDecodeError as exc:
            raise TrackerToolError(f"tracker tool {tool!r} returned non-JSON output: {text[:200]}") from exc
        if not isinstance(data, dict):
            raise TrackerToolError(f"tracker tool {tool!r} expected JSON object, got {type(data).__name__}")
        return data

    def call(self, tool: str, **arguments: Any) -> dict[str, Any]:
        actor = str(arguments.get("actor") or "")
        status = str(arguments.get("status") or "")
        if not self.allow_auditor and (status == "submitted" or actor.endswith("-auditor")):
            raise PermissionError("Only the apply-auditor node may mutate submitted status or pass an auditor actor")
        delay = self.base_backoff
        for attempt in range(self.max_lock_retries + 1):
            try:
                return self._call_once(tool, arguments)
            except TrackerToolError as exc:
                msg = str(exc).lower()
                if ("lock" in msg or "busy" in msg) and attempt < self.max_lock_retries:
                    time.sleep(delay)
                    delay *= 2
                    continue
                raise


class ChromeDevtoolsMcpClient:
    """Fail-closed stdio client for the user's `chrome-devtools` MCP server."""

    def __init__(self, spec: StdioSpec, *, cdp_url: str, root: Path = ROOT, timeout_seconds: float = 60.0) -> None:
        self._client = BaseStdioMcpClient(
            spec,
            extra_env={"CDP_URL": cdp_url},
            cwd=root,
            timeout_seconds=timeout_seconds,
        )
        self.cdp_url = cdp_url

    @classmethod
    def from_env(
        cls,
        *,
        root: Path = ROOT,
        home: Path | None = None,
        env_cfg: RunnerEnvConfig | None = None,
    ) -> "ChromeDevtoolsMcpClient":
        root = Path(root).resolve()
        home = home or Path.home()
        cfg = env_cfg or load_env_config(root)
        cdp_url = cfg.get("CDP_URL", "http://127.0.0.1:9222")
        raw = cfg.get("CHROME_DEVTOOLS_MCP_CMD")
        spec = _parse_cmd_spec(raw) if raw else _lookup_harness_mcp(("chrome-devtools", "chrome_devtools"), root, home)
        if spec is None:
            raise McpConfigError(
                "chrome-devtools MCP server is not configured; set CHROME_DEVTOOLS_MCP_CMD or configure it in your harness MCP config"
            )
        return cls(spec, cdp_url=cdp_url, root=root)

    def list_tools(self) -> list[str]:
        return self._client.list_tools()

    def call_tool(self, name: str, arguments: dict[str, Any] | None = None) -> Any:
        is_error, text = self._client.call_tool_raw(name, arguments or {})
        if is_error:
            raise McpUnavailableError(f"chrome-devtools tool {name!r} error: {text}")
        if not text:
            return {}
        try:
            return json.loads(text)
        except json.JSONDecodeError:
            return {"text": text}


class GmailMcpClient:
    """Fail-closed stdio client normalizing `list_messages`/`get_message` and `search_threads`/`get_thread`."""

    def __init__(
        self,
        spec: StdioSpec,
        *,
        candidate_email: str = "",
        root: Path = ROOT,
        timeout_seconds: float = 60.0,
    ) -> None:
        extra = {"CANDIDATE_EMAIL": candidate_email} if candidate_email else {}
        self._client = BaseStdioMcpClient(spec, extra_env=extra, cwd=root, timeout_seconds=timeout_seconds)
        self._tools: set[str] | None = None

    @classmethod
    def from_env(
        cls,
        *,
        root: Path = ROOT,
        home: Path | None = None,
        env_cfg: RunnerEnvConfig | None = None,
    ) -> "GmailMcpClient":
        root = Path(root).resolve()
        home = home or Path.home()
        cfg = env_cfg or load_env_config(root)
        raw = cfg.get("GMAIL_MCP_CMD")
        spec = _parse_cmd_spec(raw) if raw else _lookup_harness_mcp(("gmail",), root, home)
        if spec is None:
            raise McpConfigError(
                "Gmail MCP server is required and not configured; set GMAIL_MCP_CMD or install a Gmail MCP in your harness config"
            )
        return cls(spec, candidate_email=cfg.get("CANDIDATE_EMAIL"), root=root)

    def _tool_names(self) -> set[str]:
        if self._tools is None:
            self._tools = set(self._client.list_tools())
        return self._tools

    def search_messages(self, query: str, limit: int = 10) -> list[dict[str, Any]]:
        tools = self._tool_names()
        if "list_messages" in tools:
            is_err, text = self._client.call_tool_raw("list_messages", {"q": query, "maxResults": limit})
        elif "search_threads" in tools:
            is_err, text = self._client.call_tool_raw("search_threads", {"q": query, "maxResults": limit})
        else:
            raise McpUnavailableError(f"Gmail MCP exposes neither list_messages nor search_threads (found {sorted(tools)})")
        if is_err:
            raise McpUnavailableError(f"Gmail search failed: {text}")
        if not text:
            return []
        try:
            data = json.loads(text)
        except json.JSONDecodeError as exc:
            raise McpUnavailableError(f"Gmail search returned non-JSON output: {text[:200]}") from exc
        if isinstance(data, list):
            if not all(isinstance(item, dict) for item in data):
                raise McpUnavailableError("Gmail search returned non-object entries in list")
            return data
        if not isinstance(data, dict):
            raise McpUnavailableError(f"Gmail search expected JSON object or list, got {type(data).__name__}")
        items = data.get("messages")
        if items is None:
            items = data.get("threads")
        if items is None:
            return []
        if not isinstance(items, list) or not all(isinstance(item, dict) for item in items):
            raise McpUnavailableError("Gmail search returned invalid messages/threads list")
        return list(items)

    def read_message(self, item_id: str) -> dict[str, Any]:
        tools = self._tool_names()
        if "get_message" in tools:
            is_err, text = self._client.call_tool_raw("get_message", {"id": item_id})
        elif "get_thread" in tools:
            is_err, text = self._client.call_tool_raw("get_thread", {"id": item_id})
        else:
            raise McpUnavailableError(f"Gmail MCP exposes neither get_message nor get_thread (found {sorted(tools)})")
        if is_err:
            raise McpUnavailableError(f"Gmail read failed: {text}")
        if not text:
            return {}
        try:
            data = json.loads(text)
        except json.JSONDecodeError as exc:
            raise McpUnavailableError(f"Gmail read returned non-JSON output: {text[:200]}") from exc
        if not isinstance(data, dict):
            raise McpUnavailableError(f"Gmail read expected JSON object, got {type(data).__name__}")
        if "messages" in data and isinstance(data["messages"], list) and data["messages"]:
            msg = data["messages"][-1]
            if not isinstance(msg, dict):
                raise McpUnavailableError("Gmail thread message entry is not a JSON object")
            outer_thread = data.get("threadId") or data.get("id")
            if outer_thread and not msg.get("threadId"):
                msg = {**msg, "threadId": outer_thread}
            return msg
        if "threadId" not in data and item_id and "get_thread" in tools and "get_message" not in tools:
            data = {**data, "threadId": item_id}
        return data
