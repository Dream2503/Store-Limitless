"""Public readiness, upload status, and public file-stream endpoints."""

from __future__ import annotations

import asyncio
import json
import re
import shutil
import time
import unicodedata
from dataclasses import dataclass, field
from hashlib import sha256
from pathlib import Path
from typing import cast
from collections.abc import AsyncGenerator
from urllib.parse import quote

from fastapi import APIRouter, Depends, HTTPException, Query, Request
from fastapi.responses import JSONResponse, Response, StreamingResponse

from backend.database.connection import POOL
from backend.database.models import Directory, File, User
from backend.database.models.file import SYSTEM_CLIPBOARD_FILE_NAME
from backend.database.redis_server import Redis
from backend.server.jwt_handler import get_current_user
from backend.server.security import resolve_public_directory_share_id, resolve_public_share_id, verify_public_stream_token, verify_public_zip_token
from backend.server.zip_stream import ZipStreamEntry, stream_zip64, zip64_stored_content_length
from core.config import TRANSFER_PATH
from core.data_center import Database
from core.stream import Stream
from core.utils import JsonObject, get_file_mime_type, sanitize_sensitive_urls, write_log
from core.utils.discord_ import Discord
from core.utils.progress import Progress
from .upload_state import get_upload_job_metadata

router: APIRouter = APIRouter()


@router.get("/ready")
async def ready() -> JSONResponse:
    """Report whether the Discord-backed data center is ready."""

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
        "Access-Control-Allow-Methods": "GET, HEAD, OPTIONS",
        "Access-Control-Allow-Headers": "Authorization, Content-Type, Range, If-Range, If-None-Match, If-Modified-Since, Accept, Origin, X-Requested-With",
        "Access-Control-Expose-Headers": "Content-Range, Accept-Ranges, Content-Length, Content-Disposition, ETag",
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

    # Inline media players commonly cancel an initial full-file 200 response after
    # reading only the metadata. Do not advertise a full-body Content-Length for
    # that response, or the browser reports a content-length mismatch on a normal
    # preload/seek cancellation. Explicit byte ranges remain length-delimited, and
    # attachment downloads retain Content-Length for download progress/resume.
    if partial or attachment or head_only:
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


# ZIP archives are staged as they are streamed to the browser. The independent
# builder keeps running if a tunnel/client connection is cancelled, so a later
# Range request can seek directly to the requested byte instead of rebuilding
# the preceding gigabytes of ZIP output.
ZIP_CACHE_DIR = TRANSFER_PATH / "zip_downloads"
ZIP_CACHE_TTL_SECONDS = 6 * 60 * 60
ZIP_CACHE_RESERVE_BYTES = 512 * 1024 * 1024
ZIP_CACHE_READ_CHUNK_BYTES = 4 * 1024 * 1024


@dataclass(slots=True)
class _ZipArchiveState:
    path: Path
    archive_length: int
    etag: str
    expires_at: int
    condition: asyncio.Condition = field(default_factory=asyncio.Condition)
    bytes_written: int = 0
    completed: bool = False
    error: Exception | None = None
    task: asyncio.Task[None] | None = None
    readers: int = 0


_ZIP_ARCHIVES: dict[str, _ZipArchiveState] = {}
_ZIP_ARCHIVE_CREATE_LOCK = asyncio.Lock()


def _write_zip_chunk(output, chunk: bytes) -> None:
    """Write and flush one staged ZIP chunk so range readers can consume it."""

    output.write(chunk)
    output.flush()


def _read_zip_chunk(source, offset: int, length: int) -> bytes:
    """Read one requested archive range from its exact file offset."""

    source.seek(offset)
    return source.read(length)


