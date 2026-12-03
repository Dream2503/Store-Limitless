"""Import public HTTP directory-index pages as multi-file folder uploads."""

from __future__ import annotations

from asyncio import Queue, Task, create_task, gather, sleep, to_thread
from collections.abc import AsyncGenerator
from contextlib import aclosing, nullcontext
from dataclasses import dataclass
from datetime import datetime, timezone
import json
from html.parser import HTMLParser
from shutil import which
import os
import re
from time import monotonic
from urllib.parse import parse_qsl, unquote, urlencode, urljoin, urlsplit, urlunsplit
from typing import Any

from requests import Response
from core.ingestion.public_http import get

from backend.database.models import Directory, File
from core.discord_storage import Discord
from core.utils import JsonObject, get_file_mime_type, sanitize_sensitive_urls, write_log
from core.ingestion.sources import ensure_torrent_directory, safe_torrent_component, torrent_relative_parts
from core.transfers.progress import Progress
from core.ingestion.groups import (new_group_id, start_group_member, group_file_slot,
                                   drain_group_members, probe_size)
from core.ingestion.queue import ReservationSizeChanged


# Compatibility re-exports keep callers of the original module working.
from core.ingestion.http_directory_listing import (
    HttpDirectoryEntry,
    HttpDirectoryListing,
    _AndroidRenderResponse,
    _AndroidBhadooPage,
    _AnchorParser,
    _BhadooRowsParser,
    _parse_listing_size,
    _is_same_origin,
    _clean_http_url,
    _read_html,
    _is_html_listing,
    _directory_page_url,
    _extract_page_entries,
    _browser_executable,
    _inspect_bhadoo_html_directory_sync,
    _inspect_http_directory_sync,
    inspect_http_directory,
    MAX_DIRECTORY_PAGES,
    MAX_DIRECTORY_FILES,
    MAX_LISTING_BYTES,
    REQUEST_HEADERS,
)


