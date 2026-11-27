"""Download URL, media, and torrent links into StoreLimitless storage."""

from __future__ import annotations

from asyncio import CancelledError, Queue, Task, create_task, gather, sleep, to_thread
from collections.abc import AsyncGenerator, Callable, Mapping, Sequence
from contextlib import aclosing
from dataclasses import dataclass, field
from datetime import datetime, timezone
from functools import partial
from html import unescape
import inspect
import math
import os
import re
from pathlib import Path, PurePosixPath
from shutil import rmtree
from re import fullmatch
from time import monotonic, sleep as thread_sleep
from traceback import format_exc
from typing import Protocol, cast
from urllib.parse import urlparse
from uuid import uuid4

import gdown
try:
    import libtorrent
except ImportError:
    # Android uses the embedded local API without the desktop Python extension.
    # Torrent routes fail explicitly until an Android-native engine is installed.
    libtorrent = None  # type: ignore[assignment]
from requests import Response, get
from requests.exceptions import RequestException
from yt_dlp import YoutubeDL
from yt_dlp.utils import DownloadError

from backend.database.models import Directory, File
from core.config import TRANSFER_PATH
from core.utils.discord_ import Discord
from core.utils import JsonObject, get_file_mime_type, sanitize_sensitive_urls, write_log
from core.utils.progress import Progress, TransferRateTracker
from core.utils.torrent_performance import create_torrent_session, TorrentPerformanceMonitor, torrent_performance_settings
from core.utils.upload_manager import (
    UPLOAD_CONCURRENCY,
    IngestionUploadTicket,
    cancel_ingestion_upload,
    enqueue_ingestion_upload,
    ingestion_upload_slot,
)


@dataclass
class ProcessedDownloadProgress:
    """Track the currently active YouTube download stage."""

    video: Progress
    audio: Progress
    merge: Progress
    current: Progress
    rate_trackers: dict[str, TransferRateTracker] = field(default_factory=dict)


def safe_filename(name: str) -> str:
    """Reduce a remote filename to a plain filename component."""

    name = name.replace("\\", "/").rsplit("/", 1)[-1].strip()
    return name if name not in {"", ".", ".."} else "download"


def download_google_drive_file(link: str, output: Path) -> None:
    """Stream a Google Drive file directly into ``output`` for concurrent upload."""

    # Passing a path to gdown makes it write to a temporary .part file and rename
    # it only after the download completes. The upload worker watches ``output``
    # for growing chunks, so that behavior silently turns streaming into a
    # download-then-upload operation. A file-like destination disables gdown's
    # staging rename. Unbuffered writes make each received chunk visible to the
    # concurrent reader immediately.
    try:
        with output.open("wb", buffering=0) as destination:
            downloaded = gdown.download(
                url=link,
                output=destination,
                quiet=True,
                use_cookies=False,
            )
            destination.flush()
            if downloaded is None:
                raise OSError("Google Drive download failed")
    except Exception:
        output.unlink(missing_ok=True)
        raise

    if not output.is_file():
        raise OSError("Google Drive download failed")



class TorrentFileStorage(Protocol):
    """Structural interface for libtorrent's file-storage view."""

    def num_files(self) -> int: ...
    def file_path(self, index: int) -> str: ...
    def file_size(self, index: int) -> int: ...
    def file_offset(self, index: int) -> int: ...
    def piece_length(self) -> int: ...
    def pad_file_at(self, index: int) -> bool: ...


class TorrentInfo(Protocol):
    """Structural interface for libtorrent torrent metadata."""

    def files(self) -> TorrentFileStorage: ...
    def name(self) -> str: ...


class TorrentHandle(Protocol):
    """Structural interface for the small part of a libtorrent handle used here."""

    def status(self) -> object: ...
    def torrent_file(self) -> TorrentInfo: ...
    def file_progress(self) -> Sequence[int]: ...
    def have_piece(self, piece: int) -> bool: ...
    def prioritize_files(self, priorities: Sequence[int]) -> None: ...
    def pause(self) -> None: ...


class TorrentSession(Protocol):
    """Structural interface for the libtorrent session operations used here."""

    def add_torrent(self, parameters: Mapping[str, object]) -> TorrentHandle: ...
    def remove_torrent(self, handle: TorrentHandle) -> None: ...


MAX_STREAM_RETRIES: int = 50
STREAM_RETRY_MAX_DELAY: float = 5.0


class IncompleteDownloadResponseError(RuntimeError):
    """Raised when a server closes a response before its advertised byte count arrives."""


class DownloadResumeNotSupportedError(RuntimeError):
    """Raised when a remote server cannot resume a partially downloaded file."""


def _content_range(response: Response) -> tuple[int, int, int | None] | None:
    """Parse a standard Content-Range header into start, end, and optional total size."""

    value: str = response.headers.get("Content-Range", "").strip()
    match = fullmatch(r"bytes\s+(\d+)-(\d+)/(\d+|\*)", value, flags=2)

    if match is None:
        return None

    start: int = int(match.group(1))
    end: int = int(match.group(2))
    total: int | None = None if match.group(3) == "*" else int(match.group(3))
    return start, end, total


def stream_response(
        response: Response,
        output: Path,
        source_url: str | None = None,
        extra_headers: Mapping[str, str] | None = None,
) -> None:
    """Stream an HTTP response to disk, resuming interrupted transfers with byte ranges.

    The output is appended only after the source confirms the requested Range offset.
    This matters because completed chunks may already be uploading to Discord.
    """

    download_url: str = source_url or response.url
    request_headers: dict[str, str] = {
        "User-Agent": "Mozilla/5.0",
        "Accept-Encoding": "identity",
    }
    if extra_headers:
        request_headers.update({str(key): str(value) for key, value in extra_headers.items()})
    current_response: Response | None = response
    total_size: int = 0
    retry_count: int = 0

    try:
        try:
            total_size = max(0, int(response.headers.get("Content-Length", "0")))
        except (TypeError, ValueError):
            total_size = 0

        while True:
            offset: int = output.stat().st_size if output.exists() else 0

            if total_size > 0 and offset >= total_size:
                return

            segment_start: int = offset
            segment_end: int | None = None
            segment_size: int = 0

            try:
                if current_response is None:
                    headers: dict[str, str] = dict(request_headers)

                    if offset:
                        headers["Range"] = f"bytes={offset}-"

                    current_response = get(
                        download_url,
                        stream=True,
                        allow_redirects=True,
                        headers=headers,
                        timeout=(30, 60),
                    )

                    if offset:
                        status: int = current_response.status_code

                        if status in {408, 429} or status >= 500:
                            raise RequestException(f"Remote server returned HTTP {status} while resuming the download")

                        if status == 416:
                            unsatisfied: str = current_response.headers.get("Content-Range", "")
                            match = fullmatch(r"bytes\s+\*/(\d+)", unsatisfied.strip(), flags=2)

                            if match is not None and offset >= int(match.group(1)):
                                total_size = int(match.group(1))
                                current_response.close()
                                current_response = None
                                return

                            raise DownloadResumeNotSupportedError(
                                f"Remote server rejected the resume request at byte {offset} (HTTP 416)"
                            )

                        if status == 200:
                            raise DownloadResumeNotSupportedError(
                                "The remote server interrupted the download and ignored the HTTP Range request. "
                                "It must support byte-range requests to resume this partial download safely."
                            )

                        if status != 206:
                            raise DownloadResumeNotSupportedError(
                                f"The remote server could not resume the download (HTTP {status})"
                            )

                        content_range = _content_range(current_response)

                        if content_range is None or content_range[0] != offset:
                            raise DownloadResumeNotSupportedError(
                                "The remote server returned an invalid Content-Range for the resume request"
                            )

                        segment_start, segment_end, remote_total = content_range

                        if remote_total is not None:
                            if total_size > 0 and total_size != remote_total:
                                raise DownloadResumeNotSupportedError(
                                    "The remote file size changed while the download was being resumed"
                                )

                            total_size = remote_total

                    else:
                        if current_response.status_code in {408, 429} or current_response.status_code >= 500:
                            raise RequestException(
                                f"Remote server returned HTTP {current_response.status_code} while downloading"
                            )

                        if not current_response.ok:
                            raise OSError(
                                f"Remote server returned HTTP {current_response.status_code} "
                                f"{current_response.reason or 'Request rejected'}"
                            )

                elif current_response.status_code == 206:
                    content_range = _content_range(current_response)

                    if content_range is not None:
                        segment_start, segment_end, remote_total = content_range

                        if segment_start != offset:
                            raise DownloadResumeNotSupportedError(
                                "The remote server returned a byte range that does not match the downloaded file"
                            )

                        if remote_total is not None:
                            total_size = remote_total

                try:
                    segment_size = max(0, int(current_response.headers.get("Content-Length", "0")))
                except (TypeError, ValueError):
                    segment_size = 0

                if segment_end is not None:
                    range_size: int = segment_end - segment_start + 1

                    if segment_size > 0 and segment_size != range_size:
                        raise IncompleteDownloadResponseError(
                            "Remote Content-Length did not match the requested byte range"
                        )

                    segment_size = range_size

                bytes_received: int = 0
                write_mode: str = "ab" if offset else "wb"

                with output.open(write_mode, buffering=0) as destination:
                    for chunk in current_response.iter_content(chunk_size=1024 * 1024):
                        if chunk:
                            destination.write(chunk)
                            bytes_received += len(chunk)

                current_response.close()
                current_response = None

                new_offset: int = output.stat().st_size if output.exists() else 0

                if segment_size > 0 and bytes_received < segment_size:
                    raise IncompleteDownloadResponseError(
                        f"Remote response ended after {bytes_received} of {segment_size} expected bytes"
                    )

                if total_size > 0 and new_offset < total_size:
                    # A server may intentionally return a bounded 206 range. A fully
                    # received segment is valid progress, so request the next byte range
                    # immediately instead of counting it as a failed attempt.
                    if segment_end is not None and bytes_received == segment_size and new_offset == segment_end + 1:
                        retry_count = 0
                        continue

                    raise IncompleteDownloadResponseError(
                        f"Remote response ended at byte {new_offset} of {total_size}"
                    )

                return

            except (RequestException, IncompleteDownloadResponseError) as error:
                if current_response is not None:
                    current_response.close()
                    current_response = None

                retry_count += 1

                if retry_count > MAX_STREAM_RETRIES:
                    current_size: int = output.stat().st_size if output.exists() else 0
                    raise RuntimeError(
                        f"Remote download failed after {MAX_STREAM_RETRIES} resume attempts at byte {current_size}. "
                        f"Last error: {error}"
                    ) from error

                # Use a short capped delay. Repeated mid-stream connection cuts should
                # recover quickly rather than accumulating long exponential backoffs.
                thread_sleep(min(STREAM_RETRY_MAX_DELAY, 0.5 * retry_count))

    finally:
        if current_response is not None:
            current_response.close()