async def _build_staged_zip_archive(state: _ZipArchiveState, entries: list[ZipStreamEntry]) -> None:
    """Build one archive independently of any individual HTTP response."""

    started_at = time.monotonic()
    try:
        state.path.parent.mkdir(parents=True, exist_ok=True)
        with state.path.open("wb") as output:
            async for chunk in stream_zip64(entries):
                if not chunk:
                    continue
                await asyncio.to_thread(_write_zip_chunk, output, chunk)
                async with state.condition:
                    state.bytes_written += len(chunk)
                    state.condition.notify_all()

        if state.bytes_written != state.archive_length:
            raise OSError(
                f"ZIP writer produced {state.bytes_written} bytes; expected {state.archive_length}"
            )

        async with state.condition:
            state.completed = True
            state.condition.notify_all()

        write_log(
            "INFO",
            Database,
            "ZIP DOWNLOAD",
            "server",
            f"ZIP archive staged bytes={state.bytes_written} expected={state.archive_length} "
            f"duration={time.monotonic() - started_at:.1f}s path={state.path.name}",
        )
    except asyncio.CancelledError:
        state.error = RuntimeError("ZIP archive staging expired")
        async with state.condition:
            state.condition.notify_all()
        raise
    except Exception as error:
        state.error = error
        write_log(
            "ERROR",
            Database,
            "ZIP DOWNLOAD",
            "server",
            f"ZIP archive staging failed bytes={state.bytes_written} expected={state.archive_length} "
            f"error={type(error).__name__}: {sanitize_sensitive_urls(str(error))[:300]}",
        )
        async with state.condition:
            state.condition.notify_all()


async def _stream_staged_zip_range(
        state: _ZipArchiveState,
        range_start: int,
        range_end: int,
) -> AsyncGenerator[bytes]:
    """Serve bytes as soon as they are staged, waiting safely for the writer."""

    state.readers += 1
    position = range_start
    try:
        # The first GET can reach the reader before the background builder has
        # opened its output file. Wait for file creation (or a builder failure)
        # rather than failing the download with FileNotFoundError.
        async with state.condition:
            await state.condition.wait_for(
                lambda: state.path.exists() or state.completed or state.error is not None
            )
        if state.error is not None and not state.path.exists():
            raise OSError("ZIP archive creation failed") from state.error

        with state.path.open("rb") as source:
            while position <= range_end:
                async with state.condition:
                    await state.condition.wait_for(
                        lambda: state.bytes_written > position or state.completed or state.error is not None
                    )
                    available = state.bytes_written - position
                    if available <= 0:
                        if state.error is not None:
                            raise OSError("ZIP archive creation failed") from state.error
                        break
                    read_length = min(
                        ZIP_CACHE_READ_CHUNK_BYTES,
                        available,
                        range_end - position + 1,
                    )

                chunk = await asyncio.to_thread(_read_zip_chunk, source, position, read_length)
                if not chunk:
                    if state.error is not None:
                        raise OSError("ZIP archive creation failed") from state.error
                    if state.completed:
                        break
                    await asyncio.sleep(0.05)
                    continue

                position += len(chunk)
                yield chunk

        if position <= range_end:
            if state.error is not None:
                raise OSError("ZIP archive creation failed") from state.error
            raise OSError(
                f"ZIP archive ended at byte {position}; expected to serve through byte {range_end}"
            )
    finally:
        state.readers = max(0, state.readers - 1)


async def _expire_staged_zip_archive(cache_key: str, state: _ZipArchiveState) -> None:
    """Remove an archive after its signed download token expires."""

    await asyncio.sleep(max(0, state.expires_at - int(time.time())))
    while state.readers:
        await asyncio.sleep(5)

    if state.task is not None and not state.task.done():
        state.task.cancel()
        await asyncio.gather(state.task, return_exceptions=True)

    state.path.unlink(missing_ok=True)
    if _ZIP_ARCHIVES.get(cache_key) is state:
        _ZIP_ARCHIVES.pop(cache_key, None)


def _cleanup_orphaned_zip_archives() -> None:
    """Remove old staged ZIPs left behind by a previous application process."""

    ZIP_CACHE_DIR.mkdir(parents=True, exist_ok=True)
    cutoff = time.time() - ZIP_CACHE_TTL_SECONDS
    for path in ZIP_CACHE_DIR.glob("*.zip"):
        if path.stem in _ZIP_ARCHIVES:
            continue
        try:
            if path.stat().st_mtime < cutoff:
                path.unlink(missing_ok=True)
        except OSError:
            continue


