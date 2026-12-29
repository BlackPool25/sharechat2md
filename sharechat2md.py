#!/usr/bin/env python3
"""sharechat2md — public ChatGPT / Claude / Gemini / Grok share link -> Markdown.

Usage:
    sharechat2md <url> [<url> ...]            # auto-named .md file(s) in cwd
    sharechat2md <url> -o out.md              # explicit file (overwrites)
    sharechat2md <url> -o -                   # markdown to stdout
    sharechat2md <url> --format json          # versioned JSON archive instead
    sharechat2md <url> --download-assets      # also download http(s) attachments
    sharechat2md inspect <url>                # counts only, writes nothing
    sharechat2md verify <archive.json>        # validate a JSON archive
    sharechat2md capture                      # bookmarklet capture for bot-walled links

No browser automation, no login, no API key, stdlib only. Endpoint-first:
- ChatGPT: GET chatgpt.com/backend-api/share/<id> (mapping tree), fallback to
  the React-Router turbo-stream payload in the share page HTML.
- Claude:  GET claude.ai/api/chat_snapshots/<id>?rendering_mode=messages&render_all_tools=true
- Gemini:  share page WIZ_global_data -> batchexecute RPC ujx1Bf (also resolves
  share.gemini.google/<token> and g.co/gemini/share/<id> short links).
- Grok:    GET grok.com/rest/app-chat/share_links/<id> (keyed JSON).

Visible conversation by default: user + final assistant text, plus the visuals
and files a viewer actually sees — generated/uploaded images and audio,
generated files, citations as numbered Sources, and Claude artifacts/file
creations rendered as fenced code. Thinking and tool calls are always preserved
in JSON and rendered only with --include-thinking/--include-tools. Unknown
block types degrade to a placeholder note and a finding, not a crash.

Parsers adapted from hehee9/llm-shared-chat-extractor (MIT, see LICENSE).
allow: SIZE_OK — vendored provider parsers for three brittle undocumented APIs in one stdlib file.
shortcut: audio is preserved/linked, not transcribed; run --download-assets for offline copies, upgrade with an ASR pass if transcripts are needed.
"""

from __future__ import annotations

import base64
import html
import http.server
from concurrent.futures import ThreadPoolExecutor
import json
import os
import re
import shutil
import subprocess
import sys
import tempfile
import time
import unicodedata
import urllib.error
import urllib.parse
import urllib.request
from dataclasses import dataclass
from datetime import date, datetime, timezone
from http.cookiejar import CookieJar
from pathlib import Path
from typing import Any, Literal

__version__ = "1.0.0"

DEFAULT_USER_AGENT = (
    "Mozilla/5.0 (Windows NT 10.0; Win64; x64) "
    "AppleWebKit/537.36 (KHTML, like Gecko) "
    "Chrome/124.0.0.0 Safari/537.36"
)


class ShareExtractError(RuntimeError):
    """Raised when a shared conversation cannot be fetched or parsed."""

    def __init__(self, message: str, *, status: int | None = None) -> None:
        super().__init__(message)
        self.status = status


MAX_RESPONSE_BYTES = 64 * 1024 * 1024
MAX_DOWNLOAD_BYTES = 256 * 1024 * 1024

ServiceName = Literal["chatgpt", "claude", "gemini", "grok"]


_RETRY_STATUSES = {429, 500, 502, 503, 504}


def _retry_delay(exc: Any, attempt: int) -> float:
    headers = getattr(exc, "headers", None) or getattr(exc, "hdrs", None)
    retry_after = headers.get("Retry-After") if headers is not None else None
    if retry_after is not None:
        try:
            return min(float(retry_after), 10.0)
        except (TypeError, ValueError):
            pass
    return float(2 ** attempt)


@dataclass(frozen=True)
class ParsedShareUrl:
    service: ServiceName
    share_id: str
    url: str
    needs_resolve: bool = False  # short link whose token is not the share id


class HttpClient:
    def __init__(self, timeout: float = 40.0, user_agent: str = DEFAULT_USER_AGENT) -> None:
        self.timeout = timeout
        self.user_agent = user_agent
        self.cookies = CookieJar()
        self.opener = urllib.request.build_opener(urllib.request.HTTPCookieProcessor(self.cookies))

    def _deadline(self) -> float:
        return time.monotonic() + max(60.0, self.timeout * 4)

    def _read_capped(self, response: Any, deadline: float, cap: int) -> bytes:
        chunks: list[bytes] = []
        total = 0
        while True:
            if time.monotonic() > deadline:
                raise ShareExtractError("request timed out (total deadline exceeded)")
            chunk = response.read(1024 * 64)
            if not chunk:
                break
            total += len(chunk)
            if total > cap:
                raise ShareExtractError(f"response exceeds size limit ({cap // (1024 * 1024)} MiB)")
            chunks.append(chunk)
        return b"".join(chunks)

    def _fetch(self, url: str, headers: dict[str, str], *, params: dict[str, Any] | None = None) -> tuple[str, bytes]:
        """GET with scheme check, total deadline, size cap, and transient retries.

        Retries (max 2, backoff honoring Retry-After) only on 429/5xx and
        connection/timeout errors — never on 401/403/404, so dead or walled
        shares fail fast. Returns (final_url, body).
        """
        if urllib.parse.urlparse(url).scheme not in {"http", "https"}:
            raise ShareExtractError(f"refusing non-http(s) URL: {url}")
        last_error: ShareExtractError | None = None
        for attempt in range(3):
            req = urllib.request.Request(url, headers=headers, **(params or {}))
            try:
                with self.opener.open(req, timeout=self.timeout) as response:
                    return response.geturl(), self._read_capped(response, self._deadline(), MAX_RESPONSE_BYTES)
            except urllib.error.HTTPError as exc:
                last_error = ShareExtractError(f"request failed for {url}: HTTP {exc.code} {exc.reason}", status=exc.code)
                if exc.code not in _RETRY_STATUSES or attempt == 2:
                    raise last_error from exc
                time.sleep(_retry_delay(exc, attempt))
            except ShareExtractError as exc:
                last_error = exc
                if "timed out" not in str(exc) or attempt == 2:
                    raise
                time.sleep(2 ** attempt)
            except (urllib.error.URLError, TimeoutError, ConnectionError) as exc:
                last_error = ShareExtractError(f"request failed for {url}: {exc}")
                if attempt == 2:
                    raise last_error from exc
                time.sleep(2 ** attempt)
            except Exception as exc:  # urllib wraps useful network details in several exception types.
                raise ShareExtractError(f"request failed for {url}: {exc}") from exc
        raise last_error or ShareExtractError(f"request failed for {url}")

    def request(
        self,
        url: str,
        *,
        method: str = "GET",
        data: bytes | None = None,
        headers: dict[str, str] | None = None,
        accept: str = "*/*",
        referer: str | None = None,
    ) -> bytes:
        req_headers = {
            "User-Agent": self.user_agent,
            "Accept": accept,
            "Accept-Language": "ko-KR,ko;q=0.9,en-US;q=0.8,en;q=0.7",
        }
        if referer:
            req_headers["Referer"] = referer
        if headers:
            req_headers.update(headers)
        _, body = self._fetch(url, req_headers, params={"data": data, "method": method})
        return body

    def get_text(self, url: str, *, referer: str | None = None) -> str:
        body = self.request(url, accept="text/html,application/xhtml+xml,*/*", referer=referer)
        return body.decode("utf-8", errors="replace")

    def get_text_final_url(self, url: str) -> tuple[str, str]:
        """GET *url* following redirects; return (final_url, decoded_body)."""
        final_url, body = self._fetch(
            url,
            {
                "User-Agent": self.user_agent,
                "Accept": "text/html,application/xhtml+xml,*/*",
                "Accept-Language": "en-US,en;q=0.9",
            },
        )
        return final_url, body.decode("utf-8", errors="replace")

    def _download_attempt(self, url: str, part: Path) -> tuple[str | None, bool, float]:
        """One download attempt into *part*. Returns (error, transient, retry_delay)."""
        try:
            req = urllib.request.Request(url, headers={"User-Agent": self.user_agent})
            deadline = time.monotonic() + max(120.0, self.timeout * 8)
            total = 0
            with urllib.request.urlopen(req, timeout=self.timeout) as response, part.open("wb") as out:
                while True:
                    if time.monotonic() > deadline:
                        return ("download timed out (total deadline exceeded)", True, 1.0)
                    chunk = response.read(1024 * 64)
                    if not chunk:
                        break
                    total += len(chunk)
                    if total > MAX_DOWNLOAD_BYTES:
                        return ("download exceeds size limit (256 MiB)", False, 0.0)
                    out.write(chunk)
            return (None, False, 0.0)
        except urllib.error.HTTPError as exc:
            return (f"HTTP {exc.code} {exc.reason}", exc.code in _RETRY_STATUSES, _retry_delay(exc, 0))
        except (urllib.error.URLError, TimeoutError, ConnectionError) as exc:
            return (f"{exc}", True, 1.0)
        except Exception as exc:
            return (f"{exc}", False, 0.0)

    def download(self, url: str, dest: Path) -> str | None:
        """Stream *url* to *dest* via a .part file (thread-safe: plain urlopen, no shared opener).

        Retries transient failures twice. Returns None on success, error string on
        failure; never touches a pre-existing *dest* on failure.
        """
        if urllib.parse.urlparse(url).scheme not in {"http", "https"}:
            return f"refusing non-http(s) download: {url}"
        part = dest.with_name(dest.name + ".part")
        error: str | None = "download failed"
        for attempt in range(3):
            try:
                if part.is_symlink():
                    part.unlink()
                dest.parent.mkdir(parents=True, exist_ok=True)
            except OSError as exc:
                return f"{exc}"
            error, transient, delay = self._download_attempt(url, part)
            if error is None:
                try:
                    os.replace(part, dest)
                    return None
                except OSError as exc:
                    return f"{exc}"
            try:
                part.unlink(missing_ok=True)
            except OSError:
                pass
            if not transient or attempt == 2:
                break
            time.sleep(delay if attempt == 0 else max(delay, 2.0))
        return error

    def download_bytes(self, url: str, cap: int = 32 * 1024 * 1024) -> tuple[bytes | None, str | None]:
        """Fetch *url* into memory (for --embed-assets); 2 attempts on transient failures."""
        if urllib.parse.urlparse(url).scheme not in {"http", "https"}:
            return None, f"refusing non-http(s) download: {url}"
        error: str | None = "download failed"
        for attempt in range(2):
            try:
                req = urllib.request.Request(url, headers={"User-Agent": self.user_agent})
                deadline = time.monotonic() + max(120.0, self.timeout * 8)
                chunks: list[bytes] = []
                total = 0
                with urllib.request.urlopen(req, timeout=self.timeout) as response:
                    while True:
                        if time.monotonic() > deadline:
                            return None, "download timed out (total deadline exceeded)"
                        chunk = response.read(1024 * 64)
                        if not chunk:
                            break
                        total += len(chunk)
                        if total > cap:
                            return None, "download exceeds embed size limit (32 MiB)"
                        chunks.append(chunk)
                return b"".join(chunks), None
            except urllib.error.HTTPError as exc:
                error = f"HTTP {exc.code} {exc.reason}"
                if exc.code in _RETRY_STATUSES and attempt == 0:
                    time.sleep(_retry_delay(exc, attempt))
                    continue
                return None, error
            except (urllib.error.URLError, TimeoutError, ConnectionError) as exc:
                error = f"{exc}"
                if attempt == 0:
                    time.sleep(1.0)
                    continue
                return None, error
            except Exception as exc:
                return None, f"{exc}"
        return None, error

    def get_json(self, url: str, *, referer: str | None = None) -> Any:
        body = self.request(url, accept="application/json,*/*", referer=referer)
        try:
            return json.loads(body)
        except (json.JSONDecodeError, UnicodeDecodeError) as exc:
            raise ShareExtractError(f"invalid JSON from {url}: {body[:200]!r}") from exc

    def post_form(self, url: str, data: dict[str, str], *, referer: str | None = None) -> str:
        encoded = urllib.parse.urlencode(data).encode("utf-8") + b"&"
        origin = urllib.parse.urlunparse(urllib.parse.urlparse(url)._replace(path="", params="", query="", fragment=""))
        body = self.request(
            url,
            method="POST",
            data=encoded,
            accept="*/*",
            referer=referer,
            headers={
                "Content-Type": "application/x-www-form-urlencoded;charset=UTF-8",
                "Origin": origin,
                "X-Same-Domain": "1",
            },
        )
        return body.decode("utf-8", errors="replace")


def detect_share_url(value: str) -> ParsedShareUrl | None:
    text = value.strip()
    if "://" not in text:
        text = "https://" + text.lstrip("/")  # scheme-relative or bare host/path
    parsed = urllib.parse.urlparse(text)
    host = (parsed.hostname or "").lower()
    parts = [part for part in parsed.path.split("/") if part]
    clean_url = urllib.parse.urlunparse(parsed._replace(netloc=host, fragment=""))
    if host in {"chatgpt.com", "www.chatgpt.com"} and len(parts) >= 2 and parts[0] == "share":
        return ParsedShareUrl("chatgpt", parts[1], clean_url)
    if host in {"claude.ai", "www.claude.ai"} and len(parts) >= 2 and parts[0] == "share":
        return ParsedShareUrl("claude", parts[1], clean_url)
    if host in {"gemini.google.com", "www.gemini.google.com"} and len(parts) >= 2 and parts[0] == "share":
        return ParsedShareUrl("gemini", parts[1], urllib.parse.urlunparse(parsed._replace(netloc=host, query="", fragment="")))
    if host in {"g.co", "www.g.co"} and len(parts) >= 3 and parts[0] == "gemini" and parts[1] == "share":
        return ParsedShareUrl("gemini", parts[2], f"https://gemini.google.com/share/{parts[2]}")
    if host in {"share.gemini.google", "www.share.gemini.google"} and len(parts) >= 1:
        return ParsedShareUrl("gemini", parts[0], clean_url, needs_resolve=True)
    if host in {"grok.com", "www.grok.com"} and len(parts) >= 2 and parts[0] == "share":
        return ParsedShareUrl("grok", parts[1], clean_url)
    return None


def _require_supported(url: str) -> ParsedShareUrl:
    parsed = detect_share_url(url)
    if not parsed:
        raise ShareExtractError(
            "supported URLs: chatgpt.com/share/<id>, claude.ai/share/<id>, gemini.google.com/share/<id>, "
            "share.gemini.google/<token>, g.co/gemini/share/<id>, grok.com/share/<id>"
        )
    return parsed


