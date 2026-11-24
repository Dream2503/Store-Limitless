"""Public readiness, upload status, and public file-stream endpoints."""

from __future__ import annotations

import asyncio
import json
import re
import time
import zlib
import unicodedata
from hashlib import sha256
from pathlib import Path
from typing import cast
from collections.abc import AsyncGenerator
from urllib.parse import quote
from uuid import uuid4

from fastapi import APIRouter, Depends, HTTPException, Query, Request
from fastapi.responses import JSONResponse, Response, StreamingResponse

from backend.database.connection import POOL
from backend.database.models import Directory, File, User
from backend.database.models.file import SYSTEM_CLIPBOARD_FILE_NAME
from backend.database.redis_server import Redis
from backend.server.jwt_handler import get_current_user
from backend.server.security import create_public_zip_token, resolve_public_directory_share_id, resolve_public_share_id, verify_public_stream_token, verify_public_zip_token
from backend.server.zip_stream import VirtualZip64Archive, ZipStreamEntry, stream_zip64
from core.config import TRANSFER_PATH
from core.storage import Database
from core.stream import Stream
from core.utils import JsonObject, get_file_mime_type, sanitize_sensitive_urls, write_log
from core.utils.binaries import get_ffmpeg_path
from core.utils.discord_ import Discord
from core.utils.progress import Progress
from .upload_state import get_upload_job_metadata

router: APIRouter = APIRouter()


@router.get("/ready")
async def ready() -> JSONResponse:
    """Report whether at least one configured storage provider is connected."""

    return JSONResponse({"ready": Discord.ready})


@router.get("/upload/{job_id}/status")
async def upload_status(job_id: str, user: User = Depends(get_current_user)) -> JSONResponse:
    """Return progress only to the account that owns the upload job."""

    metadata: JsonObject | None = await get_upload_job_metadata(job_id)

    if metadata is None or metadata.get("username") != user.username:
        raise HTTPException(status_code=404, detail="Upload job not found")

    try:
        progress: Progress = cast("Progress", await Redis.get(job_id, "Progress"))

    except KeyError:
        raise HTTPException(status_code=404, detail="Upload job not found")

    message_lower: str = progress.message.lower()
    completed: bool = message_lower.startswith("upload complete") or message_lower.startswith("google drive folder import complete")
    failed: bool = message_lower.startswith("upload failed")
    cancelled: bool = bool(metadata.get("cancelled")) or message_lower.startswith("upload cancelled")
    file_id: int | None = None

    if completed and "id=" in progress.message:
        try:
            file_id = int(progress.message.split("id=")[-1].split()[0])

        except (ValueError, IndexError):
            file_id = None

    name: object = progress.name if progress.name not in {"update_name_from_backend", "link", ""} else metadata.get("name")
    return JSONResponse({
        "status": "cancelled" if cancelled else "completed" if completed else "error" if failed else "uploading",
        "message": " ".join(progress.message.split()[:2]) if completed else progress.message,
        "name": name,
        "transfer": progress.transfer,
        "total": max(progress.total, int(metadata.get("total") or 0)),
        "download_transfer": max(0, int(getattr(progress, "download_transfer", 0) or 0)),
        "download_total": max(0, int(getattr(progress, "download_total", 0) or 0)),
        "download_active": bool(getattr(progress, "download_active", False)),
        "download_speed": max(0.0, float(getattr(progress, "download_speed", 0) or 0)),
        "upload_speed": max(0.0, float(getattr(progress, "upload_speed", 0) or 0)),
        "download_eta": getattr(progress, "download_eta", None),
        "upload_eta": getattr(progress, "upload_eta", None),
        "ingestion_type": str(getattr(progress, "ingestion_type", "") or ""),
        "file_counts": getattr(progress, "file_counts", {}) or {},
        "last_updated_at": max(0.0, float(getattr(progress, "last_updated_at", 0) or 0)),
        "torrent_items": [
            {key: value for key, value in item.items() if not key.startswith("_")}
            for item in (getattr(progress, "torrent_items", []) or [])
            if isinstance(item, dict)
        ],
        "file_id": file_id,
    })


def _file_etag(file: File) -> str:
    """Create a stable strong validator for a stored file representation."""

    modified_at = getattr(file, "modified_at", None)
    source = f"{file.id}:{file.size}:{modified_at.isoformat() if modified_at else ''}"
    return f'"{sha256(source.encode("utf-8")).hexdigest()}"'


def _public_cors_headers(request: Request) -> dict[str, str]:
    """Attach CORS headers to public token-authorized media responses.

    Fetch requests can become redirect-tainted when the stable Vercel API host
    redirects to the active Cloudflare tunnel. Browsers may then send Origin: null
    to the final host, so matching only the frontend origin omits the CORS header.
    These routes are authorized by their signed token rather than browser cookies,
    so wildcard CORS is safe and keeps direct byte-range streaming available.
    """

    return {
        "Access-Control-Allow-Origin": "*",
        "Access-Control-Allow-Methods": "GET, HEAD, POST, OPTIONS",
        "Access-Control-Allow-Headers": "Authorization, Content-Type, Range, If-Range, If-None-Match, If-Modified-Since, Accept, Origin, X-Requested-With",
        "Access-Control-Expose-Headers": "Content-Range, Accept-Ranges, Content-Length, Content-Disposition, ETag, X-StoreLimitless-Audio-Cache-Ready",
        "Vary": "Origin",
    }


def _content_disposition(filename: str, attachment: bool) -> str:
    """Build a safe ASCII fallback plus an RFC 5987 UTF-8 filename."""

    fallback = filename.encode("ascii", "ignore").decode("ascii")
    fallback = fallback.replace('"', "'").replace("\\", "_").replace("/", "_") or "download"
    disposition = "attachment" if attachment else "inline"
    return f"{disposition}; filename=\"{fallback}\"; filename*=UTF-8''{quote(filename, safe='')}"



async def _stream_while_connected(stream: Stream) -> AsyncGenerator[bytes]:
    """Yield storage bytes and let Starlette own ASGI client-disconnect detection."""

    iterator = stream.stream()
    try:
        async for chunk in iterator:
            if chunk:
                yield chunk
    finally:
        # StreamingResponse cancels this generator when the ASGI client disconnects.
        # Do not poll Request.receive() here: Starlette is already listening on it.
        await iterator.aclose()


async def _file_response(file: File, request: Request, *, attachment: bool, head_only: bool = False) -> Response:
    """Build a byte-range response with validators suitable for interrupted downloads."""

    cors_headers: dict[str, str] = _public_cors_headers(request)
    range_header = request.headers.get("range")
    if_range = request.headers.get("if-range")
    if not file.links and int(file.size) == 0:
        content_type = get_file_mime_type(file.name, file.type or "application/octet-stream")
        headers = {
            "Accept-Ranges": "bytes",
            "Content-Type": content_type,
            "Content-Disposition": _content_disposition(file.name, attachment),
            "Cache-Control": "private, no-cache, no-transform",
            "ETag": _file_etag(file),
            "Content-Length": "0",
            "X-Content-Type-Options": "nosniff",
            "X-Accel-Buffering": "no",
            **cors_headers,
        }
        return Response(content=b"", status_code=200, headers=headers, media_type=content_type)

    try:
        stream = await Stream.prepare(file, range_header)

    except ValueError as error:
        size = max(0, int(file.size))
        etag = _file_etag(file)
        write_log(
            "WARNING",
            Database,
            "DOWNLOAD RESPONSE",
            file.username,
            f"Rejected byte range file_id={file.id} size={size} error={sanitize_sensitive_urls(str(error))[:160]}",
        )

        return Response(status_code=416, headers={"Content-Range": f"bytes */{size}", "Accept-Ranges": "bytes", "ETag": etag, **cors_headers})

    except OSError as error:
        write_log(
            "ERROR",
            Database,
            "DOWNLOAD RESPONSE",
            file.username,
            f"Stream metadata failure file_id={file.id}: {sanitize_sensitive_urls(str(error))[:250]}",
        )
        raise HTTPException(status_code=502, detail=f"File storage metadata failure: {error}", headers=cors_headers) from error

    size = max(0, int(file.size))
    etag = _file_etag(file)

    if range_header and if_range and if_range.strip() != etag:
        range_header = None
        stream = Stream(file, None)

    content_type = get_file_mime_type(file.name, file.type or "application/octet-stream")
    headers: dict[str, str] = {
        "Accept-Ranges": "bytes",
        "Content-Type": content_type,
        "Content-Disposition": _content_disposition(file.name, attachment),
        "Cache-Control": "private, no-cache, no-transform",
        "ETag": etag,
        "X-Content-Type-Options": "nosniff",
        "X-Accel-Buffering": "no",
        **cors_headers,
    }

    start = stream.byte_range.start
    end = stream.byte_range.end
    length = end - start + 1
    partial = range_header is not None

    # Browser media elements commonly cancel an initial full-file 200 response
    # after reading metadata. Omitting Content-Length avoids browser mismatch
    # errors on that normal preload/seek cancellation. Native Media3 opts in to
    # the full length because its progressive extractor uses it for seekability;
    # explicit byte ranges and attachment downloads are length-delimited too.
    native_media_player = request.headers.get("x-storelimitless-player", "").casefold() == "media3"
    if partial or attachment or head_only or native_media_player:
        headers["Content-Length"] = str(length)

    if partial:
        headers["Content-Range"] = f"bytes {start}-{end}/{size}"

    if head_only:
        return Response(status_code=206 if partial else 200, headers=headers, media_type=content_type)

    return StreamingResponse(_stream_while_connected(stream), status_code=206 if partial else 200, headers=headers, media_type=content_type)


