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
from core.ingestion.sources import preview_torrent_files, is_google_drive_folder_url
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


@router.post("/upload-batches")
async def create_upload_batch(payload: dict[str, object] = Body(...), user: User = Depends(get_current_user)) -> JSONResponse:
    """Register one tray task for a multi-file upload or a single link import."""

    name = str(payload.get("name") or "Upload task").strip()[:255]
    kind = str(payload.get("kind") or "file")
    directory = perform_validation(str(payload.get("directory") or "/home"), "directory")
    raw_items = payload.get("items")

    if kind not in {"file", "link"} or not isinstance(raw_items, list) or not raw_items or len(raw_items) > 2000:
        raise HTTPException(status_code=422, detail="Upload batch must contain between 1 and 2000 items")

    if kind == "link" and len(raw_items) != 1:
        raise HTTPException(status_code=422, detail="Only one link can be imported per upload task")

    directory_obj = await Directory.get(user.username, path=Path(directory))

    if directory_obj is None:
        raise HTTPException(status_code=404, detail="Destination directory not found")

    items: list[dict[str, object]] = []
    known_directories: dict[str, Directory] = {str(directory_obj.path): directory_obj}

    for item in raw_items:
        if isinstance(item, str):
            item_name = item.strip()
            item_size = 0
            item_directory = str(directory_obj.path)

        elif isinstance(item, dict):
            item_name = str(item.get("name") or "Upload item").strip()[:500]

            try:
                item_size = max(0, int(item.get("size") or 0))
            except (TypeError, ValueError):
                item_size = 0

            item_directory = perform_validation(
                str(item.get("directory") or directory_obj.path),
                "directory",
            )
        else:
            raise HTTPException(status_code=422, detail="Invalid upload batch item")

        if not item_name:
            item_name = "Upload item"

        destination = known_directories.get(item_directory)
        if destination is None:
            destination = await Directory.get(user.username, path=Path(item_directory))
            if destination is None:
                raise HTTPException(status_code=404, detail=f"Destination directory not found: {item_directory}")
            known_directories[item_directory] = destination

        items.append({
            "name": item_name,
            "size": item_size,
            "directory": str(destination.path),
        })

    batch_id = str(uuid4())
    await register_upload_batch(
        batch_id,
        username=user.username,
        name=name,
        kind=kind,
        directory=str(directory_obj.path),
        items=items,
    )
    return JSONResponse({"batch_id": batch_id, "status": "queued"})


@router.post("/upload-batches/{batch_id}/append")
async def append_upload_batch(
    batch_id: str,
    payload: dict[str, object] = Body(...),
    user: User = Depends(get_current_user),
) -> JSONResponse:
    """Append newly selected browser files to the user's active sequential queue."""

    raw_items = payload.get("items")
    if not isinstance(raw_items, list) or not raw_items or len(raw_items) > 2000:
        raise HTTPException(status_code=422, detail="Append between 1 and 2000 upload items")

    lock = Redis.redis.lock(f"upload:batch-lock:{batch_id}", timeout=60, blocking_timeout=30)
    async with lock:
        metadata = await get_upload_batch_metadata(batch_id)
        if metadata is None or metadata.get("username") != user.username:
            raise HTTPException(status_code=404, detail="Upload queue not found")

        if metadata.get("kind") != "file" or not metadata.get("appendable"):
            raise HTTPException(status_code=409, detail="This upload queue does not accept additional files")

        if metadata.get("cancelled") or metadata.get("status") in {"completed", "error", "cancelled"}:
            raise HTTPException(status_code=409, detail="This upload queue has already finished")

        existing_items = [
            dict(item) if isinstance(item, dict) else {"name": str(item)}
            for item in metadata.get("items", [])
        ]
        if len(existing_items) + len(raw_items) > 2000:
            raise HTTPException(status_code=422, detail="An upload queue cannot contain more than 2000 files")

        appended_items: list[dict[str, object]] = []
        directories = {str(value) for value in metadata.get("directories", []) if str(value)}
        if metadata.get("directory"):
            directories.add(str(metadata["directory"]))
        known_directories: dict[str, Directory] = {}

        for raw_item in raw_items:
            if isinstance(raw_item, str):
                item_name = raw_item.strip()[:500]
                item_size = 0
                item_directory = str(metadata.get("directory") or "/home")
            elif isinstance(raw_item, dict):
                item_name = str(raw_item.get("name") or "Upload item").strip()[:500]
                try:
                    item_size = max(0, int(raw_item.get("size") or 0))
                except (TypeError, ValueError):
                    item_size = 0
                item_directory = perform_validation(
                    str(raw_item.get("directory") or metadata.get("directory") or "/home"),
                    "directory",
                )
            else:
                raise HTTPException(status_code=422, detail="Invalid upload queue item")

            if not item_name:
                item_name = "Upload item"

            destination = known_directories.get(item_directory)
            if destination is None:
                destination = await Directory.get(user.username, path=Path(item_directory))
                if destination is None:
                    raise HTTPException(status_code=404, detail=f"Destination directory not found: {item_directory}")
                known_directories[item_directory] = destination

            directories.add(str(destination.path))
            appended_items.append({
                "name": item_name,
                "size": item_size,
                "directory": str(destination.path),
                "status": "queued",
                "message": "Queued",
            })

        metadata["items"] = existing_items + appended_items
        metadata["total_items"] = len(metadata["items"])
        metadata["directories"] = sorted(directories)
        metadata["message"] = f"{metadata['total_items']} files in upload queue"
        await Redis.set_json(upload_batch_key(batch_id), metadata)

    return JSONResponse({
        "batch_id": batch_id,
        "status": str(metadata.get("status") or "queued"),
        "total_items": int(metadata.get("total_items") or 0),
        "appended_items": len(appended_items),
    })