def _title_from_html(raw_html: str) -> str | None:
    match = re.search(r"<title>(.*?)</title>", raw_html, re.I | re.S)
    if not match:
        return None
    title = html.unescape(re.sub(r"\s+", " ", match.group(1)).strip())
    if title.startswith("ChatGPT - "):
        title = title[len("ChatGPT - ") :]
    return title or None


def _iso_time(value: Any) -> str | None:
    if value is None or isinstance(value, bool):
        return None
    try:
        if isinstance(value, list) and value:
            seconds = float(value[0]) + (float(value[1]) / 1_000_000_000 if len(value) > 1 and value[1] else 0)
        elif isinstance(value, str) and re.match(r"^\d{4}-\d\d-\d\dT", value):
            return value
        else:
            seconds = float(value)
        return datetime.fromtimestamp(seconds, tz=timezone.utc).isoformat()
    except (TypeError, ValueError, OSError, OverflowError):
        return None


def _as_dict(value: Any) -> dict[str, Any]:
    return value if isinstance(value, dict) else {}


def _message(
    role: str,
    content: str,
    *,
    timestamp: str | None = None,
    msg_id: Any = None,
    model: Any = None,
    attachments: list[dict[str, str]] | None = None,
    sources: list[dict[str, Any]] | None = None,
    thinking: str = "",
    tools: list[dict[str, str]] | None = None,
) -> dict[str, Any]:
    return {
        "role": role,
        "content": content,
        "timestamp": timestamp,
        "id": None if msg_id is None else str(msg_id),
        "model": None if model is None else str(model),
        # Each: {"kind": image|audio|video|file, "name": str, "url": str, "ref": str}
        # url = http(s)/data: link when the payload has one; ref = provider asset id/path otherwise.
        "attachments": attachments or [],
        # Numbered web sources: {"n": int, "label": str, "url": str, "excerpt": str}
        "sources": sources or [],
        # Provider-shown reasoning summary (always preserved in JSON; Markdown only with --include-thinking)
        "thinking": thinking or "",
        # Non-rendered tool calls: {"name": str, "input": str, "result": str} (Markdown only with --include-tools)
        "tools": tools or [],
    }


def _number_sources(raw_sources: list[dict[str, str]]) -> list[dict[str, Any]]:
    """Dedupe by URL, assign 1-based numbers in first-seen order."""
    out: list[dict[str, Any]] = []
    seen: dict[str, int] = {}
    for src in raw_sources:
        url = src.get("url") or ""
        if not url or url in seen:
            continue
        seen[url] = len(out) + 1
        entry: dict[str, Any] = {"n": seen[url], "label": src.get("label") or url, "url": url}
        if src.get("excerpt"):
            entry["excerpt"] = src["excerpt"]
        out.append(entry)
    return out


def _sources_markdown(sources: list[dict[str, Any]]) -> str:
    if not sources:
        return ""
    lines = ["**Sources:**", ""]
    for src in sources:
        line = f"{src['n']}. [{src['label']}]({src['url']})"
        excerpt = src.get("excerpt")
        if excerpt:
            excerpt = excerpt.strip()
            if len(excerpt) > 150:
                excerpt = excerpt[:150].rstrip() + "…"
            line += f" — {excerpt}"
        lines.append(line)
    return "\n".join(lines)


SCHEMA_VERSION = 1


def _conversation(
    service: str,
    parsed: ParsedShareUrl,
    title: str,
    messages: list[dict[str, Any]],
    metadata: dict[str, Any] | None = None,
    findings: list[dict[str, str]] | None = None,
) -> dict[str, Any]:
    if not messages:
        raise ShareExtractError("no visible user/final assistant messages found")
    all_findings: list[dict[str, str]] = list(findings or [])
    for msg in messages:
        for att in msg.get("attachments") or []:
            if att.get("ref") and not att.get("url"):
                all_findings.append({"code": "asset_without_url", "message": f"attachment '{att.get('name')}' has no public URL (ref: {att.get('ref')})"})
        if re.search(r"_\[[^\]]*part[^\]]*\]", str(msg.get("content") or "")):
            all_findings.append({"code": "unknown_content_block", "message": f"unknown content block kept as placeholder in {msg.get('role')} message {msg.get('id')}"})
        if re.search(r"<(box|Chart|AsyncImage|grid-item|table-cell)\b", str(msg.get("content") or "")):
            all_findings.append({"code": "unmodelled_visual_markup", "message": f"visual widget markup remained after conversion in {msg.get('role')} message {msg.get('id')}"})
    return {
        "schema_version": SCHEMA_VERSION,
        "service": service,
        "share_id": parsed.share_id,
        "source_url": parsed.url,
        "title": title or parsed.share_id,
        "retrieved_at": datetime.now(timezone.utc).isoformat(),
        "messages": messages,
        "metadata": metadata or {},
        "findings": all_findings,
    }


def _extract_chatgpt_stream_table(raw_html: str) -> list[Any]:
    for match in re.finditer(r'streamController\.enqueue\(("(?:\\.|[^"\\])*")\)', raw_html):
        encoded_arg = match.group(1)
        try:
            chunk = json.loads(encoded_arg)
        except json.JSONDecodeError:
            continue
        if not isinstance(chunk, str) or not chunk.lstrip().startswith("["):
            continue
        try:
            table = json.loads(chunk)
        except json.JSONDecodeError:
            continue
        if isinstance(table, list) and table:
            return table
    raise ShareExtractError("ChatGPT streamController data was not found")


def _decode_react_router_table(table: list[Any]) -> Any:
    memo: dict[int, Any] = {}
    resolving: set[int] = set()

    def decode_value(value: Any) -> Any:
        if type(value) is int:  # bool is an int subclass — JSON true must not become a ref
            return decode_ref(value)
        if isinstance(value, list):
            return [decode_value(item) for item in value]
        if isinstance(value, dict):
            out: dict[str, Any] = {}
            for key, child in value.items():
                decoded_key = decode_ref(int(key[1:])) if isinstance(key, str) and re.fullmatch(r"_\d+", key) else key
                out[str(decoded_key)] = decode_value(child)
            return out
        return value

    def decode_ref(index: int) -> Any:
        if index == -5:
            return None
        if index < 0 or index >= len(table):
            return None
        if index in memo:
            return memo[index]
        if index in resolving:
            return {"$ref": index}
        resolving.add(index)
        raw = table[index]
        if isinstance(raw, list):
            out: list[Any] = []
            memo[index] = out
            out.extend(decode_value(item) for item in raw)
        elif isinstance(raw, dict):
            out = {}
            memo[index] = out
            for key, child in raw.items():
                decoded_key = decode_ref(int(key[1:])) if isinstance(key, str) and re.fullmatch(r"_\d+", key) else key
                out[str(decoded_key)] = decode_value(child)
        else:
            out = raw
            memo[index] = out
        resolving.remove(index)
        return out

    try:
        return decode_ref(0)
    except RecursionError as exc:
        raise ShareExtractError("ChatGPT stream table nested too deeply") from exc


def _get_chatgpt_share_data(decoded_root: dict[str, Any]) -> dict[str, Any]:
    loader = _as_dict(decoded_root).get("loaderData")
    if isinstance(loader, dict):
        for key, value in loader.items():
            if isinstance(key, str) and key.startswith("routes/share.") and isinstance(value, dict):
                data = _as_dict(value.get("serverResponse")).get("data")
                if isinstance(data, dict):
                    return data
    raise ShareExtractError("ChatGPT share data was not found in loaderData")


_AUDIO_EXTS = {".mp3", ".wav", ".m4a", ".ogg", ".opus", ".flac", ".aac", ".webm"}
_VIDEO_EXTS = {".mp4", ".mov", ".mkv", ".webm"}
_IMAGE_EXTS = {".png", ".jpg", ".jpeg", ".gif", ".webp", ".svg", ".bmp", ".avif"}


def _kind_for(name: str, hint: str = "") -> str:
    """Classify an attachment as image/audio/video/file from name or provider hint."""
    ext = Path(name.lower()).suffix
    if hint == "image" or ext in _IMAGE_EXTS:
        return "image"
    if hint == "audio" or ext in _AUDIO_EXTS:
        return "audio"
    if hint == "video" or ext in _VIDEO_EXTS:
        return "video"
    return "file"


def _attachment(kind: str, name: str, url: str = "", ref: str = "") -> dict[str, str]:
    return {"kind": kind, "name": name, "url": url, "ref": ref}


def _chatgpt_parts_to_md(parts: Any) -> tuple[str, list[dict[str, str]]]:
    """ChatGPT text/multimodal parts -> (inline markdown text, attachments).

    String parts are body text (may contain image refs the viewer sees inline);
    dict parts carry asset_pointers for uploads/generated images/audio/files.
    """
    chunks: list[str] = []
    attachments: list[dict[str, str]] = []
    if isinstance(parts, str):
        return (parts, attachments) if parts else ("", attachments)
    if not isinstance(parts, list):
        return "", attachments
    for part in parts:
        if isinstance(part, str):
            if part:
                chunks.append(part)
        elif isinstance(part, dict):
            if isinstance(part.get("text"), str) and part["text"]:
                chunks.append(part["text"])  # fall through: a part can carry text AND an asset
            pointer = part.get("asset_pointer") or part.get("image_asset_pointer") or ""
            pointer = pointer if isinstance(pointer, str) else ""
            ctype = part.get("content_type") if isinstance(part.get("content_type"), str) else ""
            name = part.get("name") or part.get("file_name") or ""
            name = name if isinstance(name, str) else ""
            if pointer.startswith(("http://", "https://")):
                kind = _kind_for(name or pointer, ctype)
                attachments.append(_attachment(kind, name or Path(urllib.parse.urlparse(pointer).path).name, url=pointer))
            elif pointer:
                kind = _kind_for(name or pointer, ctype)
                attachments.append(_attachment(kind, name or pointer.rsplit("/", 1)[-1], ref=pointer))
            elif not (isinstance(part.get("text"), str) and part["text"]):
                chunks.append(f"_[{ctype or 'content'} part]")
        elif part is not None:
            chunks.append(f"_[content part: {str(part)[:80]}]")
    return "\n".join(chunks), attachments


def _chatgpt_content_to_text(content: dict[str, Any]) -> str:
    content = _as_dict(content)
    content_type = content.get("content_type")
    if content_type in {"text", "multimodal_text"}:
        text, _ = _chatgpt_parts_to_md(content.get("parts"))
        return text
    if content_type == "code":
        text = content.get("text") or "\n".join(str(part) for part in content.get("parts") or [] if part is not None)
        language = content.get("language") or ""
        return f"```{language}\n{text}\n```" if text else ""
    return ""


def _generated_file_paths(content: dict[str, Any]) -> list[str]:
    """File paths a code-interpreter/tool step produced (charts, downloads...)."""
    content = _as_dict(content)
    blob = "\n".join(str(content.get(k) or "") for k in ("text", "parts"))
    paths = re.findall(r"/mnt/data/[^\s\"')\]]+", blob)
    return list(dict.fromkeys(p.rstrip(".,") for p in paths))


def _apply_chatgpt_references(text: str, references: Any) -> tuple[str, list[dict[str, Any]]]:
    """Replace matched spans with [[n]](url) and return deduped numbered sources."""
    result = text or ""
    raw_sources: list[dict[str, str]] = []
    if isinstance(references, list):
        replacements: list[tuple[str, str]] = []
        url_number: dict[str, int] = {}
        for ref in references:
            if not isinstance(ref, dict) or ref.get("type") == "sources_footnote":
                continue
            matched = ref.get("matched_text")
            if not isinstance(matched, str) or not matched.strip() or matched not in result:
                continue
            label = str(ref.get("name") or ref.get("alt") or "source")
            label_match = re.match(r"^\(\[(.*)\]\(.*\)\)$", label.strip(), re.S) or re.match(r"^\[(.*)\]\(.*\)$", label.strip(), re.S)
            if label_match:
                label = label_match.group(1).strip() or label
            urls: list[str] = []
            items = ref.get("items")
            if isinstance(items, (list, tuple)):
                for item in items:
                    if isinstance(item, dict) and isinstance(item.get("url"), str) and item["url"]:
                        urls.append(item["url"])
            safe_urls = ref.get("safe_urls")
            if isinstance(safe_urls, (list, tuple)):
                urls.extend(url for url in safe_urls if isinstance(url, str))
            if urls:
                url = urls[0]
                if url not in url_number:
                    url_number[url] = len(url_number) + 1
                    raw_sources.append({"label": label, "url": url})
                markdown = f"[[{url_number[url]}]]({url})"
            else:
                markdown = label
            replacements.append((matched, markdown))
        for matched, markdown in sorted(replacements, key=lambda item: len(item[0]), reverse=True):
            result = result.replace(matched, markdown)
    sources = _number_sources(raw_sources)
    if "" in result:
        result = re.sub(r"filecite([^]+)", r"[file citation: \1]", result)
        result = re.sub(r"cite([^]+)", r"[citation: \1]", result)
    return result, sources


def _replace_chatgpt_references(text: str, references: Any) -> str:
    return _apply_chatgpt_references(text, references)[0]


_VISUAL_TAGS = {"box", "row", "col", "stack", "grid", "grid-item", "table", "table-row", "table-cell", "list", "list-item", "text", "title", "badge", "icon", "divider", "link", "entity", "cite", "chart", "asyncimage", "asyncimagegroup"}