async def _ensure_private_link_session_active(payload: dict[str, object], request: Request) -> None:
    """Reject session-bound URLs after logout while preserving intentional public shares."""

    session_hash = payload.get("session_hash")
    if session_hash is None:
        return

    try:
        revoked = await Redis.get_json(f"auth:revoked:{session_hash}")
    except Exception as error:
        # Private links fail closed if revocation state cannot be checked.
        raise HTTPException(
            status_code=503,
            detail="Could not validate the download session. Retry shortly.",
            headers=_public_cors_headers(request),
        ) from error

    if revoked is not None:
        raise HTTPException(
            status_code=401,
            detail="The login session that created this link has ended.",
            headers=_public_cors_headers(request),
        )


async def _owned_public_file(token: str, request: Request) -> File:
    """Resolve either a legacy signed token or a short share ID to its owner's file record."""

    try:
        payload: dict[str, object] = verify_public_stream_token(token)

    except ValueError as error:
        # New public URLs use a short, random database-backed ID. Retain support for
        # existing signed tokens so links already shared by users do not break.
        short_link = resolve_public_share_id(token)
        if short_link is None:
            raise HTTPException(
                status_code=404,
                detail="Invalid public download link",
                headers=_public_cors_headers(request),
            ) from error
        payload = short_link

    await _ensure_private_link_session_active(payload, request)
    file = await File.get(cast("str", payload["username"]), fid=int(cast("int", payload["file_id"])))

    if file is None or file.username != payload["username"]:
        raise HTTPException(status_code=404, detail="File not found", headers=_public_cors_headers(request))

    return file


def _public_folder_snapshot_sync(share_id: str) -> dict[str, object] | None:
    """Read one active shared folder and its complete active descendant tree from PostgreSQL."""

    if not re.fullmatch(r"[0-9a-f]{32}", share_id):
        return None

    link = resolve_public_directory_share_id(share_id)
    if link is None:
        return None

    username = str(link["username"])
    directory_id = int(link["directory_id"])

    with POOL.connection() as connection:
        root = connection.execute(
            """
            SELECT id, path, modified_at, username
            FROM directories
            WHERE id = %s AND username = %s AND deleted_at IS NULL
            LIMIT 1;
            """,
            (directory_id, username),
        ).fetchone()

        if root is None:
            return None

        root_path = Path(str(root["path"]))
        directory_rows = connection.execute(
            """
            SELECT id, path, modified_at, public_slug
            FROM directories
            WHERE username = %s AND deleted_at IS NULL;
            """,
            (username,),
        ).fetchall()

        # A folder inside a trashed ancestor must not remain publicly reachable
        # through an old link. Every parent up to the virtual /home root must exist.
        active_paths = {str(Path(str(row["path"]))) for row in directory_rows}
        ancestor = root_path.parent
        while ancestor != Path("/") and ancestor != ancestor.parent:
            if str(ancestor) not in active_paths:
                return None
            if ancestor == Path("/home"):
                break
            ancestor = ancestor.parent

        # Keep only directories whose entire ancestor chain from the shared root
        # is active. A trashed parent must hide its otherwise-active descendants.
        valid_directories: dict[str, dict[str, object]] = {
            str(root_path): {
                "id": int(root["id"]),
                "path": root_path,
                "modified_at": root["modified_at"],
                "public_slug": "",
            }
        }
        pending = sorted(
            (row for row in directory_rows if int(row["id"]) != directory_id),
            key=lambda row: len(Path(str(row["path"])).parts),
        )
        for row in pending:
            candidate_path = Path(str(row["path"]))
            try:
                relative = candidate_path.relative_to(root_path)
            except ValueError:
                continue
            if relative == Path(".") or str(candidate_path.parent) not in valid_directories:
                continue
            valid_directories[str(candidate_path)] = {
                "id": int(row["id"]),
                "path": candidate_path,
                "modified_at": row["modified_at"],
                "public_slug": str(row["public_slug"]),
            }

        directory_ids = [int(item["id"]) for item in valid_directories.values()]
        if directory_ids:
            file_rows = connection.execute(
                """
                SELECT id, directory_id, name, type, size, modified_at, public_slug
                FROM files
                WHERE username = %s
                  AND directory_id = ANY(%s)
                  AND deleted_at IS NULL
                  AND name NOT IN (%s, %s)
                ORDER BY lower(name), id;
                """,
                (username, directory_ids, SYSTEM_CLIPBOARD_FILE_NAME, ".__folder__"),
            ).fetchall()
        else:
            file_rows = []

    relative_path_by_id: dict[int, str] = {}
    for item in valid_directories.values():
        directory_path = Path(str(item["path"]))
        relative_path = directory_path.relative_to(root_path)
        relative_path_by_id[int(item["id"])] = "" if relative_path == Path(".") else relative_path.as_posix()

    folders: list[dict[str, object]] = []
    for item in valid_directories.values():
        relative_path = str(relative_path_by_id[int(item["id"])])
        if not relative_path:
            continue
        folders.append({
            "name": Path(relative_path).name,
            "path": relative_path,
            "share_id": str(item["public_slug"]),
            "modified_at": item["modified_at"].isoformat() if item["modified_at"] else None,
        })
    folders.sort(key=lambda item: str(item["path"]).casefold())

    files: list[dict[str, object]] = []
    for row in file_rows:
        files.append({
            "name": str(row["name"]),
            "type": str(row["type"] or "application/octet-stream"),
            "size": max(0, int(row["size"] or 0)),
            "modified_at": row["modified_at"].isoformat() if row["modified_at"] else None,
            "folder_path": relative_path_by_id.get(int(row["directory_id"]), ""),
            "share_id": str(row["public_slug"]),
        })
    files.sort(key=lambda item: (str(item["folder_path"]).casefold(), str(item["name"]).casefold()))

    return {
        "folder": {
            "name": root_path.name or "home",
            "modified_at": root["modified_at"].isoformat() if root["modified_at"] else None,
        },
        "folders": folders,
        "files": files,
    }


@router.get("/folder/{share_id}")
async def public_folder(share_id: str, request: Request) -> JSONResponse:
    """Return a public read-only manifest of a folder and all active descendant files."""

    snapshot = await asyncio.to_thread(_public_folder_snapshot_sync, share_id)
    if snapshot is None:
        raise HTTPException(
            status_code=404,
            detail="Public folder not found",
            headers=_public_cors_headers(request),
        )
    return JSONResponse(
        snapshot,
        headers={**_public_cors_headers(request), "Cache-Control": "private, no-store"},
    )


@router.get("/metadata/{token}")
async def public_file_metadata(token: str, request: Request) -> JSONResponse:
    """Return only the metadata needed to render a public file view page."""

    file = await _owned_public_file(token, request)
    return JSONResponse({
        "id": file.id,
        "name": file.name,
        "type": file.type,
        "size": max(0, int(file.size or 0)),
    })


@router.get("/stream/{token}")
async def public_stream(token: str, request: Request) -> Response:
    """Stream a file with single-range and validator support for seeking/resuming."""

    file = await _owned_public_file(token, request)
    return await _file_response(file, request, attachment=False)


@router.head("/stream/{token}")
async def public_stream_head(token: str, request: Request) -> Response:
    """Expose media type, size, and range support without streaming the file body."""

    file = await _owned_public_file(token, request)
    return await _file_response(file, request, attachment=False, head_only=True)


_AUDIO_TRANSCODE_LOCKS: dict[str, asyncio.Lock] = {}


_AUDIO_SEGMENT_SECONDS = 10.0
_AUDIO_SEGMENT_TASKS: dict[str, asyncio.Task[None]] = {}
_AUDIO_SEGMENT_STATUS: dict[str, dict[str, object]] = {}
_AUDIO_SEGMENT_SEMAPHORE = asyncio.Semaphore(1)
_AUDIO_START_OFFSETS: dict[str, float] = {}
_AUDIO_START_OFFSET_LOCKS: dict[str, asyncio.Lock] = {}


def _audio_segment_cache_path(file: File, audio_index: int, segment_index: int) -> Path:
    """Return a small owner/file-version/track/time-window scoped audio segment cache."""

    cache_key = sha256(
        f"{file.username}:{_file_etag(file)}:{audio_index}:{segment_index}:aac-fmp4-10s-v1".encode("utf-8")
    ).hexdigest()
    return TRANSFER_PATH / "media-audio-segments" / f"{cache_key}.mp4"


def _audio_segment_job_key(file: File, audio_index: int, segment_index: int) -> str:
    """Return a non-sensitive in-memory key for one audio segment."""

    return _audio_segment_cache_path(file, audio_index, segment_index).stem


async def _probe_source_audio_offset(file: File, audio_index: int) -> float:
    """Read only Matroska stream metadata and cache the selected audio/video start offset."""

    timing_key = sha256(
        f"{file.username}:{_file_etag(file)}:{audio_index}:timing-v1".encode("utf-8")
    ).hexdigest()
    cached_offset = _AUDIO_START_OFFSETS.get(timing_key)
    if cached_offset is not None:
        return cached_offset

    lock = _AUDIO_START_OFFSET_LOCKS.setdefault(timing_key, asyncio.Lock())
    async with lock:
        cached_offset = _AUDIO_START_OFFSETS.get(timing_key)
        if cached_offset is not None:
            return cached_offset

        ffmpeg_path = await asyncio.to_thread(get_ffmpeg_path)
        ffprobe_path = ffmpeg_path.with_name(
            "ffprobe.exe" if ffmpeg_path.suffix.lower() == ".exe" else "ffprobe"
        )
        server, input_url = await _start_private_ffmpeg_input_server(file)
        process: asyncio.subprocess.Process | None = None
        try:
            process = await asyncio.create_subprocess_exec(
                str(ffprobe_path),
                "-v", "error",
                "-show_entries", "stream=codec_type,start_time",
                "-of", "json",
                input_url,
                stdin=asyncio.subprocess.DEVNULL,
                stdout=asyncio.subprocess.PIPE,
                stderr=asyncio.subprocess.PIPE,
            )
            stdout, stderr = await asyncio.wait_for(process.communicate(), timeout=120)
            if process.returncode != 0:
                detail = sanitize_sensitive_urls(stderr.decode("utf-8", "replace")).strip()[:500]
                raise RuntimeError(detail or "FFprobe could not inspect Matroska stream timing.")

            data = json.loads(stdout.decode("utf-8", "replace"))
            streams = data.get("streams", [])
            audio_streams = [item for item in streams if item.get("codec_type") == "audio"]
            video_streams = [item for item in streams if item.get("codec_type") == "video"]
            if audio_index >= len(audio_streams):
                raise RuntimeError(
                    f"FFprobe found {len(audio_streams)} audio streams, but track {audio_index} was requested."
                )

            def start_time(item: dict[str, object]) -> float:
                try:
                    return float(item.get("start_time", 0.0))
                except (TypeError, ValueError):
                    return 0.0

            video_start = start_time(video_streams[0]) if video_streams else 0.0
            audio_start = start_time(audio_streams[audio_index])
            offset = audio_start - video_start
            _AUDIO_START_OFFSETS[timing_key] = offset

            write_log(
                "INFO",
                Database,
                "MEDIA AUDIO SEGMENT",
                file.username,
                f"Cached source audio timing file_id={file.id} audio_index={audio_index} "
                f"video_start={video_start:.6f} audio_start={audio_start:.6f} "
                f"relative_offset={offset:.6f}s",
            )
            return offset
        finally:
            if process is not None and process.returncode is None:
                process.kill()
                await process.wait()
            server.close()
            await server.wait_closed()