@router.get("/upload-batches")
async def get_upload_batches(user: User = Depends(get_current_user)) -> JSONResponse:
    """List whole upload tasks, including queued items and completed task history."""

    return JSONResponse({"batches": await list_user_upload_batches(user.username)})


@router.patch("/upload-batches/{batch_id}")
async def patch_upload_batch(batch_id: str, payload: dict[str, object] = Body(...), user: User = Depends(get_current_user)) -> JSONResponse:
    """Publish the queue's current item and task-level status."""

    metadata = await get_upload_batch_metadata(batch_id)

    if metadata is None or metadata.get("username") != user.username:
        raise HTTPException(status_code=404, detail="Upload task not found")

    if metadata.get("status") == "completed":
        # Completion is terminal. A late progress snapshot from the browser must not
        # replace completed per-file states with stale "downloading" values.
        return JSONResponse({"batch_id": batch_id, "status": "completed"})

    # Browser byte-progress events update one item at a time. Keep these writes outside
    # the batch JSON document so a large appendable queue is not re-serialized per event.
    sparse_progress_fields = {
        "item_index", "item_status", "item_transfer", "item_total", "item_progress", "item_message",
    }
    if (
            "item_index" in payload
            and "item_status" in payload
            and "item_transfer" in payload
            and set(payload).issubset(sparse_progress_fields)
    ):
        if metadata.get("kind") != "file":
            raise HTTPException(status_code=422, detail="Sparse progress updates are only supported for browser file queues")

        if str(payload.get("item_status") or "") != "uploading":
            raise HTTPException(status_code=422, detail="Sparse progress updates must target an uploading item")

        try:
            item_index = int(payload["item_index"])
            item_transfer = max(0, int(payload.get("item_transfer") or 0))
            item_total = max(0, int(payload.get("item_total") or 0))
            item_progress = max(0.0, min(100.0, float(payload.get("item_progress") or 0)))
        except (TypeError, ValueError):
            raise HTTPException(status_code=422, detail="Invalid sparse upload progress")

        items = metadata.get("items")
        if not isinstance(items, list) or not 0 <= item_index < len(items):
            raise HTTPException(status_code=422, detail="Invalid upload item index")

        try:
            updated = await update_upload_batch_item_progress(
                batch_id,
                user.username,
                item_index,
                transfer=item_transfer,
                total=item_total,
                progress=item_progress,
                message=str(payload.get("item_message") or "Uploading"),
            )
        except KeyError:
            # The batch may have been dismissed between the ownership check and
            # the locked sparse-progress write. This late event has nothing left
            # to update and must not fail the upload request.
            return JSONResponse({"batch_id": batch_id, "status": "removed"})

        return JSONResponse({"batch_id": batch_id, "status": str(updated.get("status") or "queued")})

    status = str(payload.get("status") or metadata.get("status") or "queued")

    if status not in {"queued", "uploading", "paused", "completed", "error", "cancelled"}:
        raise HTTPException(status_code=422, detail="Invalid upload task status")

    # Browser progress events can arrive after the user pauses. Preserve the
    # authoritative pause state while still accepting byte and item progress.
    if metadata.get("paused") and status == "uploading":
        status = "paused"

    updates: dict[str, object] = {"status": status}

    if "message" in payload and not (metadata.get("paused") and status == "paused"):
        updates["message"] = str(payload.get("message") or "")[:500]

    if "torrent_files" in payload:
        torrent_files = payload.get("torrent_files")
        if not isinstance(torrent_files, list):
            raise HTTPException(status_code=422, detail="Invalid torrent file metadata")
        if metadata.get("kind") == "link" and len(torrent_files) > 1:
            raise HTTPException(status_code=422, detail="Only one torrent link can be attached to an upload task")
        updates["torrent_files"] = torrent_files

    if "items" in payload:
        items_payload = payload.get("items")
        if not isinstance(items_payload, list):
            raise HTTPException(status_code=422, detail="Invalid upload task items")
        updates["items"] = [
            {
                "name": str(item.get("name") or "Torrent file")[:500],
                "size": max(0, int(item.get("size") or 0)),
                "status": str(item.get("status") or "queued"),
                "message": str(item.get("message") or "Queued")[:300],
                **({"directory": perform_validation(str(item["directory"]), "directory")} if item.get("directory") else {}),
                **({"index": int(item["index"])} if "index" in item else {}),
                **({"path": str(item["path"])[:1000]} if "path" in item else {}),
                **({"torrent_link": str(item["torrent_link"])} if "torrent_link" in item else {}),
                **({"torrent_index": int(item["torrent_index"])} if "torrent_index" in item else {}),
                **({"file_index": int(item["file_index"])} if "file_index" in item else {}),
                **({"transfer": max(0, int(item.get("transfer") or 0))} if "transfer" in item else {}),
                **({"total": max(0, int(item.get("total") or 0))} if "total" in item else {}),
                **({"progress": max(0.0, min(100.0, float(item.get("progress") or 0)))} if "progress" in item else {}),
                **({"download_transfer": max(0, int(item.get("download_transfer") or 0))} if "download_transfer" in item else {}),
                **({"download_total": max(0, int(item.get("download_total") or 0))} if "download_total" in item else {}),
                **({"download_speed": max(0.0, float(item.get("download_speed") or 0))} if "download_speed" in item else {}),
                **({"download_eta": None if item.get("download_eta") is None else max(0.0, float(item.get("download_eta") or 0))} if "download_eta" in item else {}),
                **({"upload_transfer": max(0, int(item.get("upload_transfer") or 0))} if "upload_transfer" in item else {}),
                **({"upload_total": max(0, int(item.get("upload_total") or 0))} if "upload_total" in item else {}),
                **({"upload_speed": max(0.0, float(item.get("upload_speed") or 0))} if "upload_speed" in item else {}),
                **({"upload_eta": None if item.get("upload_eta") is None else max(0.0, float(item.get("upload_eta") or 0))} if "upload_eta" in item else {}),
            }
            for item in items_payload if isinstance(item, dict)
        ]
        if metadata.get("appendable"):
            persisted_items = [
                dict(item) if isinstance(item, dict) else {"name": str(item)}
                for item in metadata.get("items", [])
            ]
            if len(updates["items"]) < len(persisted_items):
                updates["items"].extend(persisted_items[len(updates["items"]):])

        updates["total_items"] = len(updates["items"])
        updates["completed_items"] = sum(item["status"] == "completed" for item in updates["items"])

    if "current_name" in payload:
        updates["current_name"] = str(payload.get("current_name") or "")[:500]

    latest_item_count = len(updates.get("items", metadata.get("items", []))) if isinstance(
        updates.get("items", metadata.get("items", [])), list
    ) else max(0, int(metadata.get("total_items") or 0))

    if "current_index" in payload:
        updates["current_index"] = max(0, min(int(payload.get("current_index") or 0), latest_item_count))

    if "completed_items" in payload:
        updates["completed_items"] = max(0, min(int(payload.get("completed_items") or 0), latest_item_count))

    if "current_job_id" in payload:
        current_job_id = str(payload.get("current_job_id") or "")
        updates["current_job_id"] = current_job_id

        if current_job_id:
            child_ids = [str(value) for value in metadata.get("child_job_ids", [])]

            if current_job_id not in child_ids:
                child_ids.append(current_job_id)

            updates["child_job_ids"] = child_ids

    if "item_index" in payload and "item_status" in payload:
        try:
            item_index = int(cast("str | int | float | bool", payload.get("item_index")))

        except (TypeError, ValueError):
            raise HTTPException(status_code=422, detail="Invalid upload item index")

        item_status = str(payload.get("item_status") or "queued")

        if item_status not in {"queued", "uploading", "completed", "error", "cancelled", "skipped"}:
            raise HTTPException(status_code=422, detail="Invalid upload item status")

        items = [dict(item) if isinstance(item, dict) else {"name": str(item)} for item in metadata.get("items", [])]

        if 0 <= item_index < len(items):
            items[item_index]["status"] = item_status
            items[item_index]["message"] = str(payload.get("item_message") or item_status.title())[:300]

            if "item_transfer" in payload:
                try:
                    items[item_index]["transfer"] = max(0, int(payload.get("item_transfer") or 0))
                except (TypeError, ValueError):
                    raise HTTPException(status_code=422, detail="Invalid upload item transfer")

            if "item_total" in payload:
                try:
                    items[item_index]["total"] = max(0, int(payload.get("item_total") or 0))
                except (TypeError, ValueError):
                    raise HTTPException(status_code=422, detail="Invalid upload item total")

            if "item_progress" in payload:
                try:
                    item_progress = float(payload.get("item_progress") or 0)
                except (TypeError, ValueError):
                    raise HTTPException(status_code=422, detail="Invalid upload item progress")
                updates_item_progress = max(0.0, min(100.0, item_progress))
                items[item_index]["progress"] = updates_item_progress

            if item_status == "completed":
                completed_size = max(
                    0,
                    int(items[item_index].get("size") or 0),
                    int(items[item_index].get("total") or 0),
                )
                items[item_index]["total"] = completed_size
                items[item_index]["transfer"] = completed_size
                items[item_index]["progress"] = 100.0

            updates["items"] = items

    if status == "error":
        # Prefer the latest item snapshot supplied by the tray's child-status
        # recovery. Falling back to persisted items also supports older clients.
        raw_items = updates.get("items", metadata.get("items", []))
        items = [dict(item) if isinstance(item, dict) else {"name": str(item)} for item in raw_items]
        active_error_assigned = False

        for item in items:
            item_status = str(item.get("status") or "queued")

            if item_status == "queued":
                item["status"] = "skipped"
                item["message"] = "Not started"

            elif item_status in {"downloading", "uploading"}:
                if not active_error_assigned:
                    item["status"] = "error"
                    item["message"] = updates.get("message", "Upload failed")
                    active_error_assigned = True

                else:
                    item["status"] = "skipped"
                    item["message"] = "Not started after failure"

        updates["items"] = items
        updates["total_items"] = len(items)
        updates["completed_items"] = sum(item.get("status") == "completed" for item in items)

    try:
        updated = await update_upload_batch(batch_id, user.username, **updates)
    except KeyError:
        # A terminal batch can be removed after the initial read above but before
        # this locked write. Late browser progress snapshots are expected in that
        # small window, so treat the already-removed batch as an idempotent no-op.
        return JSONResponse({"batch_id": batch_id, "status": "removed"})

    return JSONResponse({"batch_id": batch_id, "status": str(updated.get("status") or "queued")})