def _chatgpt_visual_markup_to_md(text: str) -> str:
    """Convert ChatGPT visual-widget markup to readable Markdown.

    Assistant answers can embed UI widgets (<box>/<text>/<badge>/<grid>/…)
    instead of plain Markdown. Unwrap containers, rebuild simple tables and
    lists, turn charts into headed tables, and degrade image-by-query widgets
    (which carry no URL in the share payload) to explicit placeholders.
    Unknown leftovers are swept so no widget tags leak into the output.
    """
    if "<" not in text:
        return text
    result = text

    def image_note(query: str) -> str:
        query = " ".join(query.split())
        return f"🖼️ Image: “{query}” (no public URL in share payload)" if query else "🖼️ Image (no public URL in share payload)"

    def group_repl(match: "re.Match[str]") -> str:
        queries = re.findall(r'"([^"]+)"', match.group(1))
        return "\n\n" + "\n\n".join(image_note(q) for q in queries) + "\n\n" if queries else "\n\n"

    result = re.sub(r"<AsyncImageGroup\b[^>]*?query=\{\[(.*?)\]\}[^>]*/>", group_repl, result, flags=re.S)

    def image_repl(match: "re.Match[str]") -> str:
        qm = re.search(r'query="([^"]*)"', match.group(0))
        return "\n\n" + image_note(qm.group(1) if qm else "") + "\n\n"

    result = re.sub(r"<AsyncImage\b[^>]*/>", image_repl, result)

    def chart_repl(match: "re.Match[str]") -> str:
        tag = match.group(0)
        raw = re.search(r"content=\{\{(.*)\}\}\s*/>$", tag, re.S)
        data = None
        if raw:
            body = raw.group(1).strip()
            for candidate in (body, "{" + body + "}"):
                try:
                    data = json.loads(candidate)
                    break
                except (json.JSONDecodeError, TypeError, ValueError):
                    continue
        if not isinstance(data, dict):
            return "\n\n_Chart (data not readable from share payload)_\n\n"
        meta = data.get("meta") if isinstance(data.get("meta"), dict) else {}
        title = str(meta.get("title") or "Chart")
        lines = [f"**Chart: {title}**", ""]
        if isinstance(meta.get("description"), str) and meta["description"].strip():
            lines += [f"_{meta['description'].strip()}_", ""]
        rows = data.get("data") if isinstance(data.get("data"), list) else []
        name_key = data.get("nameKey") if isinstance(data.get("nameKey"), str) else ""
        value_key = data.get("valueKey") if isinstance(data.get("valueKey"), str) else ""
        dict_rows = [r for r in rows if isinstance(r, dict)]
        if dict_rows and name_key and value_key:
            lines.append(f"| {name_key} | {value_key} |")
            lines.append("| --- | --- |")
            for row in dict_rows[:50]:
                lines.append(f"| {row.get(name_key, '')} | {row.get(value_key, '')} |")
        return "\n\n" + "\n".join(lines) + "\n\n"

    result = re.sub(r"<Chart\b[^>]*?/>", chart_repl, result, flags=re.S)

    def attr_repl(tag_name: str, attr: str):
        def repl(match: "re.Match[str]") -> str:
            am = re.search(rf'{attr}="([^"]*)"', match.group(0))
            return am.group(1) if am else ""

        return repl

    result = re.sub(r"<Link\b[^>]*/>", attr_repl("Link", "title"), result)
    result = re.sub(r"<Entity\b[^>]*/>", attr_repl("Entity", "value"), result)
    result = re.sub(r"<Cite\b[^>]*/>", "", result)
    result = re.sub(r"<icon\b[^>]*name=\"arrow-down\"[^>]*/>", "↓", result, flags=re.I)
    result = re.sub(r"<icon\b[^>]*name=\"arrow-right\"[^>]*/>", "→", result, flags=re.I)
    result = re.sub(r"<icon\b[^>]*/>", "", result, flags=re.I)
    result = re.sub(r"<divider\b[^>]*/>", "\n\n---\n\n", result, flags=re.I)
    # Server-templated repeats: keep the inner content once, drop the loop markers.
    result = re.sub(r"\{#each[^}]*\}", "", result)
    result = re.sub(r"\{/each\}", "", result)
    for _ in range(12):
        new = result
        new = re.sub(r"<title[^>]*>(.*?)</title>", r"**\1**", new, flags=re.S | re.I)
        new = re.sub(r"<badge[^>]*>(.*?)</badge>", r"`[\1]`", new, flags=re.S | re.I)
        new = re.sub(r"<table-cell[^>]*>(.*?)</table-cell>", r"\1 | ", new, flags=re.S | re.I)
        new = re.sub(r"<table-row[^>]*>(.*?)</table-row>", r"\n\1\n", new, flags=re.S | re.I)
        new = re.sub(r"<list-item[^>]*>(.*?)</list-item>", r"\n- \1", new, flags=re.S | re.I)
        new = re.sub(r"<text[^>]*>(.*?)</text>", r"\1", new, flags=re.S | re.I)
        new = re.sub(r"<(box|row|col|stack|grid|grid-item|list|table)[^>]*>(.*?)</\1>", r"\n\n\2\n\n", new, flags=re.S | re.I)
        if new == result:
            break
        result = new
    result = re.sub(r"</?(?:" + "|".join(sorted(_VISUAL_TAGS)) + r")\b[^>]*?>", "", result, flags=re.I)
    result = re.sub(r"[ \t]+\|[ \t]*\n", "\n", result)
    result = re.sub(r"\n{3,}", "\n\n", result)
    return result


def _chatgpt_messages_from_linear(data: dict[str, Any]) -> list[dict[str, Any]]:
    """Visible user/final-assistant messages from a linear_conversation list.

    Backend JSON has channel=None throughout; HTML payloads use channel="final".
    Assistant `code` in backend JSON is intermediate interpreter traffic (skip,
    but harvest generated file paths); a `final` code answer is kept.
    """
    data = _as_dict(data)
    messages: list[dict[str, Any]] = []
    pending_files: list[dict[str, str]] = []
    pending_refs: set[str] = set()
    pending_thinking: list[str] = []
    pending_tools: list[dict[str, str]] = []
    linear = data.get("linear_conversation")
    for node in linear if isinstance(linear, list) else []:
        message = _as_dict(_as_dict(node).get("message"))
        metadata = _as_dict(message.get("metadata"))
        if metadata.get("is_visually_hidden_from_conversation") or metadata.get("is_redacted"):
            continue
        role = _as_dict(message.get("author")).get("role")
        content = _as_dict(message.get("content"))
        content_type = content.get("content_type")
        channel = message.get("channel")
        if content_type == "thoughts" and role == "assistant":
            for thought in content.get("thoughts") if isinstance(content.get("thoughts"), list) else []:
                if isinstance(thought, dict):
                    summary = thought.get("summary") if isinstance(thought.get("summary"), str) else ""
                    body = thought.get("content") if isinstance(thought.get("content"), str) else ""
                    text = summary or body
                    if summary and body and body != summary:
                        text = f"{summary}\n\n{body}"
                    if text.strip():
                        pending_thinking.append(text.strip())
            continue
        if content_type == "reasoning_recap" and role == "assistant":
            recap = content.get("content")
            if isinstance(recap, str) and recap.strip():
                pending_thinking.append(recap.strip())
            continue
        if content_type in {"execution_output"} or (role == "assistant" and content_type == "code" and channel != "final"):
            for path in _generated_file_paths(content):
                if path not in pending_refs:
                    pending_refs.add(path)
                    pending_files.append(_attachment(_kind_for(path), Path(path).name, ref=path))
            if content_type == "execution_output":
                out_text = content.get("text") if isinstance(content.get("text"), str) else ""
                if not out_text:
                    out_text = "\n".join(p for p in content.get("parts") or [] if isinstance(p, str)) if isinstance(content.get("parts"), list) else ""
                if pending_tools:
                    pending_tools[-1]["result"] = (pending_tools[-1]["result"] + "\n" + out_text).strip() if pending_tools[-1]["result"] else out_text
                elif out_text.strip():
                    pending_tools.append({"name": "execution_output", "input": "", "result": out_text})
            else:
                code_text = content.get("text") if isinstance(content.get("text"), str) else ""
                lang = content.get("language") if isinstance(content.get("language"), str) else ""
                pending_tools.append({"name": f"code:{lang}" if lang and lang != "unknown" else "code", "input": code_text, "result": ""})
            continue
        if role == "user" and content_type in {"text", "multimodal_text"}:
            text, attachments = _chatgpt_parts_to_md(content.get("parts"))
            meta_atts = metadata.get("attachments")
            for att in meta_atts if isinstance(meta_atts, list) else []:
                if isinstance(att, dict):
                    name = str(att.get("name") or att.get("file_name") or "")
                    ref = str(att.get("id") or att.get("asset_pointer") or "")
                    url = str(att.get("url") or att.get("download_url") or "")
                    mime = str(att.get("mimeType") or att.get("mime_type") or "")
                    hint = "image" if mime.startswith("image/") else "audio" if mime.startswith("audio/") else "video" if mime.startswith("video/") else ""
                    item = _attachment(_kind_for(name, hint), name, url=url, ref="" if url else ref)
                    if item not in attachments:
                        attachments.append(item)
            text = text.strip()
            if text or attachments:
                messages.append(_message("user", text, timestamp=_iso_time(message.get("create_time")), msg_id=message.get("id"), attachments=attachments))
        elif role == "assistant" and channel in {None, "final"} and content_type in {"text", "multimodal_text", "code"}:
            text, attachments = _chatgpt_parts_to_md(content.get("parts")) if content_type != "code" else (_chatgpt_content_to_text(content), [])
            text, sources = _apply_chatgpt_references(text, metadata.get("content_references"))
            text = _chatgpt_visual_markup_to_md(text)
            text = text.strip()
            if sources:
                text = f"{text}\n\n{_sources_markdown(sources)}" if text else _sources_markdown(sources)
            seen_refs = {(a.get("url") or a.get("ref")) for a in attachments}
            attachments = attachments + [a for a in pending_files if (a.get("url") or a.get("ref")) not in seen_refs]
            pending_files = []
            pending_refs = set()
            if text or attachments:
                model = metadata.get("model_slug") or metadata.get("default_model_slug") or data.get("default_model_slug")
                messages.append(_message("assistant", text, timestamp=_iso_time(message.get("create_time")), msg_id=message.get("id"), model=model, attachments=attachments, sources=sources, thinking="\n\n".join(pending_thinking), tools=list(pending_tools)))
                pending_thinking = []
                pending_tools = []
    if messages:
        # Trailing generated files / thinking / tools with no following assistant turn still belong in the archive.
        if pending_files:
            have = {(a.get("url") or a.get("ref")) for a in messages[-1]["attachments"]}
            messages[-1]["attachments"] += [a for a in pending_files if (a.get("url") or a.get("ref")) not in have]
        if pending_thinking and not messages[-1].get("thinking"):
            messages[-1]["thinking"] = "\n\n".join(pending_thinking)
        if pending_tools:
            messages[-1]["tools"] = list(messages[-1].get("tools") or []) + pending_tools
    return messages


def _chatgpt_linear_from_mapping(data: dict[str, Any]) -> list[dict[str, Any]]:
    """Walk current_node -> root (the branch the page shows) when no linear list exists."""
    data = _as_dict(data)
    mapping = data.get("mapping") if isinstance(data.get("mapping"), dict) else {}
    node_id = data.get("current_node") if isinstance(data.get("current_node"), str) else None
    chain: list[dict[str, Any]] = []
    seen: set[str] = set()
    while node_id and node_id in mapping and node_id not in seen:
        seen.add(node_id)
        entry = _as_dict(mapping.get(node_id))
        if entry.get("message"):
            chain.append({"message": entry["message"]})
        parent = entry.get("parent")
        node_id = parent if isinstance(parent, str) else None
    chain.reverse()
    return chain


MAX_FILE_BYTES = 128 * 1024 * 1024


def _save_raw(path: Path | None, data: bytes) -> None:
    if path is None:
        return
    try:
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_bytes(data)
    except OSError as exc:
        print(f"warning: could not save raw payload to {path}: {exc}", file=sys.stderr)


def _decode_saved_text(raw: bytes) -> str:
    if raw.startswith((b"\xff\xfe\x00\x00", b"\x00\x00\xfe\xff")):
        return raw.decode("utf-32", errors="replace")
    if raw.startswith((b"\xff\xfe", b"\xfe\xff")):
        return raw.decode("utf-16", errors="replace")
    return raw.decode("utf-8-sig", errors="replace")


def _read_saved_file(path: Path) -> str:
    try:
        raw = path.read_bytes()
    except OSError as exc:
        raise ShareExtractError(f"could not read saved file {path}: {exc}") from exc
    if len(raw) > MAX_FILE_BYTES:
        raise ShareExtractError(f"saved file {path} exceeds size limit (128 MiB)")
    return _decode_saved_text(raw)


def _chatgpt_from_data(data: Any, parsed: ParsedShareUrl, via: str, title_fallback: str | None = None) -> dict[str, Any]:
    if not isinstance(data, dict) or not (data.get("linear_conversation") or data.get("mapping")):
        raise ShareExtractError("ChatGPT response had no conversation mapping")
    if not data.get("linear_conversation"):
        data = {**data, "linear_conversation": _chatgpt_linear_from_mapping(data)}
    title = str(data.get("title") or title_fallback or parsed.share_id)
    messages = _chatgpt_messages_from_linear(data)
    return _conversation("chatgpt", parsed, title, messages, {"default_model_slug": data.get("default_model_slug"), "via": via})


def _extract_chatgpt(parsed: ParsedShareUrl, client: HttpClient, save_raw: Path | None = None) -> dict[str, Any]:
    # Primary: clean JSON endpoint. Fallback: turbo-stream payload in the HTML page.
    backend_error: ShareExtractError | None = None
    try:
        backend_url = f"https://chatgpt.com/backend-api/share/{urllib.parse.quote(parsed.share_id)}"
        body = client.request(backend_url, accept="application/json,*/*")
        _save_raw(save_raw, body)
        try:
            data = json.loads(body)
        except (json.JSONDecodeError, UnicodeDecodeError) as exc:
            raise ShareExtractError(f"invalid JSON from ChatGPT backend-api: {exc}") from exc
        return _chatgpt_from_data(data, parsed, "backend-api")
    except (ShareExtractError, AttributeError, TypeError, ValueError, OverflowError, RecursionError) as exc:
        backend_error = exc if isinstance(exc, ShareExtractError) else ShareExtractError(f"ChatGPT backend-api parse failed: {exc}")
    if isinstance(backend_error, ShareExtractError) and backend_error.status in {401, 403, 429, 500, 502, 503, 504}:
        raise ShareExtractError(f"{backend_error} (not falling back to HTML for HTTP {backend_error.status})") from backend_error
    try:
        raw_html = client.get_text(parsed.url)
    except ShareExtractError as exc:
        raise ShareExtractError(f"{backend_error}; HTML fallback fetch also failed: {exc}") from exc
    _save_raw(save_raw, raw_html.encode("utf-8", errors="replace"))
    html_title = _title_from_html(raw_html)
    try:
        data = _get_chatgpt_share_data(_decode_react_router_table(_extract_chatgpt_stream_table(raw_html)))
    except (ShareExtractError, AttributeError, TypeError, ValueError, OverflowError, RecursionError) as exc:
        raise ShareExtractError(f"{backend_error}; HTML fallback also failed: {exc}") from exc
    del raw_html
    return _chatgpt_from_data(data, parsed, "html", title_fallback=html_title)