async def _run_audio_segment_prepare(
        file: File,
        audio_index: int,
        segment_index: int,
) -> None:
    """Demux only one requested time window and publish its fragmented AAC/MP4 segment."""

    cache_path = _audio_segment_cache_path(file, audio_index, segment_index)
    job_key = _audio_segment_job_key(file, audio_index, segment_index)
    temporary_path = cache_path.with_name(f"{cache_path.stem}.{uuid4().hex}.tmp.mp4")
    server: asyncio.AbstractServer | None = None
    process: asyncio.subprocess.Process | None = None
    stderr_task: asyncio.Task[bytes] | None = None

    segment_start = segment_index * _AUDIO_SEGMENT_SECONDS
    segment_end = segment_start + _AUDIO_SEGMENT_SECONDS

    try:
        await asyncio.to_thread(cache_path.parent.mkdir, parents=True, exist_ok=True)
        if cache_path.is_file() and cache_path.stat().st_size > 0:
            _AUDIO_SEGMENT_STATUS[job_key] = {
                "status": "ready",
                "segment_start": segment_start,
                "segment_end": segment_end,
                "size": cache_path.stat().st_size,
            }
            return

        async with _AUDIO_SEGMENT_SEMAPHORE:
            if cache_path.is_file() and cache_path.stat().st_size > 0:
                _AUDIO_SEGMENT_STATUS[job_key] = {
                    "status": "ready",
                    "segment_start": segment_start,
                    "segment_end": segment_end,
                    "size": cache_path.stat().st_size,
                }
                return

            _AUDIO_SEGMENT_STATUS[job_key] = {
                "status": "preparing",
                "segment_start": segment_start,
                "segment_end": segment_end,
                "size": 0,
            }

            ffmpeg_path = await asyncio.to_thread(get_ffmpeg_path)
            source_offset = await _probe_source_audio_offset(file, audio_index)
            server, input_url = await _start_private_ffmpeg_input_server(file)

            # Each job opens only the requested 10-second time window. Matroska
            # Cues and HTTP Range requests let FFmpeg seek to nearby source chunks.
            # The first segment alone accounts for any audio stream start offset.
            if segment_index == 0 and source_offset > 0.001:
                delay_samples = round(source_offset * 48000)
                audio_filter = (
                    "aresample=48000,asetpts=PTS-STARTPTS,"
                    f"adelay={delay_samples}S:all=1"
                )
            elif segment_index == 0 and source_offset < -0.001:
                trim_samples = round(abs(source_offset) * 48000)
                audio_filter = (
                    "aresample=48000,"
                    f"atrim=start_sample={trim_samples},"
                    "asetpts=PTS-STARTPTS"
                )
            else:
                audio_filter = "aresample=48000,asetpts=PTS-STARTPTS"

            command = [
                str(ffmpeg_path),
                "-hide_banner",
                "-loglevel", "error",
                "-nostdin",
                "-y",
                "-ss", f"{segment_start:.3f}",
                "-i", input_url,
                "-map", f"0:a:{audio_index}",
                "-vn",
                "-sn",
                "-dn",
                "-t", f"{_AUDIO_SEGMENT_SECONDS:.3f}",
                "-af", audio_filter,
                "-c:a", "aac",
                "-profile:a", "aac_low",
                "-b:a", "192k",
                "-ac", "2",
                "-ar", "48000",
                "-movflags", "+frag_keyframe+empty_moov+default_base_moof+omit_tfhd_offset",
                "-frag_duration", "1000000",
                "-progress", "pipe:1",
                "-nostats",
                "-f", "mp4",
                str(temporary_path),
            ]

            write_log(
                "INFO",
                Database,
                "MEDIA AUDIO SEGMENT",
                file.username,
                f"Segment demux started file_id={file.id} audio_index={audio_index} "
                f"segment={segment_index} time={segment_start:.3f}-{segment_end:.3f}s "
                f"source_offset={source_offset:.6f}s",
            )

            process = await asyncio.create_subprocess_exec(
                *command,
                stdin=asyncio.subprocess.DEVNULL,
                stdout=asyncio.subprocess.PIPE,
                stderr=asyncio.subprocess.PIPE,
            )
            if process.stdout is None or process.stderr is None:
                raise RuntimeError("FFmpeg did not create segment progress pipes.")
            stderr_task = asyncio.create_task(process.stderr.read())

            latest_speed = "unknown"
            latest_output_time = 0.0
            while line := await process.stdout.readline():
                key, separator, value = line.decode("ascii", "replace").strip().partition("=")
                if not separator:
                    continue
                if key in {"out_time_us", "out_time_ms"}:
                    try:
                        latest_output_time = max(0.0, int(value) / 1_000_000)
                    except ValueError:
                        pass
                elif key == "speed":
                    latest_speed = value
                if key == "progress":
                    _AUDIO_SEGMENT_STATUS[job_key] = {
                        "status": "preparing",
                        "segment_start": segment_start,
                        "segment_end": segment_end,
                        "output_seconds": round(latest_output_time, 2),
                        "speed": latest_speed,
                        "size": temporary_path.stat().st_size if temporary_path.exists() else 0,
                    }

            return_code = await process.wait()
            stderr = await stderr_task
            if return_code != 0:
                detail = sanitize_sensitive_urls(stderr.decode("utf-8", "replace")).strip()[:700]
                raise RuntimeError(detail or f"FFmpeg exited with status {return_code}.")

            if not temporary_path.is_file() or temporary_path.stat().st_size <= 0:
                raise RuntimeError("FFmpeg produced an empty audio segment.")

            await asyncio.to_thread(temporary_path.replace, cache_path)
            _AUDIO_SEGMENT_STATUS[job_key] = {
                "status": "ready",
                "segment_start": segment_start,
                "segment_end": segment_end,
                "output_seconds": round(latest_output_time, 2),
                "speed": latest_speed,
                "size": cache_path.stat().st_size,
            }
            write_log(
                "INFO",
                Database,
                "MEDIA AUDIO SEGMENT",
                file.username,
                f"Segment demux ready file_id={file.id} audio_index={audio_index} "
                f"segment={segment_index} size={cache_path.stat().st_size}",
            )

    except asyncio.CancelledError:
        _AUDIO_SEGMENT_STATUS[job_key] = {
            "status": "cancelled",
            "segment_start": segment_start,
            "segment_end": segment_end,
            "size": 0,
        }
        raise
    except Exception as error:
        detail = sanitize_sensitive_urls(str(error))[:700]
        _AUDIO_SEGMENT_STATUS[job_key] = {
            "status": "failed",
            "segment_start": segment_start,
            "segment_end": segment_end,
            "size": 0,
            "error": detail,
        }
        write_log(
            "ERROR",
            Database,
            "MEDIA AUDIO SEGMENT",
            file.username,
            f"Segment demux failed file_id={file.id} audio_index={audio_index} "
            f"segment={segment_index} error={type(error).__name__}: {detail}",
        )
    finally:
        if process is not None and process.returncode is None:
            try:
                process.kill()
            except ProcessLookupError:
                pass
            await process.wait()
        if stderr_task is not None and not stderr_task.done():
            stderr_task.cancel()
            await asyncio.gather(stderr_task, return_exceptions=True)
        if temporary_path.exists():
            temporary_path.unlink(missing_ok=True)
        if server is not None:
            server.close()
            await server.wait_closed()


async def _audio_segment_status(
        file: File,
        audio_index: int,
        segment_index: int,
) -> dict[str, object]:
    """Return cache/job status for one 10-second audio segment."""

    cache_path = _audio_segment_cache_path(file, audio_index, segment_index)
    job_key = _audio_segment_job_key(file, audio_index, segment_index)
    segment_start = segment_index * _AUDIO_SEGMENT_SECONDS
    segment_end = segment_start + _AUDIO_SEGMENT_SECONDS

    if cache_path.is_file() and cache_path.stat().st_size > 0:
        return {
            "status": "ready",
            "segment_start": segment_start,
            "segment_end": segment_end,
            "size": cache_path.stat().st_size,
        }

    task = _AUDIO_SEGMENT_TASKS.get(job_key)
    current = _AUDIO_SEGMENT_STATUS.get(job_key)
    if task is not None and not task.done():
        return current or {
            "status": "queued",
            "segment_start": segment_start,
            "segment_end": segment_end,
            "size": 0,
        }

    return current or {
        "status": "not_started",
        "segment_start": segment_start,
        "segment_end": segment_end,
        "size": 0,
    }