@router.post("/upload-batches/{batch_id}/pause")
async def pause_upload_batch(
    batch_id: str,
    payload: dict[str, object] = Body(...),
    user: User = Depends(get_current_user),
) -> JSONResponse:
    """Pause/resume a browser-managed upload batch."""

    metadata = await get_upload_batch_metadata(batch_id)
    if metadata is None or metadata.get("username") != user.username:
        raise HTTPException(status_code=404, detail="Upload task not found")

    if metadata.get("status") in {"completed", "error", "cancelled"}:
        return JSONResponse({"batch_id": batch_id, "status": str(metadata.get("status"))})

    paused = bool(payload.get("paused"))
    # Link/torrent jobs run entirely in backend generators. They cannot be
    # safely suspended at an arbitrary byte boundary, so don't pretend otherwise.
    if paused and metadata.get("kind") == "link":
        raise HTTPException(
            status_code=409,
            detail="Pause is currently supported for browser file uploads only. Link and torrent imports cannot be paused safely yet.",
        )

    current_job_id = str(metadata.get("current_job_id") or "")
    if paused and not current_job_id:
        raise HTTPException(status_code=409, detail="Upload has not started yet; wait until file transfer begins before pausing.")

    if current_job_id:
        # The child job drives both sides of this pipeline: browser chunks arrive
        # through wait_for_all_chunks while Discord chunks are sent by upload_growing_file.
        # Publish the pause flag here so both workers observe the same state.
        job_metadata = await get_upload_job_metadata(current_job_id)
        if job_metadata and job_metadata.get("username") == user.username:
            job_metadata["paused"] = paused
            await Redis.set_json(upload_job_key(current_job_id), job_metadata)

            try:
                progress: Progress = cast("Progress", await Redis.get(current_job_id, "Progress"))
                if paused:
                    metadata["paused_progress_message"] = str(progress.message or "")
                    metadata["paused_upload_speed"] = float(progress.upload_speed or 0)
                    metadata["paused_download_speed"] = float(progress.download_speed or 0)
                    progress.message = "Paused by you"
                    progress.upload_speed = 0
                    progress.download_speed = 0
                    await Redis.set(current_job_id, progress)
                elif progress.message == "Paused by you":
                    progress.message = str(metadata.get("paused_progress_message") or "Receiving and uploading")
                    progress.upload_speed = float(metadata.get("paused_upload_speed") or 0)
                    progress.download_speed = float(metadata.get("paused_download_speed") or 0)
                    await Redis.set(current_job_id, progress)
            except KeyError:
                pass

    metadata = await update_upload_batch(
        batch_id,
        user.username,
        paused=paused,
        status="paused" if paused else ("uploading" if metadata.get("current_job_id") else "queued"),
        message="Paused by you" if paused else "Resuming upload",
        paused_at=time() if paused else None,
    )
    return JSONResponse({"batch_id": batch_id, "status": str(metadata.get("status") or "queued"), "paused": bool(metadata.get("paused"))})


