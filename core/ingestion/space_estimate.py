"""Estimate staging capacity before importing payload bytes.

Only metadata is fetched. A source without a usable estimate is admitted
exclusively; the streaming writers and media hooks still check the reserve.
"""
from __future__ import annotations

from asyncio import to_thread
from urllib.parse import urlparse, parse_qs, urlencode

from core.ingestion.public_http import head, get, validate_public_url
from yt_dlp import YoutubeDL

from core.config import IS_ANDROID
from core.utils.env import GOOGLE_API_KEY
from core.ingestion.youtube_auth import youtube_auth_options
from core.ingestion.sources import torrent_metadata_discovery, is_google_drive_folder_url
from core.ingestion.http_directory import inspect_http_directory

_HEADERS = {"User-Agent": "Mozilla/5.0", "Accept-Encoding": "identity"}


def _http_size(link: str) -> int | None:
    try:
        with head(link, allow_redirects=True, headers=_HEADERS, timeout=(10, 20)) as response:
            length = response.headers.get("Content-Length")
            if response.ok and length is not None and response.headers.get("Content-Encoding", "identity") == "identity":
                return max(0, int(length))
    except Exception:
        pass
    return None


def _drive_size(link: str) -> int | None:
    parsed = urlparse(link)
    file_id = parsed.path.split("/file/d/", 1)[1].split("/", 1)[0] if "/file/d/" in parsed.path else parse_qs(parsed.query).get("id", [None])[0]
    if not file_id:
        return None
    try:
        with get(f"https://www.googleapis.com/drive/v3/files/{file_id}",
                 params={"fields": "size", "key": GOOGLE_API_KEY}, timeout=20) as response:
            return max(0, int(response.json()["size"])) if response.ok else None
    except Exception:
        return None


def _youtube_size(link: str, username: str, selected: dict[int, str] | None) -> int | None:
    # Sequential playlist processing means only one video's inputs and muxed
    # output coexist. Avoid long per-video metadata probes for large playlists.
    if selected and len(selected) > 12:
        return None
    links = ["https://www.youtube.com/watch?" + urlencode({"v": vid}) for vid in selected.values()] if selected else [link]
    peak = 0
    for url in links:
        options = {"quiet": True, "no_warnings": True, "skip_download": True,
                   "noplaylist": True, "socket_timeout": 20,
                   "format": ("best[ext=mp4][vcodec^=avc1][acodec^=mp4a]/best[vcodec!=none][acodec!=none]"
                              if IS_ANDROID else "bestvideo[vcodec^=avc1]+bestaudio[acodec^=mp4a]/best")}
        try:
            options.update(youtube_auth_options(username, url))
            with YoutubeDL(options) as ydl:
                info = ydl.extract_info(url, download=False)
            formats = info.get("requested_formats") or [info]
            sizes = [fmt.get("filesize") or fmt.get("filesize_approx") for fmt in formats]
            if any(not size or int(size) <= 0 for size in sizes):
                return None
            # Separate streams and the final merged file can coexist. Allow
            # additional room for approximate sizes and container overhead.
            peak = max(peak, sum(int(size) for size in sizes) * 3)
        except Exception:
            return None
    return peak or None


async def estimate_link_space(link: str, username: str,
                              selected_torrent: set[int] | None,
                              selected_http: set[int] | None,
                              selected_videos: dict[int, str] | None) -> int | None:
    parsed = urlparse(link)
    host = (parsed.hostname or "").lower().removeprefix("www.")
    if parsed.scheme == "magnet":
        info, _ = await torrent_metadata_discovery().resolve(link)
        files = info.files()
        count = int(files.num_files())
        indices = set(range(count)) if selected_torrent is None else selected_torrent
        if not indices or any(i < 0 or i >= count for i in indices):
            raise ValueError("Invalid torrent selection")
        # Boundary pieces may write into neighbouring unselected files.
        total = sum(int(files.file_size(i)) for i in range(count))
        selected = sum(int(files.file_size(i)) for i in indices)
        return min(total, selected + 2 * int(info.piece_length()) * len(indices))
    await to_thread(validate_public_url, link)
    if host == "youtu.be" or host == "youtube.com" or host.endswith(".youtube.com"):
        return await to_thread(_youtube_size, link, username, selected_videos)
    if is_google_drive_folder_url(link):
        return None
    if host == "drive.google.com":
        return await to_thread(_drive_size, link)
    if parsed.path.endswith("/"):
        listing, response = await inspect_http_directory(link)
        if response is not None:
            try:
                if listing is None and response.ok:
                    raw = response.headers.get("Content-Length")
                    return max(0, int(raw)) if raw is not None else None
            finally:
                response.close()
        if listing is not None:
            entries = [entry for i, entry in enumerate(listing.entries) if selected_http is None or i in selected_http]
            if not entries or selected_http is not None and len(entries) != len(selected_http):
                raise ValueError("Invalid HTTP directory selection")
            if all(entry.size > 0 for entry in entries):
                return sum(entry.size for entry in entries)
            return None
    return await to_thread(_http_size, link)