async def _start_audio_segment_prepare(
        file: File,
        audio_index: int,
        segment_index: int,
) -> dict[str, object]:
    """Queue exactly one requested audio time window and return immediately."""

    if segment_index < 0 or segment_index > 100000:
        raise ValueError("Audio segment index is outside the supported range.")

    cache_path = _audio_segment_cache_path(file, audio_index, segment_index)
    job_key = _audio_segment_job_key(file, audio_index, segment_index)
    if cache_path.is_file() and cache_path.stat().st_size > 0:
        return await _audio_segment_status(file, audio_index, segment_index)

    task = _AUDIO_SEGMENT_TASKS.get(job_key)
    if task is None or task.done():
        _AUDIO_SEGMENT_STATUS[job_key] = {
            "status": "queued",
            "segment_start": segment_index * _AUDIO_SEGMENT_SECONDS,
            "segment_end": (segment_index + 1) * _AUDIO_SEGMENT_SECONDS,
            "size": 0,
        }
        task = asyncio.create_task(
            _run_audio_segment_prepare(file, audio_index, segment_index),
            name=f"storelimitless-audio-segment-{job_key[:12]}",
        )
        _AUDIO_SEGMENT_TASKS[job_key] = task
    return await _audio_segment_status(file, audio_index, segment_index)


def _audio_transcode_cache_path(file: File, audio_index: int, channels: int) -> Path:
    """Build an owner-scoped cache path for one source audio stream."""

    cache_key = sha256(
        f"{file.username}:{_file_etag(file)}:{audio_index}:{channels}:opus".encode("utf-8")
    ).hexdigest()
    return TRANSFER_PATH / "media-audio-cache" / f"{cache_key}.webm"


async def _start_private_ffmpeg_input_server(
        file: File,
) -> tuple[asyncio.AbstractServer, str]:
    """Expose one file to FFmpeg on loopback with true HTTP byte-range seeking."""

    secret_path = uuid4().hex

    async def handle_client(
            reader: asyncio.StreamReader,
            writer: asyncio.StreamWriter,
    ) -> None:
        try:
            request_line = await asyncio.wait_for(reader.readline(), timeout=15)
            if not request_line:
                return

            try:
                method, target, _ = request_line.decode("latin-1").strip().split(" ", 2)
            except ValueError:
                writer.write(b"HTTP/1.1 400 Bad Request\r\nContent-Length: 0\r\nConnection: close\r\n\r\n")
                await writer.drain()
                return

            headers: dict[str, str] = {}
            while True:
                header_line = await asyncio.wait_for(reader.readline(), timeout=15)
                if header_line in (b"\r\n", b"\n", b""):
                    break
                name, separator, value = header_line.decode("latin-1").partition(":")
                if separator:
                    headers[name.strip().lower()] = value.strip()

            if target.split("?", 1)[0] != "/" + secret_path:
                writer.write(b"HTTP/1.1 404 Not Found\r\nContent-Length: 0\r\nConnection: close\r\n\r\n")
                await writer.drain()
                return

            if method not in {"GET", "HEAD"}:
                writer.write(
                    b"HTTP/1.1 405 Method Not Allowed\r\n"
                    b"Allow: GET, HEAD\r\nContent-Length: 0\r\nConnection: close\r\n\r\n"
                )
                await writer.drain()
                return

            range_header = headers.get("range")
            try:
                source_stream = await Stream.prepare(file, range_header)
            except ValueError:
                writer.write(
                    f"HTTP/1.1 416 Range Not Satisfiable\r\n"
                    f"Content-Range: bytes */{file.size}\r\n"
                    f"Accept-Ranges: bytes\r\n"
                    f"Content-Length: 0\r\n"
                    f"Connection: close\r\n\r\n".encode("ascii")
                )
                await writer.drain()
                return

            byte_range = source_stream.byte_range
            content_length = byte_range.end - byte_range.start + 1
            partial = range_header is not None
            status = 206 if partial else 200
            status_text = "Partial Content" if partial else "OK"

            response_headers = [
                f"HTTP/1.1 {status} {status_text}",
                f"Content-Type: {get_file_mime_type(file.name)}",
                f"Content-Length: {content_length}",
                "Accept-Ranges: bytes",
                "Cache-Control: no-store",
                "Connection: close",
            ]
            if partial:
                response_headers.append(
                    f"Content-Range: bytes {byte_range.start}-{byte_range.end}/{file.size}"
                )

            writer.write(("\r\n".join(response_headers) + "\r\n\r\n").encode("latin-1"))
            await writer.drain()

            if method == "HEAD":
                return

            async for source_chunk in source_stream.stream():
                writer.write(source_chunk)
                await writer.drain()

        except (asyncio.CancelledError, ConnectionError, BrokenPipeError, asyncio.TimeoutError):
            # FFmpeg closes an HTTP request when it seeks to another Matroska
            # cluster. That is normal byte-range seeking, not a playback failure.
            return
        except Exception as error:
            write_log(
                "WARNING",
                Database,
                "MEDIA AUDIO INPUT",
                file.username,
                f"Internal range request failed file_id={file.id} "
                f"error={type(error).__name__}: {sanitize_sensitive_urls(str(error))[:350]}",
            )
        finally:
            writer.close()
            try:
                await writer.wait_closed()
            except (ConnectionError, BrokenPipeError):
                pass

    server = await asyncio.start_server(
        handle_client,
        host="127.0.0.1",
        port=0,
        limit=64 * 1024,
        backlog=16,
    )
    socket = server.sockets[0]
    port = int(socket.getsockname()[1])
    return server, f"http://127.0.0.1:{port}/{secret_path}"


async def _stream_transcoded_audio_process(
        file: File,
        audio_index: int,
        start_seconds: float,
        *,
        cache_path: Path | None,
) -> AsyncGenerator[bytes]:
    """Seek to one Matroska timestamp and progressively encode only its audio."""

    ffmpeg_path = await asyncio.to_thread(get_ffmpeg_path)
    server, input_url = await _start_private_ffmpeg_input_server(file)
    temporary_path = (
        cache_path.with_name(f"{cache_path.stem}.{uuid4().hex}.tmp.webm")
        if cache_path is not None else None
    )
    cache_handle = None

    command = [
        str(ffmpeg_path),
        "-hide_banner",
        "-loglevel", "error",
        "-nostdin",
        "-ss", f"{max(0.0, start_seconds):.3f}",
        "-seekable", "1",
        "-rw_timeout", "60000000",
        "-i", input_url,
        "-map", f"0:a:{audio_index}",
        "-vn",
        "-sn",
        "-dn",
        "-af", "aresample=48000,asetpts=PTS-STARTPTS",
        "-c:a", "libopus",
        "-application", "audio",
        "-frame_duration", "20",
        "-b:a", "160k",
        "-vbr", "on",
        "-ac", "2",
        "-ar", "48000",
        "-flush_packets", "1",
        "-f", "webm",
        "-live", "1",
        "-cluster_time_limit", "500",
        "-cluster_size_limit", "524288",
        "pipe:1",
    ]

    process: asyncio.subprocess.Process | None = None
    stderr_task: asyncio.Task[bytes] | None = None
    output_bytes = 0
    first_output_logged = False

    try:
        if temporary_path is not None:
            cache_handle = await asyncio.to_thread(temporary_path.open, "wb")

        process = await asyncio.create_subprocess_exec(
            *command,
            stdin=asyncio.subprocess.DEVNULL,
            stdout=asyncio.subprocess.PIPE,
            stderr=asyncio.subprocess.PIPE,
        )
        if process.stdout is None or process.stderr is None:
            raise RuntimeError("FFmpeg did not create its output pipes.")

        stderr_task = asyncio.create_task(process.stderr.read())

        # Emit short live WebM clusters while FFmpeg fetches only the indexed
        # source ranges needed for the selected timestamp and following audio.
        while True:
            output_chunk = await process.stdout.read(32 * 1024)
            if not output_chunk:
                break

            if not first_output_logged:
                first_output_logged = True
                write_log(
                    "INFO",
                    Database,
                    "MEDIA AUDIO TRANSCODE",
                    file.username,
                    f"First browser-playable Opus packet ready file_id={file.id} "
                    f"audio_index={audio_index} start_seconds={start_seconds:.3f}",
                )

            output_bytes += len(output_chunk)
            if cache_handle is not None:
                cache_handle.write(output_chunk)
            yield output_chunk

        return_code = await process.wait()
        stderr = await stderr_task

        if return_code != 0 or output_bytes == 0:
            detail = sanitize_sensitive_urls(
                stderr.decode("utf-8", "replace")
            ).strip()[:600]
            if not detail:
                detail = f"exit_code={return_code}, output_bytes={output_bytes}"
            write_log(
                "ERROR",
                Database,
                "MEDIA AUDIO TRANSCODE",
                file.username,
                f"Audio stream failed file_id={file.id} audio_index={audio_index} "
                f"start_seconds={start_seconds:.3f} exit_code={return_code} detail={detail!r}",
            )
            raise RuntimeError(
                "FFmpeg could not finish the selected audio stream. "
                "Check the server log for the FFmpeg diagnostic."
            )

        if cache_handle is not None and temporary_path is not None and cache_path is not None:
            cache_handle.flush()
            cache_handle.close()
            cache_handle = None
            await asyncio.to_thread(temporary_path.replace, cache_path)
            write_log(
                "INFO",
                Database,
                "MEDIA AUDIO TRANSCODE",
                file.username,
                f"Cached complete browser-compatible audio file_id={file.id} "
                f"audio_index={audio_index} channels=2 size={cache_path.stat().st_size}",
            )

    except asyncio.CancelledError:
        raise

    except Exception as error:
        write_log(
            "ERROR",
            Database,
            "MEDIA AUDIO TRANSCODE",
            file.username,
            f"Audio stream aborted file_id={file.id} audio_index={audio_index} "
            f"start_seconds={start_seconds:.3f} "
            f"error={type(error).__name__}: {sanitize_sensitive_urls(str(error))[:500]}",
        )
        raise

    finally:
        if cache_handle is not None:
            await asyncio.to_thread(cache_handle.close)

        if process is not None and process.returncode is None:
            try:
                process.kill()
            except ProcessLookupError:
                pass
            await process.wait()

        if stderr_task is not None and not stderr_task.done():
            stderr_task.cancel()
            await asyncio.gather(stderr_task, return_exceptions=True)

        if temporary_path is not None:
            temporary_path.unlink(missing_ok=True)

        server.close()
        await server.wait_closed()


