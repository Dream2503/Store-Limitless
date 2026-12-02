"""Optional per-account, server-local YouTube authentication.

Credentials are provisioned by the server operator, never via HTTP input.
They are not written into application data, persisted to Redis, or packaged.
"""
from __future__ import annotations

import os
import re
import stat
from io import StringIO
from pathlib import Path
from urllib.parse import urlsplit

from core.config import IS_ANDROID


class YoutubeAuthenticationError(RuntimeError):
    @classmethod
    def for_challenge(cls, username: str) -> YoutubeAuthenticationError:
        return cls(
            "YouTube requires authentication. For authorized downloads, configure or refresh "
            "the private server-local YouTube cookie file for your StoreLimitless account. "
            "If YouTube still rejects access, use its permitted download options."
        )


def is_youtube_auth_challenge(error: Exception) -> bool:
    if isinstance(error, YoutubeAuthenticationError):
        return True
    message = str(error).casefold().replace("’", "'")
    return any(marker in message for marker in (
        "sign in to confirm you're not a bot",
        "sign in to confirm you are not a bot",
        "sign in to confirm you're not a robot",
        "youtube account cookies are no longer valid",
        "youtube account cookies have expired",
        "failed to load cookies",
    ))


def youtube_auth_options(username: str, link: str) -> dict:
    """Provide a fresh, in-memory Netscape cookie file to yt-dlp if configured."""
    if IS_ANDROID or not re.fullmatch(r"[A-Za-z0-9_-]{1,128}", username):
        return {}
    parsed = urlsplit(link)
    host = (parsed.hostname or "").lower()
    if parsed.scheme != "https" or not (
        host in {"youtube.com", "www.youtube.com", "m.youtube.com", "youtu.be"}
    ):
        return {}
    path = Path.home() / ".config" / "storelimitless" / "youtube-cookies" / f"{username}.txt"
    try:
        metadata = path.lstat()
    except FileNotFoundError:
        return {}
    except OSError:
        raise YoutubeAuthenticationError("Could not access the server-local YouTube authentication file.") from None
    if not stat.S_ISREG(metadata.st_mode) or (
        os.name == "posix" and (metadata.st_mode & 0o077 or metadata.st_uid != os.geteuid())
    ):
        raise YoutubeAuthenticationError(
            "The server-local YouTube cookie file must be a regular private file owned by the backend user (mode 0600 on Linux)."
        )
    try:
        with path.open("r", encoding="utf-8-sig") as stream:
            raw = stream.read(1024 * 1024 + 1)
    except (OSError, UnicodeError):
        raise YoutubeAuthenticationError("Could not read the server-local YouTube cookie file.") from None
    lines = raw.splitlines()
    if len(raw) > 1024 * 1024 or not lines or lines[0] not in {
        "# Netscape HTTP Cookie File", "# HTTP Cookie File",
    }:
        raise YoutubeAuthenticationError("The private YouTube cookie file must use Netscape cookies.txt format.")
    filtered = ["# Netscape HTTP Cookie File"]
    for line in lines[1:]:
        if not line.strip() or (line.startswith("#") and not line.startswith("#HttpOnly_")):
            continue
        fields = line.removeprefix("#HttpOnly_").split("\t")
        if len(fields) != 7:
            raise YoutubeAuthenticationError("The private YouTube cookie file contains an invalid cookie record.")
        domain, subdomains, cookie_path, secure, expires, name, value = fields
        domain = domain.lower().lstrip(".")
        if domain != "youtube.com" and not domain.endswith(".youtube.com"):
            continue
        if (subdomains not in {"TRUE", "FALSE"} or secure not in {"TRUE", "FALSE"}
                or not cookie_path.startswith("/") or not name
                or (expires and not expires.isascii()) or (expires and not expires.isdigit())):
            raise YoutubeAuthenticationError("The private YouTube cookie file contains an invalid cookie record.")
        filtered.append(line)
    if len(filtered) == 1:
        raise YoutubeAuthenticationError("The private cookie file contains no YouTube cookies.")
    # yt-dlp supports file-like cookiefile values. A fresh buffer prevents it
    # from rewriting the operator's credential file or racing another import.
    return {"cookiefile": StringIO("\n".join(filtered) + "\n")}
