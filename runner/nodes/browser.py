"""Serial constrained chrome-devtools MCP wrapper, password sentinel injection, and Gmail OTP extraction."""
from __future__ import annotations

import base64
import re
import threading
import time
import urllib.parse
from contextlib import contextmanager
from email.utils import parseaddr
from pathlib import Path
from dataclasses import dataclass
from typing import Any, Iterator

from runner import config, guards
from runner.env import ROOT, RunnerEnvConfig
from runner.mcp_clients import ChromeDevtoolsMcpClient, GmailMcpClient, McpUnavailableError
from runner.nodes import auditor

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
_OTP_RE = re.compile(
    r"(?i)(?:code|otp|pin|passcode|verification)[^0-9]{0,24}(\d{4,8})\b|\b(\d{4,8})\b[^0-9]{0,20}(?:code|otp|pin|passcode)"
)
_URL_RE = re.compile(r"https?://[^\s)\]>'\"]+")
_FREE_MAIL_DOMAINS = (
    "gmail.com", "googlemail.com", "outlook.com", "hotmail.com", "live.com", "yahoo.com", "icloud.com",
    "me.com", "proton.me", "protonmail.com", "aol.com",
)
_ATS_DOMAINS = (
    "greenhouse.io", "lever.co", "ashbyhq.com", "workable.com", "myworkday.com", "myworkdayjobs.com",
    "smartrecruiters.com", "recruitee.com", "teamtailor.com", "bamboohr.com", "jobvite.com", "icims.com",
    "successfactors.com", "successfactors.eu", "personio.de", "personio.com", "breezy.hr", "welcomekit.co",
    "welcometothejungle.com",
)
_COMPANY_SUFFIXES = {
    "inc", "ltd", "llc", "gmbh", "srl", "spa", "sa", "ag", "bv", "nv", "plc", "corp",
    "corporation", "group", "limited", "as", "aps", "ab", "oy", "co", "company",
}


def _same_origin(active_url: str, expected_url: str) -> bool:
    a = urllib.parse.urlsplit((active_url or "").strip())
    b = urllib.parse.urlsplit((expected_url or "").strip())
    return bool(a.scheme and b.scheme and a.scheme.lower() == b.scheme.lower() and a.netloc.lower() == b.netloc.lower())


def _squash(text: str) -> str:
    return re.sub(r"[^a-z0-9]", "", (text or "").casefold())


def _company_token(company: str) -> str:
    words = re.findall(r"[a-z0-9]+", (company or "").casefold())
    while len(words) > 1 and words[-1] in _COMPANY_SUFFIXES:
        words.pop()
    return "".join(words)


def _domain_in(domain: str, suffixes: tuple[str, ...]) -> bool:
    return any(domain == entry or domain.endswith("." + entry) for entry in suffixes)


def _header_value(msg: dict[str, Any], name: str) -> str:
    fn = getattr(auditor, "header_value", None)
    if callable(fn):
        return str(fn(msg, name) or "")
    payload = msg.get("payload") if isinstance(msg.get("payload"), dict) else {}
    for hdr in payload.get("headers") or []:
        if isinstance(hdr, dict) and str(hdr.get("name", "")).lower() == name.lower():
            return str(hdr.get("value") or "")
    return str(msg.get(name.lower()) or msg.get(name) or "")


def _decode_b64url(data: str) -> str:
    if not data:
        return ""
    padded = data + "=" * (-len(data) % 4)
    try:
        return base64.urlsafe_b64decode(padded.encode("ascii")).decode("utf-8", errors="replace")
    except Exception:
        return ""


def _extract_payload_text(payload: Any) -> str:
    if not isinstance(payload, dict):
        return ""
    chunks: list[str] = []
    body = payload.get("body")
    if isinstance(body, dict) and isinstance(body.get("data"), str):
        chunks.append(_decode_b64url(body["data"]))
    for part in payload.get("parts") or []:
        chunks.append(_extract_payload_text(part))
    return "\n".join(c for c in chunks if c)


def _extract_body_text(msg: dict[str, Any]) -> str:
    fn = getattr(auditor, "extract_body_text", None)
    if callable(fn):
        return str(fn(msg) or "")
    parts = [
        str(msg.get("body") or ""),
        str(msg.get("text") or ""),
        _extract_payload_text(msg.get("payload")),
    ]
    return "\n".join(p for p in parts if p)