async def _stream_transcoded_audio(
        file: File,
        audio_index: int,
        channels: int,
        start_seconds: float,
) -> AsyncGenerator[bytes]:
    """Stream selected audio with indexed source seeking and a short browser buffer."""

    cache_path = _audio_transcode_cache_path(file, audio_index, channels)
    if start_seconds > 0.05:
        async for output_chunk in _stream_transcoded_audio_process(
            file,
            audio_index,
            start_seconds,
            cache_path=None,
        ):
            yield output_chunk
        return

    lock = _AUDIO_TRANSCODE_LOCKS.setdefault(str(cache_path), asyncio.Lock())
    async with lock:
        if cache_path.is_file() and cache_path.stat().st_size > 0:
            handle = await asyncio.to_thread(cache_path.open, "rb")
            try:
                while chunk := await asyncio.to_thread(handle.read, 64 * 1024):
                    yield chunk
            finally:
                await asyncio.to_thread(handle.close)
            return

        async for output_chunk in _stream_transcoded_audio_process(
            file,
            audio_index,
            start_seconds,
            cache_path=cache_path,
        ):
            yield output_chunk


async def _audio_cache_file_response(
        cache_path: Path,
        request: Request,
        *,
        head_only: bool,
        content_type: str = 'audio/webm; codecs="opus"',
        filename: str = "compatible-audio.webm",
) -> Response:
    """Serve a completed Opus/WebM cache file with byte-range seeking."""

    size = cache_path.stat().st_size
    etag_source = f"{cache_path.name}:{size}:{cache_path.stat().st_mtime_ns}"
    etag = f'"{sha256(etag_source.encode("utf-8")).hexdigest()}"'
    range_header = request.headers.get("range")
    if_range = request.headers.get("if-range")

    if range_header and if_range and if_range.strip() != etag:
        range_header = None

    start = 0
    end = size - 1
    partial = False

    if range_header:
        match = re.fullmatch(r"bytes=(\d*)-(\d*)", range_header.strip())
        if match is None:
            return Response(
                status_code=416,
                headers={
                    "Content-Range": f"bytes */{size}",
                    "Accept-Ranges": "bytes",
                    "ETag": etag,
                    **_public_cors_headers(request),
                },
            )

        first, last = match.groups()
        if first:
            start = int(first)
            end = int(last) if last else size - 1
            if start >= size or end < start:
                return Response(
                    status_code=416,
                    headers={
                        "Content-Range": f"bytes */{size}",
                        "Accept-Ranges": "bytes",
                        "ETag": etag,
                        **_public_cors_headers(request),
                    },
                )
            end = min(end, size - 1)
        else:
            suffix = int(last) if last else 0
            if suffix <= 0:
                return Response(
                    status_code=416,
                    headers={
                        "Content-Range": f"bytes */{size}",
                        "Accept-Ranges": "bytes",
                        "ETag": etag,
                        **_public_cors_headers(request),
                    },
                )
            start = max(size - suffix, 0)
        partial = True

    length = end - start + 1
    headers = {
        "Accept-Ranges": "bytes",
        "Content-Type": content_type,
        "Content-Disposition": f'inline; filename="{filename}"',
        "Cache-Control": "private, max-age=3600",
        "ETag": etag,
        "Content-Length": str(length),
        "X-StoreLimitless-Audio-Cache-Ready": "1",
        "X-Content-Type-Options": "nosniff",
        "X-Accel-Buffering": "no",
        **_public_cors_headers(request),
    }
    if partial:
        headers["Content-Range"] = f"bytes {start}-{end}/{size}"

    if head_only:
        return Response(status_code=206 if partial else 200, headers=headers)

    async def read_range() -> AsyncGenerator[bytes]:
        handle = await asyncio.to_thread(cache_path.open, "rb")
        try:
            await asyncio.to_thread(handle.seek, start)
            remaining = length
            while remaining > 0:
                chunk = await asyncio.to_thread(handle.read, min(1024 * 1024, remaining))
                if not chunk:
                    break
                remaining -= len(chunk)
                yield chunk
        finally:
            await asyncio.to_thread(handle.close)

    return StreamingResponse(
        read_range(),
        status_code=206 if partial else 200,
        headers=headers,
        media_type=content_type.split(";", 1)[0],
    )


async def _public_compatible_audio_response(
        token: str,
        audio_index: int,
        channels: int,
        start_seconds: float,
        request: Request,
        *,
        head_only: bool,
) -> Response:
    """Authorize one audio conversion and stream Opus/WebM immediately as FFmpeg encodes it."""

    if audio_index < 0 or audio_index > 31:
        raise HTTPException(
            status_code=422,
            detail="Audio track index must be between 0 and 31.",
            headers=_public_cors_headers(request),
        )
    if channels != 2:
        raise HTTPException(
            status_code=422,
            detail="The browser compatibility stream uses two-channel audio.",
            headers=_public_cors_headers(request),
        )
    if not 0 <= start_seconds <= 86400:
        raise HTTPException(
            status_code=422,
            detail="Audio start time must be between 0 and 86400 seconds.",
            headers=_public_cors_headers(request),
        )

    file = await _owned_public_file(token, request)
    if not file.name.lower().endswith((".mkv", ".mka", ".mk3d")):
        raise HTTPException(
            status_code=415,
            detail="Audio compatibility conversion is currently available for Matroska files only.",
            headers=_public_cors_headers(request),
        )

    cache_path = _audio_transcode_cache_path(file, audio_index, channels)
    if start_seconds <= 0.05 and cache_path.is_file() and cache_path.stat().st_size > 0:
        return await _audio_cache_file_response(
            cache_path,
            request,
            head_only=head_only,
        )

    if head_only:
        return Response(
            status_code=200,
            headers={
                "Accept-Ranges": "none",
                "Content-Type": 'audio/webm; codecs="opus"',
                "Cache-Control": "private, no-store",
                "X-StoreLimitless-Audio-Cache-Ready": "0",
                "X-Content-Type-Options": "nosniff",
                **_public_cors_headers(request),
            },
        )

    async def response_body() -> AsyncGenerator[bytes]:
        async for chunk in _stream_transcoded_audio(
            file,
            audio_index,
            channels,
            start_seconds,
        ):
            yield chunk

    return StreamingResponse(
        response_body(),
        status_code=200,
        headers={
            "Accept-Ranges": "none",
            "Content-Type": 'audio/webm; codecs="opus"',
            "Content-Disposition": 'inline; filename="compatible-audio.webm"',
            "Cache-Control": "private, no-store, no-transform",
            "X-StoreLimitless-Audio-Cache-Ready": "0",
            "X-Content-Type-Options": "nosniff",
            "X-Accel-Buffering": "no",
            **_public_cors_headers(request),
        },
        media_type="audio/webm",
    )


@router.post("/stream/{token}/audio/{audio_index}/segments/{segment_index}/prepare")
async def prepare_private_audio_segment(
        token: str,
        audio_index: int,
        segment_index: int,
        request: Request,
) -> JSONResponse:
    """Queue only one bounded source-time audio segment for background demuxing."""

    if audio_index < 0 or audio_index > 31 or segment_index < 0 or segment_index > 100000:
        raise HTTPException(status_code=422, detail="Invalid audio track or segment index.", headers=_public_cors_headers(request))

    file = await _owned_public_file(token, request)
    if not file.name.lower().endswith((".mkv", ".mka", ".mk3d")):
        raise HTTPException(status_code=415, detail="Audio segment preparation requires a Matroska file.", headers=_public_cors_headers(request))

    try:
        state = await _start_audio_segment_prepare(file, audio_index, segment_index)
    except ValueError as error:
        raise HTTPException(status_code=422, detail=str(error), headers=_public_cors_headers(request)) from error
    return JSONResponse(state, status_code=202 if state["status"] != "ready" else 200, headers=_public_cors_headers(request))


@router.get("/stream/{token}/audio/{audio_index}/segments/{segment_index}/status")
async def private_audio_segment_status(
        token: str,
        audio_index: int,
        segment_index: int,
        request: Request,
) -> JSONResponse:
    """Return whether one requested audio time window is queued, preparing or ready."""

    if audio_index < 0 or audio_index > 31 or segment_index < 0 or segment_index > 100000:
        raise HTTPException(status_code=422, detail="Invalid audio track or segment index.", headers=_public_cors_headers(request))

    file = await _owned_public_file(token, request)
    state = await _audio_segment_status(file, audio_index, segment_index)
    return JSONResponse(state, headers=_public_cors_headers(request))


async def _audio_segment_response(
        token: str,
        audio_index: int,
        segment_index: int,
        request: Request,
        *,
        head_only: bool,
) -> Response:
    """Serve one completed fMP4 audio segment with byte-range support."""

    if audio_index < 0 or audio_index > 31 or segment_index < 0 or segment_index > 100000:
        raise HTTPException(status_code=422, detail="Invalid audio track or segment index.", headers=_public_cors_headers(request))

    file = await _owned_public_file(token, request)
    if not file.name.lower().endswith((".mkv", ".mka", ".mk3d")):
        raise HTTPException(status_code=415, detail="Audio segments are available for Matroska files only.", headers=_public_cors_headers(request))

    cache_path = _audio_segment_cache_path(file, audio_index, segment_index)
    if not cache_path.is_file() or cache_path.stat().st_size <= 0:
        state = await _audio_segment_status(file, audio_index, segment_index)
        return JSONResponse(
            {"detail": "The requested audio segment is not ready yet.", **state},
            status_code=425,
            headers={**_public_cors_headers(request), "Retry-After": "1"},
        )

    return await _audio_cache_file_response(
        cache_path,
        request,
        head_only=head_only,
        content_type='audio/mp4; codecs="mp4a.40.2"',
        filename=f"audio-segment-{segment_index}.mp4",
    )


