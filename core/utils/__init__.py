"""Shared logging helpers for StoreLimitless core services."""

from __future__ import annotations

import re
from contextvars import ContextVar, Token
from datetime import datetime
from typing import TYPE_CHECKING, TypeAlias
from urllib.parse import urlsplit, urlunsplit
from mimetypes import guess_type
from pathlib import Path

JsonObject: TypeAlias = dict[str, object]


if TYPE_CHECKING:
    from core.storage import Storage


_REQUEST_ID: ContextVar[str] = ContextVar("storelimitless_request_id", default="")


def set_log_context(request_id: str) -> Token[str]:
    """Attach a correlation ID to log records in the current execution context."""

    return _REQUEST_ID.set(request_id)


def reset_log_context(token: Token[str]) -> None:
    """Restore the previous log correlation context."""

    _REQUEST_ID.reset(token)


def write_log(level: str, component: type[Storage] | Storage, func: str, user: str, message: str) -> None:
    """Write and flush a timestamped, lock-protected application log record."""

    from core.config import LOG_HANDLER, LOCK

    timestamp: str = datetime.now().strftime("%Y-%m-%d %H:%M:%S")
    request_id: str = _REQUEST_ID.get()
    context: str = f"[request_id={request_id}] " if request_id else ""

    with LOCK:
        LOG_HANDLER.write(f"[{timestamp}] [{component.NAME}] [{level}] [{func}] [{user}] {context}{message}\n")
        LOG_HANDLER.flush()


def read_chunk(path: Path, offset: int, size: int) -> bytes:
    """Read exactly the requested file slice in a worker thread."""

    with path.open("rb") as buffer:
        buffer.seek(offset)
        return buffer.read(size)


def sanitize_sensitive_urls(value: str) -> str:
    """Redact credentials, query parameters, and fragments from URLs in log/error text."""

    def redact(match: re.Match[str]) -> str:
        raw_url: str = match.group(0)
        trailing: str = ""

        while raw_url and raw_url[-1] in ".,;)]}":
            trailing = raw_url[-1] + trailing
            raw_url = raw_url[:-1]

        try:
            parsed = urlsplit(raw_url)
            hostname = parsed.hostname

            if not parsed.scheme or not hostname:
                return "<redacted-url>" + trailing

            if ":" in hostname and not hostname.startswith("["):
                hostname = f"[{hostname}]"

            try:
                port: int | None = parsed.port

            except ValueError:
                port = None

            netloc = f"{hostname}:{port}" if port is not None else hostname
            safe_query = "<redacted>" if parsed.query else ""
            safe_path = re.sub(r"(/public/stream/)watch-[^/]+", r"\1<redacted-watch-ticket>", parsed.path)
            safe_url = urlunsplit((parsed.scheme, netloc, safe_path, safe_query, ""))
            return safe_url + trailing

        except ValueError:
            return "<redacted-url>" + trailing

    return re.compile(r"https?://[^\s<>\"'`]+", re.IGNORECASE).sub(redact, value)


from mimetypes import guess_type
from pathlib import Path


MIME_TYPE_OVERRIDES: dict[str, str] = {
    ".mkv": "video/x-matroska",
    ".jpg": "image/jpeg",
    ".jpeg": "image/jpeg",
    ".jpe": "image/jpeg",
    ".jfif": "image/jpeg",
    ".png": "image/png",
    ".apng": "image/apng",
    ".gif": "image/gif",
    ".webp": "image/webp",
    ".bmp": "image/bmp",
    ".dib": "image/bmp",
    ".tif": "image/tiff",
    ".tiff": "image/tiff",
    ".avif": "image/avif",
    ".heic": "image/heic",
    ".heif": "image/heif",
    ".svg": "image/svg+xml",
    ".ico": "image/x-icon",
    # MPEG audio and AAC
    ".mp3": "audio/mpeg",
    ".mp2": "audio/mpeg",
    ".mpa": "audio/mpeg",
    ".mpga": "audio/mpeg",
    ".m2a": "audio/mpeg",
    ".aac": "audio/aac",
    # MPEG-4 audio and audiobooks
    ".m4a": "audio/mp4",
    ".m4b": "audio/mp4",
    ".m4p": "audio/mp4",
    ".m4r": "audio/mp4",
    # Ogg, Opus, and WebM audio
    ".ogg": "audio/ogg",
    ".oga": "audio/ogg",
    ".opus": "audio/ogg",
    ".spx": "audio/ogg",
    ".weba": "audio/webm",
    # Lossless PCM and professional audio
    ".wav": "audio/wav",
    ".wave": "audio/wav",
    ".bwf": "audio/wav",
    ".rf64": "audio/wav",
    ".flac": "audio/flac",
    ".fla": "audio/flac",
    ".aif": "audio/aiff",
    ".aiff": "audio/aiff",
    ".aifc": "audio/aiff",
    ".au": "audio/basic",
    ".snd": "audio/basic",
    # Mobile, legacy, and less common audio containers
    ".amr": "audio/amr",
    ".3ga": "audio/3gpp",
    ".caf": "audio/x-caf",
    ".wma": "audio/x-ms-wma",
    ".ac3": "audio/ac3",
    ".eac3": "audio/eac3",
    ".dts": "audio/vnd.dts",
    ".ape": "audio/ape",
    ".mpc": "audio/musepack",
    ".wv": "audio/wavpack",
    ".tta": "audio/tta",
    ".mka": "audio/x-matroska",
    ".ra": "audio/vnd.rn-realaudio",
    ".ram": "audio/vnd.rn-realaudio",
    ".voc": "audio/x-voc",
    ".dss": "audio/x-dss",
}


def get_file_mime_type(filename: str, fallback: str = "application/octet-stream") -> str:
    """Return a consistent MIME type for a stored filename across all services."""

    suffix: str = Path(filename).suffix.lower()
    if suffix in MIME_TYPE_OVERRIDES:
        return MIME_TYPE_OVERRIDES[suffix]

    return guess_type(filename)[0] or fallback