@router.post("/upload-batches/{batch_id}/cancel")
async def cancel_upload_batch(batch_id: str, user: User = Depends(get_current_user)) -> JSONResponse:
    """Cancel the active item and prevent remaining queued items from starting."""

    async with upload_operation_lock(f"upload:batch-operation-lock:{batch_id}"):
        metadata = await get_upload_batch_metadata(batch_id)

        # Clear Uploads may have completed first. Cancellation is idempotent once
        # the batch has already been removed, so do not turn a late click into 404/500.
        if metadata is None:
            return JSONResponse({"batch_id": batch_id, "status": "removed"})
        if metadata.get("username") != user.username:
            raise HTTPException(status_code=404, detail="Upload task not found")

        if metadata.get("status") in {"completed", "error"}:
            return JSONResponse({"batch_id": batch_id, "status": str(metadata.get("status"))})

        try:
            metadata = await update_upload_batch(
                batch_id,
                user.username,
                cancelled=True,
                cancelled_at=time(),
                status="cancelled",
                message="Upload task cancelled",
            )
        except KeyError:
            return JSONResponse({"batch_id": batch_id, "status": "removed"})

        if metadata.get("status") != "cancelled":
            return JSONResponse({"batch_id": batch_id, "status": str(metadata.get("status") or "queued")})

        child_ids = [str(value) for value in metadata.get("child_job_ids", [])]
        current_child = str(metadata.get("current_job_id") or "")

        if current_child and current_child not in child_ids:
            child_ids.append(current_child)

        completed_during_cancel = False

        for child_id in reversed(child_ids):
            child_meta = await get_upload_job_metadata(child_id)

            if not child_meta or child_meta.get("username") != user.username:
                continue

            try:
                child_progress: Progress = cast("Progress", await Redis.get(child_id, "Progress"))
                child_status = resolve_upload_job_status(str(child_progress.message or ""), child_meta)

            except KeyError:
                child_status = resolve_upload_job_status("Waiting for upload", child_meta)

            if child_status == "completed" and child_id == current_child:
                # The browser queue can be between a completed child and the combined
                # next-item transition PATCH. Preserve the just-finished file on cancel.
                completed_during_cancel = True
                break

            if child_status == "cancelled":
                cancel_upload_task(child_id)
                continue
            if child_status != "uploading":
                continue

            try:
                await cancel_upload_job_state(child_id, user.username)

            except HTTPException as error:
                if error.status_code != 409:
                    raise

                try:
                    finished_progress: Progress = cast("Progress", await Redis.get(child_id, "Progress"))
                    finished_meta = await get_upload_job_metadata(child_id)
                    completed_during_cancel = resolve_upload_job_status(str(finished_progress.message or ""), finished_meta or {}) == "completed"

                except KeyError:
                    completed_during_cancel = False

            break

        metadata = await get_upload_batch_metadata(batch_id) or metadata
        item_states = [dict(item) if isinstance(item, dict) else {"name": str(item)} for item in metadata.get("items", [])]
        current_index = int(metadata.get("current_index") or 0)
        message = "Upload task cancelled"

        # Sparse byte progress is stored separately from the batch JSON. Copy the last
        # confirmed values into the terminal item so cancellation does not reset its tray progress.
        if 0 <= current_index < len(item_states):
            raw_progress = await Redis.redis.hget(upload_batch_progress_key(batch_id), str(current_index))
            if raw_progress:
                try:
                    progress_state = json.loads(raw_progress)
                    if isinstance(progress_state, dict):
                        for field in ("transfer", "total", "progress"):
                            if field in progress_state:
                                item_states[current_index][field] = progress_state[field]
                except (TypeError, ValueError):
                    pass

        if completed_during_cancel and 0 <= current_index < len(item_states):
            current_item = item_states[current_index]
            current_item["status"] = "completed"
            current_item["message"] = "Completed while cancellation was requested"
            message = "Cancelled remaining items; the active item completed as cancellation arrived"

        for item in item_states:
            # A torrent row can be actively downloading without having entered the
            # uploading phase. Treat every nonterminal phase as cancelled so stale
            # download progress cannot remain visible after the parent is cancelled.
            if item.get("status") not in {"completed", "error", "failed", "cancelled", "skipped"}:
                item["status"] = "cancelled"
                item["message"] = "Cancelled or skipped"

        try:
            await update_upload_batch(
                batch_id,
                user.username,
                cancelled=True,
                status="cancelled",
                message=message,
                items=item_states,
                total_items=len(item_states),
                completed_items=sum(1 for item in item_states if item.get("status") == "completed"),
            )
        except KeyError:
            # A stale batch deletion outside this request's normal clear path must
            # still leave cancellation as a safe, idempotent operation.
            return JSONResponse({"batch_id": batch_id, "status": "removed"})

        return JSONResponse({"batch_id": batch_id, "status": "cancelled"})


