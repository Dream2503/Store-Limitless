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
from urllib.parse import urlparse, parse_qs
from uuid import uuid4

import gdown
try:
    import libtorrent
except ImportError:
    # Android uses the embedded local API without the desktop Python extension.
    # Torrent routes fail explicitly until an Android-native engine is installed.
    libtorrent = None  # type: ignore[assignment]
from requests import Response
from core.ingestion.public_http import get
from requests.exceptions import RequestException
from yt_dlp import YoutubeDL
from yt_dlp.utils import DownloadError

from backend.database.models import Directory, File
from core.config import TRANSFER_PATH
from core.ingestion.youtube_auth import youtube_auth_options, YoutubeAuthenticationError, is_youtube_auth_challenge
from core.discord_storage import Discord
from core.utils import JsonObject, get_file_mime_type, sanitize_sensitive_urls, write_log
from core.transfers.progress import Progress, TransferRateTracker, chunk_payload_slot
from core.torrent.performance import create_torrent_session
from core.torrent.metadata import MetadataDiscovery
from core.ingestion.queue import (
    UPLOAD_CONCURRENCY,
    IngestionUploadTicket,
    cancel_ingestion_upload,
    enqueue_ingestion_upload,
    ingestion_upload_slot,
    staging_root, guarded_write, GuardedWriter, guard_media_progress, guard_disk_space, guard_reserved_space,
    run_staging_thread,
)