def _strip_think_blocks(text: str) -> str:
    return re.sub(r"<think>[\s\S]*?</think>", "", text or "", flags=re.I).strip()


_EXT_LANG = {".html": "html", ".htm": "html", ".py": "python", ".js": "javascript", ".ts": "typescript", ".tsx": "tsx", ".jsx": "jsx", ".json": "json", ".css": "css", ".md": "markdown", ".svg": "svg", ".xml": "xml", ".sh": "bash", ".csv": "csv"}


def _fence(code: str, lang: str = "") -> str:
    code = code.strip("\n")
    longest = max((len(run) for run in re.findall(r"`+", code)), default=0)
    ticks = "`" * max(3, longest + 1)
    return f"{ticks}{lang}\n{code}\n{ticks}"


def _claude_media_attachment(part: dict[str, Any]) -> dict[str, str] | None:
    """An image/audio/document content block -> attachment (data:, url, or file ref)."""
    btype = str(part.get("type") or "")
    if btype not in {"image", "audio", "document", "file"}:
        return None
    source = part.get("source") if isinstance(part.get("source"), dict) else {}
    name = str(part.get("name") or part.get("file_name") or source.get("file_name") or "")
    media_type = source.get("media_type") or part.get("media_type") or ""
    media_type = media_type if isinstance(media_type, str) else ""
    hint = "image" if media_type.startswith("image/") or btype == "image" else "audio" if media_type.startswith("audio/") or btype == "audio" else ""
    raw_data = source.get("data") or part.get("data") or ""
    data = raw_data if isinstance(raw_data, str) else ""
    url = str(source.get("url") or part.get("url") or "")
    if data and media_type:
        url = f"data:{media_type};base64,{data}"
    elif not url and data:
        url = f"data:application/octet-stream;base64,{data}"
    ref = str(source.get("file_id") or part.get("file_id") or part.get("uuid") or "")
    if not name and ref:
        name = ref
    return _attachment(_kind_for(name, hint), name or ref, url=url, ref="" if url else ref)


def _extract_claude(parsed: ParsedShareUrl, client: HttpClient, save_raw: Path | None = None) -> dict[str, Any]:
    api_url = f"https://claude.ai/api/chat_snapshots/{urllib.parse.quote(parsed.share_id)}?rendering_mode=messages&render_all_tools=true"
    body = client.request(api_url, accept="application/json,*/*", referer=parsed.url)
    _save_raw(save_raw, body)
    try:
        data = json.loads(body)
    except (json.JSONDecodeError, UnicodeDecodeError) as exc:
        raise ShareExtractError(f"invalid JSON from Claude snapshot API: {exc}") from exc
    return _claude_from_snapshot(data, parsed)


def _claude_from_snapshot(data: Any, parsed: ParsedShareUrl) -> dict[str, Any]:
    api_url = f"https://claude.ai/api/chat_snapshots/{urllib.parse.quote(parsed.share_id)}?rendering_mode=messages&render_all_tools=true"
    raw_messages = data.get("chat_messages") if isinstance(data, dict) else None
    if not isinstance(raw_messages, list):
        raise ShareExtractError("Claude snapshot messages were not found")
    messages: list[dict[str, Any]] = []
    findings: list[dict[str, str]] = []
    for raw in raw_messages:
        if not isinstance(raw, dict):
            continue
        sender = raw.get("sender")
        role = "user" if sender == "human" else "assistant" if sender == "assistant" else None
        if not role:
            continue
        chunks: list[str] = []
        attachments: list[dict[str, str]] = []
        msg_sources_raw: list[dict[str, str]] = []
        thinking_chunks: list[str] = []
        msg_tools: list[dict[str, str]] = []
        tool_by_id: dict[str, dict[str, str]] = {}
        raw_content = raw.get("content")
        if isinstance(raw_content, str):
            parts_list: list[Any] = [{"type": "text", "text": raw_content}] if raw_content.strip() else []
        elif isinstance(raw_content, list):
            parts_list = raw_content
        else:
            parts_list = []
        for part in parts_list:
            if not isinstance(part, dict):
                continue
            btype = part.get("type")
            if btype == "text":
                text_val = part.get("text")
                if isinstance(text_val, list):
                    text_val = "\n".join(str(x) for x in text_val if isinstance(x, str))
                chunk = _strip_think_blocks(text_val if isinstance(text_val, str) else "")
                if chunk:
                    chunks.append(chunk)
                citations = part.get("citations")
                if isinstance(citations, list):
                    for cit in citations:
                        if isinstance(cit, dict) and isinstance(cit.get("url"), str) and cit["url"]:
                            msg_sources_raw.append({"label": str(cit.get("title") or cit.get("url")), "url": cit["url"]})
            elif btype in {"image", "audio", "document", "file"}:
                att = _claude_media_attachment(part)
                if att:
                    attachments.append(att)
                    extracted = str(part.get("extracted_content") or part.get("text") or "")
                    if extracted and att["kind"] == "file":
                        chunks.append(extracted.strip())
            elif btype in {"thinking", "redacted_thinking"}:
                think_val = part.get("thinking") or part.get("text") or ""
                if isinstance(think_val, str) and think_val.strip():
                    thinking_chunks.append(think_val.strip())
            elif role == "assistant" and btype == "tool_use":
                # Artifacts/created files render in content; other tools are preserved in JSON tools[].
                inp = part.get("input") if isinstance(part.get("input"), dict) else {}
                if not any(k in inp for k in ("widget_code", "file_text", "code", "path")):
                    entry = {"name": str(part.get("name") or "tool"), "input": json.dumps(inp, ensure_ascii=False)[:8000] if inp else "", "result": ""}
                    msg_tools.append(entry)
                    if isinstance(part.get("id"), str):
                        tool_by_id[part["id"]] = entry
                    continue
                title = str(inp.get("title") or inp.get("path") or part.get("name") or "artifact")
                code = str(inp.get("widget_code") or inp.get("file_text") or inp.get("code") or "").strip()
                if not code:
                    # Public snapshots redact created-file/artifact source; say so instead of an empty fence.
                    desc = str(inp.get("description") or "").strip()
                    note = f"### {title}\n\n_Artifact/file created in Claude"
                    note += f" — {desc}" if desc else ""
                    note += " (source not included in the public share snapshot)._"
                    chunks.append(note)
                    findings.append({"code": "artifact_source_redacted", "message": f"artifact '{title}' source not included in public snapshot"})
                    continue
                ext = Path(title).suffix.lower()
                lang = _EXT_LANG.get(ext) or ("jsx" if ("import React" in code or "useState" in code) else "html" if code.lstrip().lower().startswith(("<!doctype", "<html", "<div", "<svg")) else "")
                chunks.append(f"### {title}\n\n{_fence(code, lang)}")
            elif role == "assistant" and btype == "tool_result":
                result_items = part.get("content") if isinstance(part.get("content"), list) else []
                if part.get("name") == "web_search":
                    for item in result_items:
                        if isinstance(item, dict) and item.get("type") == "knowledge" and isinstance(item.get("url"), str) and item["url"]:
                            entry = {"label": str(item.get("title") or item["url"]), "url": item["url"]}
                            if isinstance(item.get("text"), str):
                                entry["excerpt"] = item["text"]
                            msg_sources_raw.append(entry)
                    continue
                paired = tool_by_id.get(part.get("tool_use_id") or "")
                if paired is not None:
                    result_text = "\n".join(str(it["text"]) for it in result_items if isinstance(it, dict) and isinstance(it.get("text"), str))
                    paired["result"] = result_text[:8000]
                for item in result_items:
                    if isinstance(item, dict) and item.get("type") == "local_resource":
                        name = str(item.get("name") or Path(str(item.get("file_path") or "")).name)
                        attachments.append(_attachment(_kind_for(name), name, url=str(item.get("url") or ""), ref=f"local:{item.get('uuid') or item.get('file_path') or ''}"))
            elif isinstance(btype, str) and btype.endswith("_result") and isinstance(part.get("text"), str) and part["text"].strip():
                chunks.append(part["text"].strip())
        raw["content"] = []  # free base64 payload copies held by the snapshot
        # Uploaded files/attachments metadata (extracted text is part of the query).
        raw_atts = raw.get("attachments") if isinstance(raw.get("attachments"), list) else []
        for att in raw_atts:
            if not isinstance(att, dict):
                continue
            name = str(att.get("file_name") or att.get("name") or "")
            extracted = str(att.get("extracted_content") or att.get("text") or "").strip()
            ref = str(att.get("file_id") or att.get("id") or "")
            url = str(att.get("url") or "")
            if extracted:
                chunks.append(f"**{name}:**\n\n{extracted}" if name else extracted)
                if ref or url:
                    attachments.append(_attachment(_kind_for(name, str(att.get("file_type") or "")), name or ref, url=url, ref="" if url else ref))
            elif name or ref:
                attachments.append(_attachment(_kind_for(name, str(att.get("file_type") or "")), name or ref, url=url, ref="" if url else ref))
        raw_files = raw.get("files") if isinstance(raw.get("files"), list) else []
        for f in raw_files:
            if isinstance(f, dict):
                name = str(f.get("file_name") or f.get("name") or "")
                url = str(f.get("url") or f.get("download_url") or "")
                ref = "" if url else str(f.get("file_id") or f.get("id") or "")
                if name or ref:
                    attachments.append(_attachment(_kind_for(name), name or ref, url=url, ref=ref))
        sources = _number_sources(msg_sources_raw)
        text = "\n\n".join(chunks).strip()
        if sources:
            text = f"{text}\n\n{_sources_markdown(sources)}" if text else _sources_markdown(sources)
        if text or attachments:
            messages.append(_message(role, text, timestamp=_iso_time(raw.get("created_at")), msg_id=raw.get("uuid"), model=raw.get("model") if role == "assistant" else None, attachments=attachments, sources=sources, thinking="\n\n".join(thinking_chunks), tools=msg_tools))
    return _conversation("claude", parsed, str(data.get("snapshot_name") or parsed.share_id), messages, {"conversation_uuid": data.get("conversation_uuid"), "raw_api_url": api_url}, findings=findings)


def _extract_wiz_value(raw_html: str, key: str) -> str:
    match = re.search(rf'"{re.escape(key)}"\s*:\s*"([^"]+)"', raw_html)
    if not match:
        raise ShareExtractError(f"Gemini WIZ_global_data.{key} was not found")
    return match.group(1)


def _parse_batchexecute_response(raw: str, rpcid: str) -> Any:
    for line in raw.splitlines():
        if not line.startswith("[["):
            continue
        try:
            rows = json.loads(line)
        except (json.JSONDecodeError, TypeError, ValueError):
            continue
        if not isinstance(rows, list):
            continue
        for row in rows:
            if isinstance(row, list) and len(row) >= 3 and row[0] == "wrb.fr" and row[1] == rpcid:
                if row[2] is None:
                    return None
                if not isinstance(row[2], str):
                    continue
                try:
                    return json.loads(row[2])
                except (json.JSONDecodeError, TypeError, ValueError):
                    continue
    raise ShareExtractError(f"Gemini batchexecute payload {rpcid} was not found")


def _gemini_prompt_text(prompt: Any) -> str:
    if isinstance(prompt, list) and prompt and isinstance(prompt[0], list):
        return "\n".join(item for item in prompt[0] if isinstance(item, str))
    return ""


def _gemini_answer_text(answer_block: Any) -> tuple[str, str | None]:
    if not isinstance(answer_block, list) or not answer_block:
        return "", None
    candidate = answer_block[0][0] if isinstance(answer_block[0], list) and answer_block[0] else None
    if not isinstance(candidate, list):
        return "", None
    response_id = str(candidate[0]) if candidate and candidate[0] is not None else None
    text = "\n".join(str(item) for item in candidate[1] if isinstance(item, str)) if len(candidate) > 1 and isinstance(candidate[1], list) else ""
    return text, response_id


_MEDIA_EXTS = frozenset(_IMAGE_EXTS | _AUDIO_EXTS | _VIDEO_EXTS)


def _collect_media_urls(node: Any, out: list[tuple[str, str]], seen: set[str], depth: int = 0) -> None:
    """Recursively collect (filename, url) image/media pairs from a JSPB payload.

    Generated images appear as [..., "name.png", "https://lh3.googleusercontent...", ...]
    sibling strings deep inside the candidate; user uploads likewise in prompt data.
    """
    if depth > 200:  # absurd nesting in a crafted payload — stop descending
        return
    if isinstance(node, list):
        for i, item in enumerate(node):
            if isinstance(item, str) and item.startswith(("https://lh3.googleusercontent.", "data:image/")) and item not in seen:
                seen.add(item)
                name = ""
                for j in range(max(0, i - 3), i):
                    prev = node[j]
                    if isinstance(prev, str) and Path(prev).suffix.lower() in _MEDIA_EXTS:
                        name = prev
                        break
                if not name:
                    name = Path(urllib.parse.urlparse(item).path).name or "image"
                out.append((name, item))
            _collect_media_urls(item, out, seen, depth + 1)
    elif isinstance(node, dict):
        for value in node.values():
            _collect_media_urls(value, out, seen, depth + 1)


def _gemini_sources_from_answer(answer_block: Any) -> list[dict[str, Any]]:
    """Collect (title, url) source pairs from candidate fields beyond the text.

    Gemini buries search/citation URLs deep in the candidate JSPB (indices >= 2,
    alongside the media block at index 12). Walk those subtrees for http(s)
    strings with a plausible title sibling; googleusercontent media is excluded
    (handled as images/attachments).
    """
    if not isinstance(answer_block, list) or not answer_block or not isinstance(answer_block[0], list) or not answer_block[0]:
        return []
    candidate = answer_block[0][0] if isinstance(answer_block[0][0], list) else None
    if not isinstance(candidate, list) or len(candidate) <= 2:
        return []
    raw: list[dict[str, str]] = []
    seen: set[str] = set()

    def walk(node: Any, depth: int = 0) -> None:
        if depth > 16:
            return
        if isinstance(node, list):
            for i, item in enumerate(node):
                if isinstance(item, str) and item.startswith(("https://", "http://")) and "googleusercontent.com" not in item and item not in seen:
                    seen.add(item)
                    label = ""
                    for j in range(i - 1, -1, -1):
                        prev = node[j]
                        if isinstance(prev, str) and len(prev) >= 8 and not prev.startswith("http"):
                            label = prev
                            break
                    raw.append({"label": label or urllib.parse.urlparse(item).hostname or item, "url": item})
                walk(item, depth + 1)
        elif isinstance(node, dict):
            for value in node.values():
                walk(value, depth + 1)

    walk(candidate[2:])
    return _number_sources(raw)