@router.post("/upload-batches/{batch_id}/items/{item_index}/cancel")
async def cancel_upload_batch_item(
        batch_id: str,
        item_index: int,
        user: User = Depends(get_current_user),
) -> JSONResponse:
    """Cancel a queued or active item without cancelling the remaining queue."""

    async with upload_operation_lock(f"upload:batch-operation-lock:{batch_id}"):
        return await _cancel_upload_batch_item_locked(batch_id, item_index, user)


async def _cancel_upload_batch_item_locked(batch_id: str, item_index: int, user: User) -> JSONResponse:
    metadata = await get_upload_batch_metadata(batch_id)
    if metadata is None or metadata.get("username") != user.username:
        raise HTTPException(status_code=404, detail="Upload task not found")
    if metadata.get("cancelled") or metadata.get("status") in {"completed", "error", "cancelled"}:
        raise HTTPException(status_code=409, detail="The upload queue is no longer active")

    items = [dict(item) if isinstance(item, dict) else {"name": str(item)} for item in metadata.get("items", [])]
    if not 0 <= item_index < len(items):
        raise HTTPException(status_code=404, detail="Upload queue item not found")
    item = items[item_index]
    item_status = str(item.get("status") or "queued")
    current_index = int(metadata.get("current_index") or 0)

    # Group members have separate backend tasks and leases. Never apply the
    # old sequential-index cancellation rules to them.
    group_kind = str(metadata.get("ingestion_type") or "")
    group_job_id = str(metadata.get("current_job_id") or "")
    if group_kind in {"http_directory", "google_drive_folder", "youtube_playlist"}:
        if item_status in {"completed", "error", "failed", "cancelled", "skipped"}:
            result = item_status
        else:
            result = request_group_cancel(group_job_id, int(item["file_index"]))
            if result == "unavailable":
                raise HTTPException(status_code=409, detail="File is finalizing or no longer active; refresh its status")
        return JSONResponse({"batch_id": batch_id, "item_index": item_index,
                             "item_status": result, "status": "uploading", "continued": True})

    # Future rows have no worker yet; cancelling one must not affect the active item.
    if item_index > current_index and item_status in {"queued", "available", "waiting_slot", "connecting"}:
        item["status"] = "cancelled"
        item["message"] = "Cancelled by you"
        updated = await update_upload_batch(
            batch_id,
            user.username,
            items=items,
            completed_items=sum(entry.get("status") == "completed" for entry in items),
            message=f"Cancelled queued item {str(item.get('name') or item_index + 1)}",
        )
        await Redis.redis.hdel(upload_batch_progress_key(batch_id), str(item_index))
        write_log(
            "INFO", Database, "UPLOAD QUEUE", user.username,
            f"Cancelled queued item batch_id={batch_id} item_index={item_index}; active item and remaining queue preserved.",
        )
        return JSONResponse({
            "batch_id": batch_id,
            "item_index": item_index,
            "item_status": "cancelled",
            "status": str(updated.get("status") or "uploading"),
            "continued": True,
        })

    if item_index < current_index:
        raise HTTPException(status_code=409, detail="This queue item has already passed its processing position")
    if item_status in {"completed", "error", "failed", "cancelled", "skipped"}:
        return JSONResponse({
            "batch_id": batch_id,
            "item_index": item_index,
            "item_status": item_status,
            "status": str(metadata.get("status") or "uploading"),
            "continued": True,
        })

    child_id = str(metadata.get("current_job_id") or "")
    child_progress: Progress | None = None
    child_metadata: dict[str, object] | None = None

    # The child can be registered a moment before the browser publishes current_job_id.
    # Recover that in-flight child from the batch's ordered child list during this window.
    candidate_child_ids = [child_id] if child_id else []
    candidate_child_ids.extend(
        str(value) for value in reversed(metadata.get("child_job_ids", []))
        if str(value) and str(value) not in candidate_child_ids
    )
    for candidate_id in candidate_child_ids:
        candidate_metadata = await get_upload_job_metadata(candidate_id)
        try:
            candidate_item_index = int(candidate_metadata.get("batch_item_index", -1)) if candidate_metadata else -1
        except (TypeError, ValueError):
            candidate_item_index = -1
        if (
                candidate_metadata
                and candidate_metadata.get("username") == user.username
                and str(candidate_metadata.get("batch_id") or "") == batch_id
                and candidate_item_index == item_index
        ):
            child_id = candidate_id
            child_metadata = candidate_metadata
            break

    if child_id:
        child_metadata = child_metadata or await get_upload_job_metadata(child_id)
        if (
                child_metadata is None
                or child_metadata.get("username") != user.username
                or str(child_metadata.get("batch_id") or "") != batch_id
                or int(child_metadata.get("batch_item_index", -1)) != item_index
        ):
            raise HTTPException(status_code=409, detail="The active upload does not match this queue item")

        try:
            child_progress = cast("Progress", await Redis.get(child_id, "Progress"))
        except KeyError:
            child_progress = None

        if child_progress is None:
            # A pending child has no transfer worker yet, but its registration can
            # still be cancelled safely and its staging metadata cleaned up.
            try:
                await cancel_upload_job_state(child_id, user.username)
            except HTTPException as error:
                if error.status_code != 409:
                    raise

        if child_progress is not None:
            child_status = resolve_upload_job_status(str(child_progress.message or ""), child_metadata)
            if child_status == "completed":
                completed_size = max(0, int(item.get("size") or item.get("total") or child_progress.total or 0))
                item.update({
                    "status": "completed",
                    "message": "Uploaded successfully",
                    "size": completed_size,
                    "total": completed_size,
                    "transfer": completed_size,
                    "progress": 100.0,
                    "download_transfer": completed_size,
                    "download_total": completed_size,
                    "upload_transfer": completed_size,
                    "upload_total": completed_size,
                })
                updated = await update_upload_batch(
                    batch_id,
                    user.username,
                    items=items,
                    completed_items=sum(entry.get("status") == "completed" for entry in items),
                )
                return JSONResponse({
                    "batch_id": batch_id,
                    "item_index": item_index,
                    "item_status": "completed",
                    "status": str(updated.get("status") or "uploading"),
                    "continued": True,
                })

            if child_status == "uploading":
                try:
                    await cancel_upload_job_state(child_id, user.username)
                except HTTPException as error:
                    if error.status_code != 409:
                        raise
                    latest_progress = await Redis.get(child_id, "Progress")
                    latest_metadata = await get_upload_job_metadata(child_id) or child_metadata
                    if resolve_upload_job_status(str(latest_progress.message or ""), latest_metadata or {}) == "completed":
                        completed_size = max(0, int(item.get("size") or item.get("total") or latest_progress.total or 0))
                        item.update({
                            "status": "completed",
                            "message": "Uploaded successfully",
                            "size": completed_size,
                            "total": completed_size,
                            "transfer": completed_size,
                            "progress": 100.0,
                            "download_transfer": completed_size,
                            "download_total": completed_size,
                            "upload_transfer": completed_size,
                            "upload_total": completed_size,
                        })
                        updated = await update_upload_batch(
                            batch_id,
                            user.username,
                            items=items,
                            completed_items=sum(entry.get("status") == "completed" for entry in items),
                        )
                        return JSONResponse({
                            "batch_id": batch_id,
                            "item_index": item_index,
                            "item_status": "completed",
                            "status": str(updated.get("status") or "uploading"),
                            "continued": True,
                        })
                    raise

    # Preserve the last confirmed byte counters on the cancelled card. These are
    # per-file values; the parent batch remains uploading so the browser can advance.
    if child_progress is not None:
        download_total = max(0, int(child_progress.download_total or item.get("size") or 0))
        download_transfer = max(0, int(child_progress.download_transfer or 0))
        upload_total = max(0, int(child_progress.total or item.get("size") or 0))
        upload_transfer = max(0, int(child_progress.transfer or 0))
        upload_transfer = min(upload_transfer, download_transfer)
        item.update({
            "download_transfer": download_transfer,
            "download_total": download_total,
            "upload_transfer": upload_transfer,
            "upload_total": upload_total,
        })

    item["status"] = "cancelled"
    item["message"] = "Cancelled by you"
    updated = await update_upload_batch(
        batch_id,
        user.username,
        items=items,
        completed_items=sum(entry.get("status") == "completed" for entry in items),
        message=f"Cancelled {str(item.get('name') or 'current file')}; continuing queue",
    )
    await Redis.redis.hdel(upload_batch_progress_key(batch_id), str(item_index))

    write_log(
        "INFO",
        Database,
        "UPLOAD QUEUE",
        user.username,
        f"Cancelled one file item batch_id={batch_id} item_index={item_index} child_job_id={child_id or '-'}; remaining items stay queued.",
    )
    return JSONResponse({
        "batch_id": batch_id,
        "item_index": item_index,
        "item_status": "cancelled",
        "status": str(updated.get("status") or "uploading"),
        "continued": True,
    })