def _verify_otp_sender(sender: str, company: str) -> bool:
    """Reject free-mail and unrelated sender domains for verification OTP emails."""
    _name, address = parseaddr(sender or "")
    if address.count("@") != 1:
        return False
    domain = address.rsplit("@", 1)[1].strip().lower().rstrip(".")
    if not domain or "." not in domain or " " in address:
        return False
    if _domain_in(domain, _FREE_MAIL_DOMAINS):
        return False
    token = _company_token(company)
    labels = [_squash(label) for label in domain.split(".")[:-1]]
    return bool((token and token in labels) or _domain_in(domain, _ATS_DOMAINS))


_PAGE_LINE_RE = re.compile(r"^\s*(\d+):\s*(.*)$")


def _extract_page_id(result: Any, posting_url: str = "") -> int | None:
    """Pick the tab id from a `list_pages` reply: the selected tab, else the posting URL's tab, else the first."""
    pages: list[tuple[int, str, bool]] = []
    if isinstance(result, dict) and isinstance(result.get("pages"), list):
        for page in result["pages"]:
            if isinstance(page, dict):
                pid = page.get("pageId", page.get("id"))
                if isinstance(pid, int) and not isinstance(pid, bool):
                    pages.append((pid, str(page.get("url") or ""), bool(page.get("selected") or page.get("isSelected"))))
    else:
        text = result.get("text") if isinstance(result, dict) else str(result)
        for line in str(text or "").splitlines():
            m = _PAGE_LINE_RE.match(line)
            if m:
                url = _URL_RE.search(m.group(2))
                pages.append((int(m.group(1)), url.group(0) if url else "", "[selected]" in line.lower()))
    if not pages:
        return None
    for pid, _url, selected in pages:
        if selected:
            return pid
    target = posting_url.split("#", 1)[0]
    for pid, url, _sel in pages:
        if target and url.split("#", 1)[0] == target:
            return pid
    return pages[0][0]


def _extract_selected_page_url(result: Any) -> str:
    if isinstance(result, dict):
        pages = result.get("pages")
        if isinstance(pages, list):
            return _extract_selected_page_url(pages)
        if result.get("url"):
            return str(result["url"]).strip()
        if isinstance(result.get("text"), str):
            text = result["text"]
            for line in text.splitlines():
                if "[selected]" in line.lower() or "(selected)" in line.lower():
                    m = _URL_RE.search(line)
                    if m:
                        return m.group(0)
            urls = _URL_RE.findall(text)
            return urls[0] if len(urls) == 1 else ""
        return ""
    if isinstance(result, list):
        for page in result:
            if isinstance(page, dict) and (page.get("selected") or page.get("isSelected") or page.get("active")):
                if page.get("url"):
                    return str(page["url"]).strip()
        if len(result) == 1 and isinstance(result[0], dict) and result[0].get("url"):
            return str(result[0]["url"]).strip()
        return ""
    if isinstance(result, str):
        return _extract_selected_page_url({"text": result})
    return ""


def active_page_url(cdp: ChromeDevtoolsMcpClient | Any) -> str:
    """Best-effort query of the selected Chrome tab's live URL via `list_pages`."""
    try:
        res = cdp.call_tool("list_pages", {})
    except Exception:
        return ""
    return _extract_selected_page_url(res)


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
                try:
                    guards.release_lease(token, root=root)
                except guards.GateRefusedError:
                    pass
        finally:
            BROWSER_SEMAPHORE.release()


_INTERACTIVE_ROLES = frozenset({
    "textbox", "searchbox", "combobox", "listbox", "option", "checkbox", "radio", "button",
    "link", "spinbutton", "slider", "switch", "menuitem", "menuitemcheckbox", "menuitemradio",
})
# chrome-devtools-mcp lines look like `uid=1_12 combobox ... value="x"`; text nodes carry no role: `uid=1_11 "Label"`.
_SNAPSHOT_ROLE_RE = re.compile(r'^\s*uid=\S+\s+(?:([A-Za-z][\w-]*)|")')
_SNAPSHOT_KEEP_RE = re.compile(
    r"alert|error|invalid|required|captcha|recaptcha|hcaptcha|verify you are human|security check|"
    r"upload|attached|application received|thank you|submitted|confirmation|"
    r"own words|\bAI\b|ChatGPT|generative|artificial intelligence|payment|credit card|passport|visa|sponsorship|"
    r"turnstile|cloudflare|challenge|not a robot|human verification|verification code|one-time|\botp\b|"
    r"sign in|log in|password|no longer|unavailable|closed|expired|not accepting",
    re.IGNORECASE,
)
# Roles that count as a real form (links alone must not defeat the full-snapshot fallback).
_FORM_ROLES = _INTERACTIVE_ROLES - {"link", "menuitem", "menuitemcheckbox", "menuitemradio"}
# Structural/alert roles always kept: section titles and banners the inspect LLM must see.
_STRUCTURE_ROLES = frozenset({"heading", "form", "dialog", "alert", "alertdialog", "status", "iframe", "legend", "group", "radiogroup"})
_LABEL_LOOKBACK = 3