@router.get("/stream/{token}/audio/{audio_index}/segments/{segment_index}")
async def get_private_audio_segment(
        token: str,
        audio_index: int,
        segment_index: int,
        request: Request,
) -> Response:
    """Download one completed audio time window for MediaSource append."""

    return await _audio_segment_response(token, audio_index, segment_index, request, head_only=False)


@router.head("/stream/{token}/audio/{audio_index}/segments/{segment_index}")
async def head_private_audio_segment(
        token: str,
        audio_index: int,
        segment_index: int,
        request: Request,
) -> Response:
    """Return metadata for one completed audio segment without reading its body."""

    return await _audio_segment_response(token, audio_index, segment_index, request, head_only=True)


@router.get("/stream/{token}/audio/{audio_index}")
async def public_stream_compatible_audio(
        token: str,
        audio_index: int,
        request: Request,
        channels: int = Query(default=2, ge=2, le=2),
        start: float = Query(default=0.0, ge=0.0, le=86400.0),
) -> Response:
    """Transcode one Matroska audio stream to Opus/WebM and stream output immediately."""

    return await _public_compatible_audio_response(
        token,
        audio_index,
        channels,
        start,
        request,
        head_only=False,
    )


@router.head("/stream/{token}/audio/{audio_index}")
async def public_stream_compatible_audio_head(
        token: str,
        audio_index: int,
        request: Request,
        channels: int = Query(default=2, ge=2, le=2),
        start: float = Query(default=0.0, ge=0.0, le=86400.0),
) -> Response:
    """Return audio MIME/cache status without triggering a potentially long conversion."""

    return await _public_compatible_audio_response(
        token,
        audio_index,
        channels,
        start,
        request,
        head_only=True,
    )


@router.get("/download/{token}")
async def public_download(token: str, request: Request) -> Response:
    """Download an attachment with byte ranges, validators, and resumable transfers."""

    file = await _owned_public_file(token, request)
    return await _file_response(file, request, attachment=True)


@router.head("/download/{token}")
async def public_download_head(token: str, request: Request) -> Response:
    """Expose file length and range validators for download managers before transfer."""

    file = await _owned_public_file(token, request)
    return await _file_response(file, request, attachment=True, head_only=True)


def _safe_zip_download_filename(value: str | None) -> str:
    """Normalize a user-supplied archive filename for a safe Content-Disposition header."""

    filename = unicodedata.normalize("NFC", str(value or "")).strip()
    # Accept a filename, not a path. Strip directories and replace characters that
    # are unsafe or invalid in common filesystems and HTTP header values.
    filename = filename.replace("\\", "/").split("/")[-1]
    filename = re.sub(r'[\x00-\x1f\x7f<>:"|?*]+', "_", filename).strip(" .")
    if not filename or filename in {".", ".."}:
        filename = "StoreLimitless-files"
    if not filename.lower().endswith(".zip"):
        filename += ".zip"
    # Keep Content-Disposition comfortably within common header limits.
    if len(filename) > 150:
        stem = filename[:-4] if filename.lower().endswith(".zip") else filename
        filename = f"{stem[:146]}.zip"
    return filename


# ZIP downloads retain only small CRC32 metadata. The archive itself is never
# assembled or written to disk: virtual byte offsets are mapped directly to
# source-file byte ranges by VirtualZip64Archive.
ZIP_CRC_CACHE_TTL_SECONDS = 6 * 60 * 60
_ZIP_CRC_MEMORY: dict[str, tuple[int, int]] = {}
_ZIP_CRC_LOCKS: dict[str, asyncio.Lock] = {}


def _zip_range_headers(
        range_header: str | None,
        if_range: str | None,
        etag: str,
        total: int,
) -> tuple[int, int, bool] | None:
    """Resolve one HTTP byte range. Return None when the range is invalid."""

    if range_header and if_range and if_range.strip() != etag:
        range_header = None

    if not range_header:
        return 0, total - 1, False

    match = re.fullmatch(r"bytes=(\d*)-(\d*)", range_header.strip())
    if match is None or "," in range_header:
        return None

    first, last = match.groups()
    if first:
        start = int(first)
        end = int(last) if last else total - 1
        if start >= total or end < start:
            return None
        return start, min(end, total - 1), True

    suffix_length = int(last or 0)
    if suffix_length <= 0:
        return None
    return max(0, total - suffix_length), total - 1, True


def _zip_crc_key(archive_key: str, entry_index: int) -> str:
    """Build a Redis key for one checksum within an immutable archive snapshot."""

    return f"storelimitless:zip-crc:{archive_key}:{entry_index}"


async def _read_zip_crc_cache(cache_key: str) -> int | None:
    """Read a small CRC32 value from the process cache or Redis."""

    now = int(time.time())
    memory_value = _ZIP_CRC_MEMORY.get(cache_key)
    if memory_value is not None:
        checksum, expires_at = memory_value
        if expires_at > now:
            return checksum
        _ZIP_CRC_MEMORY.pop(cache_key, None)

    try:
        cached = await Redis.get_json(cache_key)
    except Exception as error:
        write_log(
            "WARNING",
            Database,
            "ZIP CRC CACHE",
            "server",
            f"CRC cache read failed error={type(error).__name__}: {sanitize_sensitive_urls(str(error))[:180]}",
        )
        return None

    if isinstance(cached, int) and not isinstance(cached, bool) and 0 <= cached <= 0xFFFFFFFF:
        _ZIP_CRC_MEMORY[cache_key] = (cached, now + ZIP_CRC_CACHE_TTL_SECONDS)
        return cached
    return None


async def _write_zip_crc_cache(cache_key: str, checksum: int, expires_at: int) -> None:
    """Persist only a four-byte checksum value; never persist generated ZIP bytes."""

    ttl = max(1, min(ZIP_CRC_CACHE_TTL_SECONDS, expires_at - int(time.time())))
    normalized = int(checksum) & 0xFFFFFFFF
    _ZIP_CRC_MEMORY[cache_key] = (normalized, int(time.time()) + ttl)

    # Bound the tiny process-local fast cache even if many distinct archives are used.
    if len(_ZIP_CRC_MEMORY) > 20000:
        now = int(time.time())
        expired = [key for key, (_, expiry) in _ZIP_CRC_MEMORY.items() if expiry <= now]
        for key in expired[:10000]:
            _ZIP_CRC_MEMORY.pop(key, None)

    try:
        await Redis.set_json(cache_key, normalized, ex=ttl)
    except Exception as error:
        write_log(
            "WARNING",
            Database,
            "ZIP CRC CACHE",
            "server",
            f"CRC cache write failed error={type(error).__name__}: {sanitize_sensitive_urls(str(error))[:180]}",
        )


async def _virtual_zip_response(
        entries: list[ZipStreamEntry],
        archive: VirtualZip64Archive,
        entry_files: dict[int, File],
        archive_key: str,
        archive_etag: str,
        expires_at: int,
        request: Request,
        filename: str,
) -> Response:
    """Serve a ZIP as a virtual byte sequence with HTTP range and resume support."""

    selected_range = _zip_range_headers(
        request.headers.get("range"),
        request.headers.get("if-range"),
        archive_etag,
        archive.length,
    )
    if selected_range is None:
        return Response(status_code=416, headers={
            "Content-Range": f"bytes */{archive.length}",
            "Accept-Ranges": "bytes",
            "ETag": archive_etag,
            "Content-Length": "0",
            **_public_cors_headers(request),
        })

    range_start, range_end, partial = selected_range
    response_length = range_end - range_start + 1
    is_full_archive_stream = range_start == 0 and range_end == archive.length - 1
    headers = {
        "Content-Disposition": _content_disposition(_safe_zip_download_filename(filename), attachment=True),
        # Keep this media type so Cloudflare Tunnel treats the response as live streaming.
        "Content-Type": "text/event-stream",
        "Cache-Control": "private, no-store, no-cache, must-revalidate, no-transform",
        "Accept-Ranges": "bytes",
        "ETag": archive_etag,
        "X-Content-Type-Options": "nosniff",
        "X-Accel-Buffering": "no",
        "Referrer-Policy": "no-referrer",
        **_public_cors_headers(request),
    }
    # Bounded byte ranges have a deterministic body length and must retain it for
    # resume/download managers. A complete streaming GET deliberately omits this
    # header: if a large source read or client connection ends early, the server
    # must not turn that interruption into an ASGI Content-Length mismatch error.
    # HEAD still advertises the exact virtual archive size without sending a body.
    if request.method == "HEAD" or not is_full_archive_stream:
        headers["Content-Length"] = str(response_length)

    if partial:
        headers["Content-Range"] = f"bytes {range_start}-{range_end}/{archive.length}"

    if request.method == "HEAD":
        return Response(status_code=206 if partial else 200, headers=headers, media_type="text/event-stream")

    async def get_crc32(entry_index: int, entry: ZipStreamEntry) -> int:
        """Return a cached CRC, calculating it from the original file only when required."""

        cache_key = _zip_crc_key(archive_key, entry_index)
        cached = await _read_zip_crc_cache(cache_key)
        if cached is not None:
            return cached

        lock = _ZIP_CRC_LOCKS.setdefault(cache_key, asyncio.Lock())
        async with lock:
            cached = await _read_zip_crc_cache(cache_key)
            if cached is not None:
                return cached

            file = entry_files.get(entry_index)
            if file is None:
                return 0

            try:
                source = await Stream.prepare(file)
                checksum = 0
                async for chunk in source.stream():
                    checksum = zlib.crc32(chunk, checksum)
                checksum &= 0xFFFFFFFF
            except (OSError, ValueError) as error:
                raise OSError(f'Cannot calculate ZIP checksum for "{file.name}": {error}') from error

            await _write_zip_crc_cache(cache_key, checksum, expires_at)
            return checksum

    async def cache_streamed_crc(entry_index: int, entry: ZipStreamEntry, checksum: int) -> None:
        """Cache checksums as a normal forward-only download finishes each file."""

        if entry_index in entry_files:
            await _write_zip_crc_cache(
                _zip_crc_key(archive_key, entry_index),
                checksum,
                expires_at,
            )

    if range_start == 0 and range_end == archive.length - 1:
        # A full GET is naturally sequential. Compute CRCs during transfer rather
        # than pre-reading every source file before sending the first byte.
        body = stream_zip64(entries, on_crc32=cache_streamed_crc)
    else:
        body = archive.stream_range(range_start, range_end, get_crc32)

    return StreamingResponse(
        body,
        status_code=206 if partial else 200,
        headers=headers,
        media_type="text/event-stream",
    )