@dataclass
class ProcessedDownloadProgress:
    """Track the currently active YouTube download stage."""

    video: Progress
    audio: Progress
    merge: Progress
    current: Progress
    rate_trackers: dict[str, TransferRateTracker] = field(default_factory=dict)
    expected_streams: dict[str, int] = field(default_factory=dict)
    finished_streams: set[str] = field(default_factory=set)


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
    parsed = urlparse(link)
    file_id = parsed.path.split("/file/d/", 1)[1].split("/", 1)[0] if "/file/d/" in parsed.path else parse_qs(parsed.query).get("id", [""])[0]
    if not re.fullmatch(r"[A-Za-z0-9_-]+", file_id):
        raise ValueError("Invalid Google Drive file ID")
    try:
        with output.open("wb", buffering=0) as destination:
            downloaded = gdown.download(
                id=file_id,
                output=GuardedWriter(destination),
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
                            guarded_write(destination, chunk)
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

    guard_media_progress()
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
    # yt-dlp may expose both stream sizes on the first hook. Keep estimates
    # separate from actual received bytes, and never count merging as network I/O.
    for fmt in info.get("requested_formats") or []:
        if not isinstance(fmt, dict):
            continue
        stream = "audio" if fmt.get("vcodec") == "none" else "video"
        estimate = fmt.get("filesize") or fmt.get("filesize_approx") or 0
        if stream not in progress_state.finished_streams and estimate:
            progress_state.expected_streams.setdefault(stream, max(0, int(estimate)))
    if vcodec not in (None, "none") and acodec == "none":
        progress_state.expected_streams.setdefault("audio", 0)
    progress_state.expected_streams.setdefault(phase_name, 0)
    rate_tracker = progress_state.rate_trackers.setdefault(phase_name, TransferRateTracker())

    if data.get("status") == "downloading":
        progress.transfer = max(0, int(data.get("downloaded_bytes", 0) or 0))
        reported_total = int(data.get("total_bytes") or data.get("total_bytes_estimate") or progress_state.expected_streams.get(phase_name) or 0)
        progress.total = max(progress.transfer, reported_total) if reported_total > 0 else 0
        progress_state.expected_streams[phase_name] = progress.total
        progress.download_total = progress.total
        progress.download_transfer = progress.transfer
        progress.download_active = True
        progress.download_speed, _ = rate_tracker.sample(
            progress.download_transfer,
            0,
            active=True,
            now=monotonic(),
        )
        # Native yt-dlp speed is useful before the rolling estimator has enough samples.
        native_speed = data.get("speed")
        if progress.download_speed <= 0 and isinstance(native_speed, (int, float)) and math.isfinite(native_speed) and native_speed > 0:
            progress.download_speed = float(native_speed)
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
        progress_state.expected_streams[phase_name] = progress.total
        progress_state.finished_streams.add(phase_name)
        rate_tracker.sample(progress.download_transfer, progress.download_total, active=False, now=monotonic())
        progress.download_speed = 0.0
        progress.download_eta = None


def youtube_postprocessor_hook(data: Mapping[str, object], *, progress_state: ProcessedDownloadProgress) -> None:
    """Update progress while yt-dlp merges audio and video streams."""

    if data.get("status") == "started":
        guard_media_progress(merging=True)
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
    guard_media_progress(merging=True)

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


def canonical_youtube_video(link: str) -> str:
    parsed = urlparse(link)
    host = (parsed.hostname or "").lower()
    if host == "youtu.be":
        video_id = parsed.path.strip("/")
    elif host == "youtube.com" or host.endswith(".youtube.com"):
        parts = parsed.path.strip("/").split("/")
        video_id = parse_qs(parsed.query).get("v", [""])[0] if parsed.path == "/watch" else (
            parts[1] if len(parts) == 2 and parts[0] in {"shorts", "embed", "live", "v"} else ""
        )
    else:
        video_id = ""
    if not re.fullmatch(r"[A-Za-z0-9_-]{11}", video_id):
        raise ValueError("Expected a valid YouTube video URL")
    return "https://www.youtube.com/watch?v=" + video_id


def download_youtube_file(link: str, temp_dir: Path, ffmpeg_path: Path | None, file: File, progress_state: ProcessedDownloadProgress) -> None:
    """Run yt-dlp synchronously; the caller runs this helper in a worker thread.

    Desktop uses separate video/audio streams and FFmpeg. Android first prefers a
    progressive single-file format, then natively muxes separate AVC/AAC streams.
    """

    link = canonical_youtube_video(link)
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

    options.update(youtube_auth_options(file.username, link))
    try:
        try:
            with YoutubeDL(options) as ydl:
                ydl.download([link])
        except DownloadError as error:
            if (ffmpeg_path is None and not is_youtube_auth_challenge(error)
                    and "requested format is not available" in str(error).lower()):
                # Obtain a fresh in-memory cookie jar for a separate downloader.
                options.update(youtube_auth_options(file.username, link))
                _download_and_mux_android_youtube_streams(
                    link,
                    temp_dir,
                    options,
                    file,
                    progress_state,
                )
                return
            raise
    except DownloadError as error:
        if is_youtube_auth_challenge(error):
            raise YoutubeAuthenticationError.for_challenge(file.username) from None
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
    deadline = monotonic() + 120

    while True:
        status: object = handle.status()
        raise_torrent_error(status)

        if bool(getattr(status, "has_metadata", False)):
            return

        if monotonic() >= deadline:
            raise TimeoutError("Timed out while retrieving torrent metadata")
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


_metadata_discovery: MetadataDiscovery | None = None


def torrent_metadata_discovery() -> MetadataDiscovery:
    global _metadata_discovery
    if libtorrent is None:
        raise RuntimeError("Torrent preview is unavailable in this Android build; use a server with the torrent engine enabled.")
    if _metadata_discovery is None:
        _metadata_discovery = MetadataDiscovery(libtorrent, TRANSFER_PATH / "torrent-preview", raise_torrent_error)
    return _metadata_discovery


def warm_torrent_metadata_discovery() -> None:
    if libtorrent is not None:
        torrent_metadata_discovery().warm()


def close_torrent_metadata_discovery() -> None:
    global _metadata_discovery
    _metadata_discovery = None


async def preview_torrent_files(link: str, timeout_seconds: int = 120) -> JsonObject:
    """Read verified magnet metadata without requesting the torrent payload."""
    info, _ = await torrent_metadata_discovery().resolve(link, timeout_seconds)
    torrent_files = info.files()
    torrent_name = safe_torrent_component(str(info.name()))
    padding_check = getattr(torrent_files, "pad_file_at", None)
    entries: list[JsonObject] = []
    for index in range(int(torrent_files.num_files())):
        if callable(padding_check) and padding_check(index):
            continue
        parts = torrent_relative_parts(str(torrent_files.file_path(index)))
        entries.append({"index": index, "path": "/".join(parts), "size": int(torrent_files.file_size(index))})
    return {"name": torrent_name, "files": entries}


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

    # The listing already provides the destination name. A file-like writer
    # allows a hard byte check even on gdown versions without progress hooks.
    with output_path.open("wb", buffering=0) as destination:
        kwargs["output"] = GuardedWriter(destination)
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

    temp_dir: Path = (staging_root(TRANSFER_PATH / file.username / "google-drive-folder") / uuid4().hex).resolve()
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

                    actual_path = await run_staging_thread(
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
            folder_match = re.search(r"/drive/folders/([A-Za-z0-9_-]+)", urlparse(link).path)
            if not folder_match:
                raise ValueError("Invalid Google Drive folder ID")
            entries = await to_thread(
                gdown.download_folder,
                url="https://drive.google.com/drive/folders/" + folder_match.group(1),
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
            if not re.fullmatch(r"[A-Za-z0-9_-]+", file_id):
                raise OSError("Google Drive returned an invalid file ID")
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
    """One FIFO lease and one continuous native download per entire torrent."""
    if libtorrent is None:
        raise RuntimeError("Torrent downloading requires a server with libtorrent enabled")

    from core.torrent.window import metadata_parameters
    from core.torrent.pipeline import ReadyParts, Part
    from core.utils import read_chunk

    storage = Discord
    base_directory = await Directory.get(file.username, did=file.directory_id)
    if base_directory is None or base_directory.id is None:
        raise ValueError("The destination directory no longer exists")

    progress = Progress(file.name or "Torrent", "Waiting for torrent upload slot", 0)
    progress.ingestion_type = "torrent"
    items: list[JsonObject] = []
    ticket = await enqueue_ingestion_upload(file.name or "Torrent", file.username)

    async def run_torrent():
        # Hold the single Redis FIFO slot through metadata, all payload
        # downloads, every child upload, database saves and native cleanup.
        async with ingestion_upload_slot(ticket):
            temp_dir = (staging_root(TRANSFER_PATH / "torrent-download") / uuid4().hex).resolve()
            session = None
            handle = None
            active: dict[Task, Part] = {}
            models = {}
            results = {}
            paths = {}
            trackers = {}
            first_saved_id = None

            async def wait_alert(success, failure=None, timeout=30):
                deadline = monotonic() + timeout
                while monotonic() < deadline:
                    for alert in session.pop_alerts():
                        name = type(alert).__name__
                        if name == failure or name == "file_error_alert":
                            raise OSError("Native torrent storage operation failed: " + sanitize_sensitive_urls(str(alert)))
                        if name == success:
                            return
                    await sleep(.05)
                raise TimeoutError("Native torrent storage operation timed out: " + success)

            def refresh():
                progress.transfer = sum(int(item["upload_transfer"]) for item in items)
                progress.download_transfer = sum(int(item["download_transfer"]) for item in items)
                progress.download_active = any(not item["download_complete"] and item["status"] != "error" for item in items)
                for item in items:
                    down, up = trackers[int(item["file_index"])]
                    item["download_speed"], item["download_eta"] = down.sample(
                        int(item["download_transfer"]), int(item["size"]),
                        active=not item["download_complete"] and item["status"] != "error")
                    item["upload_speed"], item["upload_eta"] = up.sample(
                        int(item["upload_transfer"]), int(item["size"]),
                        active=item["status"] == "uploading")
                progress.download_speed = sum(float(item["download_speed"]) for item in items)
                progress.upload_speed = sum(float(item["upload_speed"]) for item in items)
                progress.download_eta = (progress.total - progress.download_transfer) / progress.download_speed if progress.download_speed > 0 and progress.download_transfer < progress.total else None
                progress.upload_eta = (progress.total - progress.transfer) / progress.upload_speed if progress.upload_speed > 0 and progress.transfer < progress.total else None
                progress.torrent_items = [dict(item) for item in items]

            async def upload_part(part):
                model = models[part.file_index]
                path = paths[part.file_index]
                # Do not trust a sparse file's apparent length; the caller
                # checks every intersecting piece and flushes native disk IO.
                if not path.resolve().is_relative_to(temp_dir) or path.is_symlink():
                    raise ValueError("Unsafe torrent source path")
                async with chunk_payload_slot(storage):
                    payload = await to_thread(read_chunk, path, part.offset, part.size)
                    if len(payload) != part.size:
                        raise OSError("Short read from verified torrent part")
                    reference, url = await storage.upload(payload, f"{model.name}.part{part.number:03d}", progress)
                if not reference or not url:
                    raise RuntimeError("Incomplete storage acknowledgement")
                return str(reference), str(url)

            try:
                progress.message = "Inspecting torrent metadata"
                info, peer_hints = await torrent_metadata_discovery().resolve(link)
                files = info.files()
                torrent_name = safe_torrent_component(str(info.name()))
                count = int(files.num_files())
                selected = set(range(count)) if selected_indices is None else set(selected_indices)
                if not selected or any(index < 0 or index >= count for index in selected):
                    raise ValueError("Invalid torrent selection")
                all_paths = {}
                for index in range(count):
                    all_paths[index] = torrent_relative_parts(str(files.file_path(index)))
                    symlink = getattr(files, "symlink", None)
                    if callable(symlink) and symlink(index):
                        raise ValueError("Torrent symlinks are not supported")
                padding = getattr(files, "pad_file_at", None)
                selected = sorted(index for index in selected if not callable(padding) or not padding(index))
                if not selected:
                    raise ValueError("No uploadable torrent files selected")
                piece_length = int(info.piece_length())
                chunk_size = int(storage.MAX_SIZE)
                capacity = max(1, int(storage.MAX_PARALLEL_UPLOADS))
                ranges = []
                temp_dir.mkdir(parents=True, exist_ok=False)
                for index in selected:
                    parts = all_paths[index]
                    size = int(files.file_size(index))
                    ranges.append((index, int(files.file_offset(index)), size))
                    paths[index] = temp_dir.joinpath(*parts)
                    items.append({"file_index": index, "name": "/".join(parts), "path": "/".join(parts),
                                  "size": size, "total": size, "transfer": 0,
                                  "download_total": size, "download_transfer": 0,
                                  "download_complete": False, "upload_total": size, "upload_transfer": 0,
                                  "download_speed": 0.0, "upload_speed": 0.0,
                                  "download_eta": None, "upload_eta": None,
                                  "status": "downloading", "message": "Waiting for verified pieces"})
                    trackers[index] = (TransferRateTracker(), TransferRateTracker())
                    results[index] = {}
                by_index = {int(item["file_index"]): item for item in items}
                progress.name = torrent_name
                progress.total = sum(int(item["size"]) for item in items)
                progress.download_total = progress.total
                refresh()
                # The parent reservation includes selected torrent pieces and
                # boundary/padding overhead before the native handle starts.
                guard_disk_space()

                session = create_torrent_session(libtorrent)
                categories = libtorrent.alert.category_t
                mask = int(session.get_settings()["alert_mask"])
                session.apply_settings({"alert_mask": mask | int(categories.storage_notification) | int(categories.error_notification)})
                params = metadata_parameters(libtorrent, link, temp_dir)
                flags = libtorrent.torrent_flags
                params.ti = info
                params.flags = (params.flags | flags.paused) & ~flags.upload_mode & ~flags.default_dont_download & ~flags.auto_managed
                for flag in ("seed_mode", "no_verify_files"):
                    value = getattr(flags, flag, None)
                    if value is not None:
                        params.flags &= ~value
                params.storage_mode = libtorrent.storage_mode_t.storage_mode_sparse
                priorities = [4 if index in selected else 0 for index in range(count)]
                params.file_priorities = priorities
                handle = session.add_torrent(params)
                handle.prioritize_files(priorities)
                deadline = monotonic() + 15
                while list(map(int, handle.get_file_priorities())) != priorities:
                    raise_torrent_error(handle.status())
                    if monotonic() >= deadline:
                        raise RuntimeError("Could not apply selected torrent file priorities")
                    await sleep(.05)

                # Start the one native handle before creating virtual folders;
                # all selected files can receive pieces concurrently.
                handle.resume()
                for peer in peer_hints:
                    try:
                        handle.connect_peer(peer)
                    except (RuntimeError, TypeError, ValueError):
                        pass
                for index in selected:
                    parts = tuple(safe_torrent_component(part) for part in all_paths[index])
                    directory = await ensure_torrent_directory(file.username, base_directory, parts[:-1])
                    if directory.id is None:
                        raise RuntimeError("Could not create torrent destination")
                    models[index] = File(directory_id=directory.id, name=parts[-1], type=get_file_mime_type(parts[-1]),
                                         size=int(by_index[index]["size"]), modified_at=datetime.now(timezone.utc),
                                         links=[], username=file.username)

                pending = ReadyParts(ranges, chunk_size, piece_length)
                expected_parts = {index: (size + chunk_size - 1) // chunk_size for index, _, size in ranges}
                file_ranges = {index: (offset, size) for index, offset, size in ranges}
                next_log = monotonic() + 15
                progress.message = "Downloading + uploading torrent"
                write_log("INFO", storage, "TORRENT", file.username,
                          f"Torrent owns one disk reservation; files={len(selected)}, shared chunk workers={capacity}")

                next_space_check = monotonic()
                while True:
                    guard_disk_space()
                    if monotonic() >= next_space_check:
                        guard_reserved_space()
                        next_space_check = monotonic() + 1.0
                    status = handle.status()
                    raise_torrent_error(status)
                    # Use one native piece bitfield snapshot for scheduling
                    # instead of hundreds of synchronous native calls per tick.
                    pieces = getattr(status, "pieces", None)
                    have_piece = pieces.__getitem__ if pieces is not None and len(pieces) == int(info.num_pieces()) else handle.have_piece
                    try:
                        received = handle.file_progress(1)
                    except (TypeError, AttributeError):
                        received = handle.file_progress()
                    for index in selected:
                        item = by_index[index]
                        offset, size = file_ranges[index]
                        item["download_transfer"] = min(size, max(0, int(received[index])))
                        # A completed download must consist of verified pieces
                        # even on a binding with no piece-granular progress flag.
                        if item["download_transfer"] < size:
                            item["download_complete"] = False
                        elif not item["download_complete"]:
                            item["download_complete"] = size == 0 or all(
                                have_piece(piece) for piece in range(offset // piece_length,
                                                                      (offset + size - 1) // piece_length + 1))

                    failure = None
                    for task, part in list(active.items()):
                        if not task.done():
                            continue
                        del active[task]
                        try:
                            reference, url = task.result()
                            item = by_index[part.file_index]
                            if part.number in results[part.file_index]:
                                raise RuntimeError("Duplicate torrent part acknowledgement")
                            results[part.file_index][part.number] = (reference, url)
                            item["upload_transfer"] = int(item["upload_transfer"]) + part.size
                            item["transfer"] = item["upload_transfer"]
                            write_log("INFO", storage, "UPLOAD", file.username,
                                      f"Uploaded {models[part.file_index].name} part {part.number}/{expected_parts[part.file_index]}")
                        except BaseException as error:
                            if failure is None:
                                failure = error
                    if failure is not None:
                        refresh()
                        raise failure

                    for index in selected:
                        item = by_index[index]
                        if item["status"] == "completed":
                            continue
                        if len(results[index]) == expected_parts[index]:
                            size = int(item["size"])
                            if item["upload_transfer"] != size:
                                raise RuntimeError("Torrent acknowledgement count does not match file size")
                            item.update(status="uploading", message="Finalizing upload")
                            refresh()
                            models[index].links = [results[index][number] for number in range(1, expected_parts[index] + 1)]
                            await models[index].save()
                            if first_saved_id is None:
                                first_saved_id = models[index].id
                                file.id = first_saved_id
                            item.update(status="completed", message="Completed", download_transfer=size,
                                        download_complete=True, upload_transfer=size, transfer=size)
                        elif any(part.file_index == index for part in active.values()) or results[index]:
                            item.update(status="uploading", message="Uploading" if item["download_complete"] else "Downloading + uploading")
                        else:
                            item.update(status="downloading", message="Waiting to upload" if item["download_complete"] else "Downloading")

                    refresh()
                    if all(item["status"] == "completed" for item in items):
                        break

                    completed_files = {index for index in selected if by_index[index]["download_complete"]}
                    ready = pending.take(have_piece, capacity - len(active),
                                         completed_files=completed_files)
                    if ready:
                        # have_piece means hash verified, not necessarily
                        # flushed to filesystem. Flush before external reads.
                        session.pop_alerts()
                        handle.flush_cache()
                        await wait_alert("cache_flushed_alert")
                        for part in ready:
                            if not all(handle.have_piece(piece) for piece in range(part.first_piece, part.last_piece + 1)):
                                raise OSError("Torrent piece became unavailable before upload")
                            item = by_index[part.file_index]
                            item.update(status="uploading", message="Uploading" if item["download_complete"] else "Downloading + uploading")
                            active[create_task(upload_part(part))] = part

                    if monotonic() >= next_log:
                        next_log = monotonic() + 15
                        write_log("INFO", storage, "TORRENT", file.username,
                                  f"Torrent throughput: native={int(getattr(status, 'download_payload_rate', 0) or 0)} B/s; "
                                  f"Discord={progress.upload_speed:.0f} B/s; active_parts={len(active)}; "
                                  f"peers={int(getattr(status, 'num_peers', 0) or 0)}")
                    await sleep(.1)

                file.id = first_saved_id
                refresh()
                progress.download_active = False
                progress.message = "Finalizing torrent"

            finally:
                # All child upload tasks must finish/cancel before the lease
                # releases. Do not delete files from under an active handle.
                for task in active:
                    if not task.done():
                        task.cancel()
                if active:
                    await gather(*active, return_exceptions=True)
                if session is not None and handle is not None:
                    session.pop_alerts()
                    handle.pause()
                    options = getattr(libtorrent, "options_t", None)
                    delete_files = getattr(options, "delete_files", getattr(type(session), "delete_files", 1))
                    session.remove_torrent(handle, delete_files)
                    await wait_alert("torrent_deleted_alert", "torrent_delete_failed_alert")
                if temp_dir.exists():
                    await to_thread(rmtree, temp_dir)

            progress.message = f"Upload Complete: {len(items)} torrent file(s)"

    worker = create_task(run_torrent(), name="torrent-group-import")
    try:
        while not worker.done():
            yield progress
            await sleep(.25)
        await worker
        yield progress
    except Exception as error:
        for item in items:
            if item["status"] != "completed":
                item.update(status="error", message="Upload failed", upload_speed=0, download_speed=0,
                            upload_eta=None, download_eta=None)
        progress.torrent_items = [dict(item) for item in items]
        progress.transfer = sum(int(item["upload_transfer"]) for item in items)
        progress.download_transfer = sum(int(item["download_transfer"]) for item in items)
        progress.download_active = False
        progress.download_speed = progress.upload_speed = 0
        progress.download_eta = progress.upload_eta = None
        progress.message = "Upload failed: " + sanitize_sensitive_urls(str(error))[:160]
        write_log("ERROR", storage, "TORRENT", file.username, progress.message)
        yield progress
    finally:
        if not worker.done():
            worker.cancel()
        await gather(worker, return_exceptions=True)
        if not ticket.claimed:
            await cancel_ingestion_upload(ticket)
