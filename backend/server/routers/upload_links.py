"""Upload initiation, chunk reception, and link-based upload endpoints."""

from __future__ import annotations

import json
from asyncio import CancelledError, Task, create_task, shield, wait_for
from contextlib import aclosing
from datetime import datetime, timezone
from pathlib import Path
from time import time
from typing import cast
from urllib.parse import SplitResult, parse_qs, unquote, urlsplit
from uuid import uuid4

import aiofiles
from fastapi import APIRouter, Body, Depends, Header, HTTPException, Query, Request
from fastapi.responses import JSONResponse
from starlette.requests import ClientDisconnect

from backend.database.models import Directory, File, User
from backend.database.redis_server import Redis
from backend.server.jwt_handler import get_current_user
from backend.server.security import resolve_public_share_id, verify_public_stream_token
from backend.server.utils import perform_validation
from core.config import TRANSFER_PATH
from core.storage import Database
from core.transfer import file_upload, link_upload
from core.utils import get_file_mime_type, sanitize_sensitive_urls, write_log
from core.ingestion.sources import preview_torrent_files, is_google_drive_folder_url, preview_google_drive_folder
from core.ingestion.groups import request_group_cancel
from core.ingestion.http_directory import inspect_http_directory
from core.ingestion.youtube_playlist import is_youtube_playlist, preview_youtube_playlist, parse_playlist_selection
from core.transfers.progress import Progress
from core.ingestion.queue import (cancel_ingestion_upload, enqueue_ingestion_upload, ingestion_upload_slot,
                                  queue_positions, is_active_ticket, guard_disk_space, drain_task, ReservationSizeChanged)
from core.ingestion.space_estimate import estimate_link_space
from backend.server.services.upload_state import (
    cancel_upload_task,
    cancel_upload_job_state,
    browser_ingress,
    drain_browser_ingress,
    upload_operation_lock,
    upload_worker_active,
    cleanup_upload_artifacts,
    get_upload_batch_metadata,
    get_upload_job_metadata,
    list_user_upload_batches,
    list_user_upload_jobs,
    pending_upload_key,
    record_written_range,
    register_upload_job,
    resolve_upload_job_status,
    run_chunk_upload_job,
    terminal_upload_job_key,
    track_upload_task,
    register_upload_batch,
    reconcile_completed_link_batch,
    update_upload_batch,
    update_upload_batch_item_progress,
    upload_batch_key,
    upload_batch_progress_key,
    touch_upload_activity,
    upload_chunk_progress_key,
    user_upload_batches_key,
    upload_job_key,
    upload_session_key,
    user_upload_jobs_key,
    wait_for_all_chunks,
)

router: APIRouter = APIRouter()


def _storelimitless_share_token(raw_link: str) -> str | None:
    """Extract a token from a StoreLimitless short share, legacy view, or public stream URL."""

    try:
        parsed = urlsplit(raw_link)
    except ValueError:
        return None

    if parsed.scheme not in {"http", "https"} or not parsed.netloc:
        return None

    segments = [segment for segment in parsed.path.split("/") if segment]
    if len(segments) == 2 and segments[0] in {"s", "view"}:
        return unquote(segments[1])

    if len(segments) == 3 and segments[0] == "public" and segments[1] in {"stream", "download"}:
        return unquote(segments[2])

    return None


@router.get("/torrent-preview")
async def torrent_preview(link: str, user: User = Depends(get_current_user)) -> JSONResponse:
    """Return torrent file names and sizes without downloading their payload."""
    raw_link: str = link.strip()
    parsed_link: SplitResult = urlsplit(raw_link)
    query: dict[str, list[str]] = {cast("str", key.lower()): cast("list[str]", values) for key, values in parse_qs(parsed_link.query).items()}
    has_info_hash: bool = any(topic.lower().startswith(("urn:btih:", "urn:btmh:")) for topic in query.get("xt", []))

    if parsed_link.scheme.lower() != "magnet" or not raw_link.lower().startswith("magnet:?") or not has_info_hash:
        raise HTTPException(status_code=400, detail="Invalid torrent magnet URI")

    try:
        preview: dict[str, object] = await preview_torrent_files(raw_link)

    except TimeoutError as error:
        raise HTTPException(status_code=504, detail=str(error)) from error

    except (ValueError, OSError, RuntimeError) as error:
        raise HTTPException(status_code=422, detail=str(error)) from error

    return JSONResponse(preview)