async def _delete_upload_batch(batch_id: str, username: str, *, cancel_active: bool = False) -> None:
    """Serialize whole-batch deletion with any in-flight cancellation workflow."""

    async with upload_operation_lock(f"upload:batch-operation-lock:{batch_id}"):
        await _delete_upload_batch_locked(batch_id, username, cancel_active=cancel_active)


async def _delete_upload_batch_locked(batch_id: str, username: str, *, cancel_active: bool = False) -> None:
    """Delete a terminal batch and the child job records belonging to it."""

    metadata = await get_upload_batch_metadata(batch_id)

    if metadata is None:
        # Serialize stale-index cleanup with late progress writes and concurrent
        # dismiss requests that use the same per-batch lock.
        batch_lock = Redis.redis.lock(f"upload:batch-lock:{batch_id}", timeout=60, blocking_timeout=30)
        async with batch_lock:
            latest = await get_upload_batch_metadata(batch_id)
            if latest is not None and latest.get("username") != username:
                raise HTTPException(status_code=404, detail="Upload task not found")
            if latest is None:
                await Redis.redis.srem(user_upload_batches_key(username), batch_id)
                await Redis.delete_key(upload_batch_progress_key(batch_id))
        return

    if metadata.get("username") != username:
        raise HTTPException(status_code=404, detail="Upload task not found")

    child_ids = [str(value) for value in metadata.get("child_job_ids", [])]

    if metadata.get("status") in {"queued", "uploading", "paused"}:
        if not cancel_active:
            raise HTTPException(status_code=409, detail="Cancel the active upload task before removing it")

        metadata = await update_upload_batch(
            batch_id,
            username,
            cancelled=True,
            cancelled_at=time(),
            status="cancelled",
            message="Upload task cancelled and removed",
        )
        if metadata.get("status") != "cancelled":
            raise HTTPException(status_code=409, detail="Upload task is already finishing")

        child_ids = [str(value) for value in metadata.get("child_job_ids", [])]
        current_child = str(metadata.get("current_job_id") or "")

        if current_child and current_child not in child_ids:
            child_ids.append(current_child)

        for child_id in reversed(child_ids):
            child_meta = await get_upload_job_metadata(child_id)

            if not child_meta or child_meta.get("username") != username:
                continue

            try:
                child_progress: Progress = cast("Progress", await Redis.get(child_id, "Progress"))
                child_status = resolve_upload_job_status(str(child_progress.message or ""), child_meta)

            except KeyError:
                continue

            if child_status != "uploading":
                continue

            try:
                await cancel_upload_job_state(child_id, username)

            except HTTPException as error:
                if error.status_code != 409:
                    raise

        await update_upload_batch(
            batch_id,
            username,
            cancelled=True,
            status="cancelled",
            message="Upload task cancelled and removed",
        )

    # Do not remove staging data or job metadata while a cancelled worker is
    # still unwinding. Clear Uploads can skip this batch and retry after cleanup.
    current_child = str(metadata.get("current_job_id") or "")
    if current_child and current_child not in child_ids:
        child_ids.append(current_child)
    for child_id in child_ids:
        child_meta = await get_upload_job_metadata(child_id)
        if not child_meta or child_meta.get("username") != username:
            continue
        try:
            child_progress = await Redis.get(child_id, "Progress")
            child_status = resolve_upload_job_status(str(child_progress.message or ""), child_meta)
        except KeyError:
            child_status = resolve_upload_job_status("Waiting for upload", child_meta)
        if child_status == "uploading":
            # A failed cancellation request may have marked only the parent.
            # Never delete a child that has not reached its own terminal state.
            if metadata.get("cancelled") or metadata.get("status") == "cancelled":
                await cancel_upload_job_state(child_id, username)
            else:
                raise HTTPException(status_code=409, detail="Upload is still active; cancel it before removing")
        if upload_worker_active(child_id):
            raise HTTPException(status_code=409, detail="Upload cleanup is still running; try removing it again shortly")

    for child_id in child_ids:
        child_meta = await get_upload_job_metadata(child_id)
        if child_meta and child_meta.get("username") == username:
            await cleanup_upload_artifacts(child_id)
            await Redis.redis.srem(user_upload_jobs_key(username), child_id)
            await Redis.delete_key(upload_job_key(child_id))
            await Redis.delete(child_id, "Progress")
            await Redis.redis.expire(terminal_upload_job_key(child_id), 24 * 60 * 60)

    # Use the same lock as update_upload_batch(). Once this block removes
    # the key, any already-in-flight PATCH will observe the missing batch and
    # return the idempotent "removed" response instead of leaking a KeyError.
    batch_lock = Redis.redis.lock(f"upload:batch-lock:{batch_id}", timeout=60, blocking_timeout=30)
    async with batch_lock:
        latest = await get_upload_batch_metadata(batch_id)
        if latest is not None and latest.get("username") != username:
            raise HTTPException(status_code=404, detail="Upload task not found")

        await Redis.redis.srem(user_upload_batches_key(username), batch_id)
        await Redis.delete_key(upload_batch_progress_key(batch_id))
        await Redis.delete_key(upload_batch_key(batch_id))