def update_progress_name(file: File, name: str, progress_state: ProcessedDownloadProgress) -> None:
    """Keep the database file and all download progress stages consistently named."""

    if not name:
        return

    file.name = name
    progress_state.video.name = name
    progress_state.audio.name = name
    progress_state.merge.name = name
    progress_state.current.name = name


def get_download_name(data: Mapping[str, object]) -> str | None:
    """Derive a stable output filename from yt-dlp's hook data."""

    info: JsonObject = data.get("info_dict") or {}
    raw_filename: str = str(data.get("tmpfilename") or data.get("filename") or "")

    if not raw_filename:
        return None

    filename: str = Path(raw_filename).name

    if filename.endswith(".part"):
        filename = filename[:-len(".part")]

    temp_path: Path = Path(filename)
    extension: str = temp_path.suffix
    title: str | None = info.get("title")
    vcodec: str | None = info.get("vcodec")
    acodec: str | None = info.get("acodec")
    separate_stream: bool = (vcodec not in (None, "none") and acodec == "none") or (acodec not in (None, "none") and vcodec == "none")

    if separate_stream:
        extension = ".mkv"

    if title:
        return f"{title}{extension}" if extension else title

    stem: str = temp_path.stem
    format_id: str = str(info.get("format_id") or "")

    if format_id:
        for marker in (f".f{format_id}", f".{format_id}"):
            if stem.endswith(marker):
                stem = stem[:-len(marker)]
                break

    else:
        possible_id: list[str] = stem.rsplit(".f", 1)

        if len(possible_id) == 2 and possible_id[1].isdigit():
            stem = possible_id[0]

    return f"{stem}{extension}" if extension else stem


def youtube_progress_hook(data: Mapping[str, object], *, file: File, progress_state: ProcessedDownloadProgress) -> None:
    """Update video/audio progress from yt-dlp's download hook."""

    info: JsonObject = data.get("info_dict") or {}
    resolved_name: str | None = get_download_name(data)

    if resolved_name is not None and resolved_name != file.name:
        update_progress_name(file, cast("str", resolved_name), progress_state)

    filename: str = str(data.get("filename") or "")

    if filename.endswith((".vtt", ".srt", ".ass", ".ttml", ".srv1", ".srv2", ".srv3")):
        return

    vcodec: str | None = info.get("vcodec")
    acodec: str | None = info.get("acodec")

    if vcodec not in (None, "none") and acodec == "none":
        progress_state.current = progress_state.video
        progress_state.video.message = "Downloading Video"

    elif acodec not in (None, "none") and vcodec == "none":
        progress_state.current = progress_state.audio
        progress_state.audio.message = "Downloading Audio"

    progress: Progress = progress_state.current
    phase_name = "video" if progress is progress_state.video else "audio"
    rate_tracker = progress_state.rate_trackers.setdefault(phase_name, TransferRateTracker())

    if data.get("status") == "downloading":
        progress.total = max(0, int(data.get("total_bytes") or data.get("total_bytes_estimate") or 0))
        progress.transfer = max(0, int(data.get("downloaded_bytes", 0) or 0))
        progress.download_total = progress.total
        progress.download_transfer = progress.transfer
        progress.download_active = True
        progress.download_speed, _ = rate_tracker.sample(
            progress.download_transfer,
            0,
            active=True,
            now=monotonic(),
        )
        remaining = max(0, progress.download_total - progress.download_transfer)
        progress.download_eta = (
            remaining / progress.download_speed
            if remaining > 0 and progress.download_speed > 0
            else None
        )

    elif data.get("status") == "finished":
        finished_bytes = max(
            progress.transfer,
            int(data.get("downloaded_bytes", 0) or 0),
        )
        if finished_bytes > 0:
            progress.total = finished_bytes
        progress.transfer = progress.total
        progress.download_total = progress.total
        progress.download_transfer = progress.total
        progress.download_active = False
        rate_tracker.sample(progress.download_transfer, progress.download_total, active=False, now=monotonic())
        progress.download_speed = 0.0
        progress.download_eta = None


def youtube_postprocessor_hook(data: Mapping[str, object], *, progress_state: ProcessedDownloadProgress) -> None:
    """Update progress while yt-dlp merges audio and video streams."""

    if data.get("status") == "started":
        progress_state.current = progress_state.merge
        progress_state.merge.message = "Merging Audio and Video"

    elif data.get("status") == "finished":
        progress_state.merge.transfer = progress_state.merge.total


def _download_and_mux_android_youtube_streams(
        link: str,
        temp_dir: Path,
        options: JsonObject,
        file: File,
        progress_state: ProcessedDownloadProgress,
) -> None:
    """Download separate AVC/AAC streams and mux them with Android's native media APIs."""

    pair_options: JsonObject = dict(options)
    pair_options.update({
        # A comma selects two independent downloads. Unlike '+', it does not
        # ask yt-dlp to invoke FFmpeg's merger.
        "format": (
            "bestvideo[ext=mp4][vcodec^=avc1],"
            "bestaudio[ext=m4a][acodec^=mp4a]"
        ),
        "outtmpl": str(temp_dir / "%(title)s.%(format_id)s.%(ext)s"),
        "fixup": "never",
    })

    try:
        with YoutubeDL(pair_options) as ydl:
            ydl.download([link])
    except DownloadError as error:
        if "requested format is not available" in str(error).lower():
            raise RuntimeError(
                "This YouTube video does not expose separate AVC/MP4 video and "
                "AAC/M4A audio streams which Android can combine. Try another "
                "video or import this source using the desktop version."
            ) from error
        raise

    downloaded_files: list[Path] = [
        path for path in temp_dir.iterdir()
        if path.is_file() and not path.name.endswith((".part", ".ytdl"))
    ]
    video_files: list[Path] = [
        path for path in downloaded_files if path.suffix.lower() == ".mp4"
    ]
    audio_files: list[Path] = [
        path for path in downloaded_files if path.suffix.lower() == ".m4a"
    ]

    if len(video_files) != 1 or len(audio_files) != 1:
        raise RuntimeError(
            "Android downloaded the separate YouTube streams, but could not "
            "identify exactly one AVC video file and one AAC audio file."
        )

    video_path: Path = video_files[0]
    audio_path: Path = audio_files[0]
    output_name: str = safe_filename(Path(file.name).stem or "youtube-video")
    output_path: Path = temp_dir / f"{output_name}.mp4"
    merge_size: int = video_path.stat().st_size + audio_path.stat().st_size

    progress_state.current = progress_state.merge
    progress_state.merge.message = "Merging Audio and Video"
    progress_state.merge.total = merge_size
    progress_state.merge.transfer = 0
    progress_state.merge.download_active = False
    progress_state.merge.download_speed = 0.0
    progress_state.merge.download_eta = None

    try:
        # Chaquopy exposes the Android class through java.jclass. The Kotlin
        # helper copies encoded samples with MediaExtractor/MediaMuxer: no
        # FFmpeg binary, codec re-encoding, or extra pip dependency is needed.
        from java import jclass

        native_muxer = jclass("com.storelimitless.mobile.YouTubeMediaMuxer")
        native_muxer.muxAvcAac(
            str(video_path),
            str(audio_path),
            str(output_path),
        )
    except Exception as error:
        raise RuntimeError(
            "Android could not combine the separate YouTube AVC/AAC streams: "
            f"{error}"
        ) from error

    if not output_path.is_file() or output_path.stat().st_size <= 0:
        raise RuntimeError("Android YouTube merging completed without producing a valid MP4 file.")

    video_path.unlink(missing_ok=True)
    audio_path.unlink(missing_ok=True)
    progress_state.merge.transfer = progress_state.merge.total


def download_youtube_file(link: str, temp_dir: Path, ffmpeg_path: Path | None, file: File, progress_state: ProcessedDownloadProgress) -> None:
    """Run yt-dlp synchronously; the caller runs this helper in a worker thread.

    Desktop uses separate video/audio streams and FFmpeg. Android first prefers a
    progressive single-file format, then natively muxes separate AVC/AAC streams.
    """

    options: JsonObject = {
        "quiet": True,
        "no_warnings": True,
        "noprogress": True,
        "noplaylist": True,
        "outtmpl": str(temp_dir / "%(title)s.%(ext)s"),
        "socket_timeout": 60,
        "retries": 10,
        "progress_hooks": [partial(youtube_progress_hook, file=file, progress_state=progress_state)],
    }

    if ffmpeg_path is None:
        # Prefer a progressive MP4 (AVC + AAC), then any other single-file
        # audio/video format. Only if none exists do we download an AVC/AAC pair
        # and pass it to Android's native MediaExtractor/MediaMuxer implementation.
        options.update({
            "format": (
                "best[ext=mp4][vcodec^=avc1][acodec^=mp4a]/"
                "best[ext=mp4][vcodec!=none][acodec!=none]/"
                "best[vcodec!=none][acodec!=none]"
            ),
            "fixup": "never",
        })
    else:
        options.update({
            "format": "bestvideo[vcodec^=avc1]+bestaudio[acodec^=mp4a]/best",
            "merge_output_format": "mkv",
            "ffmpeg_location": str(ffmpeg_path.parent),
            "postprocessor_hooks": [
                partial(youtube_postprocessor_hook, progress_state=progress_state)
            ],
        })

    with YoutubeDL(options) as ydl:
        try:
            ydl.download([link])
        except DownloadError as error:
            if ffmpeg_path is None and "requested format is not available" in str(error).lower():
                _download_and_mux_android_youtube_streams(
                    link,
                    temp_dir,
                    options,
                    file,
                    progress_state,
                )
                return
            raise


def safe_torrent_component(component: str) -> str:
    """Convert an untrusted torrent path component into a portable name."""

    cleaned: str = "".join(
        "_" if character in '<>:"|?*\\/' or ord(character) < 32 else character
        for character in str(component)
    ).strip().rstrip(" .")

    if cleaned in {"", ".", ".."}:
        raise ValueError(f"Torrent contains an invalid path component: {component!r}")

    return cleaned