async def download_http_directory(
        file: File,
        listing: HttpDirectoryListing,
        selected_files: set[int] | None = None,
        *, group_id: str | None = None,
) -> AsyncGenerator[Progress]:
    """Download every indexed file and store it beneath a new directory in StoreLimitless."""

    storage = Discord

    base_directory = await Directory.get(file.username, did=file.directory_id)
    if base_directory is None or base_directory.id is None:
        raise ValueError("The destination directory no longer exists")

    # No group-level capacity lease or fixed worker count: each child is admitted
    # by the same scheduler as every other account's transfers.
    group_id = group_id or new_group_id()

    progress = Progress(listing.root_name, "Creating directories", 0)
    progress.ingestion_type = "http_directory"
    progress.download_active = True

    root_directory = await ensure_torrent_directory(file.username, base_directory, (listing.root_name,))
    directory_cache: dict[tuple[str, ...], Directory] = {(): root_directory}
    items: list[JsonObject] = []
    work_items: list[tuple[int, HttpDirectoryEntry, Directory, JsonObject]] = []
    workers: list[Task[None]] = []

    selected_entries = [
        (index, entry)
        for index, entry in enumerate(listing.entries)
        if selected_files is None or index in selected_files
    ]
    if selected_files is not None and (not selected_files or len(selected_entries) != len(selected_files)):
        raise ValueError("The selected HTTP directory file indexes are invalid or no longer available")

    for index, entry in selected_entries:
        parent_parts = entry.relative_parts[:-1]
        target_directory = directory_cache.get(parent_parts)
        if target_directory is None:
            target_directory = await ensure_torrent_directory(
                file.username,
                base_directory,
                (listing.root_name, *parent_parts),
            )
            directory_cache[parent_parts] = target_directory

        relative_path = "/".join((listing.root_name, *entry.relative_parts))
        item: JsonObject = {
            "file_index": index,
            "torrent_index": 0,
            "name": relative_path,
            "path": relative_path,
            "size": entry.size,
            "total": entry.size,
            "transfer": 0,
            "download_transfer": 0,
            "download_total": entry.size,
            "download_speed": 0.0,
            "download_eta": None,
            "upload_transfer": 0,
            "upload_total": 0,
            "upload_speed": 0.0,
            "upload_eta": None,
            "status": "queued",
            "download_complete": False,
            "message": "Queued for download",
        }
        items.append(item)
        work_items.append((index, entry, target_directory, item))

    def refresh_snapshot(message: str | None = None) -> None:
        """Publish aggregate download/storage progress and per-file details."""

        download_transfer = 0
        download_total = 0
        upload_transfer = 0
        upload_total = 0
        download_speed = 0.0
        upload_speed = 0.0

        sample_at = monotonic()
        for item in items:
            size = max(0, int(item.get("size") or item.get("total") or 0))
            status = str(item.get("status") or "queued")
            item_download = max(0, int(item.get("download_transfer") or 0))
            item_download_total = max(0, int(item.get("download_total") or 0))
            item_upload = max(0, int(item.get("upload_transfer") or 0))
            item_upload_total = max(0, int(item.get("upload_total") or 0))

            if status == "completed":
                item_download = max(item_download, size)
                item_upload = max(item_upload, size)
                item_download_total = max(item_download_total, size)
                item_upload_total = max(item_upload_total, size)

            item["download_transfer"] = item_download
            item["upload_transfer"] = item_upload

            for phase, counter, phase_total in (
                ("download", item_download, item_download_total),
                ("upload", item_upload, item_upload_total),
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
                        # Ignore the idle gap and start a fresh rate window after a pause.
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

                if phase_total > 0 and counter >= phase_total:
                    speed = 0.0
                elif phase == "download" and bool(item.get("download_complete")):
                    speed = 0.0
                elif phase == "upload" and status != "uploading":
                    speed = 0.0

                item[f"{phase}_speed"] = speed
                item[f"{phase}_eta"] = (
                    max(0.0, (phase_total - counter) / speed)
                    if phase_total > counter and speed > 0 else None
                )
                item[f"_{phase}_sample_at"] = sample_at_next
                item[f"_{phase}_sample_bytes"] = sample_bytes_next
                item[f"_{phase}_last_moved_at"] = last_moved_at

            download_transfer += item_download
            download_total += item_download_total
            upload_transfer += item_upload
            upload_total += item_upload_total
            download_speed += max(0.0, float(item.get("download_speed") or 0))
            upload_speed += max(0.0, float(item.get("upload_speed") or 0))

        progress.name = listing.root_name
        progress.ingestion_type = "http_directory"
        # A file waiting for a shared transfer slot has not started its source
        # request yet. Only count files with an active source transfer here.
        progress.download_active = any(
            item.get("status") in {"downloading", "uploading"}
            and not bool(item.get("download_complete"))
            for item in items
        )
        progress.download_transfer = download_transfer
        progress.download_total = download_total
        progress.transfer = upload_transfer
        progress.total = upload_total
        progress.download_speed = download_speed
        progress.upload_speed = upload_speed
        progress.download_eta = (
            max(0.0, (download_total - download_transfer) / download_speed)
            if download_total > download_transfer and download_speed > 0 else None
        )
        progress.upload_eta = (
            max(0.0, (upload_total - upload_transfer) / upload_speed)
            if upload_total > upload_transfer and upload_speed > 0 else None
        )
        progress.torrent_items = [
            {key: value for key, value in item.items() if not key.startswith("_")}
            for item in items
        ]
        progress.file_counts = {
            "discovered": len(items),
            "pending": sum(item.get("status") in {"queued", "waiting_slot", "connecting"} for item in items),
            "waiting_slot": sum(item.get("status") == "waiting_slot" for item in items),
            "connecting": sum(item.get("status") == "connecting" for item in items),
            "downloading": sum(
                item.get("status") == "downloading"
                or item.get("status") == "uploading" and not bool(item.get("download_complete"))
                for item in items
            ),
            "downloaded": sum(bool(item.get("download_complete")) for item in items),
            "waiting_upload": sum(item.get("status") == "waiting_upload" for item in items),
            "uploading": sum(item.get("status") == "uploading" for item in items),
            "completed": sum(item.get("status") == "completed" for item in items),
            "failed": sum(item.get("status") == "error" for item in items),
            "cancelled": sum(item.get("status") in {"cancelled", "skipped"} for item in items),
        }
        if message:
            progress.message = message

    async def download_worker(work) -> None:
        from core.ingestion.download import download_unprocessed_link
        from core.ingestion.space_estimate import _http_size

        index, entry, target_directory, item = work
        relative_parts = entry.relative_parts
        target_path = "/".join((listing.root_name, *relative_parts))
        local_file_name = relative_parts[-1]
        remote_file = File(
            directory_id=int(target_directory.id),
            name=local_file_name,
            type=entry.mime_type or get_file_mime_type(local_file_name) or "application/octet-stream",
            size=entry.size,
            modified_at=datetime.now(timezone.utc),
            links=[],
            username=file.username,
        )

        try:
            item.update(status="connecting", message="Checking required disk space")
            # Listing badges are estimates, sometimes rounded or stale. Only
            # source metadata can establish a bounded disk reservation.
            size = await probe_size(_http_size, entry.url, entry.referer)
            for attempt in range(3):
                item.update(size=size or 0, total=size or 0, download_total=size or 0, upload_total=size or 0)
                remote_file.size = size or 0
                try:
                    async with group_file_slot(
                        group_id, item, file.username, size,
                        shared_unknown=(urlsplit(entry.url).hostname or "").lower().removeprefix("www.") != "drive.google.com",
                    ):
                        async with aclosing(download_unprocessed_link(remote_file, entry.url, referer=entry.referer,
                                                                            verify_reserved_size=True)) as download_stream:
                            async for child_progress in download_stream:
                                declared_download_size = max(0, int(child_progress.download_total or 0))
                                # Only use a stable source-size declaration here. child_progress.total
                                # can be the current growing-file size when Content-Length is absent;
                                # treating it as the final size marks a still-running download complete.
                                downloaded = max(0, int(child_progress.download_transfer or 0))
                                uploaded = max(0, int(child_progress.transfer or 0))
                                child_message = str(child_progress.message or "")
                                waiting_for_slot = child_message.casefold().startswith(
                                    "waiting for an available transfer slot"
                                )
                                connecting = child_message.casefold().startswith("connecting to source")
                                download_active = bool(child_progress.download_active)
                                source_finished = not waiting_for_slot and not connecting and not download_active

                                # While the source is running, use its declared size or the
                                # directory listing size. Once the producer stops, its final
                                # download_total is authoritative even when the listing size
                                # was stale or the server omitted Content-Length.
                                download_size = declared_download_size or (size or 0)
                                if source_finished:
                                    download_size = declared_download_size or downloaded

                                download_complete = source_finished
                                if download_size > 0:
                                    downloaded = min(downloaded, download_size)
                                    uploaded = min(uploaded, download_size)
                                if waiting_for_slot:
                                    stage = "waiting_slot"
                                    message = "Waiting for an available transfer slot"
                                elif connecting:
                                    stage = "connecting"
                                    message = "Connecting to source"
                                elif uploaded > 0 and not download_complete:
                                    stage = "uploading"
                                    message = (
                                        f"Downloading + uploading · "
                                        f"{downloaded * 100 / download_size:.1f}% downloaded"
                                        if download_size else "Downloading + uploading"
                                    )
                                elif uploaded > 0:
                                    stage = "uploading"
                                    message = (
                                        f"Uploading · {uploaded * 100 / max(1, download_size):.1f}%"
                                        if download_size else "Uploading"
                                    )
                                elif download_complete:
                                    stage = "waiting_upload"
                                    message = "Download complete · waiting for upload"
                                else:
                                    stage = "downloading"
                                    message = str(child_progress.message or "Downloading file")[:300]

                                item_size = (
                                    download_size
                                    if source_finished
                                    else max(int(item.get("size") or 0), download_size)
                                )
                                item.update({
                                    "name": target_path,
                                    "path": target_path,
                                    # While active, keep the stable advertised denominator. Once
                                    # finished, replace it with the final size observed by the producer.
                                    "size": item_size,
                                    "total": item_size,
                                    "transfer": uploaded,
                                    "download_transfer": downloaded,
                                    "download_total": download_size,
                                    "download_complete": download_complete,
                                    "upload_transfer": uploaded,
                                    "upload_total": download_size,
                                    "status": stage,
                                    "message": message,
                                })
                                await sleep(0)

                        item["_finalizing"] = True
                        await remote_file.save()
                        final_path = "/".join((listing.root_name, *relative_parts[:-1], remote_file.name))
                        final_size = max(0, int(remote_file.size or 0))
                        item.update({
                            "name": final_path,
                            "path": final_path,
                            "size": final_size,
                            "total": final_size,
                            "transfer": final_size,
                            "download_transfer": final_size,
                            "download_total": final_size,
                            "download_complete": True,
                            "upload_transfer": final_size,
                            "upload_total": final_size,
                            "download_speed": 0.0,
                            "download_eta": None,
                            "upload_speed": 0.0,
                            "upload_eta": None,
                            "status": "completed",
                            "message": "Completed",
                        })
                        write_log(
                            "INFO", storage, "HTTP DIRECTORY", file.username,
                            f"Imported HTTP directory file index={index} path={final_path!r} size={final_size}",
                        )
                    break
                except ReservationSizeChanged as error:
                    # The downloader checks response headers before writing or
                    # uploading any bytes. Leaving the slot releases the old
                    # reservation; the corrected size competes in the normal queue.
                    if attempt == 2 or error.size == size:
                        raise
                    size = error.size
                    item.update(status="waiting_slot", message="Rechecking disk space for actual file size")
                    write_log("INFO", storage, "HTTP DIRECTORY", file.username,
                              f"Requeueing file index={index}; {error}")
        except Exception as error:
            item.update({
                "status": "error",
                "message": f"Download/upload failed: {sanitize_sensitive_urls(str(error))[:180]}",
            })
            write_log(
                "ERROR", storage, "HTTP DIRECTORY", file.username,
                f"Failed to import HTTP directory entry {target_path!r}: {sanitize_sensitive_urls(str(error))}",
            )

    try:
        for work in work_items:
            workers.append(start_group_member(group_id, work[3], lambda work=work: download_worker(work)))

        while any(not worker.done() for worker in workers):
            if any(
                item.get("status") == "downloading"
                or item.get("status") == "uploading" and not bool(item.get("download_complete"))
                for item in items
            ):
                stage = "Downloading files"
            elif any(item.get("status") == "uploading" for item in items):
                stage = "Uploading files"
            elif any(item.get("status") == "connecting" for item in items):
                stage = "Connecting to source"
            elif any(item.get("status") == "waiting_slot" for item in items):
                stage = "Waiting for disk space"
            else:
                stage = "Waiting for downloads"
            refresh_snapshot(stage)
            yield progress
            await sleep(0.25)

        await gather(*workers, return_exceptions=True)
        failures = sum(item.get("status") == "error" for item in items)
        all_cancelled = all(item.get("status") in {"cancelled", "skipped"} for item in items)
        progress.download_active = False
        refresh_snapshot(
            f"Upload failed: {failures} of {len(items)} HTTP directory files failed"
            if failures else "Upload cancelled" if all_cancelled else "HTTP directory import complete"
        )
        yield progress
        write_log(
            "INFO" if not failures else "WARNING",
            storage,
            "HTTP DIRECTORY",
            file.username,
            f"HTTP directory import finished for {listing.root_name!r}: "
            f"{len(items) - failures} succeeded, {failures} failed",
        )
    finally:
        await drain_group_members(workers)