def _extract_gemini(parsed: ParsedShareUrl, client: HttpClient, save_raw: Path | None = None) -> dict[str, Any]:
    source_url = parsed.url
    if parsed.needs_resolve:
        final_url, raw_html = client.get_text_final_url(parsed.url)
        reparsed = detect_share_url(final_url)
        if reparsed and reparsed.service == "gemini" and not reparsed.needs_resolve:
            parsed = reparsed
        else:
            raise ShareExtractError(f"could not resolve Gemini short link {source_url} (final: {final_url})")
    else:
        raw_html = client.get_text(parsed.url)
    bl = _extract_wiz_value(raw_html, "cfb2h")
    fsid = _extract_wiz_value(raw_html, "FdrFJe")
    html_title = _title_from_html(raw_html)
    del raw_html
    rpcid = "ujx1Bf"
    query = urllib.parse.urlencode({"rpcids": rpcid, "source-path": f"/share/{parsed.share_id}", "bl": bl, "f.sid": fsid, "hl": "en-US", "_reqid": "325091", "rt": "c"})
    endpoint = f"https://gemini.google.com/_/BardChatUi/data/batchexecute?{query}"
    f_req = json.dumps([[[rpcid, json.dumps([None, parsed.share_id, [4]], separators=(",", ":")), None, "generic"]]], separators=(",", ":"))
    raw_response = client.post_form(endpoint, {"f.req": f_req}, referer=parsed.url)
    _save_raw(save_raw, raw_response.encode("utf-8", errors="replace"))
    payload = _parse_batchexecute_response(raw_response, rpcid)
    return _gemini_from_payload(payload, parsed, source_url, html_title)


def _gemini_from_payload(payload: Any, parsed: ParsedShareUrl, source_url: str, html_title: str | None) -> dict[str, Any]:
    rpcid = "ujx1Bf"
    root = payload[0] if isinstance(payload, list) and payload else None
    if not isinstance(root, list) or not isinstance(root[1] if len(root) > 1 else None, list):
        raise ShareExtractError("Gemini conversation turns were not found")
    meta = root[2] if len(root) > 2 and isinstance(root[2], list) else []
    title = meta[1] if len(meta) > 1 and isinstance(meta[1], str) and meta[1] else (html_title or parsed.share_id)
    messages: list[dict[str, Any]] = []
    for turn in root[1]:
        if not isinstance(turn, list) or len(turn) < 3:
            continue
        turn_ids = turn[0] if isinstance(turn[0], list) else []
        turn_id = turn_ids[1] if len(turn_ids) > 1 else None
        timestamp = _iso_time(turn[4] if len(turn) > 4 else None)
        user_text = _gemini_prompt_text(turn[2]).strip()
        uploads: list[tuple[str, str]] = []
        _collect_media_urls(turn[2], uploads, set())
        user_atts = [_attachment(_kind_for(name), name, url=url) for name, url in uploads if url not in user_text]
        if user_text or user_atts:
            messages.append(_message("user", user_text, timestamp=timestamp, msg_id=turn_id, attachments=user_atts))
        answer_text, response_id = _gemini_answer_text(turn[3]) if len(turn) > 3 else ("", None)
        answer_text = answer_text.strip()
        pairs: list[tuple[str, str]] = []
        if len(turn) > 3:
            _collect_media_urls(turn[3], pairs, set())
        used: set[str] = set()
        for index, (name, url) in enumerate(pairs):
            placeholder = f"http://googleusercontent.com/image_generation_content/{index}"
            if placeholder in answer_text:
                answer_text = answer_text.replace(placeholder, f"![{name}]({url})")
                used.add(url)
        leftovers = [_attachment(_kind_for(name), name, url=url) for name, url in pairs if url not in used]
        sources = _gemini_sources_from_answer(turn[3]) if len(turn) > 3 else []
        if sources:
            answer_text = f"{answer_text}\n\n{_sources_markdown(sources)}" if answer_text else _sources_markdown(sources)
        thinking_text = ""
        if len(turn) > 3 and isinstance(turn[3], list) and turn[3] and isinstance(turn[3][0], list) and turn[3][0] and isinstance(turn[3][0][0], list) and len(turn[3][0][0]) > 11:
            cand11 = turn[3][0][0][11]
            if isinstance(cand11, str):
                thinking_text = cand11.strip()
            elif isinstance(cand11, list):
                bits = [x for x in cand11 if isinstance(x, str) and x.strip()]
                thinking_text = "\n\n".join(bits).strip()
        if answer_text or leftovers:
            messages.append(_message("assistant", answer_text, timestamp=timestamp, msg_id=response_id, attachments=leftovers, sources=sources, thinking=thinking_text))
    title = str(title).strip()
    if not title or len(title) > 120 or title.startswith("{"):
        # Share-page titles for image chats are the raw prompt JSON; derive a short title instead.
        first_user = next((m["content"] for m in messages if m["role"] == "user" and m["content"].strip()), "")
        title = parsed.share_id
        for ln in first_user.splitlines():
            cand = ln.strip().lstrip('{"').strip()
            if '": "' in cand:
                cand = cand.split('": "', 1)[1].strip().rstrip('",')
            elif '":' in cand:
                continue  # JSON key line, not prose
            if len(cand) >= 20:
                title = (cand[:90].rstrip() + "…") if len(cand) > 90 else cand
                break
    conversation = _conversation("gemini", parsed, title, messages, {"rpcid": rpcid})
    conversation["source_url"] = source_url  # keep the link the user pasted
    return conversation


def _grok_attachment(item: Any, hint: str) -> dict[str, str] | None:
    if isinstance(item, str) and item.strip():
        if item.startswith(("http://", "https://")):
            return _attachment(_kind_for(item, hint), Path(urllib.parse.urlparse(item).path).name or item, url=item)
        return _attachment(_kind_for(item, hint), item, ref=item)
    if isinstance(item, dict):
        url = next((item[k] for k in ("url", "download_url", "imageUrl", "uri") if isinstance(item.get(k), str)), "")
        name = next((item[k] for k in ("name", "file_name", "filename", "title") if isinstance(item.get(k), str)), "")
        ref = next((item[k] for k in ("fileId", "file_id", "id") if isinstance(item.get(k), str)), "")
        if not url and not ref and not name:
            return None
        display = name or (Path(urllib.parse.urlparse(url).path).name if url else "") or ref
        return _attachment(_kind_for(display, hint), display, url=url, ref="" if url else ref)
    return None


def _grok_from_payload(data: Any, parsed: ParsedShareUrl) -> dict[str, Any]:
    if not isinstance(data, dict) or not isinstance(data.get("conversation"), dict) or not isinstance(data.get("responses"), list):
        raise ShareExtractError("Grok share payload has no conversation/responses")
    if not data["responses"]:
        raise ShareExtractError("Grok share carried no conversation (deleted, never existed, or made private)")
    header = data["conversation"]
    title = header.get("title") if isinstance(header.get("title"), str) and header.get("title") else parsed.share_id
    findings: list[dict[str, str]] = []
    messages: list[dict[str, Any]] = []
    for raw in data["responses"]:
        if not isinstance(raw, dict):
            findings.append({"code": "unmodelled_content_type", "message": f"{type(raw).__name__} response skipped"})
            continue
        sender = raw.get("sender")
        role = "user" if isinstance(sender, str) and sender.lower() == "human" else "assistant" if isinstance(sender, str) and sender.lower() == "assistant" else None
        if role is None:
            findings.append({"code": "unrecognised_role", "message": f"sender {sender!r} preserved as skipped"})
            continue
        text = raw.get("message") if isinstance(raw.get("message"), str) else ""
        # Citation cards: JSON strings keyed by id; inline grok:render markup replaced with numbered refs.
        cards: dict[str, dict[str, Any]] = {}
        card_list = raw.get("cardAttachmentsJson") if isinstance(raw.get("cardAttachmentsJson"), list) else []
        for card_raw in card_list:
            card: Any = None
            if isinstance(card_raw, str):
                try:
                    card = json.loads(card_raw)
                except (json.JSONDecodeError, TypeError, ValueError):
                    card = None
            elif isinstance(card_raw, dict):
                card = card_raw
            if isinstance(card, dict) and isinstance(card.get("id"), str):
                cards[card["id"]] = card
        titles: dict[str, str] = {}
        for result in raw.get("webSearchResults") if isinstance(raw.get("webSearchResults"), list) else []:
            if isinstance(result, dict) and isinstance(result.get("url"), str) and isinstance(result.get("title"), str):
                titles.setdefault(result["url"], result["title"])
        sources_raw: list[dict[str, str]] = []
        url_number: dict[str, int] = {}

        def _replace_render(match: "re.Match[str]") -> str:
            attrs = dict(re.findall(r'([\w-]+)="([^"]*)"', match.group(1)))
            card = cards.get(attrs.get("card_id", ""))
            if attrs.get("type") == "render_inline_citation" and isinstance(card, dict) and isinstance(card.get("url"), str) and card["url"]:
                url = card["url"]
                if url not in url_number:
                    url_number[url] = len(url_number) + 1
                    sources_raw.append({"label": titles.get(url) or url, "url": url})
                return f"[[{url_number[url]}]]({url})"
            findings.append({"code": "unmodelled_content_type", "message": f"grok:render markup preserved in text (card_id={attrs.get('card_id')!r})"})
            return match.group(0)

        text = re.sub(r"<grok:render\b([^>]*)>.*?</grok:render>", _replace_render, text, flags=re.S)
        sources = _number_sources(sources_raw)
        if sources:
            text = f"{text.strip()}\n\n{_sources_markdown(sources)}" if text.strip() else _sources_markdown(sources)
        # Steps: prose -> thinking; <xai:tool_usage_card> strings -> tools.
        thinking_parts: list[str] = []
        tools: list[dict[str, str]] = []
        steps = raw.get("steps") if isinstance(raw.get("steps"), list) else []
        for step in steps:
            if not isinstance(step, dict):
                continue
            for t in step.get("text") if isinstance(step.get("text"), list) else []:
                if not isinstance(t, str) or not t.strip():
                    continue
                if t.lstrip().startswith("<xai:tool_usage_card"):
                    name_match = re.search(r"<xai:tool_name>(.*?)</xai:tool_name>", t, re.S)
                    args_match = re.search(r"<!\[CDATA\[(.*?)\]\]>", t, re.S)
                    tools.append({"name": name_match.group(1).strip() if name_match else "tool", "input": (args_match.group(1).strip() if args_match else t.strip())[:8000], "result": ""})
                else:
                    thinking_parts.append(t.strip())
            usage_results = step.get("toolUsageResults")
            if tools and isinstance(usage_results, list) and usage_results and not tools[-1]["result"]:
                tools[-1]["result"] = json.dumps(usage_results, ensure_ascii=False)[:8000]
        # Declared media/files: attach what carries a URL/ref, flag the rest as withheld.
        attachments: list[dict[str, str]] = []
        att_seen: set[str] = set()
        for key, hint in (("generatedImageUrls", "image"), ("imageAttachments", "image"), ("imageEditUris", "image"), ("fileAttachments", "file")):
            declared = raw.get(key) if isinstance(raw.get(key), list) else []
            made = 0
            for item in declared:
                att = _grok_attachment(item, hint)
                if att is not None:
                    dedupe_key = att["url"] or att["ref"]
                    if dedupe_key not in att_seen:
                        att_seen.add(dedupe_key)
                        attachments.append(att)
                        made += 1
            if declared and not made:
                findings.append({"code": "attachment_withheld", "message": f"{len(declared)} {key} declared, none carried"})
        if raw.get("partial") is True:
            findings.append({"code": "message_content_withheld", "message": "response marked partial"})
        stream_errors = raw.get("streamErrors")
        if isinstance(stream_errors, list) and stream_errors:
            findings.append({"code": "message_content_withheld", "message": f"{len(stream_errors)} stream error(s) recorded"})
        model = raw.get("model") if isinstance(raw.get("model"), str) else None
        if text.strip() or attachments or thinking_parts or tools:
            messages.append(_message(role, text.strip(), timestamp=_iso_time(raw.get("createTime")), msg_id=raw.get("responseId"), model=model if role == "assistant" else None, attachments=attachments, sources=sources, thinking="\n\n".join(thinking_parts), tools=tools))
    return _conversation("grok", parsed, title, messages, {"conversation_id": header.get("conversationId") if isinstance(header.get("conversationId"), str) else None, "via": "share_links-api"}, findings=findings)


def _extract_grok(parsed: ParsedShareUrl, client: HttpClient, save_raw: Path | None = None) -> dict[str, Any]:
    # Share ids arrive percent-encoded; decode once, then re-quote for the API path.
    api_url = f"https://grok.com/rest/app-chat/share_links/{urllib.parse.quote(urllib.parse.unquote(parsed.share_id), safe='')}"
    try:
        body = client.request(api_url, accept="application/json,*/*")
    except ShareExtractError as exc:
        if exc.status in {400, 404}:
            raise ShareExtractError(f"Grok share not found (deleted, never existed, or made private): {parsed.url}") from exc
        raise
    _save_raw(save_raw, body)
    try:
        data = json.loads(body)
    except (json.JSONDecodeError, UnicodeDecodeError) as exc:
        raise ShareExtractError(f"invalid JSON from Grok share API: {exc}") from exc
    return _grok_from_payload(data, parsed)


def extract_share(url: str, *, client: HttpClient | None = None, save_raw: Path | None = None) -> dict[str, Any]:
    parsed = _require_supported(url)
    client = client or HttpClient()
    match parsed.service:
        case "chatgpt":
            return _extract_chatgpt(parsed, client, save_raw)
        case "claude":
            return _extract_claude(parsed, client, save_raw)
        case "gemini":
            return _extract_gemini(parsed, client, save_raw)
        case "grok":
            return _extract_grok(parsed, client, save_raw)
        case unreachable:
            raise AssertionError(unreachable)  # ServiceName is a closed Literal


def extract_from_file(url: str, path: Path) -> dict[str, Any]:
    """Reparse a saved payload (see --save-html) without any network access.

    *url* still determines provider/provenance. ChatGPT accepts backend JSON or
    a saved share-page HTML; Claude accepts chat_snapshots JSON (a saved page
    shell contains no conversation); Gemini accepts a saved batchexecute
    response body.
    """
    parsed = _require_supported(url)
    text = _read_saved_file(path)
    return _extract_from_text(parsed, text, f"saved file {path}")


