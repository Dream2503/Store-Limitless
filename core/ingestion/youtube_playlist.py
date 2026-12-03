"""YouTube playlist inspection and selected-video folder imports."""

from __future__ import annotations

import json
import re
from asyncio import to_thread, sleep, gather
from collections.abc import AsyncGenerator
from contextlib import aclosing
from urllib.parse import parse_qs, urlencode, urlsplit

from yt_dlp import YoutubeDL
from yt_dlp.utils import DownloadError

from backend.database.models import Directory, File
from core.ingestion.sources import ensure_torrent_directory, safe_torrent_component
from core.ingestion.youtube_auth import youtube_auth_options, YoutubeAuthenticationError, is_youtube_auth_challenge
from core.transfers.progress import Progress
from core.utils import sanitize_sensitive_urls, write_log
from core.discord_storage import Discord
from core.ingestion.groups import (new_group_id, start_group_member, group_file_slot,
                                   drain_group_members, probe_size, skip_pending_members)

_VIDEO_ID = re.compile(r"[A-Za-z0-9_-]{11}")
_PLAYLIST_ID = re.compile(r"[A-Za-z0-9_-]{1,150}")
_MAX_PLAYLIST_ITEMS = 5000


def is_youtube_playlist(link: str) -> bool:
    try:
        parsed = urlsplit(link)
        host = (parsed.hostname or "").lower()
        return (
            parsed.scheme in {"http", "https"}
            and (host == "youtu.be" or host == "youtube.com" or host.endswith(".youtube.com"))
            and bool(parse_qs(parsed.query).get("list"))
        )
    except ValueError:
        return False


def _playlist_url(link: str) -> str:
    if not is_youtube_playlist(link):
        raise ValueError("Expected a YouTube playlist URL")
    playlist_id = parse_qs(urlsplit(link).query)["list"][0]
    if not _PLAYLIST_ID.fullmatch(playlist_id):
        raise ValueError("Invalid YouTube playlist ID")
    return "https://www.youtube.com/playlist?" + urlencode({"list": playlist_id})


def _inspect(link: str, username: str) -> dict:
    options = {
        "quiet": True, "no_warnings": True, "extract_flat": "in_playlist",
        "skip_download": True, "noplaylist": False, "ignoreerrors": True,
        "socket_timeout": 30, "playlistend": _MAX_PLAYLIST_ITEMS + 1,
    }
    canonical_url = _playlist_url(link)
    options.update(youtube_auth_options(username, canonical_url))
    try:
        with YoutubeDL(options) as ydl:
            info = ydl.extract_info(canonical_url, download=False)
    except DownloadError as error:
        if is_youtube_auth_challenge(error):
            raise YoutubeAuthenticationError.for_challenge(username) from None
        raise OSError("YouTube playlist metadata could not be retrieved") from error
    if not info or info.get("_type") != "playlist":
        raise ValueError("YouTube did not return an accessible playlist")
    entries = list(info.get("entries") or [])
    if len(entries) > _MAX_PLAYLIST_ITEMS:
        raise ValueError("Playlist exceeds the supported 5000-entry preview limit")
    try:
        name = safe_torrent_component(str(info.get("title") or "YouTube playlist")[:200])
    except ValueError:
        name = "YouTube playlist"
    files = []
    for index, entry in enumerate(entries):
        if not isinstance(entry, dict):
            continue
        video_id = str(entry.get("id") or "")
        title = str(entry.get("title") or video_id)
        if not _VIDEO_ID.fullmatch(video_id) or entry.get("availability") in {"private", "subscriber_only", "premium_only", "needs_auth"} or title.casefold() in {"[private video]", "[deleted video]", "private video", "deleted video"}:
            continue
        try:
            title = safe_torrent_component(title[:240])
        except ValueError:
            title = video_id
        files.append({"index": index, "video_id": video_id, "name": title, "path": title,
                      "size": 0, "duration": entry.get("duration") or 0})
    if not files:
        raise ValueError("Playlist contains no accessible videos")
    return {"name": name, "source_type": "youtube-playlist", "files": files}


async def preview_youtube_playlist(link: str, username: str = "") -> dict:
    return await to_thread(_inspect, link, username)