async def _stream_zip_file(file: File) -> AsyncGenerator[bytes]:
    """Read a complete file sequentially for the initial forward-only ZIP response."""

    try:
        source = await Stream.prepare(file)
    except (OSError, ValueError) as error:
        write_log(
            "ERROR",
            Database,
            "ZIP DOWNLOAD",
            file.username,
            f"Entry preparation failed file_id={file.id} name={file.name!r} "
            f"error={type(error).__name__}: {sanitize_sensitive_urls(str(error))[:250]}",
        )
        raise OSError(f'Cannot read "{file.name}": {error}') from error

    try:
        async for chunk in source.stream():
            yield chunk
    except (OSError, ValueError) as error:
        raise OSError(f'Cannot read "{file.name}": {error}') from error


async def _stream_zip_file_range(file: File, start: int, end: int) -> AsyncGenerator[bytes]:
    """Read only one inclusive byte range from the original stored file."""

    try:
        source = await Stream.prepare(file, f"bytes={start}-{end}")
    except (OSError, ValueError) as error:
        raise OSError(f'Cannot prepare byte range for "{file.name}": {error}') from error

    try:
        async for chunk in source.stream():
            yield chunk
    except (OSError, ValueError) as error:
        raise OSError(f'Cannot read byte range for "{file.name}": {error}') from error


def _append_zip_file_entry(
        entries: list[ZipStreamEntry],
        entry_files: dict[int, File],
        name: str,
        file: File,
) -> None:
    """Add one reusable file entry and retain its source record for checksum calculation."""

    size = max(0, int(file.size or 0))
    entry = ZipStreamEntry(
        name=name,
        source=None if size == 0 else _stream_zip_file(file),
        size=size,
        range_source=(
            (lambda start, end, source_file=file: _stream_zip_file_range(source_file, start, end))
            if size > 0 else None
        ),
    )
    entry_index = len(entries)
    entries.append(entry)
    if size > 0:
        entry_files[entry_index] = file


def _record_zip_file_identity(archive_identity: list[dict[str, object]], entry_name: str, file: File) -> None:
    """Track file metadata that must stay stable across byte-range resume requests."""

    archive_identity.append({
        "kind": "file",
        "name": entry_name,
        "id": file.id,
        "size": max(0, int(file.size or 0)),
        "modified_at": file.modified_at.isoformat(),
        "links": file.links,
    })


async def _serve_virtual_zip(
        entries: list[ZipStreamEntry],
        entry_files: dict[int, File],
        archive_identity: list[dict[str, object]],
        expires_at: int,
        request: Request,
        filename: str,
        username: str,
) -> Response:
    """Create a virtual ZIP layout and serve it without staging the archive."""

    if not entries:
        raise HTTPException(
            status_code=422,
            detail="The selected items do not contain any active files or folders",
            headers=_public_cors_headers(request),
        )
    if len(entries) > 10000:
        raise HTTPException(
            status_code=413,
            detail="This selection contains too many ZIP entries (maximum 10,000)",
            headers=_public_cors_headers(request),
        )

    try:
        archive = VirtualZip64Archive(entries)
    except (TypeError, ValueError, AssertionError) as error:
        raise HTTPException(
            status_code=422,
            detail=f"Could not prepare the ZIP layout: {error}",
            headers=_public_cors_headers(request),
        ) from error

    archive_etag = '"' + sha256(
        json.dumps(archive_identity, ensure_ascii=False, sort_keys=True, separators=(",", ":")).encode("utf-8")
    ).hexdigest() + '"'
    archive_key = sha256(archive_etag.encode("utf-8")).hexdigest()

    write_log(
        "INFO",
        Database,
        "ZIP DOWNLOAD",
        username,
        f"Serving virtual ZIP entries={len(entries)} bytes={archive.length} "
        f"source_files={len(entry_files)} disk_staging=false",
    )
    return await _virtual_zip_response(
        entries,
        archive,
        entry_files,
        archive_key,
        archive_etag,
        expires_at,
        request,
        filename,
    )


def _public_folder_zip_records_sync(
        share_id: str,
) -> tuple[Directory, list[Directory], list[File]] | None:
    """Load an active public folder tree and its file metadata directly from PostgreSQL."""

    if not re.fullmatch(r"[0-9a-f]{32}", share_id):
        return None

    link = resolve_public_directory_share_id(share_id)
    if link is None:
        return None

    username = str(link["username"])
    directory_id = int(link["directory_id"])
    with POOL.connection() as connection:
        root_row = connection.execute(
            """
            SELECT id, path, modified_at, deleted_at, public_slug, username
            FROM directories
            WHERE id = %s AND username = %s AND deleted_at IS NULL
            LIMIT 1;
            """,
            (directory_id, username),
        ).fetchone()
        if root_row is None:
            return None

        root_path = Path(str(root_row["path"]))
        directory_rows = connection.execute(
            """
            SELECT id, path, modified_at, deleted_at, public_slug, username
            FROM directories
            WHERE username = %s AND deleted_at IS NULL;
            """,
            (username,),
        ).fetchall()

        active_paths = {str(Path(str(row["path"]))) for row in directory_rows}
        ancestor = root_path.parent
        while ancestor != Path("/") and ancestor != ancestor.parent:
            if str(ancestor) not in active_paths:
                return None
            if ancestor == Path("/home"):
                break
            ancestor = ancestor.parent

        valid_rows: dict[str, dict[str, object]] = {str(root_path): root_row}
        for row in sorted(directory_rows, key=lambda item: len(Path(str(item["path"])).parts)):
            candidate_path = Path(str(row["path"]))
            if int(row["id"]) == directory_id:
                continue
            try:
                relative = candidate_path.relative_to(root_path)
            except ValueError:
                continue
            if relative == Path(".") or str(candidate_path.parent) not in valid_rows:
                continue
            valid_rows[str(candidate_path)] = row

        directory_ids = [int(row["id"]) for row in valid_rows.values()]
        file_rows = connection.execute(
            """
            SELECT id, directory_id, name, type, size, modified_at,
                   links, deleted_at, username, public_slug
            FROM files
            WHERE username = %s
              AND directory_id = ANY(%s)
              AND deleted_at IS NULL
              AND name NOT IN (%s, %s)
            ORDER BY lower(name), id;
            """,
            (username, directory_ids, SYSTEM_CLIPBOARD_FILE_NAME, ".__folder__"),
        ).fetchall()

    root = Directory(
        id=int(root_row["id"]),
        path=root_path,
        modified_at=root_row["modified_at"],
        deleted_at=None,
        public_slug=str(root_row["public_slug"]),
        username=username,
    )
    descendants = [
        Directory(
            id=int(row["id"]),
            path=Path(str(row["path"])),
            modified_at=row["modified_at"],
            deleted_at=None,
            public_slug=str(row["public_slug"]),
            username=username,
        )
        for path_key, row in valid_rows.items()
        if path_key != str(root_path)
    ]

    files: list[File] = []
    for row in file_rows:
        raw_links = row["links"] or []
        links = [
            (str(pair[0]), str(pair[1]) if len(pair) > 1 and pair[1] is not None else None)
            for pair in raw_links
            if isinstance(pair, (list, tuple)) and pair
        ]
        files.append(File(
            id=int(row["id"]),
            directory_id=int(row["directory_id"]),
            name=str(row["name"]),
            type=str(row["type"] or "application/octet-stream"),
            size=max(0, int(row["size"] or 0)),
            modified_at=row["modified_at"],
            deleted_at=None,
            links=links,
            username=username,
            public_slug=str(row["public_slug"]),
        ))

    return root, descendants, files