def _snapshot_role(line: str) -> str:
    m = _SNAPSHOT_ROLE_RE.match(line)
    if not m:
        return ""
    return (m.group(1) or "statictext").lower()


def snapshot_text(raw: Any) -> str:
    """Unwrap the MCP client's `{"text": ...}` envelope; a stringified dict would collapse the tree onto one line."""
    if isinstance(raw, dict) and "text" in raw:
        return str(raw["text"])
    return str(raw)


def compact_snapshot(raw: str) -> str:
    """Keep form controls (with uids), the text nodes that label them, headings/banners, and alert/upload/confirmation lines.

    Falls back to the full snapshot when no form control survives (closed posting, login wall, link-only page).
    """
    lines = (raw or "").splitlines()
    keep: set[int] = set()
    form_controls = 0
    for i, line in enumerate(lines):
        role = _snapshot_role(line)
        if role in _INTERACTIVE_ROLES:
            form_controls += role in _FORM_ROLES
            keep.add(i)
            # question/label context: walk back over non-control lines (text nodes, headings) up to the lookback
            for j in range(i - 1, max(i - 1 - _LABEL_LOOKBACK, -1), -1):
                rj = _snapshot_role(lines[j])
                if rj in _INTERACTIVE_ROLES:
                    break
                if rj in ("statictext", "heading", "group", "legend", "radiogroup"):
                    keep.add(j)
        elif role in _STRUCTURE_ROLES or _SNAPSHOT_KEEP_RE.search(line):
            keep.add(i)
    if not form_controls:
        return raw
    return "\n".join(lines[i] for i in sorted(keep))


@contextmanager
def cdp_session(cdp: Any) -> Iterator[Any]:
    """Hold one chrome-devtools-mcp process open for a browser session (page ids and uids are process-local).

    Clients without `session()` (test fakes, already-persistent clients) are used as-is.
    """
    if not isinstance(cdp, ChromeDevtoolsMcpClient):
        yield cdp
        return
    with cdp.session() as live:
        yield live


_SNAPSHOT_LINE_RE = re.compile(r'^\s*uid=(\S+)\s+(?:([A-Za-z][\w-]*)\s*)?(?:"([^"]*)")?(.*)$')
_UPLOAD_HINT_RE = re.compile(r"attach|upload|choose file|browse|no file chosen|drop.{0,12}file|select file", re.IGNORECASE)
_UPLOAD_EXCLUDE_RE = re.compile(r"^\s*(remove|delete|clear)\b", re.IGNORECASE)
_COVER_RE = re.compile(r"cover|motivation|anschreiben|presentazione|lettre", re.IGNORECASE)
_CV_RE = re.compile(r"resume|\bcv\b|curriculum|lebenslauf", re.IGNORECASE)
_SAFE_UID_RE = re.compile(r"^[A-Za-z0-9_-]{1,40}$")  # real uids look like 1_29; the charset blocks injection via page text


def parse_snapshot_lines(raw: str) -> dict[str, tuple[str, str]]:
    """Map every `uid` in a chrome-devtools snapshot to `(role, accessible name)`; text nodes get role `statictext`."""
    out: dict[str, tuple[str, str]] = {}
    for line in (raw or "").splitlines():
        m = _SNAPSHOT_LINE_RE.match(line)
        if m and _SAFE_UID_RE.match(m.group(1)):
            role = (m.group(2) or ("statictext" if m.group(3) is not None else "")).lower()
            out[m.group(1)] = (role, m.group(3) or "")
    return out