def _extract_from_text(parsed: ParsedShareUrl, text: str, label: str) -> dict[str, Any]:
    conv: dict[str, Any]
    match parsed.service:
        case "chatgpt":
            if text.lstrip().startswith("{"):
                try:
                    data = json.loads(text)
                except (json.JSONDecodeError, UnicodeDecodeError) as exc:
                    raise ShareExtractError(f"saved ChatGPT JSON is invalid: {exc}") from exc
                conv = _chatgpt_from_data(data, parsed, "file")
            else:
                data = _get_chatgpt_share_data(_decode_react_router_table(_extract_chatgpt_stream_table(text)))
                conv = _chatgpt_from_data(data, parsed, "file", title_fallback=_title_from_html(text))
        case "claude":
            try:
                data = json.loads(text)
            except (json.JSONDecodeError, UnicodeDecodeError) as exc:
                raise ShareExtractError(
                    "saved Claude file is not chat_snapshots JSON (a saved share page contains no conversation); "
                    f"save the /api/chat_snapshots/ response JSON instead: {exc}"
                ) from exc
            conv = _claude_from_snapshot(data, parsed)
        case "gemini":
            try:
                payload = _parse_batchexecute_response(text, "ujx1Bf")
            except ShareExtractError as exc:
                raise ShareExtractError(
                    f"saved Gemini file has no batchexecute ujx1Bf payload ({exc}); "
                    "reparse needs the saved batchexecute response body (see --save-html), not just the share page HTML"
                ) from exc
            conv = _gemini_from_payload(payload, parsed, parsed.url, _title_from_html(text))
        case "grok":
            try:
                data = json.loads(text)
            except (json.JSONDecodeError, UnicodeDecodeError) as exc:
                raise ShareExtractError(f"saved Grok file is not share_links JSON: {exc}") from exc
            conv = _grok_from_payload(data, parsed)
        case unreachable:
            raise AssertionError(unreachable)  # ServiceName is a closed Literal
    conv["retrieved_at"] = None
    conv.setdefault("metadata", {})["via"] = "file"
    conv["findings"] = [{"code": "offline_reparse", "message": f"parsed from {label}"}] + list(conv.get("findings") or [])
    return conv


_SERVICE_LABEL = {"chatgpt": "ChatGPT", "claude": "Claude", "gemini": "Gemini", "grok": "Grok"}
_ROLE_LABEL = {"user": "User", "assistant": "Assistant"}


_WINDOWS_RESERVED = {"con", "prn", "aux", "nul"} | {f"com{i}" for i in range(1, 10)} | {f"lpt{i}" for i in range(1, 10)}


def slugify(title: Any, fallback: str = "chat") -> str:
    slug = re.sub(r"[\W_]+", "-", unicodedata.normalize("NFKD", str(title or "")), flags=re.UNICODE).strip("-").lower()
    slug = slug[:80].strip("-")
    if not slug or slug in _WINDOWS_RESERVED:
        slug = re.sub(r"[\W_]+", "-", unicodedata.normalize("NFKD", str(fallback or "chat")), flags=re.UNICODE).strip("-").lower()[:80].strip("-") or "chat"
        if slug in _WINDOWS_RESERVED:
            slug = f"{slug}-chat"
    return slug


def unique_path(directory: Path, stem: str, suffix: str) -> Path:
    candidate = directory / f"{stem}{suffix}"
    n = 2
    while os.path.lexists(candidate):  # lexists: broken symlinks count as taken
        candidate = directory / f"{stem}-{n}{suffix}"
        n += 1
    return candidate


def _attachment_ref(att: dict[str, str]) -> str:
    return att.get("url") or att.get("ref") or ""


def _safe_asset_name(index: int, name: str, fallback: str) -> str:
    base = Path(name).name if name else fallback
    base = re.sub(r"[^\w.\-]+", "-", base, flags=re.UNICODE).strip("-.") or fallback
    prefix = f"{index:02d}-"
    stem, dot, ext = base.rpartition(".")
    suffix = f".{ext}" if dot and stem and len(ext) <= 10 else ""
    if suffix:
        base = stem
    budget = 200 - len(prefix.encode("utf-8")) - len(suffix.encode("utf-8"))
    while len(base.encode("utf-8")) > budget and base:
        base = base[:-1]
    return f"{prefix}{base.strip('-.') or 'file'}{suffix}"


_MIME_BY_EXT = {".png": "image/png", ".jpg": "image/jpeg", ".jpeg": "image/jpeg", ".gif": "image/gif", ".webp": "image/webp", ".svg": "image/svg+xml", ".mp3": "audio/mpeg", ".wav": "audio/wav", ".m4a": "audio/mp4", ".ogg": "audio/ogg", ".mp4": "video/mp4", ".mov": "video/quicktime", ".pdf": "application/pdf"}


def prepare_assets(
    conversation: dict[str, Any],
    *,
    client: HttpClient,
    md_path: Path | None,
    download: bool,
    embed: bool = False,
) -> tuple[dict[str, str], list[str]]:
    """Map attachment url/ref -> display target for the markdown.

    - data: URIs are materialised to <stem>_assets/ when writing to a file.
    - http(s) URLs are downloaded only when *download* is set (efficient default:
      keep remote links); failures keep the remote link and warn.
    Returns (mapping keyed by (url or ref), warnings).
    """
    mapping: dict[str, str] = {}
    warnings: list[str] = []
    if md_path is None and not embed:
        return mapping, warnings
    asset_dir = md_path.parent / f"{md_path.stem}_assets" if md_path is not None else None
    if asset_dir is not None and asset_dir.is_symlink():
        warnings.append("asset directory is a symlink; refusing to write through it (remote/data links kept)")
        return mapping, warnings
    counter = 0
    seen: set[str] = set()
    jobs: list[tuple[str, str, Path]] = []  # (mapping key, url, dest) — downloaded in parallel below
    for message in conversation.get("messages") or []:
        for att in message.get("attachments") or []:
            url, ref = att.get("url") or "", att.get("ref") or ""
            key = url or ref
            if not key or key in seen:
                continue
            seen.add(key)
            if url.startswith("data:") and not embed:
                header, sep, payload = url.partition(",")
                if not sep or ";base64" not in header:
                    warnings.append(f"unsupported data URI (not base64), keeping inline: {att.get('name') or key[:40]}")
                    continue
                mime = header[5:].split(";")[0] or "application/octet-stream"
                mime_ext = {"image/png": ".png", "image/jpeg": ".jpg", "image/gif": ".gif", "image/webp": ".webp", "image/svg+xml": ".svg", "audio/mpeg": ".mp3", "audio/wav": ".wav", "audio/x-wav": ".wav", "audio/mp4": ".m4a", "video/mp4": ".mp4"}.get(mime)
                ext = mime_ext or Path(att.get("name") or "").suffix or ".bin"
                counter += 1
                dest = asset_dir / _safe_asset_name(counter, att.get("name") or f"asset{ext}", f"asset{ext}")
                if mime_ext and dest.suffix.lower() != mime_ext:
                    dest = dest.with_suffix(mime_ext)  # trust the payload mime over a stray name suffix
                try:
                    if dest.is_symlink():
                        dest.unlink()  # never write through a planted symlink
                    dest.parent.mkdir(parents=True, exist_ok=True)
                    dest.write_bytes(base64.b64decode(payload, validate=False))
                    mapping[key] = dest.relative_to(md_path.parent).as_posix()
                except Exception as exc:
                    warnings.append(f"could not save data attachment {att.get('name') or key[:40]}: {exc}")
            elif (download or embed) and url.startswith(("http://", "https://")):
                counter += 1
                name = att.get("name") or Path(urllib.parse.urlparse(url).path).name or "file"
                dest = asset_dir / _safe_asset_name(counter, name, "file") if asset_dir is not None else Path(_safe_asset_name(counter, name, "file"))
                jobs.append((key, url, dest))
    if download or embed:
        # Inline markdown images (e.g. Gemini lh3 generations substituted into text).
        for message in conversation.get("messages") or []:
            for alt, url in re.findall(r"!\[([^\]]*)\]\((https?://[^)\s]+)\)", str(message.get("content") or "")):
                if url in seen:
                    continue
                seen.add(url)
                counter += 1
                name = Path(alt).name if "." in alt else Path(urllib.parse.urlparse(url).path).name or alt or "image"
                dest = asset_dir / _safe_asset_name(counter, name, "image") if asset_dir is not None else Path(_safe_asset_name(counter, name, "image"))
                jobs.append((url, url, dest))
    if jobs and embed:
        def _run_embed(job: tuple[str, str, Path]) -> tuple[str, str, str | None, str | None]:
            key, job_url, dest = job
            data, error = client.download_bytes(job_url)
            if error is not None or data is None:
                return key, job_url, None, error or "download failed"
            mime = _MIME_BY_EXT.get(dest.suffix.lower(), "application/octet-stream")
            return key, job_url, f"data:{mime};base64,{base64.b64encode(data).decode('ascii')}", None

        with ThreadPoolExecutor(max_workers=4) as pool:
            embed_results = list(pool.map(_run_embed, jobs))
        for key, job_url, data_uri, error in embed_results:
            if error is None and data_uri is not None:
                mapping[key] = data_uri
            else:
                warnings.append(f"embed download failed ({error}), keeping remote link: {job_url}")
    elif jobs:
        def _run(job: tuple[str, str, Path]) -> tuple[str, str, Path, str | None]:
            key, job_url, dest = job
            return key, job_url, dest, client.download(job_url, dest)

        with ThreadPoolExecutor(max_workers=4) as pool:
            results = list(pool.map(_run, jobs))  # map preserves job order for deterministic warnings/mapping
        for key, job_url, dest, error in results:
            if error is None and md_path is not None:
                mapping[key] = dest.relative_to(md_path.parent).as_posix()
            else:
                warnings.append(f"download failed ({error}), keeping remote link: {job_url}")
    return mapping, warnings


def _md_target(url: str) -> str:
    return f"<{url}>" if re.search(r"[\s()<>]", url) else url


def _render_attachment(att: dict[str, str], mapping: dict[str, str]) -> str:
    kind = att.get("kind") or "file"
    name = re.sub(r"[\r\n]+", " ", str(att.get("name") or att.get("ref") or "attachment")).strip()
    key = _attachment_ref(att)
    target = mapping.get(key)
    url = target or att.get("url") or ""
    ref = re.sub(r"[\r\n]+", " ", str(att.get("ref") or "")).strip()
    alt = name.replace("]", "").replace("[", "").replace("`", "'")
    if kind == "image":
        if url:
            return f"![{alt}]({_md_target(url)})"
        return f"![{alt}]({_md_target(ref)})" if ref and "://" in ref else f"🖼️ Image: `{name}`" + (f" (asset `{ref}` — no public URL in share payload)" if ref else "")
    if kind == "audio":
        if url:
            return f"🎙️ Audio: [{alt}]({_md_target(url)})"
        return f"🎙️ Audio: `{name}`" + (f" (asset `{ref}` — no public URL in share payload)" if ref else " (no public URL in share payload)")
    if kind == "video":
        if url:
            return f"🎬 Video: [{alt}]({_md_target(url)})"
        return f"🎬 Video: `{name}`" + (f" (asset `{ref}`)" if ref else "")
    if url:
        return f"📎 [{alt}]({_md_target(url)})"
    return f"📎 `{name}`" + (f" (asset `{ref}`)" if ref else "")


def to_markdown(
    conversation: dict[str, Any],
    *,
    asset_map: dict[str, str] | None = None,
    include_thinking: bool = False,
    include_tools: bool = False,
    frontmatter: bool = False,
) -> str:
    asset_map = asset_map or {}
    title = str(conversation.get("title") or conversation["share_id"]).replace("\n", " ").strip()
    lines: list[str] = []
    if frontmatter:
        lines = [
            "---",
            f"title: {json.dumps(title, ensure_ascii=False)}",
            f"service: {conversation['service']}",
            f"source: {json.dumps(str(conversation['source_url']), ensure_ascii=False)}",
            f"share_id: {json.dumps(str(conversation['share_id']), ensure_ascii=False)}",
            f"exported: {date.today().isoformat()}",
            f"messages: {len(conversation.get('messages') or [])}",
            "---",
            "",
        ]
    lines += [
        f"# {title}",
        "",
        f"> Source: {conversation['source_url']}",
        f"> Service: {_SERVICE_LABEL.get(conversation['service'], conversation['service'])}",
        f"> Exported: {date.today().isoformat()}",
        "",
    ]
    for message in conversation.get("messages") or []:
        role = _ROLE_LABEL.get(str(message.get("role")), str(message.get("role") or ""))
        lines.append(f"## {role}")
        meta = " · ".join(str(x) for x in (message.get("timestamp"), message.get("model")) if x)
        if meta:
            lines.extend(["", f"_{meta}_"])
        if include_thinking and isinstance(message.get("thinking"), str) and message["thinking"].strip():
            lines.extend(["", "<details><summary>Thinking</summary>", "", message["thinking"].strip(), "", "</details>"])
        if include_tools:
            for tool in message.get("tools") or []:
                if not isinstance(tool, dict):
                    continue
                lines.extend(["", f"**Tool `{tool.get('name') or 'tool'}`**"])
                tool_input = str(tool.get("input") or "").strip()
                if tool_input:
                    lines.extend(["", _fence(tool_input, "json" if tool_input[:1] in "{[" else "")])
                tool_result = str(tool.get("result") or "").strip()
                if tool_result:
                    lines.extend(["", "Result:", "", _fence(tool_result)])
        content = str(message.get("content") or "").strip()
        if content and asset_map:
            content = re.sub(r"\]\((https?://[^)\s]+)\)", lambda mo: f"]({asset_map[mo.group(1)]})" if mo.group(1) in asset_map else mo.group(0), content)
        if content:
            lines.extend(["", content])
        for att in message.get("attachments") or []:
            lines.extend(["", _render_attachment(att, asset_map)])
        lines.append("")
    return "\n".join(lines).rstrip() + "\n"


def to_json_text(conversation: dict[str, Any], *, pretty: bool = False) -> str:
    return json.dumps(conversation, ensure_ascii=False, indent=2 if pretty else None)


_LANG_EXT = {"python": "py", "py": "py", "javascript": "js", "js": "js", "typescript": "ts", "ts": "ts", "jsx": "jsx", "tsx": "tsx", "html": "html", "json": "json", "css": "css", "markdown": "md", "md": "md", "svg": "svg", "xml": "xml", "bash": "sh", "sh": "sh", "shell": "sh", "csv": "csv", "rust": "rs", "go": "go", "java": "java", "c": "c", "cpp": "cpp", "c++": "cpp", "sql": "sql", "yaml": "yml", "yml": "yml", "text": "txt", "txt": "txt", "ruby": "rb", "php": "php", "lua": "lua", "r": "r"}