def parse_playlist_selection(selected_files: str, selected_videos: str) -> dict[int, str]:
    try:
        indexes = json.loads(selected_files)
        pairs = json.loads(selected_videos)
        if not isinstance(indexes, list) or not isinstance(pairs, list) or not indexes or len(indexes) != len(pairs) or len(indexes) > _MAX_PLAYLIST_ITEMS:
            raise ValueError
        if any(type(index) is not int or index < 0 for index in indexes):
            raise ValueError
        result = {}
        for pair in pairs:
            if not isinstance(pair, list) or len(pair) != 2:
                raise ValueError
            index, video_id = pair
            if type(index) is not int or index < 0 or index in result or not isinstance(video_id, str) or not _VIDEO_ID.fullmatch(video_id):
                raise ValueError
            result[index] = video_id
        if set(indexes) != set(result) or len(set(indexes)) != len(indexes):
            raise ValueError
        return result
    except (ValueError, TypeError):
        raise ValueError("Select at least one valid video from the playlist preview") from None


async def download_youtube_playlist(
    file: File, link: str, selected_videos: dict[int, str] | None, *, group_id: str | None = None,
) -> AsyncGenerator[Progress]:
    """Reuse the single-video pipeline, persisting only selected videos."""
    from core.ingestion.download import download_processed_link
    from core.ingestion.space_estimate import _youtube_size

    group_id = group_id or new_group_id()
    if not selected_videos:
        raise ValueError("Select videos from the playlist before importing")
    preview = await preview_youtube_playlist(link, file.username)
    # Match the preview's video IDs, not current positions: playlists can change
    # between inspection and import. Keep original indices for the tray.
    by_id = {entry["video_id"]: entry for entry in preview["files"]}
    if any(video_id not in by_id for video_id in selected_videos.values()):
        raise ValueError("Selected videos changed or became unavailable; inspect the playlist again")
    base = await Directory.get(file.username, did=file.directory_id)
    if base is None or base.id is None:
        raise ValueError("The destination directory no longer exists")
    folder = await ensure_torrent_directory(file.username, base, (preview["name"],))
    if folder.id is None:
        raise RuntimeError("Could not create the playlist folder")

    progress = Progress(preview["name"], "Preparing playlist", 0)
    progress.ingestion_type = "youtube_playlist"
    items = [
        {"file_index": index, "torrent_index": 0, "name": by_id[vid]["name"],
         "path": by_id[vid]["name"], "size": 0, "total": 0, "transfer": 0,
         "download_transfer": 0, "download_total": 0, "download_complete": False,
         "upload_transfer": 0, "upload_total": 0, "status": "queued", "message": "Queued"}
        for index, vid in sorted(selected_videos.items())
    ]

    def snapshot(message: str) -> Progress:
        progress.message = message
        progress.torrent_items = [{k: v for k, v in item.items() if not k.startswith("_")} for item in items]
        progress.transfer = sum(int(item["upload_transfer"]) for item in items)
        progress.total = sum(int(item["upload_total"]) for item in items)
        progress.download_transfer = sum(int(item["download_transfer"]) for item in items)
        progress.download_total = sum(int(item["download_total"]) for item in items)
        progress.download_active = any(item["status"] == "downloading" for item in items)
        progress.download_speed = sum(float(item.get("download_speed") or 0) for item in items if item["status"] == "downloading")
        progress.upload_speed = sum(float(item.get("upload_speed") or 0) for item in items if item["status"] == "uploading")
        # The full playlist ETA is unknown until all pending video sizes are known.
        progress.download_eta = None
        progress.upload_eta = None
        progress.file_counts = {
            "discovered": len(items), "pending": sum(item["status"] in {"queued", "connecting", "waiting_slot"} for item in items),
            "downloading": sum(item["status"] == "downloading" for item in items),
            "uploading": sum(item["status"] == "uploading" for item in items),
            "completed": sum(item["status"] == "completed" for item in items),
            "failed": sum(item["status"] == "error" for item in items),
            "skipped": sum(item["status"] == "skipped" for item in items),
            "downloaded": sum(bool(item["download_complete"]) for item in items),
        }
        return progress

    def error_detail(error: Exception) -> str:
        detail = sanitize_sensitive_urls(str(error))
        if Discord.TOKEN:
            detail = detail.replace(Discord.TOKEN, "<redacted>")
        detail = re.sub(r"(?i)\b(?:authorization|cookie|set-cookie)\s*[:=][^\r\n]*", "<redacted>", detail)
        return " ".join(detail.split())[:220] or type(error).__name__

    async def video_worker(item) -> None:
        video_id = selected_videos[item["file_index"]]
        child = File(directory_id=folder.id, name=item["name"], type="video/mp4",
                     size=0, links=[], username=file.username)
        url = "https://www.youtube.com/watch?" + urlencode({"v": video_id})
        # Metadata extraction and format selection are not byte transfers.
        item.update(status="connecting", message="Preparing to download",
                    download_speed=0.0, download_eta=None, upload_speed=0.0, upload_eta=None)
        phase = "YouTube download"
        write_log("INFO", Discord, "YOUTUBE PLAYLIST", file.username,
                  f"Starting video {video_id}, playlist index={item['file_index']}")
        try:
            item.update(status="connecting", message="Checking required disk space")
            size = await probe_size(_youtube_size, url, file.username, None)
            async with group_file_slot(group_id, item, file.username, size):
                item.update(status="connecting", message="Preparing to download")
                async with aclosing(download_processed_link(child, url, playlist_metrics=True)) as stream:
                    async for current in stream:
                        stage = str(current.message)
                        uploading = stage.casefold().startswith(("upload", "finalizing"))
                        item["message"] = stage
                        item["name"] = current.name or child.name
                        if uploading or stage.casefold() == "waiting to upload":
                            phase = "Discord upload"
                            size = max(0, int(child.size or current.total or 0))
                            waiting = not uploading
                            item.update(status="waiting_upload" if waiting else "uploading", size=size, total=size,
                                        transfer=0 if waiting else current.transfer,
                                        upload_transfer=0 if waiting else current.transfer,
                                        upload_total=size, download_total=size, download_transfer=size,
                                        download_complete=True, upload_speed=0 if waiting else current.upload_speed,
                                        upload_eta=None if waiting else current.upload_eta,
                                        download_speed=0, download_eta=None)
                        elif (not item["download_transfer"] and not current.download_transfer
                              and not current.transfer and "merging" not in stage.casefold()):
                            # The initial yt-dlp snapshot uses a download-stage name
                            # even before the first byte arrives. Keep the row idle.
                            item.update(status="connecting", message="Preparing to download",
                                        download_speed=0.0, download_eta=None,
                                        upload_speed=0.0, upload_eta=None)
                            continue
                        else:
                            phase = "Media processing" if "merging" in stage.casefold() else "YouTube download"
                            item.update(status="downloading",
                                        download_transfer=current.download_transfer,
                                        download_total=current.download_total,
                                        download_stage_transfer=current.transfer,
                                        download_stage_total=current.total,
                                        download_speed=current.download_speed,
                                        download_eta=current.download_eta, upload_speed=0, upload_eta=None)
                phase = "Saving file metadata"
                item["_finalizing"] = True
                await child.save()
                size = child.size
                item.update(name=child.name, path=child.name, size=size, total=size,
                            transfer=size, upload_transfer=size, upload_total=size,
                            download_transfer=size, download_total=size, download_complete=True,
                            status="completed", message="Completed", download_speed=0, upload_speed=0,
                            download_eta=None, upload_eta=None)
        except Exception as error:
            detail = f"{phase}: {type(error).__name__}: {error_detail(error)}"
            item.update(status="error", message=detail[:290], download_speed=0, upload_speed=0,
                        download_eta=None, upload_eta=None)
            write_log("WARNING", Discord, "YOUTUBE PLAYLIST", file.username,
                      f"Video {video_id} failed at playlist index={item['file_index']}: {detail}")
            if phase == "YouTube download" and (isinstance(error, YoutubeAuthenticationError) or is_youtube_auth_challenge(error)):
                skip_pending_members(group_id, "Not attempted: YouTube authentication required")

    workers = []
    try:
        for item in items:
            workers.append(start_group_member(group_id, item, lambda item=item: video_worker(item)))
        while any(not worker.done() for worker in workers):
            if any(item["status"] == "downloading" for item in items):
                stage = "Downloading playlist videos"
            elif any(item["status"] == "uploading" for item in items):
                stage = "Uploading playlist videos"
            elif any(item["status"] == "waiting_slot" for item in items):
                stage = "Waiting for disk space"
            else:
                stage = "Preparing selected videos"
            yield snapshot(stage)
            await sleep(0.25)
        await gather(*workers, return_exceptions=True)
    finally:
        await drain_group_members(workers)

    failed = [item for item in items if item["status"] == "error"]
    all_cancelled = all(item["status"] in {"cancelled", "skipped"} for item in items)
    yield snapshot(f"Upload failed: {len(failed)} of {len(items)} playlist videos failed. "
                   f"First error: {failed[0]['message']}" if failed else
                   "Upload cancelled" if all_cancelled else "YouTube playlist import complete")