@router.delete("/upload-batches/{batch_id}")
async def dismiss_upload_batch(batch_id: str, user: User = Depends(get_current_user)) -> JSONResponse:
    """Remove one terminal task from the tray."""

    await _delete_upload_batch(batch_id, user.username)
    return JSONResponse({"message": "Upload task removed"})


@router.delete("/upload-batches")
async def clear_upload_batches(user: User = Depends(get_current_user)) -> JSONResponse:
    """Clear terminal tasks and terminal rows inside active multi-file batches."""

    terminal_statuses = {"completed", "error", "failed", "cancelled", "skipped"}
    batch_ids = await Redis.redis.smembers(user_upload_batches_key(user.username))
    removed_batch_ids: list[str] = []
    dismissed_items: dict[str, list[int]] = {}
    deferred_batch_ids: list[str] = []

    async def remove_terminal_batch(batch_id: str) -> None:
        try:
            await _delete_upload_batch(batch_id, user.username)
        except HTTPException as error:
            if error.status_code not in {409, 503}:
                raise
            deferred_batch_ids.append(batch_id)
        else:
            removed_batch_ids.append(batch_id)

    # Reconcile child-job results before deciding what is terminal. In particular,
    # a browser-file batch may still be uploading while earlier file rows completed
    # or failed and later files remain queued.
    await list_user_upload_batches(user.username)

    for raw_batch_id in list(batch_ids):
        batch_id = str(raw_batch_id)
        metadata = await get_upload_batch_metadata(batch_id)

        # Clean stale account-index entries, but never touch a batch owned by another user.
        if metadata is None:
            await remove_terminal_batch(batch_id)
            continue

        if metadata.get("username") != user.username:
            continue

        batch_status = str(metadata.get("status") or "queued").lower()
        if batch_status in terminal_statuses:
            await remove_terminal_batch(batch_id)
            continue

        raw_items = metadata.get("items")
        if not isinstance(raw_items, list):
            continue

        # Keep the original item indexes intact. The browser queue runner and its
        # child jobs address items by index, so removing rows from this list would
        # corrupt current_index and per-item cancellation/progress references.
        items = [
            dict(item) if isinstance(item, dict) else {"name": str(item)}
            for item in raw_items
        ]
        terminal_indexes: list[int] = []

        for item_index, item in enumerate(items):
            item_status = str(item.get("status") or "queued").lower()
            if item_status in terminal_statuses and not item.get("dismissed"):
                item["dismissed"] = True
                terminal_indexes.append(item_index)

        if terminal_indexes:
            await update_upload_batch(batch_id, user.username, items=items)
            await Redis.redis.hdel(
                upload_batch_progress_key(batch_id),
                *(str(index) for index in terminal_indexes),
            )
            dismissed_items[batch_id] = terminal_indexes

    return JSONResponse({
        "message": "Terminal upload history cleared",
        "removed_batch_ids": removed_batch_ids,
        "dismissed_items": dismissed_items,
        "deferred_batch_ids": deferred_batch_ids,
    })