def find_upload_uids(raw: str) -> dict[str, str]:
    """Locate file-upload controls in a snapshot: `{"cv": uid, "cover": uid}` (only the kinds found).

    Pure text parsing of untrusted page content; returned uids are validated to the `<n>_<n>` shape.
    """
    lines = (raw or "").splitlines()
    cands: list[tuple[str, str, str]] = []  # (kind, role, uid)
    for i, line in enumerate(lines):
        m = _SNAPSHOT_LINE_RE.match(line)
        if not m or not _SAFE_UID_RE.match(m.group(1)):
            continue
        role, name = (m.group(2) or "").lower(), m.group(3) or ""
        if role not in ("button", "link", "textbox") or _UPLOAD_EXCLUDE_RE.match(name):
            continue
        if not _UPLOAD_HINT_RE.search(f"{name} {m.group(4)}"):
            continue
        context = f"{name} {m.group(4)}"
        for j in range(i - 1, max(i - 4, -1), -1):
            pm = _SNAPSHOT_LINE_RE.match(lines[j])
            prole = ((pm.group(2) or ("statictext" if pm and pm.group(3) is not None else "")) if pm else "").lower()
            if prole in ("button", "textbox", "combobox", "checkbox", "radio"):
                break
            context += " " + (pm.group(3) or "" if pm else "")
        kind = "cover" if _COVER_RE.search(context) else "cv" if _CV_RE.search(context) else "unknown"
        cands.append((kind, role, m.group(1)))

    def pick(kind: str) -> str | None:
        pool = [c for c in cands if c[0] == kind]
        pool.sort(key=lambda c: c[1] != "button")  # prefer the real control over its wrapping link
        return pool[0][2] if pool else None

    found: dict[str, str] = {}
    cv, cover = pick("cv"), pick("cover")
    unknown = [c for c in cands if c[0] == "unknown"]
    if cv is None and unknown:
        cv = unknown.pop(0)[2]
    if cover is None and unknown:
        cover = unknown.pop(0)[2]
    if cv:
        found["cv"] = cv
    if cover:
        found["cover"] = cover
    return found


@dataclass
class PageRead:
    """Result of `ConstrainedBrowserSession.read_page`: a framed snapshot, or a screenshot when the snapshot failed."""

    framed: str | None = None
    screenshot: Path | None = None
    reason: str = ""