def torrent_relative_parts(raw_path: str) -> tuple[str, ...]:
    """Validate a torrent-relative path before using it on disk or in the virtual tree."""

    path: PurePosixPath = PurePosixPath(raw_path)
    parts: tuple[str, ...] = tuple(part for part in path.parts if part not in {"", "."})

    if path.is_absolute() or not parts or any(part == ".." or "\\" in part or "\x00" in part for part in parts):
        raise ValueError(f"Torrent contains an unsafe file path: {raw_path!r}")

    return parts


def raise_torrent_error(status: object) -> None:
    """Raise only for a non-zero libtorrent error code.

    Some libtorrent bindings expose ``errc`` as an error_code object whose
    truthiness does not reliably indicate failure. In particular, a successful
    code can stringify to ``Success`` while still evaluating as truthy.
    """

    error_code: object | None = getattr(status, "errc", None)

    if error_code is None:
        return

    code_value: object | None = getattr(error_code, "value", None)

    if callable(code_value):
        try:
            code_value = code_value()

        except Exception:
            code_value = None

    if code_value is not None:
        try:
            if int(code_value) == 0:
                return

        except (TypeError, ValueError):
            pass

    try:
        detail: str = str(error_code.message()).strip()

    except Exception:
        detail = str(error_code).strip()

    if not detail or detail.casefold() == "success":
        return

    raise OSError(f"Torrent engine error: {detail}")


async def wait_for_torrent_metadata(handle: TorrentHandle, progress: Progress, fallback_name: str) -> AsyncGenerator[Progress]:
    """Wait for magnet metadata and report peer discovery while waiting."""

    while True:
        status: object = handle.status()
        raise_torrent_error(status)

        if bool(getattr(status, "has_metadata", False)):
            return

        peers: int = int(getattr(status, "num_peers", 0) or 0)
        progress.name = str(getattr(status, "name", "") or fallback_name)
        progress.message = "Searching for peers" if peers == 0 else "Downloading torrent metadata"
        progress.transfer = 0
        progress.total = 0
        yield progress
        await sleep(0.5)


async def wait_for_torrent_download(
        handle: TorrentHandle,
        progress: Progress,
        torrent_name: str,
        expected_total: int,
        processed_download: dict[str, bool],
        torrent_files: TorrentFileStorage | None = None,
        selected_indices: set[int] | None = None,
) -> AsyncGenerator[Progress]:
    """Report torrent download stages until libtorrent confirms completion."""

    while True:
        status: object = handle.status()
        raise_torrent_error(status)

        if not bool(getattr(status, "has_metadata", False)):
            progress.message = "Downloading torrent metadata"
            progress.transfer = 0
            progress.total = expected_total

        else:
            current_total: int = int(getattr(status, "total_wanted", 0) or expected_total)
            current_done: int = int(getattr(status, "total_wanted_done", 0) or 0)
            progress.total = current_total
            progress.transfer = min(current_done, current_total) if current_total else 0
            progress.name = str(getattr(status, "name", "") or torrent_name)

            if torrent_files is not None:
                try:
                    file_progress: list[int] = [int(value) for value in handle.file_progress()]
                    padding_check: Callable[[int], bool] | None = cast("Callable[[int], bool] | None", getattr(torrent_files, "pad_file_at", None))
                    item_progress: list[JsonObject] = []

                    for file_index in range(int(torrent_files.num_files())):
                        if (
                                (selected_indices is not None and file_index not in selected_indices) or
                                callable(padding_check) and padding_check(file_index)
                        ):
                            continue

                        raw_path: str = str(torrent_files.file_path(file_index))
                        path_parts: tuple[str, ...] = torrent_relative_parts(raw_path)
                        display_path: str = "/".join(path_parts[1:] if len(path_parts) > 1 else path_parts)
                        file_size: int = int(torrent_files.file_size(file_index))
                        downloaded: int = min(file_size, max(0, file_progress[file_index])) if file_index < len(file_progress) else 0
                        item_progress.append({
                            "file_index": file_index,
                            "name": display_path or Path(raw_path).name,
                            "transfer": downloaded,
                            "total": file_size,
                            "status": "downloaded" if file_size == 0 or downloaded >= file_size else "downloading" if downloaded else "queued",
                        })

                    progress.torrent_items = item_progress

                except (AttributeError, RuntimeError, TypeError, ValueError, IndexError):
                    pass

            peers: int = int(getattr(status, "num_peers", 0) or 0)
            seeds: int = int(getattr(status, "num_seeds", 0) or 0)
            is_seeding: bool = bool(getattr(status, "is_seeding", False))
            is_finished: bool = bool(getattr(status, "is_finished", False))

            if is_seeding or is_finished:
                processed_download["value"] = True
                progress.transfer = progress.total
                progress.message = (
                    "Torrent seeding state reached; stopping peers and preparing upload"
                    if is_seeding else "Torrent download complete; preparing upload"
                )
                yield progress
                return

            if peers == 0:
                progress.message = "Searching for peers"

            else:
                progress.message = f"Downloading from peers ({peers} connected, {seeds} seeds)"

        yield progress
        await sleep(0.5)


async def ensure_torrent_directory(username: str, base_directory: Directory, relative_directory_parts: tuple[str, ...]) -> Directory:
    """Create or restore each missing directory beneath the selected destination."""

    current: Directory = base_directory

    for component in relative_directory_parts:
        next_path: Path = current.path / safe_torrent_component(component)
        child: Directory | None = await Directory.get(username, path=next_path)

        if child is None:
            child = await Directory.get(username, path=next_path, trash=True)

            if child is not None:
                await child.restore()

            else:
                child = Directory(path=next_path, username=username)
                await child.save()

        current = cast("Directory", child)

    return current


async def preview_torrent_files(link: str, timeout_seconds: int = 120) -> JsonObject:
    """Read magnet metadata without downloading the torrent payload."""
    if libtorrent is None:
        raise RuntimeError("Torrent preview is unavailable in this Android build; use a server with the torrent engine enabled.")

    session: TorrentSession | None = None
    handle: TorrentHandle | None = None
    preview_dir: Path = TRANSFER_PATH / "torrent-preview" / uuid4().hex
    preview_dir.mkdir(parents=True, exist_ok=True)
    deadline: float = monotonic() + timeout_seconds

    try:
        session = cast("TorrentSession", create_torrent_session(libtorrent, metadata_only=True))
        handle = session.add_torrent({"url": link, "save_path": str(preview_dir)})

        while True:
            status: object = handle.status()
            raise_torrent_error(status)

            if bool(getattr(status, "has_metadata", False)):
                info: TorrentInfo = handle.torrent_file()
                handle.prioritize_files([0] * int(info.files().num_files()))
                break

            if monotonic() >= deadline:
                raise TimeoutError("Timed out while retrieving torrent metadata")

            await sleep(0.5)

        info: TorrentInfo = handle.torrent_file()
        torrent_files: TorrentFileStorage = info.files()
        torrent_name: str = safe_torrent_component(str(info.name()))
        padding_check: Callable[[int], bool] | None = cast("Callable[[int], bool] | None", getattr(torrent_files, "pad_file_at", None))
        entries: list[JsonObject] = []

        for index in range(int(torrent_files.num_files())):
            if callable(padding_check) and padding_check(index):
                continue

            raw_path = str(torrent_files.file_path(index))
            parts = torrent_relative_parts(raw_path)
            entries.append({"index": index, "path": "/".join(parts), "size": int(torrent_files.file_size(index))})

        return {"name": torrent_name, "files": entries}

    finally:
        if session is not None and handle is not None:
            try:
                handle.pause()
                session.remove_torrent(handle)

            except Exception:
                pass

        rmtree(preview_dir, ignore_errors=True)


def get_downloadable_torrent_files(
        torrent_files: TorrentFileStorage,
        temp_dir: Path,
        torrent_name_raw: str,
        torrent_name: str,
        selected_indices: set[int] | None = None,
) -> list[tuple[int, Path, tuple[str, ...]]]:
    """Resolve completed non-padding torrent files, preserving their source indexes and directory layout."""

    root_on_disk: Path = temp_dir / torrent_name_raw
    has_torrent_root_folder: bool = root_on_disk.is_dir()
    download_root: Path = temp_dir.resolve()
    downloadable_files: list[tuple[int, Path, tuple[str, ...]]] = []
    file_count: int = int(torrent_files.num_files())
    padding_check: Callable[[int], bool] | None = cast("Callable[[int], bool] | None", getattr(torrent_files, "pad_file_at", None))

    for index in range(file_count):
        if (selected_indices is not None and index not in selected_indices) or callable(padding_check) and padding_check(index):
            continue

        parts: tuple[str, ...] = torrent_relative_parts(str(torrent_files.file_path(index)))
        direct_path: Path = temp_dir.joinpath(*parts)
        nested_path: Path = root_on_disk.joinpath(*parts) if parts[0] != torrent_name_raw else direct_path
        local_path: Path | None = None
        local_path_includes_root: bool = False

        for candidate in (direct_path, nested_path):
            try:
                resolved_candidate: Path = candidate.resolve()

                if not resolved_candidate.is_relative_to(download_root):
                    raise ValueError(f"Torrent path escapes its download directory: {candidate}")

            except (OSError, RuntimeError) as error:
                raise ValueError(f"Invalid torrent output path: {candidate}") from error

            if candidate.is_file() and not candidate.is_symlink():
                local_path = candidate
                local_path_includes_root = parts[0] == torrent_name_raw
                break

        if local_path is None:
            raise FileNotFoundError(f"Torrent download is missing expected file: {str(PurePosixPath(*parts))}")

        if has_torrent_root_folder:
            inner_parts: tuple[str, ...] = parts[1:] if local_path_includes_root and parts[0] == torrent_name_raw else parts

            if not inner_parts:
                inner_parts = (local_path.name,)

            target_parts: tuple[str, ...] = (torrent_name, *(safe_torrent_component(part) for part in inner_parts),)

        else:
            target_parts = tuple(safe_torrent_component(part) for part in parts)

        downloadable_files.append((index, local_path, target_parts))

    return downloadable_files