def extract_code_blocks(conversation: dict[str, Any], code_dir: Path) -> int:
    """Write assistant fenced blocks to snippet files; artifact headings name the file. Returns count."""
    code_dir.mkdir(parents=True, exist_ok=True)
    count = 0
    pattern = re.compile(r"(?:^###[ \t]+(?P<title>[^\n]+)\n\n)?^(?P<fence>`{3,})(?P<lang>[^\n]*)\n(?P<code>.*?)^(?P=fence)[ \t]*$", re.M | re.S)
    for message in conversation.get("messages") or []:
        if message.get("role") != "assistant":
            continue
        for match in pattern.finditer(str(message.get("content") or "")):
            lang = match.group("lang").strip().split()[0] if match.group("lang").strip() else ""
            ext = _LANG_EXT.get(lang.lower(), re.sub(r"[^a-z0-9]", "", lang.lower())[:10] or "txt")
            title = (match.group("title") or "").strip()
            if title and "." in title:
                dest_name = _safe_asset_name(count + 1, Path(title).name, f"snippet.{ext}")
                if Path(dest_name).suffix.lower() not in {f".{ext}"} and ext in {"html", "py", "js", "ts"}:
                    dest_name = Path(dest_name).with_suffix(f".{ext}").name
            elif title:
                dest_name = _safe_asset_name(count + 1, f"{title}.{ext}", f"snippet.{ext}")
            else:
                dest_name = _safe_asset_name(count + 1, f"snippet.{ext}", f"snippet.{ext}")
            dest = code_dir / dest_name
            if dest.is_symlink():
                dest.unlink()
            dest.write_text(match.group("code"), encoding="utf-8")
            count += 1
    # Tool inputs that are themselves code (ChatGPT interpreter, shell commands).
    for message in conversation.get("messages") or []:
        if message.get("role") != "assistant":
            continue
        for tool in message.get("tools") or []:
            if not isinstance(tool, dict):
                continue
            raw_input = str(tool.get("input") or "").strip()
            if not raw_input:
                continue
            code_text, ext = "", "txt"
            if isinstance(tool.get("name"), str) and (tool["name"] == "code" or tool["name"].startswith("code:")):
                code_text = raw_input
                ext = _LANG_EXT.get(tool["name"][5:], "py") if ":" in tool["name"] else "py"
            else:
                try:
                    parsed_input = json.loads(raw_input)
                except (json.JSONDecodeError, TypeError, ValueError):
                    parsed_input = None
                if isinstance(parsed_input, dict):
                    for key, key_ext in (("command", "sh"), ("file_text", "txt"), ("code", "txt")):
                        if isinstance(parsed_input.get(key), str) and parsed_input[key].strip():
                            body = parsed_input[key]
                            ext = Path(str(parsed_input.get("path") or "")).suffix.lstrip(".") or key_ext
                            code_text = body
                            break
            if not code_text.strip():
                continue
            dest_name = _safe_asset_name(count + 1, f"snippet.{ext}", f"snippet.{ext}")
            dest = code_dir / dest_name
            if dest.is_symlink():
                dest.unlink()
            dest.write_text(code_text, encoding="utf-8")
            count += 1
    return count


def _sanitize_text(text: str) -> str:
    return re.sub(r"[\ud800-\udfff]", "�", text)


def _atomic_write(path: Path, text: str, *, exclusive: bool = False) -> None:
    """Write via temp file in the same dir + rename; exclusive mode never follows/replaces a symlink."""
    data = _sanitize_text(text).encode("utf-8")
    fd, tmp_name = tempfile.mkstemp(dir=str(path.parent), prefix=f".{path.name}.", suffix=".tmp")
    tmp = Path(tmp_name)
    try:
        with os.fdopen(fd, "wb") as fh:
            fh.write(data)
        os.chmod(tmp, 0o644)
        if exclusive:
            try:
                os.link(tmp, path)  # fails if path exists, incl. broken symlink
            except FileExistsError as exc:
                raise ShareExtractError(f"output already exists: {path}") from exc
            tmp.unlink()
        else:
            os.replace(tmp, path)
    except BaseException:
        tmp.unlink(missing_ok=True)
        raise


_REDACT_PATTERNS: list[tuple[str, str]] = [
    (r"-----BEGIN [A-Z ]*PRIVATE KEY-----.*?-----END [A-Z ]*PRIVATE KEY-----", "[REDACTED:private-key]"),
    (r"\bAKIA[0-9A-Z]{16}\b", "[REDACTED:aws-key]"),
    (r"\b(?:ghp|gho|ghu|ghs|ghr)_[A-Za-z0-9_]{20,}\b", "[REDACTED:github-token]"),
    (r"\bgithub_pat_[A-Za-z0-9_]{20,}\b", "[REDACTED:github-token]"),
    (r"\bsk-(?:ant-|proj-)?[A-Za-z0-9_\-]{16,}\b", "[REDACTED:api-key]"),
    (r"\bxox[baprs]-[A-Za-z0-9-]{10,}\b", "[REDACTED:slack-token]"),
    (r"\beyJ[A-Za-z0-9_-]{10,}\.[A-Za-z0-9_-]{10,}\.[A-Za-z0-9_-]{10,}\b", "[REDACTED:jwt]"),
    (r"(?i)\b(Bearer)\s+[A-Za-z0-9._\-]{10,}", r"\1 [REDACTED:token]"),
    (r"(?i)\b(api[_-]?key|access[_-]?token|client[_-]?secret|password|passwd|secret)\b\s*[:=]\s*['\"]?[^\s'\"]{4,}", r"\1=[REDACTED:credential]"),
]


def _redact_text(text: str) -> tuple[str, int]:
    total = 0
    for pattern, replacement in _REDACT_PATTERNS:
        text, n = re.subn(pattern, replacement, text, flags=re.S if "PRIVATE KEY" in pattern else 0)
        total += n
    return text, total


def _redact_obj(obj: Any) -> int:
    """Redact credential patterns in every string inside *obj* (in place); return count."""
    count = 0
    if isinstance(obj, dict):
        for key, value in list(obj.items()):
            if isinstance(value, str):
                new_value, n = _redact_text(value)
                obj[key] = new_value
                count += n
            else:
                count += _redact_obj(value)
    elif isinstance(obj, list):
        for i, value in enumerate(obj):
            if isinstance(value, str):
                new_value, n = _redact_text(value)
                obj[i] = new_value
                count += n
            else:
                count += _redact_obj(value)
    return count


def _write_one(
    url: str,
    *,
    output: str | None,
    fmt: str,
    pretty: bool,
    download_assets: bool,
    client: HttpClient,
    include_thinking: bool = False,
    include_tools: bool = False,
    from_file: str | None = None,
    save_html: str | None = None,
    frontmatter: bool = False,
    output_dir: str | None = None,
    title_override: str | None = None,
    extract_code: bool = False,
    code_dir: str | None = None,
    embed_assets: bool = False,
    redact_secrets: bool = False,
    html_twin: bool = False,
    pdf_twin: bool = False,
) -> Path | None:
    if from_file is not None:
        conversation = extract_from_file(url, Path(from_file).expanduser())
    else:
        conversation = extract_share(url, client=client, save_raw=Path(save_html).expanduser() if save_html else None)
    return _write_conversation(
        conversation, output=output, fmt=fmt, pretty=pretty, download_assets=download_assets, client=client,
        include_thinking=include_thinking, include_tools=include_tools, frontmatter=frontmatter,
        output_dir=output_dir, title_override=title_override, extract_code=extract_code, code_dir=code_dir,
        embed_assets=embed_assets, redact_secrets=redact_secrets, html_twin=html_twin, pdf_twin=pdf_twin,
    )


def _write_conversation(
    conversation: dict[str, Any],
    *,
    output: str | None,
    fmt: str,
    pretty: bool,
    download_assets: bool,
    client: HttpClient,
    include_thinking: bool = False,
    include_tools: bool = False,
    frontmatter: bool = False,
    output_dir: str | None = None,
    title_override: str | None = None,
    extract_code: bool = False,
    code_dir: str | None = None,
    embed_assets: bool = False,
    redact_secrets: bool = False,
    html_twin: bool = False,
    pdf_twin: bool = False,
) -> Path | None:
    if title_override:
        conversation.setdefault("metadata", {})["original_title"] = conversation.get("title")
        conversation["title"] = title_override
    if redact_secrets:
        redactions = _redact_obj(conversation)
        if redactions:
            conversation.setdefault("findings", []).append({"code": "secrets_redacted", "message": f"{redactions} credential-like string(s) redacted"})
            print(f"warning: redacted {redactions} credential-like string(s)", file=sys.stderr)
    suffix = ".json" if fmt == "json" else ".md"
    stdout_mode = output == "-"
    exclusive = False
    if output is not None and not stdout_mode:
        out_path = Path(output).expanduser()
        out_path.parent.mkdir(parents=True, exist_ok=True)
    elif stdout_mode:
        out_path = None
    else:
        directory = Path(output_dir).expanduser() if output_dir else Path.cwd()
        directory.mkdir(parents=True, exist_ok=True)
        out_path = unique_path(directory, slugify(str(conversation["title"]), str(conversation["share_id"])), suffix)
        exclusive = True

    if download_assets and embed_assets:
        print("warning: --embed-assets wins over --download-assets", file=sys.stderr)
        download_assets = False
    if download_assets and (fmt != "markdown" or out_path is None):
        print("warning: --download-assets ignored (only applies when writing a Markdown file)", file=sys.stderr)
    if extract_code and (fmt != "markdown" or out_path is None):
        print("warning: --extract-code ignored (only applies when writing a Markdown file)", file=sys.stderr)
    if (html_twin or pdf_twin) and (fmt != "markdown" or out_path is None):
        print("warning: --html/--pdf ignored (only applies when writing a Markdown file)", file=sys.stderr)
    asset_map: dict[str, str] = {}
    if fmt == "markdown" and (out_path is not None or embed_assets):
        asset_map, warnings = prepare_assets(conversation, client=client, md_path=out_path, download=download_assets, embed=embed_assets)
        for warning in warnings:
            print(f"warning: {warning}", file=sys.stderr)
            conversation.setdefault("findings", []).append({"code": "asset_download_failed", "message": warning})
    text = to_json_text(conversation, pretty=pretty) if fmt == "json" else to_markdown(conversation, asset_map=asset_map, include_thinking=include_thinking, include_tools=include_tools, frontmatter=frontmatter)
    if out_path is None:
        try:
            sys.stdout.reconfigure(errors="replace")
        except Exception:
            pass
        try:
            sys.stdout.write(_sanitize_text(text if text.endswith("\n") else text + "\n"))
        except BrokenPipeError:
            try:
                sys.stdout.close()
            except Exception:
                pass
        return None
    _atomic_write(out_path, text, exclusive=exclusive)
    if extract_code and fmt == "markdown":
        target = Path(code_dir).expanduser() if code_dir else out_path.parent / f"{out_path.stem}_code"
        written = extract_code_blocks(conversation, target)
        print(f"extracted {written} code snippet(s) to {target}", file=sys.stderr)
    if (html_twin or pdf_twin) and fmt == "markdown":
        pandoc = shutil.which("pandoc")
        if not pandoc:
            print("warning: pandoc not found; --html/--pdf skipped (install pandoc to enable twins)", file=sys.stderr)
        else:
            jobs = []
            if html_twin:
                jobs.append([pandoc, str(out_path), "-s", "--embed-resources", "-o", str(out_path.with_suffix(".html"))])
            if pdf_twin:
                jobs.append([pandoc, str(out_path), "-o", str(out_path.with_suffix(".pdf"))])
            for cmd in jobs:
                try:
                    proc = subprocess.run(cmd, capture_output=True, text=True, timeout=180)
                    if proc.returncode == 0:
                        print(f"wrote {cmd[-1]}", file=sys.stderr)
                    else:
                        print(f"warning: {' '.join(cmd[:2])} failed ({proc.returncode}): {(proc.stderr or '').strip()[:300]}", file=sys.stderr)
                except (OSError, subprocess.TimeoutExpired) as exc:
                    print(f"warning: twin generation failed for {cmd[-1]}: {exc}", file=sys.stderr)
    return out_path


def verify_conversation(data: Any) -> list[str]:
    """Return a list of problems with an archive dict ([] means valid)."""
    problems: list[str] = []
    if not isinstance(data, dict):
        return ["top level is not a JSON object"]
    if data.get("schema_version") != SCHEMA_VERSION:
        problems.append(f"unsupported schema_version: {data.get('schema_version')!r} (expected {SCHEMA_VERSION})")
    for field in ("service", "share_id", "source_url", "title"):
        if not isinstance(data.get(field), str) or not data.get(field):
            problems.append(f"missing or invalid field: {field}")
    if data.get("service") not in {*_SERVICE_LABEL, "grok"}:
        problems.append(f"unknown service: {data.get('service')!r}")
    messages = data.get("messages")
    if not isinstance(messages, list) or not messages:
        problems.append("messages must be a non-empty list")
        messages = []
    for i, msg in enumerate(messages):
        if not isinstance(msg, dict):
            problems.append(f"messages[{i}] is not an object")
            continue
        if msg.get("role") not in {"user", "assistant"}:
            problems.append(f"messages[{i}].role invalid: {msg.get('role')!r}")
        if not isinstance(msg.get("content"), str):
            problems.append(f"messages[{i}].content must be a string")
        atts = msg.get("attachments", [])
        if not isinstance(atts, list) or any(not isinstance(a, dict) or not {"kind", "name", "url", "ref"} <= set(a) for a in atts):
            problems.append(f"messages[{i}].attachments malformed")
        srcs = msg.get("sources", [])
        if not isinstance(srcs, list) or any(not isinstance(s, dict) or not {"n", "label", "url"} <= set(s) for s in srcs):
            problems.append(f"messages[{i}].sources malformed")
        if not isinstance(msg.get("thinking", ""), str):
            problems.append(f"messages[{i}].thinking must be a string")
        tools = msg.get("tools", [])
        if not isinstance(tools, list) or any(not isinstance(t, dict) or not {"name", "input", "result"} <= set(t) for t in tools):
            problems.append(f"messages[{i}].tools malformed")
    findings = data.get("findings", [])
    if not isinstance(findings, list) or any(not isinstance(f, dict) or "code" not in f or "message" not in f for f in findings):
        problems.append("findings malformed")
    return problems