def _create_staged_zip_state(
        cache_key: str,
        archive_length: int,
        archive_etag: str,
        expires_at: int,
) -> _ZipArchiveState:
    """Reserve enough local disk space for one resumable ZIP archive."""

    _cleanup_orphaned_zip_archives()
    ZIP_CACHE_DIR.mkdir(parents=True, exist_ok=True)

    outstanding_bytes = sum(
        max(0, state.archive_length - state.bytes_written)
        for state in _ZIP_ARCHIVES.values()
        if not state.completed and state.error is None
    )
    free_bytes = shutil.disk_usage(ZIP_CACHE_DIR).free
    required_bytes = archive_length + outstanding_bytes + ZIP_CACHE_RESERVE_BYTES
    if free_bytes < required_bytes:
        raise HTTPException(
            status_code=507,
            detail=(
                "Not enough temporary disk space to prepare a resumable ZIP. "
                f"Required approximately {required_bytes / (1024 ** 3):.2f} GiB including reserve; "
                f"available {free_bytes / (1024 ** 3):.2f} GiB."
            ),
        )

    archive_path = ZIP_CACHE_DIR / f"{cache_key}.zip"
    archive_path.unlink(missing_ok=True)
    state = _ZipArchiveState(
        path=archive_path,
        archive_length=archive_length,
        etag=archive_etag,
        expires_at=expires_at,
    )
    _ZIP_ARCHIVES[cache_key] = state
    return state


async def _staged_zip_response(
        state: _ZipArchiveState,
        request: Request,
        filename: str,
) -> Response:
    """Serve an initial stream or an efficient byte-range read from the staged ZIP."""

    if state.task is not None and state.task.done() and state.error is not None:
        raise HTTPException(status_code=500, detail="The ZIP archive could not be prepared. Check the server log for details.")

    archive_length = state.archive_length
    range_header = request.headers.get("range")
    if_range = request.headers.get("if-range")
    if range_header and if_range and if_range.strip() != state.etag:
        range_header = None

    range_start = 0
    range_end = archive_length - 1
    partial = False
    if range_header:
        match = re.fullmatch(r"bytes=(\d*)-(\d*)", range_header.strip())
        if not match or "," in range_header:
            return Response(status_code=416, headers={
                "Content-Range": f"bytes */{archive_length}",
                "Accept-Ranges": "bytes",
                "ETag": state.etag,
                "Content-Length": "0",
                **_public_cors_headers(request),
            })

        first, last = match.groups()
        if first:
            range_start = int(first)
            range_end = int(last) if last else archive_length - 1
        else:
            suffix_length = int(last or 0)
            if suffix_length <= 0:
                return Response(status_code=416, headers={
                    "Content-Range": f"bytes */{archive_length}",
                    "Accept-Ranges": "bytes",
                    "ETag": state.etag,
                    "Content-Length": "0",
                    **_public_cors_headers(request),
                })
            range_start = max(0, archive_length - suffix_length)
            range_end = archive_length - 1

        if range_start >= archive_length or range_end < range_start:
            return Response(status_code=416, headers={
                "Content-Range": f"bytes */{archive_length}",
                "Accept-Ranges": "bytes",
                "ETag": state.etag,
                "Content-Length": "0",
                **_public_cors_headers(request),
            })

        range_end = min(range_end, archive_length - 1)
        partial = True

    response_length = range_end - range_start + 1
    headers = {
        "Content-Disposition": _content_disposition(_safe_zip_download_filename(filename), attachment=True),
        # Keep this exact media type so cloudflared recognizes the response as live streaming.
        "Content-Type": "text/event-stream",
        "Cache-Control": "private, no-store, no-cache, must-revalidate, no-transform",
        "Accept-Ranges": "bytes",
        "ETag": state.etag,
        "X-Content-Type-Options": "nosniff",
        "X-Accel-Buffering": "no",
        "Referrer-Policy": "no-referrer",
        "Content-Length": str(response_length),
        **_public_cors_headers(request),
    }
    if partial:
        headers["Content-Range"] = f"bytes {range_start}-{range_end}/{archive_length}"

    # Cloudflare Tunnel buffers ordinary responses by default. It documents
    # text/event-stream as the signal for live streaming. Content-Disposition
    # keeps normal browser downloads saving the body with the requested ZIP name.
    if request.method == "HEAD":
        return Response(status_code=206 if partial else 200, headers=headers, media_type="text/event-stream")

    return StreamingResponse(
        _stream_staged_zip_range(state, range_start, range_end),
        status_code=206 if partial else 200,
        headers=headers,
        media_type="text/event-stream",
    )