async def download_torrent_to_disk(
        link: str,
        temp_dir: Path,
        progress: Progress,
        fallback_name: str,
        result: JsonObject,
        selected_indices: set[int] | None = None,
) -> AsyncGenerator[Progress]:
    """Download a complete torrent and return its metadata through ``result``."""

    try:
        import libtorrent

    except ImportError as error:
        raise RuntimeError("Torrent downloads require the optional 'python-libtorrent' dependency") from error

    torrent_session: TorrentSession | None = None
    handle: TorrentHandle | None = None
    processed_download: bool = False

    try:
        torrent_session = cast("TorrentSession", create_torrent_session(libtorrent))
        handle = torrent_session.add_torrent({"url": link, "save_path": str(temp_dir)})

        async for progress_value in wait_for_torrent_metadata(handle, progress, fallback_name):
            yield progress_value

        torrent_info: TorrentInfo = handle.torrent_file()
        torrent_files: TorrentFileStorage = torrent_info.files()
        torrent_name_raw: str = str(torrent_info.name())
        torrent_name_parts: tuple[str, ...] = torrent_relative_parts(torrent_name_raw)

        if len(torrent_name_parts) != 1:
            raise ValueError("Torrent root name must be a single safe path component")

        torrent_name_raw = torrent_name_parts[0]
        torrent_name: str = safe_torrent_component(torrent_name_raw)
        file_count: int = int(torrent_files.num_files())
        expected_total: int = 0
        padding_check: Callable[[int], bool] | None = cast("Callable[[int], bool] | None", getattr(torrent_files, "pad_file_at", None))
        if selected_indices is not None:
            if not selected_indices or any(index < 0 or index >= file_count for index in selected_indices):
                raise ValueError("Torrent file selection is empty or contains invalid file indexes")

            priorities = [4 if index in selected_indices else 0 for index in range(file_count)]
            handle.prioritize_files(priorities)

        for index in range(file_count):
            if (selected_indices is not None and index not in selected_indices) or callable(padding_check) and padding_check(index):
                continue

            expected_total += int(torrent_files.file_size(index))

        progress.name = torrent_name
        progress.total = expected_total
        progress.transfer = 0
        progress.message = "Torrent metadata received; waiting for peers"
        yield progress
        processed_state: dict[str, bool] = {"value": processed_download}

        async for progress_value in wait_for_torrent_download(
                handle, progress, torrent_name, expected_total, processed_state, torrent_files, selected_indices
        ):
            yield progress_value

        processed_download = processed_state["value"]

        if not processed_download:
            raise RuntimeError("Torrent did not reach a completed download state")

        result["torrent_files"] = torrent_files
        result["torrent_name_raw"] = torrent_name_raw
        result["torrent_name"] = torrent_name
        result["expected_total"] = expected_total
        progress.message = "Torrent download complete; preparing upload"
        yield progress

    finally:
        if torrent_session is not None and handle is not None:
            try:
                try:
                    handle.pause()

                finally:
                    torrent_session.remove_torrent(handle)

            except Exception:
                pass


def is_google_drive_folder_url(link: str) -> bool:
    """Return whether a URL identifies a Google Drive folder rather than a single file."""

    parsed = urlparse(str(link or "").strip())
    return (
        parsed.scheme.lower() in {"http", "https"}
        and (parsed.hostname or "").lower().removeprefix("www.") == "drive.google.com"
        and re.search(r"/drive/folders/[-\w]+(?:/view)?/?$", parsed.path or "") is not None
    )


def _public_google_drive_folder_title(link: str) -> str:
    """Resolve a public folder title when its public listing contains no files."""

    parsed = urlparse(link)
    folder_match = re.search(r"/drive/folders/([-\w]+)", parsed.path or "")
    if folder_match is None:
        raise ValueError("Could not determine the Google Drive folder ID from the URL")
    folder_id = folder_match.group(1)
    response: Response = get(
        f"https://drive.google.com/embeddedfolderview?id={folder_id}",
        headers={"User-Agent": "Mozilla/5.0"},
        timeout=(15, 30),
    )

    try:
        response.raise_for_status()
        title_match = fullmatch(r"(?is).*?<title[^>]*>(.*?)</title>.*", response.text)
        if title_match is None:
            raise OSError("Google Drive did not return a folder title for this public link")
        title = unescape(re.sub(r"<[^>]+>", "", title_match.group(1))).strip()
        title = re.sub(r"\s+-\s+Google Drive$", "", title, flags=re.IGNORECASE).strip()
        if not title:
            raise OSError("Google Drive returned an empty folder name")
        return title
    finally:
        response.close()


def _download_google_drive_entry(
        file_id: str,
        output_path: Path,
        item: JsonObject,
) -> Path:
    """Download one public Google Drive file using gdown into a unique staging path."""

    parameters = inspect.signature(gdown.download).parameters
    output: str = str(output_path) if output_path.suffix else f"{output_path.parent}{os.sep}"

    kwargs: JsonObject = {
        "id": file_id,
        "output": output,
        "quiet": True,
        # The job only accepts public links; do not silently use an unrelated server login.
        "use_cookies": False,
    }
    if "resume" in parameters:
        kwargs["resume"] = True

    if "progress" in parameters:
        def report_download(downloaded: int, total: int | None) -> None:
            item["download_transfer"] = max(0, int(downloaded or 0))
            if total is not None:
                item["download_total"] = max(0, int(total))
                item["total"] = max(int(item.get("total") or 0), int(total))
                item["size"] = max(int(item.get("size") or 0), int(total))
            item["message"] = "Downloading file"

        kwargs["progress"] = report_download

    result = gdown.download(**kwargs)
    if not result:
        raise OSError("Google Drive did not produce a downloadable file")

    actual_path = Path(result) if isinstance(result, (str, os.PathLike)) else output_path
    if not actual_path.is_file():
        if output_path.is_file():
            actual_path = output_path
        else:
            raise OSError("Google Drive download ended without producing a complete file")

    actual_size = actual_path.stat().st_size
    expected_size = max(0, int(item.get("download_total") or 0))
    if expected_size > 0 and actual_size != expected_size:
        raise OSError(f"Google Drive download was incomplete ({actual_size} of {expected_size} bytes)")

    item["download_transfer"] = actual_size
    item["download_total"] = actual_size
    item["total"] = actual_size
    item["size"] = actual_size
    return actual_path