@router.post("/download-zip/folder/{share_id}/selection")
async def public_folder_selection_zip_link(share_id: str, request: Request) -> JSONResponse:
    """Create a short-lived ZIP link for selected items inside one public shared folder."""

    try:
        selection = await request.json()
    except (ValueError, TypeError) as error:
        raise HTTPException(
            status_code=422,
            detail="A valid JSON selection is required",
            headers=_public_cors_headers(request),
        ) from error

    if not isinstance(selection, dict):
        raise HTTPException(status_code=422, detail="Invalid ZIP selection", headers=_public_cors_headers(request))

    file_share_ids = selection.get("file_share_ids", [])
    folder_share_ids = selection.get("folder_share_ids", [])
    if not isinstance(file_share_ids, list) or not isinstance(folder_share_ids, list):
        raise HTTPException(status_code=422, detail="File and folder selections must be lists", headers=_public_cors_headers(request))

    selected_count = len(file_share_ids) + len(folder_share_ids)
    if selected_count < 1 or selected_count > 500:
        raise HTTPException(
            status_code=422,
            detail="Select between 1 and 500 files and folders to download as a ZIP",
            headers=_public_cors_headers(request),
        )

    for share_ids in (file_share_ids, folder_share_ids):
        if any(not isinstance(value, str) or not re.fullmatch(r"[0-9a-f]{32}", value) for value in share_ids):
            raise HTTPException(status_code=422, detail="Invalid public item identifier", headers=_public_cors_headers(request))
        if len(set(share_ids)) != len(share_ids):
            raise HTTPException(status_code=422, detail="Duplicate selected items are not allowed", headers=_public_cors_headers(request))

    records = await asyncio.to_thread(_public_folder_zip_records_sync, share_id)
    if records is None:
        raise HTTPException(
            status_code=404,
            detail="Public folder not found",
            headers=_public_cors_headers(request),
        )

    root, descendants, files = records
    files_by_share_id = {
        str(file.public_slug): file
        for file in files
        if file.public_slug
    }
    folders_by_share_id = {
        str(folder.public_slug): folder
        for folder in descendants
        if folder.public_slug
    }

    selected_files = [files_by_share_id[value] for value in file_share_ids if value in files_by_share_id]
    selected_folders = [folders_by_share_id[value] for value in folder_share_ids if value in folders_by_share_id]
    if len(selected_files) != len(file_share_ids) or len(selected_folders) != len(folder_share_ids):
        raise HTTPException(
            status_code=404,
            detail="One or more selected items are outside this shared folder or are no longer available",
            headers=_public_cors_headers(request),
        )

    token = create_public_zip_token(
        [int(file.id) for file in selected_files if file.id is not None],
        root.username,
        folder_ids=[int(folder.id) for folder in selected_folders if folder.id is not None],
        expires_in=15 * 60,
    )
    write_log(
        "INFO",
        Database,
        "PUBLIC ZIP LINK",
        root.username,
        f"Created public selection ZIP link files={len(selected_files)} folders={len(selected_folders)}",
    )
    return JSONResponse(
        {"public_token": token, "expires_in": 15 * 60},
        headers={**_public_cors_headers(request), "Cache-Control": "private, no-store"},
    )


@router.head("/download-zip/folder/{share_id}")
@router.get("/download-zip/folder/{share_id}")
async def public_folder_zip_download(
        share_id: str,
        request: Request,
        filename: str | None = Query(default=None, max_length=180),
) -> Response:
    """Download a shared folder as a virtual ZIP without authentication or archive staging."""

    records = await asyncio.to_thread(_public_folder_zip_records_sync, share_id)
    if records is None:
        raise HTTPException(
            status_code=404,
            detail="Public folder not found",
            headers=_public_cors_headers(request),
        )

    root, descendants, files = records
    root_path = Path(root.path)
    root_name = root_path.name or "shared-folder"
    entries: list[ZipStreamEntry] = [
        ZipStreamEntry(name=f"{root_name}/", source=None, size=0)
    ]
    entry_files: dict[int, File] = {}
    archive_identity: list[dict[str, object]] = [{
        "kind": "directory",
        "id": root.id,
        "path": str(root_path),
        "modified_at": root.modified_at.isoformat(),
        "entry_name": f"{root_name}/",
    }]

    directory_path_by_id = {
        int(item.id): Path(item.path)
        for item in descendants
        if item.id is not None
    }
    if root.id is not None:
        directory_path_by_id[int(root.id)] = root_path

    for directory in sorted(
        descendants,
        key=lambda item: (len(Path(item.path).parts), str(item.path).casefold()),
    ):
        relative = Path(directory.path).relative_to(root_path)
        if not relative.parts:
            continue
        entry_name = f"{root_name}/{relative.as_posix().rstrip('/')}/"
        entries.append(ZipStreamEntry(name=entry_name, source=None, size=0))
        archive_identity.append({
            "kind": "directory",
            "id": directory.id,
            "path": str(directory.path),
            "modified_at": directory.modified_at.isoformat(),
            "entry_name": entry_name,
        })

    for file in files:
        parent_path = directory_path_by_id.get(int(file.directory_id))
        if parent_path is None or not parent_path.is_relative_to(root_path):
            continue
        relative_parent = parent_path.relative_to(root_path)
        file_name = Path(str(file.name).replace("\\", "/")).name or "download"
        entry_name = "/".join([root_name, *relative_parent.parts, file_name])
        _record_zip_file_identity(archive_identity, entry_name, file)
        _append_zip_file_entry(entries, entry_files, entry_name, file)

    expires_at = int(time.time()) + ZIP_CRC_CACHE_TTL_SECONDS
    archive_filename = filename or f"{root_name}.zip"
    return await _serve_virtual_zip(
        entries,
        entry_files,
        archive_identity,
        expires_at,
        request,
        archive_filename,
        root.username,
    )


@router.head("/download-zip/{token}")
@router.get("/download-zip/{token}")
async def public_zip_download(
        token: str,
        request: Request,
        filename: str = Query(default="StoreLimitless-files.zip", max_length=180),
) -> Response:
    """Serve selected files/folders as a virtual ZIP64 byte sequence without disk staging."""

    try:
        payload = verify_public_zip_token(token)
    except ValueError as error:
        raise HTTPException(
            status_code=404,
            detail="Invalid or expired ZIP download link",
            headers=_public_cors_headers(request),
        ) from error

    await _ensure_private_link_session_active(payload, request)

    username = cast("str", payload["username"])
    file_ids = cast("list[int]", payload.get("file_ids", []))
    folder_ids = cast("list[int]", payload.get("folder_ids", []))
    expires_at = int(payload.get("exp") or (int(time.time()) + ZIP_CRC_CACHE_TTL_SECONDS))

    all_directories = await Directory.get_all(username)
    # Internal marker records are not user files and must never enter a public archive.
    all_files = [
        file for file in await File.get_all(username)
        if file.name != ".__folder__"
    ]
    directories_by_id = {
        int(directory.id): directory
        for directory in all_directories
        if directory.id is not None and directory.username == username
    }
    directory_path_by_id = {
        int(directory.id): Path(directory.path)
        for directory in all_directories
        if directory.id is not None and directory.username == username
    }

    selected_files: list[File] = []
    for file_id in file_ids:
        file = await File.get(username, fid=file_id)
        if file is None or file.username != username or file.name == ".__folder__":
            raise HTTPException(
                status_code=404,
                detail="One or more selected files are no longer available",
                headers=_public_cors_headers(request),
            )
        selected_files.append(file)

    selected_folders: list[Directory] = []
    for folder_id in folder_ids:
        folder = directories_by_id.get(folder_id)
        if folder is None or folder.username != username:
            raise HTTPException(
                status_code=404,
                detail="One or more selected folders are no longer available",
                headers=_public_cors_headers(request),
            )
        if Path(folder.path) == Path("/home"):
            raise HTTPException(
                status_code=400,
                detail="The home root cannot be downloaded as a folder",
                headers=_public_cors_headers(request),
            )
        selected_folders.append(folder)

    # If both a parent and its child are selected, archive only the parent.
    selected_folders.sort(key=lambda folder: (len(Path(folder.path).parts), str(folder.path).casefold()))
    folder_roots: list[Directory] = []
    folder_root_paths: list[Path] = []
    for folder in selected_folders:
        folder_path = Path(folder.path)
        if any(folder_path == root or folder_path.is_relative_to(root) for root in folder_root_paths):
            continue
        folder_roots.append(folder)
        folder_root_paths.append(folder_path)

    entries: list[ZipStreamEntry] = []
    entry_files: dict[int, File] = {}
    archive_identity: list[dict[str, object]] = []
    used_root_names: set[str] = set()

    def unique_root_name(value: str) -> str:
        base = str(value or "").strip().strip(". ") or "folder"
        candidate = base
        suffix = 1
        while candidate.casefold() in used_root_names:
            candidate = f"{base} ({suffix})"
            suffix += 1
        used_root_names.add(candidate.casefold())
        return candidate

    for folder in folder_roots:
        root_path = Path(folder.path)
        root_name = unique_root_name(root_path.name)
        root_entry_name = f"{root_name}/"
        entries.append(ZipStreamEntry(name=root_entry_name, source=None, size=0))
        archive_identity.append({
            "kind": "directory",
            "id": folder.id,
            "path": str(root_path),
            "modified_at": folder.modified_at.isoformat(),
            "entry_name": root_entry_name,
        })

        descendant_directories = sorted(
            (
                directory for directory in all_directories
                if directory.id != folder.id
                and directory.username == username
                and Path(directory.path).is_relative_to(root_path)
            ),
            key=lambda directory: (len(Path(directory.path).parts), str(directory.path).casefold()),
        )
        for directory in descendant_directories:
            relative = Path(directory.path).relative_to(root_path)
            if not relative.parts:
                continue
            entry_name = f"{root_name}/{relative.as_posix().rstrip('/')}/"
            entries.append(ZipStreamEntry(name=entry_name, source=None, size=0))
            archive_identity.append({
                "kind": "directory",
                "id": directory.id,
                "path": str(directory.path),
                "modified_at": directory.modified_at.isoformat(),
                "entry_name": entry_name,
            })

        for file in all_files:
            parent_path = directory_path_by_id.get(int(file.directory_id))
            if parent_path is None or file.username != username or not parent_path.is_relative_to(root_path):
                continue
            relative_parent = parent_path.relative_to(root_path)
            file_name = Path(str(file.name).replace("\\", "/")).name or "download"
            entry_name = "/".join([root_name, *relative_parent.parts, file_name])
            _record_zip_file_identity(archive_identity, entry_name, file)
            _append_zip_file_entry(entries, entry_files, entry_name, file)

    for file in selected_files:
        parent_path = directory_path_by_id.get(int(file.directory_id))
        if parent_path is not None and any(
                parent_path == root or parent_path.is_relative_to(root)
                for root in folder_root_paths
        ):
            continue

        file_name = Path(str(file.name).replace("\\", "/")).name or "download"
        _record_zip_file_identity(archive_identity, file_name, file)
        _append_zip_file_entry(entries, entry_files, file_name, file)

    return await _serve_virtual_zip(
        entries,
        entry_files,
        archive_identity,
        expires_at,
        request,
        filename,
        username,
    )