def _verify_main(args: list[str]) -> int:
    if not args:
        print("usage: sharechat2md verify <archive.json> [<archive.json> ...]", file=sys.stderr)
        return 2
    failures = 0
    for name in args:
        try:
            data = json.loads(Path(name).read_text(encoding="utf-8"))
        except (OSError, UnicodeError, json.JSONDecodeError) as exc:
            failures += 1
            print(f"{name}: FAIL ({exc})", file=sys.stderr)
            continue
        problems = verify_conversation(data)
        if problems:
            failures += 1
            print(f"{name}: FAIL ({'; '.join(problems)})", file=sys.stderr)
        else:
            n_findings = len(data.get("findings") or [])
            print(f"{name}: OK ({data.get('service')}, {len(data.get('messages') or [])} messages, {n_findings} findings)")
    return 1 if failures else 0


_BOOKMARKLET_TEMPLATE = r"""javascript:(async()=>{const P=__PORT__;const u=location.href;let kind='html',text=document.documentElement.outerHTML;try{const h=location.hostname;const id=(u.split('/share/')[1]||'').split(/[?#]/)[0];
if(h.includes('claude')){kind='claude-json';text=await(await fetch('/api/chat_snapshots/'+id+'?rendering_mode=messages&render_all_tools=true',{credentials:'include'})).text();}
else if(h.includes('chatgpt')){kind='chatgpt-json';text=await(await fetch('/backend-api/share/'+id,{credentials:'include'})).text();}
else if(h.includes('grok')){kind='grok-json';text=await(await fetch('/rest/app-chat/share_links/'+encodeURIComponent(decodeURIComponent(id)),{credentials:'include'})).text();}
else if(h.includes('gemini')){const html=document.documentElement.outerHTML;const bl=(html.match(/"cfb2h"\s*:\s*"([^"]+)"/)||[])[1];const fs=(html.match(/"FdrFJe"\s*:\s*"([^"]+)"/)||[])[1];const q=new URLSearchParams({rpcids:'ujx1Bf','source-path':'/share/'+id,bl:bl,'f.sid':fs,hl:'en-US',_reqid:'325091',rt:'c'});const body='f.req='+encodeURIComponent(JSON.stringify([[['ujx1Bf',JSON.stringify([null,id,[4]]),null,'generic']]]]));const r=await fetch('https://gemini.google.com/_/BardChatUi/data/batchexecute?'+q,{method:'POST',credentials:'include',headers:{'Content-Type':'application/x-www-form-urlencoded;charset=UTF-8','X-Same-Domain':'1'},body});kind='gemini-batchexecute';text=await r.text();}
}catch(e){}
await fetch('http://127.0.0.1:'+P+'/',{method:'POST',headers:{'Content-Type':'text/plain'},body:JSON.stringify({url:u,kind:kind,text:text})});
alert('sharechat2md: sent to capture');})()"""


def _bookmarklet_js(port: int) -> str:
    return _BOOKMARKLET_TEMPLATE.replace("__PORT__", str(port))


class _CaptureHandler(http.server.BaseHTTPRequestHandler):
    server_version = "sharechat2md-capture/1"

    def log_message(self, format: str, *args: Any) -> None:  # keep the terminal clean
        pass

    def _cors(self) -> None:
        self.send_header("Access-Control-Allow-Origin", "*")
        self.send_header("Access-Control-Allow-Methods", "POST, OPTIONS")
        self.send_header("Access-Control-Allow-Headers", "Content-Type")

    def do_OPTIONS(self) -> None:
        self.send_response(204)
        self._cors()
        self.end_headers()

    def do_POST(self) -> None:
        if self.path not in {"/", "/capture"}:
            self.send_response(404)
            self.end_headers()
            return
        try:
            length = int(self.headers.get("Content-Length") or 0)
        except ValueError:
            length = 0
        if length < 0 or length > 32 * 1024 * 1024:
            self.send_response(413)
            self.end_headers()
            return
        raw = self.rfile.read(length) if length else b""
        try:
            payload = json.loads(raw.decode("utf-8", errors="replace"))
        except (json.JSONDecodeError, TypeError, ValueError):
            payload = None
        if not isinstance(payload, dict) or not isinstance(payload.get("url"), str) or not isinstance(payload.get("text"), str):
            self.send_response(400)
            self._cors()
            self.end_headers()
            return
        self.server.captured = payload  # type: ignore[attr-defined]
        self.send_response(200)
        self._cors()
        self.send_header("Content-Type", "text/plain")
        self.end_headers()
        self.wfile.write(b"ok")


def _make_capture_server(port: int) -> http.server.ThreadingHTTPServer:
    server = http.server.ThreadingHTTPServer(("127.0.0.1", port), _CaptureHandler)
    server.captured = None  # type: ignore[attr-defined]
    server.daemon_threads = True
    return server


def _capture_main(args: list[str]) -> int:
    import argparse

    parser = argparse.ArgumentParser(prog="sharechat2md capture", description="Wait for the bookmarklet to send one share conversation from your browser session (for bot-walled links).")
    parser.add_argument("-o", "--output", help="Output file ('-' = stdout, default: auto-named from title in cwd)")
    parser.add_argument("--format", choices=["markdown", "json"], default="markdown")
    parser.add_argument("--pretty", action="store_true")
    parser.add_argument("--download-assets", action="store_true")
    parser.add_argument("--embed-assets", action="store_true")
    parser.add_argument("--include-thinking", action="store_true")
    parser.add_argument("--include-tools", action="store_true")
    parser.add_argument("--frontmatter", action="store_true")
    parser.add_argument("--extract-code", action="store_true")
    parser.add_argument("--code-dir")
    parser.add_argument("--redact-secrets", action="store_true")
    parser.add_argument("--html", action="store_true")
    parser.add_argument("--pdf", action="store_true")
    parser.add_argument("--port", type=int, default=0, help="Localhost port (default: ephemeral)")
    parser.add_argument("--wait", type=float, default=300.0, help="Seconds to wait for the bookmarklet (default: 300)")
    parsed_args = parser.parse_args(args)
    server = _make_capture_server(parsed_args.port)
    port = server.server_address[1]
    print(f"sharechat2md capture listening on http://127.0.0.1:{port}/")
    print("1) Create a bookmark whose URL is the javascript: line below (copy it whole).")
    print(_bookmarklet_js(port))
    print("2) Open a public ChatGPT/Claude/Gemini/Grok share link in your browser (log in if prompted), click the bookmarklet, and wait for the alert.")
    print(f"Waiting up to {parsed_args.wait:g}s for one capture…")
    deadline = time.monotonic() + parsed_args.wait
    try:
        server.timeout = 1.0
        while getattr(server, "captured", None) is None and time.monotonic() < deadline:
            server.handle_request()
    finally:
        server.server_close()
    captured = getattr(server, "captured", None)
    if not captured:
        print("error: no capture received before timeout", file=sys.stderr)
        return 1
    try:
        parsed_url = _require_supported(str(captured["url"]))
        conversation = _extract_from_text(parsed_url, str(captured["text"]), "browser capture")
    except ShareExtractError as exc:
        print(f"error: {captured['url']}: {exc}", file=sys.stderr)
        return 1
    written = _write_conversation(
        conversation, output=parsed_args.output, fmt=parsed_args.format, pretty=parsed_args.pretty,
        download_assets=parsed_args.download_assets, client=HttpClient(),
        include_thinking=parsed_args.include_thinking, include_tools=parsed_args.include_tools,
        frontmatter=parsed_args.frontmatter, extract_code=parsed_args.extract_code or parsed_args.code_dir is not None,
        code_dir=parsed_args.code_dir, embed_assets=parsed_args.embed_assets,
        redact_secrets=parsed_args.redact_secrets, html_twin=parsed_args.html, pdf_twin=parsed_args.pdf,
    )
    if written is not None:
        print(f"wrote {written}", file=sys.stderr)
    return 0


def _inspect_main(args: list[str]) -> int:
    if not args:
        print("usage: sharechat2md inspect <url> [<url> ...]", file=sys.stderr)
        return 2
    failures = 0
    for url in args:
        try:
            conv = extract_share(url)
        except (ShareExtractError, OSError, UnicodeError) as exc:
            failures += 1
            print(f"{url}: error: {exc}", file=sys.stderr)
            continue
        msgs = conv.get("messages") or []
        users = sum(1 for x in msgs if x.get("role") == "user")
        atts = sum(len(x.get("attachments") or []) for x in msgs)
        srcs = sum(len(x.get("sources") or []) for x in msgs)
        print(f"{url}: {conv.get('service')} '{conv.get('title')}' — {len(msgs)} messages ({users} user, {len(msgs) - users} assistant), {atts} attachments, {srcs} sources, {len(conv.get('findings') or [])} findings")
    return 1 if failures else 0


def _main_urls(argv: list[str]) -> int:
    import argparse

    parser = argparse.ArgumentParser(
        prog="sharechat2md",
        description="Convert public ChatGPT/Claude/Gemini share links to Markdown (visible conversation, images/audio/files preserved).",
    )
    parser.add_argument("urls", nargs="+", help="Share URL(s): chatgpt.com/share/..., claude.ai/share/..., gemini.google.com/share/..., share.gemini.google/..., g.co/gemini/share/..., grok.com/share/...")
    parser.add_argument("-o", "--output", help="Output file ('-' = stdout, default: auto-named from title in cwd)")
    parser.add_argument("--format", choices=["markdown", "json"], default="markdown", help="Output format (default: markdown)")
    parser.add_argument("--pretty", action="store_true", help="Pretty-print JSON")
    parser.add_argument("--download-assets", action="store_true", help="Download http(s) image/audio/file attachments into <name>_assets/ and link locally (data: attachments are always saved when writing a file)")
    parser.add_argument("--timeout", type=float, default=40.0, help="Per-request timeout in seconds (default: 40)")
    parser.add_argument("--version", action="version", version=f"sharechat2md {__version__}", help="Show version and exit")
    parser.add_argument("--include-thinking", action="store_true", help="Render provider reasoning summaries in Markdown 'Thinking' sections (always preserved in JSON)")
    parser.add_argument("--include-tools", action="store_true", help="Render non-artifact tool calls/results in Markdown (always preserved in JSON)")
    parser.add_argument("--from-file", metavar="PATH", help="Reparse a saved payload file (see --save-html) instead of fetching; the URL still sets provider/provenance. Single URL only")
    parser.add_argument("--save-html", metavar="PATH", help="Also save the raw primary payload (ChatGPT backend JSON/HTML, Claude snapshot JSON, Gemini batchexecute response) to PATH for --from-file. Single URL only")
    parser.add_argument("--frontmatter", action="store_true", help="Prepend YAML frontmatter (title/service/source/share_id/messages) to Markdown output")
    parser.add_argument("--output-dir", metavar="DIR", help="Write auto-named output into DIR instead of cwd (not with -o)")
    parser.add_argument("--title", metavar="TITLE", help="Override the conversation title (H1 and filename slug). Single URL only")
    parser.add_argument("--extract-code", action="store_true", help="Write assistant code blocks to snippet files (see --code-dir)")
    parser.add_argument("--code-dir", metavar="DIR", help="Directory for --extract-code snippets (default: <output-name>_code next to the Markdown)")
    parser.add_argument("-q", "--quiet", action="store_true", help="Suppress 'wrote ...' and batch summary messages")
    parser.add_argument("--embed-assets", action="store_true", help="Embed http(s) image/audio/file attachments as data URIs (single self-contained Markdown; wins over --download-assets)")
    parser.add_argument("--redact-secrets", action="store_true", help="Redact credential-like strings (keys, tokens, passwords, private keys) before writing")
    parser.add_argument("--html", action="store_true", help="Also write a standalone HTML twin via pandoc (if installed)")
    parser.add_argument("--pdf", action="store_true", help="Also write a PDF twin via pandoc (if installed)")
    args = parser.parse_args(argv)
    if "-" in args.urls:
        stdin_urls = [ln.strip() for ln in sys.stdin.read().splitlines() if ln.strip() and not ln.strip().startswith("#")]
        expanded: list[str] = []
        for url in args.urls:
            expanded.extend(stdin_urls if url == "-" else [url])
        if not expanded:
            parser.error("stdin contained no URLs")
        args.urls = expanded
    if args.output == "":
        parser.error("-o/--output must not be empty (use -o - for stdout)")
    if args.timeout <= 0:
        parser.error("--timeout must be positive")
    if len(args.urls) > 1 and args.output is not None:
        parser.error("-o/--output can only be used with a single URL")
    if len(args.urls) > 1 and (args.from_file is not None or args.save_html is not None):
        parser.error("--from-file/--save-html can only be used with a single URL")
    if args.from_file is not None and args.save_html is not None:
        parser.error("--from-file and --save-html cannot be used together")
    if len(args.urls) > 1 and args.title is not None:
        parser.error("--title can only be used with a single URL")
    if args.output is not None and args.output_dir is not None:
        parser.error("--output-dir cannot be used with -o/--output")
    client = HttpClient(timeout=args.timeout)
    failures = 0
    for url in args.urls:
        try:
            written = _write_one(url, output=args.output, fmt=args.format, pretty=args.pretty, download_assets=args.download_assets, client=client, include_thinking=args.include_thinking, include_tools=args.include_tools, from_file=args.from_file, save_html=args.save_html, frontmatter=args.frontmatter, output_dir=args.output_dir, title_override=args.title, extract_code=args.extract_code or args.code_dir is not None, code_dir=args.code_dir, embed_assets=args.embed_assets, redact_secrets=args.redact_secrets, html_twin=args.html, pdf_twin=args.pdf)
            if written is not None and not args.quiet:
                print(f"wrote {written}", file=sys.stderr)
        except (ShareExtractError, OSError, UnicodeError) as exc:
            failures += 1
            print(f"error: {url}: {exc}", file=sys.stderr)
    if len(args.urls) > 1 and not args.quiet:
        print(f"{len(args.urls) - failures}/{len(args.urls)} URLs succeeded", file=sys.stderr)
    return 1 if failures else 0


def main(argv: list[str] | None = None) -> int:
    args = list(sys.argv[1:]) if argv is None else list(argv)
    if args and args[0] == "verify":
        return _verify_main(args[1:])
    if args and args[0] == "inspect":
        return _inspect_main(args[1:])
    if args and args[0] == "capture":
        return _capture_main(args[1:])
    return _main_urls(args)


if __name__ == "__main__":
    raise SystemExit(main())