@router.get("/http-directory-preview")
async def http_directory_preview(link: str, user: User = Depends(get_current_user)) -> JSONResponse:
    """Return selectable files from an HTTP directory without downloading their contents."""
    raw_link = perform_validation(link.strip(), "link")
    parsed = urlsplit(raw_link)
    if parsed.scheme.lower() not in {"http", "https"} or not parsed.path.endswith("/"):
        raise HTTPException(status_code=400, detail="Expected an HTTP(S) directory URL ending in a slash")

    try:
        listing, initial_response = await inspect_http_directory(raw_link)
        if initial_response is not None:
            initial_response.close()
        if listing is None:
            raise ValueError("The URL did not return a supported directory listing")
    except TimeoutError as error:
        raise HTTPException(status_code=504, detail=str(error)) from error
    except (PermissionError, ValueError, OSError, RuntimeError) as error:
        raise HTTPException(status_code=422, detail=str(error)) from error

    files = [
        {
            "index": index,
            "path": "/".join(entry.relative_parts),
            "name": entry.relative_parts[-1],
            "size": max(0, int(entry.size or 0)),
        }
        for index, entry in enumerate(listing.entries)
    ]
    return JSONResponse({"name": listing.root_name, "source_type": "http-directory", "files": files})

@router.get("/google-drive-folder-preview")
async def google_drive_folder_preview(link: str, user: User = Depends(get_current_user)) -> JSONResponse:
    raw_link = perform_validation(link.strip(), "link")
    if not is_google_drive_folder_url(raw_link):
        raise HTTPException(status_code=400, detail="Expected a public Google Drive folder URL")
    try:
        return JSONResponse(await preview_google_drive_folder(raw_link))
    except Exception as error:
        raise HTTPException(status_code=422, detail="Could not inspect Google Drive folder: " + sanitize_sensitive_urls(str(error))) from error


@router.get("/youtube-playlist-preview")
async def youtube_playlist_preview(link: str, user: User = Depends(get_current_user)) -> JSONResponse:
    """Inspect public playlist metadata without downloading video payloads."""
    raw_link = perform_validation(link.strip(), "link")
    if not is_youtube_playlist(raw_link):
        raise HTTPException(status_code=400, detail="Expected a YouTube playlist URL")
    try:
        return JSONResponse(await preview_youtube_playlist(raw_link, user.username))
    except (ValueError, OSError, RuntimeError) as error:
        raise HTTPException(status_code=422, detail="Could not inspect the YouTube playlist: " + sanitize_sensitive_urls(str(error))) from error