async def download_google_drive_folder(file: File, link: str) -> AsyncGenerator[Progress]:
    """Run a sliding window of shared-concurrency download/upload pipelines for a public Drive folder."""

    from core.transfer import file_upload

    storage = Discord

    base_directory: Directory | None = await Directory.get(file.username, did=file.directory_id)
    if base_directory is None or base_directory.id is None:
        raise ValueError("The destination directory no longer exists")

    temp_dir: Path = (TRANSFER_PATH / file.username / "google-drive-folder" / uuid4().hex).resolve()
    temp_dir.mkdir(parents=True, exist_ok=True)
    progress = Progress(file.name or "Google Drive folder", "Discovering folder contents", 0)
    progress.ingestion_type = "google_drive_folder"
    progress.download_active = True
    items: list[JsonObject] = []
    tickets: dict[int, IngestionUploadTicket] = {}
    download_queue: Queue[tuple[int, str, tuple[str, ...], Directory, JsonObject] | None] = Queue()
    download_workers: list[Task[None]] = []
    root_name = ""

    def refresh_snapshot(message: str | None = None) -> None:
        """Update backend-visible job and per-file progress from worker snapshots."""

        sample_at = monotonic()
        total_bytes = sum(max(0, int(item.get("total") or item.get("size") or 0)) for item in items)
        download_bytes = 0
        upload_bytes = 0
        known_download_total = 0
        known_upload_total = total_bytes

        for item in items:
            size = max(0, int(item.get("total") or item.get("size") or 0))
            status = str(item.get("status") or "queued")

            # gdown versions without a progress callback still write to a staging
            # file before atomically publishing the finished destination. Observe
            # those staged bytes so progress stays backend-driven on every version.
            if status == "downloading":
                staging_value = str(item.get("_staging_dir") or "")
                if staging_value:
                    staging_path = Path(staging_value)
                    try:
                        staged_bytes = sum(
                            candidate.stat().st_size
                            for candidate in staging_path.rglob("*")
                            if candidate.is_file()
                        )
                    except OSError:
                        staged_bytes = 0
                    item["download_transfer"] = max(
                        int(item.get("download_transfer") or 0),
                        staged_bytes,
                    )

            downloaded = max(0, int(item.get("download_transfer") or 0))
            uploaded = max(0, int(item.get("upload_transfer") or 0))
            if status in {"waiting_upload", "uploading", "completed"}:
                downloaded = max(downloaded, size)
            if status == "completed":
                uploaded = size
            item["download_transfer"] = downloaded
            item["upload_transfer"] = uploaded

            for phase, counter, phase_total in (
                ("download", downloaded, max(0, int(item.get("download_total") or 0))),
                ("upload", uploaded, max(0, int(item.get("upload_total") or 0))),
            ):
                previous_at = float(item.get(f"_{phase}_sample_at") or sample_at)
                elapsed = max(0.0, sample_at - previous_at)
                previous_bytes = max(0, int(item.get(f"_{phase}_sample_bytes") or 0))
                previous_speed = max(0.0, float(item.get(f"{phase}_speed") or 0))
                last_moved_at = float(item.get(f"_{phase}_last_moved_at") or sample_at)
                sample_at_next = previous_at
                sample_bytes_next = previous_bytes

                if counter < previous_bytes:
                    speed = 0.0
                    last_moved_at = sample_at
                    sample_at_next = sample_at
                    sample_bytes_next = counter
                elif counter > previous_bytes:
                    if sample_at - last_moved_at >= 3:
                        speed = 0.0
                        last_moved_at = sample_at
                        sample_at_next = sample_at
                        sample_bytes_next = counter
                    else:
                        last_moved_at = sample_at
                        if elapsed >= 0.5:
                            measured_speed = (counter - previous_bytes) / elapsed
                            speed = measured_speed if previous_speed <= 0 else previous_speed * 0.4 + measured_speed * 0.6
                            sample_at_next = sample_at
                            sample_bytes_next = counter
                        else:
                            speed = previous_speed
                else:
                    stale = sample_at - last_moved_at >= 3
                    speed = 0.0 if stale else previous_speed
                    if stale:
                        sample_at_next = sample_at
                        sample_bytes_next = counter

                phase_active = (
                    status == "downloading" if phase == "download" else status == "uploading"
                )
                if phase_total > 0 and counter >= phase_total or not phase_active:
                    speed = 0.0

                item[f"{phase}_speed"] = speed
                item[f"{phase}_eta"] = (
                    max(0.0, (phase_total - counter) / speed)
                    if phase_total > counter and speed > 0 else None
                )
                item[f"_{phase}_sample_at"] = sample_at_next
                item[f"_{phase}_sample_bytes"] = sample_bytes_next
                item[f"_{phase}_last_moved_at"] = last_moved_at

            download_bytes += min(size, downloaded) if size > 0 else downloaded
            upload_bytes += min(size, uploaded) if size > 0 else uploaded
            known_download_total += max(0, int(item.get("download_total") or 0))

        aggregate_download_speed = sum(
            max(0.0, float(item.get("download_speed") or 0))
            for item in items
        )
        aggregate_upload_speed = sum(
            max(0.0, float(item.get("upload_speed") or 0))
            for item in items
        )

        progress.name = root_name or progress.name
        progress.ingestion_type = "google_drive_folder"
        progress.download_active = any(item.get("status") == "downloading" for item in items)
        progress.download_transfer = download_bytes
        progress.download_total = known_download_total
        progress.download_speed = aggregate_download_speed
        download_remaining = max(0, known_download_total - download_bytes)
        progress.download_eta = (
            download_remaining / aggregate_download_speed
            if download_remaining > 0 and aggregate_download_speed > 0
            else None
        )
        progress.transfer = upload_bytes
        progress.total = known_upload_total
        progress.upload_speed = aggregate_upload_speed
        upload_remaining = max(0, known_upload_total - upload_bytes)
        progress.upload_eta = (
            upload_remaining / aggregate_upload_speed
            if upload_remaining > 0 and aggregate_upload_speed > 0
            else None
        )
        progress.torrent_items = [
            {key: value for key, value in item.items() if not key.startswith("_")}
            for item in items
        ]
        progress.file_counts = {
            "discovered": len(items),
            "pending": sum(item.get("status") in {"queued", "pending", "available", "waiting_slot"} for item in items),
            "waiting_slot": sum(item.get("status") == "waiting_slot" for item in items),
            "downloading": sum(item.get("status") == "downloading" for item in items),
            "downloaded": sum(item.get("status") in {"downloaded", "waiting_upload", "uploading", "completed"} for item in items),
            "waiting_upload": sum(item.get("status") == "waiting_upload" for item in items),
            "uploading": sum(item.get("status") == "uploading" for item in items),
            "completed": sum(item.get("status") == "completed" for item in items),
            "failed": sum(item.get("status") == "error" for item in items),
            "cancelled": sum(item.get("status") in {"cancelled", "skipped"} for item in items),
        }
        if message:
            progress.message = message

    async def download_worker() -> None:
        """Run each file through a complete download/upload slot, then take the next queued file."""

        while True:
            entry = await download_queue.get()
            if entry is None:
                download_queue.task_done()
                return

            index, file_id, relative_parts, target_directory, item = entry
            ticket: IngestionUploadTicket | None = None
            try:
                relative_path = "/".join((root_name, *relative_parts))
                ticket = await enqueue_ingestion_upload(relative_path, file.username)
                tickets[index] = ticket
                item["status"] = "waiting_slot"
                item["message"] = "Waiting for transfer slot"

                # Hold one shared slot for the whole file lifecycle. The worker
                # downloads, uploads, saves, releases the slot, and only then
                # takes another entry. This creates a sliding four-file window.
                async with ingestion_upload_slot(ticket):
                    staging_dir = temp_dir / "payload" / f"{index:06d}"
                    staging_dir.mkdir(parents=True, exist_ok=True)
                    proposed_path = staging_dir / relative_parts[-1]
                    item["_staging_dir"] = str(staging_dir)
                    item["status"] = "downloading"
                    item["message"] = "Downloading file"

                    actual_path = await to_thread(
                        _download_google_drive_entry,
                        file_id,
                        proposed_path,
                        item,
                    )
                    actual_size = actual_path.stat().st_size
                    actual_name = actual_path.name
                    relative_path = "/".join((root_name, *relative_parts[:-1], actual_name))
                    item.update({
                        "name": relative_path,
                        "path": relative_path,
                        "size": actual_size,
                        "total": actual_size,
                        "download_transfer": actual_size,
                        "download_total": actual_size,
                        "download_complete": True,
                        "download_speed": 0.0,
                        "download_eta": None,
                        "upload_transfer": 0,
                        "upload_total": actual_size,
                        "status": "uploading",
                        "message": "Download complete · uploading",
                    })

                    remote_file = File(
                        directory_id=cast("int", target_directory.id),
                        name=actual_name,
                        type=get_file_mime_type(actual_name),
                        size=actual_size,
                        modified_at=datetime.now(timezone.utc),
                        links=[],
                        username=file.username,
                    )
                    async with aclosing(
                        file_upload(
                            remote_file,
                            actual_path,
                            intermediate=True,
                            queue_slot_held=True,
                        )
                    ) as upload_stream:
                        async for upload_progress in upload_stream:
                            transferred = min(
                                actual_size,
                                max(0, int(upload_progress.transfer or 0)),
                            )
                            item.update({
                                "transfer": transferred,
                                "total": actual_size,
                                "size": actual_size,
                                "download_transfer": actual_size,
                                "download_total": actual_size,
                                "download_complete": True,
                                "upload_transfer": transferred,
                                "upload_total": actual_size,
                                "status": "uploading",
                                "message": (
                                    f"Uploading · {transferred * 100 / actual_size:.1f}%"
                                    if actual_size else "Uploading file"
                                ),
                            })
                            await sleep(0)

                    await remote_file.save()
                    # Match the database conflict-resolution name if a duplicate existed.
                    final_name = remote_file.name
                    if final_name != actual_name:
                        relative_path = "/".join((root_name, *relative_parts[:-1], final_name))
                        item["name"] = relative_path
                        item["path"] = relative_path

                    actual_path.unlink(missing_ok=True)
                    item.update({
                        "transfer": actual_size,
                        "total": actual_size,
                        "size": actual_size,
                        "download_transfer": actual_size,
                        "download_total": actual_size,
                        "download_complete": True,
                        "upload_transfer": actual_size,
                        "upload_total": actual_size,
                        "download_speed": 0.0,
                        "download_eta": None,
                        "upload_speed": 0.0,
                        "upload_eta": None,
                        "status": "completed",
                        "message": "Completed",
                    })
                    write_log(
                        "INFO",
                        storage,
                        "GOOGLE DRIVE",
                        file.username,
                        f"Imported folder file index={index} path={relative_path!r} size={actual_size}",
                    )
            except CancelledError:
                raise
            except Exception as error:
                item.update({
                    "status": "error",
                    "message": f"Download/upload failed: {sanitize_sensitive_urls(str(error))[:180]}",
                })
                write_log(
                    "ERROR",
                    storage,
                    "GOOGLE DRIVE",
                    file.username,
                    f"Failed to import folder entry {item.get('path')}: {sanitize_sensitive_urls(str(error))}",
                )
            finally:
                if ticket is not None:
                    try:
                        await cancel_ingestion_upload(ticket)
                    finally:
                        tickets.pop(index, None)
                download_queue.task_done()

    try:
        try:
            entries = await to_thread(
                gdown.download_folder,
                url=link,
                output=f"{temp_dir}{os.sep}",
                quiet=True,
                skip_download=True,
                use_cookies=False,
            )
        except TypeError as error:
            raise RuntimeError("Google Drive folder ingestion requires gdown>=6.0.0") from error

        if not isinstance(entries, list):
            raise OSError("Google Drive did not return a folder file listing")

        # gdown entry paths are relative to the submitted folder and generally omit
        # the root name. Resolve the root from the public folder listing instead of
        # accidentally treating the first file's parent directory as the root.
        root_name = safe_torrent_component(await to_thread(_public_google_drive_folder_title, link))
        progress.name = root_name
        progress.message = "Creating directories"
        base_directory = cast("Directory", await Directory.get(file.username, did=file.directory_id))
        await ensure_torrent_directory(file.username, base_directory, (root_name,))

        descriptors: list[tuple[object, tuple[str, ...], Directory]] = []
        for index, entry in enumerate(entries):
            file_id = str(getattr(entry, "id", "") or "")
            raw_path = str(getattr(entry, "path", "") or "")
            if not file_id:
                raise OSError("Google Drive returned a file without an ID")
            try:
                raw_parts = torrent_relative_parts(raw_path)
                # Some folder listings include the root prefix, while gdown's current
                # public API normally returns paths relative to the selected folder.
                if len(raw_parts) > 1 and raw_parts[0].casefold() == root_name.casefold():
                    raw_parts = raw_parts[1:]
                relative_parts = tuple(safe_torrent_component(part) for part in raw_parts)
                if not relative_parts:
                    raise ValueError("Google Drive returned an empty file path")
            except ValueError as error:
                raise OSError(f"Google Drive returned an unsafe path: {raw_path!r}") from error

            target_directory = await ensure_torrent_directory(
                file.username,
                base_directory,
                (root_name, *relative_parts[:-1]),
            )
            item = {
                "file_index": index,
                "name": "/".join((root_name, *relative_parts)),
                "path": "/".join((root_name, *relative_parts)),
                "size": 0,
                "total": 0,
                "transfer": 0,
                "download_transfer": 0,
                "download_total": 0,
                "download_speed": 0.0,
                "download_eta": None,
                "upload_transfer": 0,
                "upload_total": 0,
                "upload_speed": 0.0,
                "upload_eta": None,
                "download_complete": False,
                "status": "queued",
                "message": "Queued for download",
            }
            items.append(item)
            descriptors.append((entry, relative_parts, target_directory))

        progress.torrent_items = [dict(item) for item in items]
        progress.message = "Downloading files" if entries else "Google Drive folder import complete"
        if not entries:
            refresh_snapshot("Google Drive folder import complete")
            yield progress
            return

        # Use the same limit as the shared FIFO lease manager. Each worker
        # holds one lease from source download through storage save, and takes
        # the next file immediately after releasing its completed file.
        download_concurrency = min(UPLOAD_CONCURRENCY, len(descriptors))
        for index, (entry, relative_parts, target_directory) in enumerate(descriptors):
            file_id = str(getattr(entry, "id"))
            download_queue.put_nowait((index, file_id, relative_parts, target_directory, items[index]))

        for _ in range(download_concurrency):
            download_queue.put_nowait(None)

        download_workers = [
            create_task(download_worker(), name=f"gdrive-download-{i}")
            for i in range(download_concurrency)
        ]

        while any(not worker.done() for worker in download_workers):
            downloading = any(item.get("status") == "downloading" for item in items)
            uploading = any(item.get("status") == "uploading" for item in items)
            waiting = any(item.get("status") == "waiting_slot" for item in items)
            if downloading and uploading:
                stage = "Downloading and uploading files"
            elif downloading:
                stage = "Downloading files"
            elif uploading:
                stage = "Uploading files"
            elif waiting:
                stage = "Waiting for transfer slots"
            else:
                stage = "Processing folder queue"
            refresh_snapshot(stage)
            yield progress
            await sleep(0.25)

        await gather(*download_workers)
        failures = sum(item.get("status") == "error" for item in items)
        refresh_snapshot(
            f"Upload failed: {failures} of {len(items)} Google Drive folder files failed"
            if failures else "Google Drive folder import complete"
        )
        yield progress
        write_log(
            "INFO" if not failures else "WARNING",
            storage,
            "GOOGLE DRIVE",
            file.username,
            f"Folder import finished for {root_name}: {len(items) - failures} succeeded, {failures} failed",
        )
    finally:
        await gather(
            *(cancel_ingestion_upload(ticket) for ticket in tickets.values()),
            return_exceptions=True,
        )
        for task in download_workers:
            if not task.done():
                task.cancel()
        await gather(*download_workers, return_exceptions=True)
        rmtree(temp_dir, ignore_errors=True)


