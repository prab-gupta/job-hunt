"""Serial constrained chrome-devtools MCP wrapper, password sentinel injection, and Gmail OTP extraction."""
from __future__ import annotations

import re
import threading
import urllib.parse
from contextlib import contextmanager
from pathlib import Path
from typing import Any, Iterator

from runner import config, guards
from runner.env import ROOT, RunnerEnvConfig
from runner.mcp_clients import ChromeDevtoolsMcpClient, GmailMcpClient

PASSWORD_SENTINEL = "<<JOBS_ACCOUNT_PASSWORD>>"
BROWSER_SEMAPHORE = threading.BoundedSemaphore(1)

_FORBIDDEN_TOOLS = frozenset({"evaluate_script", "evaluate", "run_script"})
_ALLOWED_TOOLS = frozenset(
    {
        "list_pages",
        "select_page",
        "new_page",
        "take_snapshot",
        "take_screenshot",
        "navigate_page",
        "click",
        "fill",
        "fill_form",
        "hover",
        "press_key",
        "wait_for",
        "upload_file",
    }
)
_OTP_RE = re.compile(r"(?i)(?:code|otp|pin|passcode|verification)[^0-9]{0,24}(\d{4,8})\b|\b(\d{4,8})\b[^0-9]{0,20}(?:code|otp|pin|passcode)")


def _same_origin(active_url: str, expected_url: str) -> bool:
    a = urllib.parse.urlsplit((active_url or "").strip())
    b = urllib.parse.urlsplit((expected_url or "").strip())
    return bool(a.scheme and b.scheme and a.scheme.lower() == b.scheme.lower() and a.netloc.lower() == b.netloc.lower())


@contextmanager
def acquire_browser_slot(
    *,
    holder: str,
    cdp_url: str | None = None,
    ttl: int = 900,
    root: Path = ROOT,
) -> Iterator[dict[str, Any]]:
    """Serialize all browser work across threads and hold a cooperative CDP lease."""
    BROWSER_SEMAPHORE.acquire()
    token = ""
    try:
        lease = guards.acquire_lease(holder, ttl=ttl, cdp_url=cdp_url, root=root)
        token = str(lease["token"])
        yield lease
    finally:
        try:
            if token:
                guards.release_lease(token, root=root)
        finally:
            BROWSER_SEMAPHORE.release()


class ConstrainedBrowserSession:
    """Wraps `chrome-devtools` MCP calls to prevent local file reads, un-staged uploads, and premature submits."""

    def __init__(
        self,
        *,
        cdp: ChromeDevtoolsMcpClient | Any,
        root: Path,
        posting_url: str,
        env_cfg: RunnerEnvConfig,
    ) -> None:
        self.cdp = cdp
        self.root = Path(root).resolve()
        self.posting_url = posting_url
        self.env_cfg = env_cfg
        self._uploads_dir = (self.root / "browser_sandbox/uploads").resolve()

    def call_safe(self, tool_name: str, arguments: dict[str, Any] | None = None) -> Any:
        args = dict(arguments or {})
        if tool_name in _FORBIDDEN_TOOLS or tool_name not in _ALLOWED_TOOLS:
            raise PermissionError(f"Tool {tool_name!r} is disallowed in constrained browser sessions")
        if tool_name == "navigate_page":
            target = str(args.get("url") or "")
            scheme = urllib.parse.urlsplit(target).scheme.lower()
            if scheme not in {"http", "https"}:
                raise PermissionError(f"Disallowed URL scheme in navigate_page: {target!r}")
        elif tool_name == "upload_file":
            raw_path = str(args.get("filePath") or args.get("path") or "")
            resolved = Path(raw_path).resolve()
            if not resolved.is_relative_to(self._uploads_dir) or not resolved.is_file():
                raise PermissionError(f"upload_file path must be a staged file under {self._uploads_dir}: {raw_path!r}")
        return self.cdp.call_tool(tool_name, args)

    def snapshot_framed(self) -> str:
        raw = self.call_safe("take_snapshot", {})
        return config.frame_untrusted(str(raw), source=self.posting_url)

    def fill_field(self, *, uid: str, value: str, active_url: str) -> Any:
        if PASSWORD_SENTINEL in value:
            if not _same_origin(active_url, self.posting_url):
                raise PermissionError(f"Refusing password injection on mismatched origin: {active_url!r} != {self.posting_url!r}")
            if not self.env_cfg.jobs_account_password:
                raise PermissionError("JOBS_ACCOUNT_PASSWORD is empty in .env and .secrets/job-accounts.env")
            actual = value.replace(PASSWORD_SENTINEL, self.env_cfg.jobs_account_password)
        else:
            actual = value
        return self.call_safe("fill", {"uid": uid, "value": actual})

    def submit_with_receipts(
        self,
        *,
        submit_uid: str,
        company: str,
        role: str,
        receipt_ids: list[str],
        cover_letter_required: bool,
    ) -> Any:
        guards.verify_submit_bundle(
            root=self.root,
            url=self.posting_url,
            company=company,
            role=role,
            receipt_ids=receipt_ids,
            cover_letter_required=cover_letter_required,
        )
        return self.cdp.call_tool("click", {"uid": submit_uid})


def fetch_otp_from_gmail(gmail: GmailMcpClient | Any, *, company: str, candidate_email: str) -> str:
    """Fetch a single-use verification OTP via Gmail MCP in deterministic Python without touching LLM state."""
    query = f'to:{candidate_email} newer_than:1d "{company}" (code OR OTP OR verification)'
    hits = gmail.search_messages(query, limit=3)
    for item in hits:
        item_id = str(item.get("id") or "")
        if not item_id:
            continue
        msg = gmail.read_message(item_id)
        hay = " ".join(
            str(msg.get(k) or "")
            for k in ("subject", "snippet", "body", "text")
        )
        m = _OTP_RE.search(hay)
        if m:
            return m.group(1) or m.group(2)
    raise RuntimeError(f"No verification OTP found in Gmail for {company!r}")