@router.post("/upload-link")
async def upload_link(
        link: str,
        directory: str,
        batch_id: str = "",
        selected_files: str = "",
        selected_videos: str = "",
        playlist_selection: dict | None = Body(default=None),
        user: User = Depends(get_current_user),
) -> JSONResponse:
    """Start a background job that imports an HTTP(S), YouTube, or torrent magnet link."""

    raw_link: str = link.strip()
    if not raw_link or any(char.isspace() for char in raw_link):
        raise HTTPException(status_code=422, detail="Enter exactly one URL or magnet per upload")
    storelimitless_token = _storelimitless_share_token(raw_link)
    initial_hostname: str = (urlsplit(raw_link).hostname or "").lower()
    parsed_link: SplitResult = urlsplit(raw_link)
    is_magnet: bool = parsed_link.scheme.lower() == "magnet"

    selected_http_files: set[int] | None = None
    selected_playlist_videos: dict[int, str] | None = None
    is_playlist = is_youtube_playlist(raw_link)
    is_drive_folder = is_google_drive_folder_url(raw_link)
    selected_drive_files: dict[int, tuple[str, str]] | None = None
    if is_drive_folder and playlist_selection is not None:
        if selected_files or selected_videos or playlist_selection.get("selected_videos") is not None:
            raise HTTPException(status_code=400, detail="Invalid Google Drive selection")
        selected_files = json.dumps(playlist_selection.get("selected_files"))
    elif not is_playlist and playlist_selection is not None:
        if selected_files or selected_videos or playlist_selection.get("selected_videos") is not None:
            raise HTTPException(status_code=400, detail="Invalid file selection")
        selected_files = json.dumps(playlist_selection.get("selected_files"))
    if is_playlist:
        try:
            if playlist_selection is not None:
                selected_files = json.dumps(playlist_selection.get("selected_files"))
                selected_videos = json.dumps(playlist_selection.get("selected_videos"))
            selected_playlist_videos = parse_playlist_selection(selected_files, selected_videos)
        except (ValueError, TypeError) as error:
            raise HTTPException(status_code=400, detail=str(error)) from error
    elif selected_videos:
        raise HTTPException(status_code=400, detail="Video selection requires a YouTube playlist")
    if is_magnet:
        query: dict[str, list[str]] = {cast("str", key.lower()): cast("list[str]", values) for key, values in parse_qs(parsed_link.query).items()}
        exact_topics: list[str] = query.get("xt", [])
        has_info_hash: bool = any(topic.lower().startswith(("urn:btih:", "urn:btmh:")) for topic in exact_topics)

        if not raw_link.lower().startswith("magnet:?") or not has_info_hash:
            raise HTTPException(status_code=400, detail="Invalid torrent magnet URI: missing a valid xt topic")

        link = raw_link
        raw_name: str = (query.get("dn") or [""])[0] or "Torrent"
        try:
            selected_torrent_files: set[int] | None = {int(index) for index in json.loads(selected_files)} if selected_files else None

        except (TypeError, ValueError, json.JSONDecodeError) as error:
            raise HTTPException(status_code=400, detail="Invalid selected torrent file indexes") from error

        if selected_torrent_files is not None and (not selected_torrent_files or min(selected_torrent_files) < 0):
            raise HTTPException(status_code=400, detail="Select at least one valid torrent file")

    else:
        selected_torrent_files = None
        selected_http_files: set[int] | None = None
        link = perform_validation(raw_link, "link")
        parsed_link = urlsplit(link)
        if selected_files and not is_playlist and not is_drive_folder:
            if parsed_link.scheme.lower() not in {"http", "https"} or not parsed_link.path.endswith("/"):
                raise HTTPException(status_code=400, detail="File selection is only supported for HTTP directory links")
            try:
                selected_http_files = {int(index) for index in json.loads(selected_files)}
            except (TypeError, ValueError, json.JSONDecodeError) as error:
                raise HTTPException(status_code=400, detail="Invalid selected HTTP directory file indexes") from error
            if not selected_http_files or min(selected_http_files) < 0:
                raise HTTPException(status_code=400, detail="Select at least one valid directory file")
        raw_name = unquote(Path(parsed_link.path).name).strip() or (parsed_link.hostname or "Link import")

    link_name: str = raw_name.replace("\\", "/").rsplit("/", 1)[-1].strip()[:255] or "Link import"
    source_host: str = (parsed_link.hostname or "").lower().removeprefix("www.")
    is_youtube: bool = not is_magnet and (source_host == "youtu.be" or source_host == "youtube.com" or source_host.endswith(".youtube.com"))

    if batch_id:
        batch = await get_upload_batch_metadata(batch_id)

        if batch is None or batch.get("username") != user.username:
            raise HTTPException(status_code=404, detail="Upload task not found")

        if batch.get("cancelled") or batch.get("status") in {"cancelled", "completed", "error"}:
            raise HTTPException(status_code=409, detail="Upload task is no longer active")

    if is_drive_folder and selected_files:
        try:
            indices = json.loads(selected_files)
            if not isinstance(indices, list) or not indices or any(type(index) is not int or index < 0 for index in indices):
                raise ValueError("Select at least one valid Google Drive file")
            if not batch_id:
                raise ValueError("Inspect the Google Drive folder before selecting files")
            sources = batch.get("torrent_files", [])
            if not isinstance(sources, list) or len(sources) != 1 or sources[0].get("sourceType") != "google-drive-folder" or sources[0].get("link") != raw_link:
                raise ValueError("Google Drive folder preview does not match this import")
            available = {int(entry["index"]): (str(entry["drive_id"]), str(entry["path"]))
                         for entry in sources[0]["files"]}
            selected_drive_files = {index: available[index] for index in indices}
        except (TypeError, ValueError, KeyError, AttributeError) as error:
            raise HTTPException(status_code=400, detail="Invalid or stale Google Drive selection; inspect the folder again") from error

    directory_obj: Directory | None = await Directory.get(user.username, path=Path(directory))

    if directory_obj is None:
        raise HTTPException(status_code=404, detail="Directory not found")

    if storelimitless_token:
        # Resolve the source record through the public share token. The recipient
        # always receives a new database row owned by their account.
        try:
            share_payload: dict[str, str | int] = verify_public_stream_token(storelimitless_token)
        except ValueError:
            share_payload = resolve_public_share_id(storelimitless_token) or {}

        if not share_payload:
            raise HTTPException(
                status_code=404,
                detail=(
                    "This StoreLimitless share was not found in this database. "
                    "Direct database copies work only for shares created by this StoreLimitless instance."
                ),
            )

        # Session-bound private links are not public shares and must not be imported.
        if share_payload.get("type") is not None:
            raise HTTPException(status_code=403, detail="Private StoreLimitless links cannot be imported as public shares")

        source_username = share_payload.get("username")
        source_file_id = share_payload.get("file_id")
        if (
            not isinstance(source_username, str)
            or not source_username
            or not isinstance(source_file_id, int)
            or isinstance(source_file_id, bool)
            or source_file_id <= 0
        ):
            raise HTTPException(status_code=404, detail="Invalid StoreLimitless share link")

        source_file = await File.get(source_username, fid=source_file_id)
        if source_file is None or source_file.username != source_username:
            raise HTTPException(status_code=404, detail="The shared StoreLimitless file no longer exists")

        copied_file = File(
            directory_id=cast("int", directory_obj.id),
            name=source_file.name,
            type=source_file.type,
            size=source_file.size,
            modified_at=source_file.modified_at,
            deleted_at=None,
            links=list(source_file.links),
            username=user.username,
        )
        await copied_file.save()

        job_id = str(uuid4())
        progress = Progress(copied_file.name, f"StoreLimitless copy complete (file id={copied_file.id})", copied_file.size)
        progress.transfer = copied_file.size
        await Redis.set(job_id, progress)
        await register_upload_job(
            job_id,
            username=user.username,
            name=copied_file.name,
            kind="link",
            directory=str(directory_obj.path),
            total=copied_file.size,
            batch_id=batch_id,
        )
        write_log(
            "INFO",
            Database,
            "STORELIMITLESS COPY",
            user.username,
            f"Copied file metadata source_user={source_username!r} source_file_id={source_file_id} "
            f"new_file_id={copied_file.id} name={copied_file.name!r} "
            f"shared_parts={len(copied_file.links)} directory={directory_obj.path}",
        )
        return JSONResponse({
            "job_id": job_id,
            "import_type": "storelimitless-copy",
            "file_id": copied_file.id,
            "file_name": copied_file.name,
            "file_size": copied_file.size,
        })

    file: File = File(
        directory_id=cast("int", directory_obj.id),
        name=link_name,
        type="application/octet-stream",
        size=0,
        modified_at=datetime.now(timezone.utc),
        links=[],
        username=user.username
    )
    job_id: str = str(uuid4())
    await Redis.set(job_id, Progress(file.name, "Checking required disk space", 0))
    await register_upload_job(
        job_id,
        username=user.username,
        name=link_name,
        kind="link",
        directory=str(directory_obj.path),
        batch_id=batch_id,
    )
    import_kind: str = "torrent" if is_magnet else "youtube-playlist" if is_playlist else "youtube" if is_youtube else "http-link"
    write_log(
        "INFO",
        Database,
        "UPLOAD JOB",
        user.username,
        f"Registered link import job_id={job_id} kind={import_kind} source_host={source_host or 'unknown'} "
        f"name={link_name!r} directory={directory_obj.path} "
        f"batch_id={batch_id or '-'}",
    )

    if batch_id:
        latest_batch = await get_upload_batch_metadata(batch_id)

        if (
                latest_batch is None
                or latest_batch.get("username") != user.username
                or latest_batch.get("cancelled") or latest_batch.get("status") in {"cancelled", "completed", "error"}
        ):
            await Redis.redis.srem(user_upload_jobs_key(user.username), job_id)
            await Redis.delete_key(upload_job_key(job_id))
            await Redis.delete(job_id, "Progress")
            raise HTTPException(status_code=409, detail="Upload task was cancelled or removed")

    async def run_upload_job() -> None:
        ticket = None
        try:
            if is_playlist or is_google_drive_folder_url(link):
                await run_import()
                return
            # A trailing slash can be a directory index or a direct object.
            # Discover once before reserving capacity, then pass the result down.
            http_checked = not is_magnet and not is_youtube and parsed_link.path.endswith("/")
            if http_checked:
                listing, response = await inspect_http_directory(link)
                if response is not None:
                    response.close()
                if listing is not None:
                    await run_import(http_listing=listing, http_checked=True)
                    return
                if selected_http_files is not None:
                    raise ValueError("The selected HTTP directory is no longer available")
            size = await estimate_link_space(link, user.username, selected_torrent_files,
                                             selected_http_files, selected_playlist_videos)
            latest = await get_upload_job_metadata(job_id)
            if not latest or latest.get("cancelled") or latest.get("failed"):
                return
            for attempt in range(3):
                latest = await get_upload_job_metadata(job_id)
                if not latest or latest.get("cancelled") or latest.get("failed"):
                    return
                message = "Waiting for disk space" if size is not None else "Waiting for disk space (source size unknown)"
                await Redis.set(job_id, Progress(file.name, message, size or 0))
                ticket = await enqueue_ingestion_upload(
                    file.name, user.username, size=size, ticket_id=job_id,
                    shared_unknown=not is_magnet and not is_youtube
                    and (parsed_link.hostname or "").lower().removeprefix("www.") != "drive.google.com",
                )
                try:
                    async with ingestion_upload_slot(ticket):
                        await run_import(http_checked=http_checked, verify_reserved_size=not is_magnet and not is_youtube)
                    break
                except ReservationSizeChanged as error:
                    if attempt == 2 or error.size == size:
                        raise
                    size = error.size
                    write_log("INFO", Database, "UPLOAD QUEUE", user.username,
                              f"Requeueing direct import job_id={job_id}; {error}")
        except CancelledError:
            latest = await get_upload_job_metadata(job_id)
            if latest and not latest.get("cancelled") and not latest.get("failed"):
                await Redis.set(job_id, Progress(file.name, "Upload failed: disk reservation interrupted", 0))
            raise
        except Exception as error:
            latest = await get_upload_job_metadata(job_id)
            if latest and not latest.get("cancelled"):
                await Redis.set(job_id, Progress(file.name, f"Upload failed: {sanitize_sensitive_urls(str(error))[:300]}", 0))
        finally:
            if ticket is not None:
                await cancel_ingestion_upload(ticket)

    async def run_import(http_listing=None, http_checked: bool = False, verify_reserved_size: bool = False) -> None:
        """Persist progress while the source URL is imported into storage."""

        progress: Progress

        write_log(
            "INFO",
            Database,
            "UPLOAD JOB",
            user.username,
            f"Background import started job_id={job_id} kind={import_kind} name={file.name!r}",
        )

        try:
            download_link: str = link

            latest_metadata = await get_upload_job_metadata(job_id)

            if latest_metadata is None or latest_metadata.get("cancelled"):
                await Redis.set(job_id, Progress(file.name, "Upload cancelled", 0))
                return

            # The task is cancelled while the async generator is paused at a
            # yielded progress update. Explicitly close the stream so the torrent
            # generator's finally block pauses/removes libtorrent and cancels uploads.
            async with aclosing(link_upload(file, download_link, selected_torrent_files, selected_http_files, selected_playlist_videos,
                                             group_id=job_id, http_listing=http_listing, http_checked=http_checked,
                                             selected_drive_files=selected_drive_files, verify_reserved_size=verify_reserved_size)) as link_progress:
                async for progress in link_progress:
                    latest_metadata = await get_upload_job_metadata(job_id)

                    if latest_metadata is None or latest_metadata.get("cancelled"):
                        await Redis.set(job_id, Progress(file.name, "Upload cancelled", 0))
                        return

                    if is_youtube and not is_playlist and batch_id:
                        candidate_name = str(progress.name or "").replace("\\", "/").rsplit("/", 1)[-1].strip()
                        original_name = link_name
                        normalized_candidate = candidate_name.casefold()
                        placeholder_names = {"", "link", "upload", "torrent", "watch", "shorts", "embed", "live", "video", "update_name_from_backend"}
                        is_video_id = len(candidate_name) == 11 and all(character.isalnum() or character in "_-" for character in candidate_name)
                        is_resolved_name = (
                                candidate_name
                                and normalized_candidate not in placeholder_names
                                and candidate_name != original_name
                                and not candidate_name.lower().startswith(("http://", "https://"))
                                and not is_video_id
                        )
                        latest_batch = await get_upload_batch_metadata(batch_id)

                        if latest_batch and latest_batch.get("username") == user.username:
                            batch_updates: dict[str, object] = {}

                            if is_resolved_name:
                                if str(latest_batch.get("current_name") or "") != candidate_name:
                                    batch_updates["current_name"] = candidate_name

                                batch_items: object = latest_batch.get("items")

                                if isinstance(batch_items, list):
                                    normalized_items: list[dict[str, object]] = [
                                        dict(item) if isinstance(item, dict) else {"name": str(item)}
                                        for item in batch_items
                                    ]
                                    item_index: int = int(latest_batch.get("current_index") or 0)

                                    if 0 <= item_index < len(normalized_items) and str(normalized_items[item_index].get("name") or "") != candidate_name:
                                        normalized_items[item_index]["name"] = candidate_name
                                        batch_updates["items"] = normalized_items

                            stage_message = str(progress.message or "").strip()

                            if (
                                    stage_message.casefold() in {"downloading video", "downloading audio", "merging audio and video", "uploading file"}
                                    and str(latest_batch.get("message") or "") != stage_message
                            ):
                                batch_updates["message"] = stage_message

                            if batch_updates:
                                await update_upload_batch(batch_id, user.username, **batch_updates)

                    await Redis.set(job_id, progress)

            # The storage worker, not the browser's polling loop, owns successful completion.
            # This avoids leaving a finished link/torrent batch stuck at 95% when a proxy
            # request drops the child's final status or the browser's final PATCH.
            write_log(
                "INFO",
                Database,
                "UPLOAD JOB",
                user.username,
                f"Transfer pipeline finished job_id={job_id}; background generator exhausted",
            )
            if batch_id:
                await reconcile_completed_link_batch(batch_id, user.username, job_id)

        except ReservationSizeChanged:
            raise
        except CancelledError:
            write_log("INFO", Database, "UPLOAD JOB", user.username, f"Background import cancelled job_id={job_id}")
            raise

        except Exception as error:
            latest_metadata = await get_upload_job_metadata(job_id)

            if latest_metadata and latest_metadata.get("cancelled"):
                await Redis.set(job_id, Progress(file.name, "Upload cancelled", 0))
                return

            failure_detail: str = " ".join(sanitize_sensitive_urls(str(error)).split())[:400]
            failure_message: str = f"Upload failed: {failure_detail or type(error).__name__}"
            write_log(
                "ERROR",
                Database,
                "UPLOAD JOB",
                user.username,
                f"Background import failed job_id={job_id} kind={import_kind} "
                f"error={type(error).__name__}: {failure_detail or 'no error detail'}",
            )

            try:
                await Redis.set(job_id, Progress(file.name, failure_message, 0))

            except Exception as status_error:
                write_log(
                    "ERROR",
                    Database,
                    "UPLOAD",
                    file.username,
                    f"Could not persist failed upload job {job_id} ({type(status_error).__name__})"
                )

    upload_task: Task[None] = create_task(run_upload_job())
    track_upload_task(upload_task, job_id)
    return JSONResponse({"job_id": job_id})