async def download_torrent(file: File, link: str, selected_indices: set[int] | None = None) -> AsyncGenerator[Progress]:
    """Upload each selected torrent file in the background as soon as it finishes downloading."""
    if libtorrent is None:
        raise RuntimeError("Torrent downloading is unavailable in this Android build; use a server with the torrent engine enabled.")

    from core.transfer import file_upload

    storage = Discord

    base_directory: Directory | None = await Directory.get(file.username, did=file.directory_id)

    if base_directory is None or base_directory.id is None:
        raise ValueError("The destination directory no longer exists")

    safe_link: str = sanitize_sensitive_urls(link)
    temp_dir: Path = TRANSFER_PATH / file.username / "torrent-download" / uuid4().hex
    temp_dir.mkdir(parents=True, exist_ok=True)
    progress: Progress = Progress(file.name or "Torrent", "Connecting to torrent network", 0)
    progress.ingestion_type = "torrent"
    progress.download_active = True
    torrent_session: TorrentSession | None = None
    handle: TorrentHandle | None = None
    active_uploads: dict[int, Task[File]] = {}
    pending_uploads: dict[
        int, tuple[File, Path, JsonObject, str, int, int, Task[None], IngestionUploadTicket]
    ] = {}
    stream_producers: dict[int, Task[None]] = {}
    stream_contexts: dict[int, tuple[File, Path, JsonObject, str, int, Task[None]]] = {}
    stream_safe_bytes: dict[int, int] = {}
    max_concurrent_file_uploads: int = UPLOAD_CONCURRENCY
    tray_items: list[JsonObject] = []
    first_model_claimed = False

    async def publish_torrent_file_chunks(
            index: int,
            torrent_file: File,
            local_size: int,
    ) -> None:
        """Expose only fully verified torrent pieces to the growing-file uploader."""

        if handle is None:
            raise RuntimeError("Torrent handle is no longer available")

        piece_length = int(torrent_files.piece_length())
        if piece_length <= 0:
            raise RuntimeError("Torrent returned an invalid piece length")

        file_offset = int(torrent_files.file_offset(index))
        chunk_size = max(1, int(storage.MAX_SIZE))
        available = 0
        # Advance over pieces already verified for this file. Avoid scanning the
        # same completed pieces on every 100 ms wake-up or chunk boundary.
        next_piece = file_offset // piece_length

        while available < local_size:
            next_available = min(local_size, available + chunk_size)
            first_piece = (file_offset + available) // piece_length
            last_piece = (file_offset + next_available - 1) // piece_length

            while True:
                current_handle = handle
                if current_handle is None:
                    raise RuntimeError("Torrent stopped before all file chunks were downloaded")

                next_piece = max(next_piece, first_piece)
                while next_piece <= last_piece and current_handle.have_piece(next_piece):
                    next_piece += 1
                if next_piece > last_piece:
                    break

                # The parent progress loop checks torrent errors centrally.
                # This producer only advances verified contiguous ranges.
                await sleep(0.1)

            # have_piece() is true only after the complete piece has passed its hash
            # check and has been written to disk. A contiguous prefix is therefore safe
            # for upload even though libtorrent writes the full file out of order.
            available = next_available
            torrent_file.size = available
            stream_safe_bytes[index] = available
            await sleep(0)

        torrent_file.size = local_size
        stream_safe_bytes[index] = local_size

    async def upload_completed_file(
            torrent_file: File,
            local_path: Path,
            item: JsonObject,
            relative_name: str,
            local_size: int,
            sequence: int,
            producer: Task[None],
            ticket: IngestionUploadTicket,
    ) -> File:
        """Upload verified 10 MB chunks while libtorrent continues downloading."""

        try:
            async with ingestion_upload_slot(ticket):
                item.update({
                    "transfer": 0,
                    "total": local_size,
                    "upload_transfer": 0,
                    "upload_total": local_size,
                    "status": "uploading",
                    "message": "Downloading + uploading",
                })
                async with aclosing(file_upload(
                        torrent_file,
                        local_path,
                        upload_task=producer,
                        intermediate=True,
                        track_download=True,
                        download_total=local_size,
                        queue_slot_held=True,
                        total_size=local_size,
                )) as upload_stream:
                    async for upload_progress in upload_stream:
                        transferred = min(local_size, max(0, int(upload_progress.transfer or 0)))
                        downloaded = min(
                            local_size,
                            max(
                                int(item.get("download_transfer") or 0),
                                int(upload_progress.download_transfer or 0),
                            ),
                        )
                        item.update({
                            "transfer": transferred,
                            "total": local_size,
                            "download_transfer": downloaded,
                            "download_total": local_size,
                            "upload_transfer": transferred,
                            "upload_total": local_size,
                            "status": "uploading",
                            "message": (
                                f"Downloading + uploading · {transferred * 100 / local_size:.1f}%"
                                if downloaded < local_size and local_size
                                else f"Uploading · {transferred * 100 / local_size:.1f}%"
                                if local_size else "Uploading"
                            ),
                        })
                        await sleep(0)

                await torrent_file.save()
                # Stop retaining this file only after every verified byte has been
                # uploaded and its storage references have been persisted.
                current_handle = handle
                file_priority = getattr(current_handle, "file_priority", None)
                if callable(file_priority):
                    try:
                        file_priority(int(item["file_index"]), 0)
                    except Exception:
                        pass
                local_path.unlink(missing_ok=True)

            item.update({
                "transfer": local_size,
                "total": local_size,
                "download_transfer": local_size,
                "download_total": local_size,
                "download_complete": True,
                "upload_transfer": local_size,
                "upload_total": local_size,
                "status": "completed",
                "message": "Completed",
            })
            write_log(
                "INFO",
                storage,
                "TORRENT",
                file.username,
                f"Uploaded streamed torrent file {sequence}: {relative_name}",
            )
            return torrent_file

        except Exception as error:
            current_handle = handle
            file_priority = getattr(current_handle, "file_priority", None)
            if callable(file_priority):
                try:
                    file_priority(int(item["file_index"]), 0)
                except Exception:
                    pass
            item.update({
                "status": "error",
                "message": f"Upload failed: {str(error)[:160]}",
            })
            raise
        finally:
            if not producer.done():
                producer.cancel()
            await gather(producer, return_exceptions=True)
            if not ticket.claimed:
                await cancel_ingestion_upload(ticket)

    def start_pending_uploads() -> None:
        """Start only a bounded number of upload coroutines for already-enqueued FIFO tickets."""

        while pending_uploads and len(active_uploads) < max_concurrent_file_uploads:
            index = next(iter(pending_uploads))
            (
                torrent_file,
                local_path,
                item,
                relative_name,
                local_size,
                sequence,
                producer,
                ticket,
            ) = pending_uploads.pop(index)
            active_uploads[index] = create_task(
                upload_completed_file(
                    torrent_file,
                    local_path,
                    item,
                    relative_name,
                    local_size,
                    sequence,
                    producer,
                    ticket,
                )
            )

    try:
        write_log("INFO", storage, "TORRENT", file.username, f"Starting magnet download: {safe_link}")
        torrent_session = cast("TorrentSession", create_torrent_session(libtorrent))
        handle = torrent_session.add_torrent({"url": link, "save_path": str(temp_dir)})
        monitor = TorrentPerformanceMonitor()
        settings = torrent_performance_settings()
        write_log("INFO", storage, "TORRENT", file.username,
                  f"Torrent tuning: connections={settings.get('connections_limit', 'default')}, "
                  f"request_queue={settings.get('max_out_request_queue', 'default')}, "
                  f"download_limit={settings['download_rate_limit']} (0=unlimited)")

        async for progress_value in wait_for_torrent_metadata(handle, progress, file.name or "Torrent"):
            yield progress_value

        torrent_info: TorrentInfo = handle.torrent_file()
        torrent_files: TorrentFileStorage = torrent_info.files()
        torrent_name_raw: str = str(torrent_info.name())
        torrent_name_parts: tuple[str, ...] = torrent_relative_parts(torrent_name_raw)

        if len(torrent_name_parts) != 1:
            raise ValueError("Torrent root name must be a single safe path component")

        torrent_name_raw = torrent_name_parts[0]
        torrent_name: str = safe_torrent_component(torrent_name_raw)
        file_count: int = int(torrent_files.num_files())
        padding_check: Callable[[int], bool] | None = cast("Callable[[int], bool] | None", getattr(torrent_files, "pad_file_at", None))
        selected: set[int] = set(selected_indices) if selected_indices is not None else {
            index for index in range(file_count)
            if not callable(padding_check) or not padding_check(index)
        }

        if not selected or any(index < 0 or index >= file_count for index in selected):
            raise ValueError("Torrent file selection is empty or contains invalid file indexes")

        selected_order: list[int] = sorted(
            index for index in selected
            if not (callable(padding_check) and padding_check(index))
        )
        if not selected_order:
            raise OSError("Torrent selection did not contain any uploadable files")

        # Let libtorrent download every selected file concurrently. The shared
        # ingestion queue still limits storage uploads to one whole file at a time;
        # each file's verified chunks stream to that uploader as soon as they are ready.
        handle.prioritize_files([
            4 if index in selected else 0
            for index in range(file_count)
        ])
        set_sequential_download = getattr(handle, "set_sequential_download", None)
        if callable(set_sequential_download):
            set_sequential_download(False)

        file_sizes: dict[int, int] = {index: int(torrent_files.file_size(index)) for index in selected_order}
        total_upload_bytes: int = sum(file_sizes.values())
        progress.name = torrent_name
        progress.total = total_upload_bytes
        progress.transfer = 0
        progress.message = "Torrent metadata received; downloading selected files"

        for index in selected_order:
            raw_path = str(torrent_files.file_path(index))
            parts = torrent_relative_parts(raw_path)
            display_parts = parts[1:] if len(parts) > 1 and parts[0] == torrent_name_raw else parts
            tray_items.append({
                "file_index": index,
                "name": "/".join(display_parts) or Path(raw_path).name,
                "transfer": 0,
                "total": file_sizes[index],
                "download_transfer": 0,
                "download_total": file_sizes[index],
                "download_speed": 0.0,
                "download_eta": None,
                "upload_transfer": 0,
                "upload_total": file_sizes[index],
                "upload_speed": 0.0,
                "upload_eta": None,
                "download_complete": False,
                "status": "queued",
                "message": "Waiting for download",
            })

        progress.torrent_items = [dict(item) for item in tray_items]
        yield progress

        processed_indices: set[int] = set()
        saved_count: int = 0
        scheduled_count: int = 0
        first_saved_id: int | None = None

        while len(processed_indices) < len(selected_order):
            # Collect finished uploads while libtorrent continues downloading.
            for index, task in list(active_uploads.items()):
                if not task.done():
                    continue

                del active_uploads[index]
                try:
                    saved_file: File = task.result()
                except Exception:
                    # One file's Discord upload failure must not cancel downloads/uploads for
                    # other selected torrent files. The worker already recorded its error.
                    processed_indices.add(index)
                    continue

                processed_indices.add(index)
                saved_count += 1

                if first_saved_id is None:
                    first_saved_id = saved_file.id

            start_pending_uploads()
            status: object = handle.status()
            raise_torrent_error(status)
            raw_file_progress = handle.file_progress()
            file_progress = [max(0, int(value)) for value in raw_file_progress]

            # Keep each file's raw download count current while the growing-file
            # uploader reports storage progress independently.
            for item in tray_items:
                index = int(item["file_index"])
                size = file_sizes[index]
                downloaded = min(size, file_progress[index]) if index < len(file_progress) else 0

                if index in processed_indices:
                    if item.get("status") != "error":
                        item.update({
                            "transfer": size,
                            "total": size,
                            "download_transfer": size,
                            "download_total": size,
                            "download_complete": True,
                            "upload_transfer": size,
                            "upload_total": size,
                            "status": "completed",
                            "message": "Completed",
                        })
                    continue

                item["download_transfer"] = max(
                    downloaded,
                    min(size, int(item.get("download_transfer") or 0)),
                )
                item["download_total"] = size
                item["download_complete"] = stream_safe_bytes.get(index, 0) >= size

                if index in active_uploads:
                    # Leave upload_transfer/status to the uploader task.
                    continue

                if index in pending_uploads:
                    item["status"] = (
                        "waiting_upload"
                        if bool(item.get("download_complete"))
                        else "downloading"
                    )
                    item["message"] = (
                        "Download complete · waiting for upload slot"
                        if bool(item.get("download_complete"))
                        else "Downloading · waiting for upload slot"
                    )
                    continue

                if index in stream_contexts:
                    item["status"] = "downloading"
                    item["message"] = (
                        "Downloading · first 10 MB ready"
                        if stream_safe_bytes.get(index, 0) > 0
                        else "Downloading"
                    )
                    continue

                item.update({
                    "transfer": item["download_transfer"],
                    "total": size,
                    "status": "downloading" if downloaded > 0 else "queued",
                    "message": "Downloading" if downloaded > 0 else "Waiting for download",
                })

            # Resolve each selected torrent path as soon as libtorrent creates it.
            # A separate producer then exposes only contiguous 10 MB ranges for which
            # every underlying torrent piece has passed verification.
            for index in selected_order:
                if index in processed_indices or index in stream_contexts:
                    continue

                try:
                    resolved = get_downloadable_torrent_files(
                        torrent_files,
                        temp_dir,
                        torrent_name_raw,
                        torrent_name,
                        {index},
                    )
                except FileNotFoundError:
                    continue

                if not resolved:
                    continue

                candidate_index, candidate_path, target_parts = resolved[0]
                if candidate_index != index or not candidate_path.is_file():
                    continue

                target_directory = await ensure_torrent_directory(
                    file.username, base_directory, target_parts[:-1]
                )
                target_name = target_parts[-1]
                relative_display_path = "/".join(target_parts)
                local_size = file_sizes[index]

                if not first_model_claimed:
                    torrent_file = file
                    first_model_claimed = True
                    torrent_file.directory_id = cast("int", target_directory.id)
                    torrent_file.name = target_name
                    torrent_file.type = get_file_mime_type(target_name)
                    torrent_file.size = 0
                    torrent_file.modified_at = datetime.now(timezone.utc)
                    torrent_file.links = []
                else:
                    torrent_file = File(
                        directory_id=cast("int", target_directory.id),
                        name=target_name,
                        type=get_file_mime_type(target_name),
                        size=0,
                        modified_at=datetime.now(timezone.utc),
                        links=[],
                        username=file.username,
                    )

                item = next(item for item in tray_items if int(item["file_index"]) == index)
                item.update({
                    "name": relative_display_path,
                    "path": relative_display_path,
                    "transfer": 0,
                    "total": local_size,
                    "download_transfer": min(
                        local_size,
                        file_progress[index] if index < len(file_progress) else 0,
                    ),
                    "download_total": local_size,
                    "upload_transfer": 0,
                    "upload_total": local_size,
                    "status": "downloading",
                    "message": "Downloading",
                })

                producer = create_task(
                    publish_torrent_file_chunks(index, torrent_file, local_size),
                    name=f"torrent-file-ready-{index}",
                )
                stream_producers[index] = producer
                stream_contexts[index] = (
                    torrent_file,
                    candidate_path,
                    item,
                    relative_display_path,
                    local_size,
                    producer,
                )

            # Enqueue the storage upload as soon as the first 10 MiB range
            # (or the complete smaller file) is verified and safe to read.
            for index in selected_order:
                if index in processed_indices or index in active_uploads or index in pending_uploads:
                    continue

                context = stream_contexts.get(index)
                if context is None:
                    continue

                (
                    torrent_file,
                    candidate_path,
                    item,
                    relative_display_path,
                    local_size,
                    producer,
                ) = context
                first_upload_size = min(max(1, int(storage.MAX_SIZE)), local_size)
                if stream_safe_bytes.get(index, 0) < first_upload_size:
                    continue

                scheduled_count += 1
                item.update({
                    "name": relative_display_path,
                    "path": relative_display_path,
                    "total": local_size,
                    "upload_transfer": 0,
                    "upload_total": local_size,
                    "status": "waiting_upload",
                    "message": "First 10 MB downloaded · waiting for upload slot",
                })
                write_log(
                    "INFO",
                    storage,
                    "TORRENT",
                    file.username,
                    f"Starting streamed upload {scheduled_count}/{len(selected_order)}: {relative_display_path}",
                )
                ticket = await enqueue_ingestion_upload(relative_display_path, file.username)
                pending_uploads[index] = (
                    torrent_file,
                    candidate_path,
                    item,
                    relative_display_path,
                    local_size,
                    scheduled_count,
                    producer,
                    ticket,
                )

            # A producer can fail before its first upload chunk is ready. Surface that
            # as a per-file error instead of waiting forever for a threshold that cannot arrive.
            for index, producer in list(stream_producers.items()):
                if (
                    index in processed_indices
                    or index in active_uploads
                    or index in pending_uploads
                    or not producer.done()
                ):
                    continue
                try:
                    producer.result()
                except CancelledError:
                    raise
                except Exception as error:
                    item = next(item for item in tray_items if int(item["file_index"]) == index)
                    item.update({
                        "status": "error",
                        "message": f"Download failed: {sanitize_sensitive_urls(str(error))[:160]}",
                    })
                    processed_indices.add(index)
                    write_log(
                        "ERROR",
                        storage,
                        "TORRENT",
                        file.username,
                        f"Failed to stream torrent file {item.get('name')!r}: {sanitize_sensitive_urls(str(error))}",
                    )

            start_pending_uploads()

            # Persist download and storage-upload bytes independently; item-level metrics
            # are computed by the backend and survive Redis status polling and page refreshes.
            aggregate_download: int = 0
            aggregate_upload: int = 0
            aggregate_download_speed: float = 0.0
            aggregate_upload_speed: float = 0.0
            sample_time: float = monotonic()
            for item in tray_items:
                index = int(item["file_index"])
                size = file_sizes[index]
                item_status = str(item.get("status") or "queued")

                if item_status == "completed":
                    downloaded = size
                else:
                    live_downloaded = file_progress[index] if index < len(file_progress) else 0
                    downloaded = min(
                        size,
                        max(live_downloaded, int(item.get("download_transfer") or 0)),
                    )
                if item_status == "completed":
                    uploaded = size
                elif item_status == "uploading":
                    uploaded = min(
                        size,
                        max(0, int(item.get("upload_transfer", item.get("transfer", 0) or 0))),
                    )
                else:
                    uploaded = 0
                item.update({
                    "download_transfer": downloaded,
                    "download_total": size,
                    "download_complete": stream_safe_bytes.get(index, 0) >= size,
                    "upload_transfer": uploaded,
                    "upload_total": size,
                })
                previous_download_at = float(item.get("_download_sample_at") or item.get("_sample_at") or sample_time)
                previous_upload_at = float(item.get("_upload_sample_at") or item.get("_sample_at") or sample_time)
                previous_download = max(0, int(item.get("_download_sample_bytes", item.get("_sample_download", 0)) or 0))
                previous_upload = max(0, int(item.get("_upload_sample_bytes", item.get("_sample_upload", 0)) or 0))
                download_elapsed = max(0.0, sample_time - previous_download_at)
                upload_elapsed = max(0.0, sample_time - previous_upload_at)

                # Wait for at least half a second of byte movement before updating
                # rates. This avoids deriving unstable ETAs from one 100 ms torrent
                # polling interval while preserving short enough feedback for the tray.
                minimum_sample_interval = 0.5
                stale_after_seconds = 3.0
                try:
                    previous_download_speed = float(item.get("download_speed") or 0)
                except (TypeError, ValueError):
                    previous_download_speed = 0.0
                if not math.isfinite(previous_download_speed) or previous_download_speed < 0:
                    previous_download_speed = 0.0

                try:
                    previous_upload_speed = float(item.get("upload_speed") or 0)
                except (TypeError, ValueError):
                    previous_upload_speed = 0.0
                if not math.isfinite(previous_upload_speed) or previous_upload_speed < 0:
                    previous_upload_speed = 0.0

                try:
                    previous_download_moved_at = float(
                        item.get("_download_moved_at") or previous_download_at
                    )
                except (TypeError, ValueError):
                    previous_download_moved_at = sample_time
                if not math.isfinite(previous_download_moved_at) or previous_download_moved_at > sample_time:
                    previous_download_moved_at = sample_time

                try:
                    previous_upload_moved_at = float(
                        item.get("_upload_moved_at") or previous_upload_at
                    )
                except (TypeError, ValueError):
                    previous_upload_moved_at = sample_time
                if not math.isfinite(previous_upload_moved_at) or previous_upload_moved_at > sample_time:
                    previous_upload_moved_at = sample_time

                if downloaded < previous_download:
                    download_speed = 0.0
                    download_moved_at = sample_time
                    download_sample_at = sample_time
                    download_sample_bytes = downloaded
                elif downloaded > previous_download:
                    if sample_time - previous_download_moved_at >= stale_after_seconds:
                        # Rebase after a long pause instead of averaging a new burst
                        # together with the idle time since the last sampled bytes.
                        download_speed = 0.0
                        download_moved_at = sample_time
                        download_sample_at = sample_time
                        download_sample_bytes = downloaded
                    elif download_elapsed >= minimum_sample_interval:
                        measured_speed = (downloaded - previous_download) / download_elapsed
                        download_speed = measured_speed if previous_download_speed <= 0 else previous_download_speed * 0.4 + measured_speed * 0.6
                        download_moved_at = sample_time
                        download_sample_at = sample_time
                        download_sample_bytes = downloaded
                    else:
                        download_speed = previous_download_speed
                        download_moved_at = sample_time
                        download_sample_at = previous_download_at
                        download_sample_bytes = previous_download
                else:
                    download_moved_at = previous_download_moved_at
                    stale = sample_time - download_moved_at >= stale_after_seconds
                    download_speed = 0.0 if stale else previous_download_speed
                    download_sample_at = sample_time if stale else previous_download_at
                    download_sample_bytes = downloaded if stale else previous_download

                if uploaded < previous_upload:
                    upload_speed = 0.0
                    upload_moved_at = sample_time
                    upload_sample_at = sample_time
                    upload_sample_bytes = uploaded
                elif uploaded > previous_upload:
                    if sample_time - previous_upload_moved_at >= stale_after_seconds:
                        upload_speed = 0.0
                        upload_moved_at = sample_time
                        upload_sample_at = sample_time
                        upload_sample_bytes = uploaded
                    elif upload_elapsed >= minimum_sample_interval:
                        measured_speed = (uploaded - previous_upload) / upload_elapsed
                        upload_speed = measured_speed if previous_upload_speed <= 0 else previous_upload_speed * 0.4 + measured_speed * 0.6
                        upload_moved_at = sample_time
                        upload_sample_at = sample_time
                        upload_sample_bytes = uploaded
                    else:
                        upload_speed = previous_upload_speed
                        upload_moved_at = sample_time
                        upload_sample_at = previous_upload_at
                        upload_sample_bytes = previous_upload
                else:
                    upload_moved_at = previous_upload_moved_at
                    stale = sample_time - upload_moved_at >= stale_after_seconds
                    upload_speed = 0.0 if stale else previous_upload_speed
                    upload_sample_at = sample_time if stale else previous_upload_at
                    upload_sample_bytes = uploaded if stale else previous_upload

                download_remaining = max(0, size - downloaded)
                upload_remaining = max(0, size - uploaded)
                item["download_speed"] = (
                    download_speed
                    if download_remaining > 0 and math.isfinite(download_speed) and download_speed > 0
                    else 0.0
                )
                item["upload_speed"] = (
                    upload_speed
                    if upload_remaining > 0 and math.isfinite(upload_speed) and upload_speed > 0
                    else 0.0
                )

                download_eta = download_remaining / item["download_speed"] if download_remaining and item["download_speed"] > 0 else None
                upload_eta = upload_remaining / item["upload_speed"] if upload_remaining and item["upload_speed"] > 0 else None
                aggregate_download_speed += item["download_speed"]
                aggregate_upload_speed += item["upload_speed"]
                max_eta = 365 * 24 * 60 * 60
                item["download_eta"] = download_eta if download_eta is not None and math.isfinite(download_eta) and download_eta <= max_eta else None
                item["upload_eta"] = upload_eta if upload_eta is not None and math.isfinite(upload_eta) and upload_eta <= max_eta else None

                item["_download_moved_at"] = download_moved_at
                item["_upload_moved_at"] = upload_moved_at
                item["_download_sample_at"] = download_sample_at
                item["_download_sample_bytes"] = download_sample_bytes
                item["_upload_sample_at"] = upload_sample_at
                item["_upload_sample_bytes"] = upload_sample_bytes
                aggregate_download += downloaded
                aggregate_upload += uploaded

            progress.ingestion_type = "torrent"
            progress.download_active = any(
                not bool(item.get("download_complete"))
                and item.get("status") not in {"error", "cancelled", "skipped"}
                for item in tray_items
            )
            progress.download_transfer = min(total_upload_bytes, aggregate_download)
            progress.download_total = total_upload_bytes
            progress.download_speed = aggregate_download_speed
            download_remaining = max(0, total_upload_bytes - progress.download_transfer)
            progress.download_eta = (
                download_remaining / aggregate_download_speed
                if download_remaining > 0 and aggregate_download_speed > 0
                else None
            )
            progress.name = torrent_name
            progress.transfer = min(total_upload_bytes, aggregate_upload)
            progress.total = total_upload_bytes
            progress.upload_speed = aggregate_upload_speed
            upload_remaining = max(0, total_upload_bytes - progress.transfer)
            progress.upload_eta = (
                upload_remaining / aggregate_upload_speed
                if upload_remaining > 0 and aggregate_upload_speed > 0
                else None
            )
            progress.torrent_items = [dict(item) for item in tray_items]

            diagnostic = monitor.sample(torrent_session, status, aggregate_download_speed, aggregate_upload_speed)
            if diagnostic is not None:
                write_log("INFO", storage, "TORRENT", file.username, diagnostic)

            peers = int(getattr(status, "num_peers", 0) or 0)
            seeds = int(getattr(status, "num_seeds", 0) or 0)
            uploading_any = any(item.get("status") == "uploading" for item in tray_items)
            if peers and uploading_any:
                progress.message = f"Downloading + uploading torrent files ({peers} peers, {seeds} seeds)"
            elif peers:
                progress.message = f"Downloading torrent files ({peers} peers, {seeds} seeds)"
            elif uploading_any:
                progress.message = "Uploading torrent files"
            elif any(item.get("status") == "waiting_upload" for item in tray_items):
                progress.message = "Waiting for upload slot"
            else:
                progress.message = "Searching for peers"

            yield progress

            # A libtorrent completion flag describes source downloading, not the
            # completion of this application's per-file Discord uploads. Selected
            # files can download concurrently, while their upload tickets wait in
            # the shared FIFO behind HTTP-directory or other ingestion work. Do not
            # gate this loop on a single active-file index: the loop condition above
            # deliberately waits for every selected file upload task to finish.
            # Each producer exposes only verified contiguous 10 MiB ranges, and
            # upload_growing_file waits for the next safe range before sending it.
            # Native network/disk threads continue independently; the Python
            # progress and file-discovery loop need not query them ten times/sec.
            await sleep(0.25)

        file.id = first_saved_id
        failed_count = sum(item.get("status") == "error" for item in tray_items)
        final_message = (
            f"Upload failed: {failed_count} of {len(selected_order)} torrent files failed; "
            f"{saved_count} completed"
            if failed_count else f"Upload Complete: {saved_count} torrent file(s)"
        )
        final_progress: Progress = Progress(torrent_name, final_message, total_upload_bytes)
        final_progress.transfer = sum(
            min(file_sizes[int(item["file_index"])], max(0, int(item.get("upload_transfer") or 0)))
            for item in tray_items
            if int(item["file_index"]) in file_sizes
        )
        final_progress.download_transfer = sum(
            min(
                file_sizes[int(item["file_index"])],
                max(0, int(item.get("download_transfer") or 0)),
            )
            for item in tray_items
            if int(item["file_index"]) in file_sizes
        )
        final_progress.download_total = total_upload_bytes
        final_progress.download_active = False
        final_progress.ingestion_type = "torrent"
        final_progress.torrent_items = [dict(item) for item in tray_items]
        write_log(
            "INFO" if not failed_count else "WARNING",
            storage,
            "TORRENT",
            file.username,
            f"Torrent download with concurrent chunk uploads finished: {saved_count} succeeded, {failed_count} failed, {total_upload_bytes} bytes selected",
        )
        yield final_progress

    except Exception as error:
        details: str = sanitize_sensitive_urls(f"{error}\n{format_exc()}")
        write_log("ERROR", storage, "TORRENT", file.username, f"Torrent import failed: {details}")
        raise

    finally:
        active_tasks: list[Task[File]] = list(active_uploads.values())
        producer_tasks: list[Task[None]] = list(stream_producers.values())
        for task in active_tasks:
            task.cancel()
        for task in producer_tasks:
            if not task.done():
                task.cancel()

        if active_tasks or producer_tasks:
            await gather(*active_tasks, *producer_tasks, return_exceptions=True)

        await gather(
            *(cancel_ingestion_upload(work[-1]) for work in pending_uploads.values()),
            return_exceptions=True,
        )

        if torrent_session is not None and handle is not None:
            try:
                try:
                    handle.pause()
                finally:
                    torrent_session.remove_torrent(handle)
            except Exception:
                pass

        rmtree(temp_dir, ignore_errors=True)