@router.head("/download-zip/{token}")
@router.get("/download-zip/{token}")
async def public_zip_download(
        token: str,
        request: Request,
        filename: str = Query(default="StoreLimitless-files.zip", max_length=180),
) -> Response:
    """Stage a ZIP64 archive progressively while streaming it, enabling direct byte-range resume."""

    try:
        payload = verify_public_zip_token(token)
    except ValueError as error:
        raise HTTPException(status_code=404, detail="Invalid or expired ZIP download link", headers=_public_cors_headers(request)) from error

    await _ensure_private_link_session_active(payload, request)

    username = cast("str", payload["username"])
    file_ids = cast("list[int]", payload.get("file_ids", []))
    folder_ids = cast("list[int]", payload.get("folder_ids", []))

    cache_key = sha256(token.encode("utf-8")).hexdigest()
    cached_archive = _ZIP_ARCHIVES.get(cache_key)
    expires_at = int(payload.get("exp") or (int(time.time()) + ZIP_CACHE_TTL_SECONDS))
    if cached_archive is not None and cached_archive.expires_at > int(time.time()):
        return await _staged_zip_response(cached_archive, request, filename)
    if cached_archive is not None:
        cached_archive.path.unlink(missing_ok=True)
        _ZIP_ARCHIVES.pop(cache_key, None)

    all_directories = await Directory.get_all(username)
    # The UI intentionally hides these internal marker records; ZIP archives must
    # not expose them either when a whole directory tree is downloaded.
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

    # If a selected folder contains another selected folder, only archive the parent
    # once. This also prevents a selected file inside a selected folder being added twice.
    selected_folders.sort(key=lambda folder: (len(Path(folder.path).parts), str(folder.path).casefold()))
    folder_roots: list[Directory] = []
    folder_root_paths: list[Path] = []
    for folder in selected_folders:
        folder_path = Path(folder.path)
        if any(folder_path == root or folder_path.is_relative_to(root) for root in folder_root_paths):
            continue
        folder_roots.append(folder)
        folder_root_paths.append(folder_path)

    async def stream_file(file: File) -> AsyncGenerator[bytes]:
        try:
            source = await Stream.prepare(file)
        except (OSError, ValueError) as error:
            # Preparation happens before Stream.stream() can record a storage failure.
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
            # Stream.stream() already recorded the underlying failure.
            raise OSError(f'Cannot read "{file.name}": {error}') from error

    entries: list[ZipStreamEntry] = []
    archive_identity: list[dict[str, object]] = []
    used_root_names: set[str] = set()

    def record_file_identity(entry_name: str, file: File) -> None:
        """Track metadata that must stay stable across byte-range resume requests."""

        archive_identity.append({
            "kind": "file",
            "name": entry_name,
            "id": file.id,
            "size": max(0, int(file.size or 0)),
            "modified_at": file.modified_at.isoformat(),
            "data_center": file.data_center,
            "links": file.links,
        })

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
        entries.append(ZipStreamEntry(name=f"{root_name}/", source=None, size=0))
        archive_identity.append({
            "kind": "directory",
            "id": folder.id,
            "path": str(root_path),
            "modified_at": folder.modified_at.isoformat(),
            "entry_name": f"{root_name}/",
        })

        descendant_directories = sorted(
            (
                directory for directory in all_directories
                if directory.id != folder.id and directory.username == username
                and Path(directory.path).is_relative_to(root_path)
            ),
            key=lambda directory: (len(Path(directory.path).parts), str(directory.path).casefold()),
        )
        for directory in descendant_directories:
            relative = Path(directory.path).relative_to(root_path)
            if relative.parts:
                directory_entry_name = f"{root_name}/{relative.as_posix().rstrip('/')}/"
                entries.append(ZipStreamEntry(
                    name=directory_entry_name,
                    source=None,
                    size=0,
                ))
                archive_identity.append({
                    "kind": "directory",
                    "id": directory.id,
                    "path": str(directory.path),
                    "modified_at": directory.modified_at.isoformat(),
                    "entry_name": directory_entry_name,
                })

        for file in all_files:
            parent_path = directory_path_by_id.get(int(file.directory_id))
            if parent_path is None or file.username != username or not parent_path.is_relative_to(root_path):
                continue

            relative_parent = parent_path.relative_to(root_path)
            file_name = Path(str(file.name).replace("\\", "/")).name or "download"
            relative_parts = [root_name, *relative_parent.parts, file_name]
            entry_name = "/".join(relative_parts)
            record_file_identity(entry_name, file)
            if not file.links and int(file.size or 0) == 0:
                entries.append(ZipStreamEntry(name=entry_name, source=None, size=0))
            else:
                entries.append(ZipStreamEntry(
                    name=entry_name,
                    source=stream_file(file),
                    size=max(0, int(file.size or 0)),
                ))

    for file in selected_files:
        parent_path = directory_path_by_id.get(int(file.directory_id))
        if parent_path is not None and any(parent_path == root or parent_path.is_relative_to(root) for root in folder_root_paths):
            continue

        # Explicit file selections live at the archive root. Stored file names are
        # leaf names; the ZIP writer additionally rejects unsafe relative paths.
        file_name = Path(str(file.name).replace("\\", "/")).name or "download"
        record_file_identity(file_name, file)
        if not file.links and int(file.size or 0) == 0:
            entries.append(ZipStreamEntry(name=file_name, source=None, size=0))
        else:
            entries.append(ZipStreamEntry(
                name=file_name,
                source=stream_file(file),
                size=max(0, int(file.size or 0)),
            ))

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

    archive_length = zip64_stored_content_length(entries)
    archive_etag = '"' + sha256(
        json.dumps(archive_identity, ensure_ascii=False, sort_keys=True, separators=(",", ":")).encode("utf-8")
    ).hexdigest() + '"'

    async with _ZIP_ARCHIVE_CREATE_LOCK:
        # HEAD/GET and browser retry requests can arrive together. Only one
        # request may create the staged archive for a given signed token.
        existing_archive = _ZIP_ARCHIVES.get(cache_key)
        if existing_archive is not None and existing_archive.expires_at > int(time.time()):
            return await _staged_zip_response(existing_archive, request, filename)
        if existing_archive is not None:
            existing_archive.path.unlink(missing_ok=True)
            _ZIP_ARCHIVES.pop(cache_key, None)

        state = _create_staged_zip_state(
            cache_key,
            archive_length,
            archive_etag,
            expires_at,
        )
        state.task = asyncio.create_task(
            _build_staged_zip_archive(state, entries),
            name=f"storelimitless-zip-{cache_key[:12]}",
        )
        asyncio.create_task(
            _expire_staged_zip_archive(cache_key, state),
            name=f"storelimitless-zip-expiry-{cache_key[:12]}",
        )

        write_log(
            "INFO",
            Database,
            "ZIP DOWNLOAD",
            username,
            f"Started resumable ZIP archive entries={len(entries)} expected_bytes={archive_length} "
            f"cache={state.path.name}",
        )
        return await _staged_zip_response(state, request, filename)