class ConstrainedBrowserSession:
    """Wraps `chrome-devtools` MCP calls to prevent local file reads, un-staged uploads, and premature submits."""

    # Newer chrome-devtools-mcp servers require `pageId` on page-scoped tools; learned from the first rejection.
    _needs_page_id = False
    _page_id: int | None = None
    _latest: dict[str, tuple[str, str]] = {}
    _history: dict[str, tuple[str, str]] = {}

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
        elif tool_name == "take_screenshot":
            shots = (self.root / "browser_sandbox/screenshots").resolve()
            target = Path(str(args.get("filePath") or "")).resolve()
            if not args.get("filePath") or not target.is_relative_to(shots):
                raise PermissionError(f"take_screenshot filePath must be under {shots}")
        elif tool_name == "upload_file":
            raw_path = str(args.get("filePath") or args.get("path") or "")
            resolved = Path(raw_path).resolve()
            if not resolved.is_relative_to(self._uploads_dir) or not resolved.is_file():
                raise PermissionError(f"upload_file path must be a staged file under {self._uploads_dir}: {raw_path!r}")
        result = self._cdp_call(tool_name, args)
        if tool_name == "navigate_page":
            self._page_id = None  # the tab list may have changed; re-resolve on next use
        elif tool_name == "take_snapshot":
            self._record_snapshot(snapshot_text(result))
        return result

    def _record_snapshot(self, text: str) -> None:
        parsed = parse_snapshot_lines(text)
        if parsed:
            self._latest = parsed
            self._history = {**self._history, **parsed}

    def resolve_uid(self, uid: str, label: str = "") -> str:
        """Return a uid valid in the latest snapshot of this process (uids from other snapshots/processes go stale).

        Matches on the remembered role/name (or the supplied label); refuses rather than guesses when ambiguous.
        """
        if not uid:
            return uid
        if not self._latest:
            self.call_safe("take_snapshot", {})
        latest = self._latest
        want = (label or "").strip().lower()
        if uid in latest and (not want or not latest[uid][1] or want in latest[uid][1].lower()):
            return uid
        role, name = self._history.get(uid, (None, label))
        name = (name or "").strip().lower()
        suffix = uid.split("_", 1)[-1]
        pool = [u for u, (r, _n) in latest.items() if r in _INTERACTIVE_ROLES and (role is None or r == role)]
        if name:
            hits = [u for u in pool if name in latest[u][1].lower()]
        else:
            hits = [u for u in pool if u.split("_", 1)[-1] == suffix]
        if len(hits) != 1:
            raise PermissionError(f"cannot re-resolve stale uid {uid!r} (label {label!r}): {len(hits)} candidates")
        return hits[0]

    def upload_uids(self) -> dict[str, str]:
        """Fresh full snapshot -> file-upload control uids for this process (`cv`, `cover`)."""
        return find_upload_uids(snapshot_text(self.call_safe("take_snapshot", {})))

    def capture_screenshot(self) -> Path:
        shots = (self.root / "browser_sandbox/screenshots")
        shots.mkdir(parents=True, exist_ok=True)
        path = shots / f"shot-{int(time.time() * 1000)}.png"
        self.call_safe("take_screenshot", {"filePath": str(path), "format": "png"})
        if not path.is_file() or path.stat().st_size == 0:
            raise McpUnavailableError(f"take_screenshot produced no image at {path}")
        return path

    def read_page(self, *, compact: bool = True) -> PageRead:
        """Framed snapshot when readable; otherwise a screenshot (snapshot error, empty tree, or no uid lines)."""
        reason = ""
        try:
            framed = self.snapshot_framed(compact=compact)
            if len(parse_snapshot_lines(framed)) >= 2:
                return PageRead(framed=framed)
            reason = "snapshot contained no readable page tree"
        except McpUnavailableError as exc:
            reason = f"snapshot failed: {exc}"
        return PageRead(screenshot=self.capture_screenshot(), reason=reason)

    def _resolve_page_id(self) -> int:
        if self._page_id is None:
            self._page_id = _extract_page_id(self.cdp.call_tool("list_pages", {}), self.posting_url)
        if self._page_id is None:
            raise McpUnavailableError("chrome-devtools list_pages returned no pages to target")
        return self._page_id

    def _with_page_id(self, tool_name: str, args: dict[str, Any]) -> dict[str, Any]:
        out = {**args, "pageId": self._resolve_page_id()}
        if tool_name == "upload_file" and "filePath" in out and "filePaths" not in out:
            out["filePaths"] = [out.pop("filePath")]
        return out

    def _cdp_call(self, tool_name: str, args: dict[str, Any]) -> Any:
        """Call the MCP tool; adapt to servers that require `pageId` (learned from the first rejection)."""
        if tool_name in ("list_pages", "new_page") or "pageId" in args:
            return self.cdp.call_tool(tool_name, args)
        if self._needs_page_id:
            return self.cdp.call_tool(tool_name, self._with_page_id(tool_name, args))
        try:
            return self.cdp.call_tool(tool_name, args)
        except McpUnavailableError as exc:
            if "pageId" not in str(exc):
                raise
            self._needs_page_id = True
            return self.cdp.call_tool(tool_name, self._with_page_id(tool_name, args))

    def snapshot_framed(self, compact: bool = True) -> str:
        raw = snapshot_text(self.call_safe("take_snapshot", {}))
        if compact:
            raw = compact_snapshot(raw)
        return config.frame_untrusted(raw, source=self.posting_url)

    def fill_field(self, *, uid: str, value: str, active_url: str) -> Any:
        if PASSWORD_SENTINEL in value:
            if not _same_origin(active_url, self.posting_url):
                raise PermissionError(f"Refusing password injection on mismatched origin: {active_url!r} != {self.posting_url!r}")
            try:
                pages_res = self.cdp.call_tool("list_pages", {})
            except Exception as exc:
                raise PermissionError(f"Refusing password injection: unable to query live active tab URL ({exc})") from exc
            live_url = _extract_selected_page_url(pages_res)
            if not live_url:
                raise PermissionError("Refusing password injection: list_pages returned no active tab URL")
            if not _same_origin(live_url, self.posting_url):
                raise PermissionError(f"Refusing password injection on mismatched live origin: {live_url!r} != {self.posting_url!r}")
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
        return self._cdp_call("click", {"uid": submit_uid})


def fetch_otp_from_gmail(gmail: GmailMcpClient | Any, *, company: str, candidate_email: str) -> str:
    """Fetch a single-use verification OTP via Gmail MCP in deterministic Python without touching LLM state."""
    query = f'to:{candidate_email} newer_than:1d "{company}" (code OR OTP OR verification)'
    hits = gmail.search_messages(query, limit=3)
    for item in hits:
        item_id = str(item.get("id") or "")
        if not item_id:
            continue
        msg = gmail.read_message(item_id)
        sender = _header_value(msg, "From")
        if not _verify_otp_sender(sender, company):
            continue
        subject = _header_value(msg, "Subject")
        hay = " ".join(
            [
                subject,
                str(msg.get("snippet") or ""),
                _extract_body_text(msg),
            ]
        )
        m = _OTP_RE.search(hay)
        if m:
            return m.group(1) or m.group(2)
    raise RuntimeError(f"No verified verification OTP found in Gmail for {company!r}")
