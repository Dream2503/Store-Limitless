"""Coordinate file uploads and remote-link downloads through Discord storage."""

from __future__ import annotations

from asyncio import Task
from contextlib import aclosing
from pathlib import Path
from traceback import format_exc
from collections.abc import AsyncGenerator, Awaitable, Callable
from urllib.parse import ParseResult, parse_qs, urlparse

from backend.database.models import File, User
from core.discord_storage import Discord
from core.utils import sanitize_sensitive_urls, write_log
from core.ingestion.download import download_processed_link, download_unprocessed_link
from core.ingestion.sources import download_google_drive_folder, is_google_drive_folder_url
from core.ingestion.http_directory import download_http_directory, inspect_http_directory
from core.ingestion.youtube_playlist import is_youtube_playlist, download_youtube_playlist
from core.transfers.progress import Progress, upload_growing_file
from core.ingestion.queue import (
    IngestionUploadTicket,
    cancel_ingestion_upload,
    enqueue_ingestion_upload,
    ingestion_upload_slot,
)


async def file_upload(
        file: File,
        file_path: Path,
        upload_task: Task[None] | None = None,
        intermediate: bool = False,
        track_download: bool = False,
        download_total: int = 0,
        queue_slot_held: bool = False,
        pause_check: Callable[[], Awaitable[bool]] | None = None,
        bypass_queue: bool = False,
        total_size: int = 0,
        download_from_path: bool = False,
) -> AsyncGenerator[Progress]:
    """Upload a file, optionally bypassing the shared FIFO for interactive edits."""

    storage = Discord

    ticket: IngestionUploadTicket | None = None
    if not queue_slot_held:
        ticket = await enqueue_ingestion_upload(
            file.name, file.username, size=max(int(total_size or 0), file_path.stat().st_size),
            root=file_path.parent,
        )

    async def upload_and_finalize() -> AsyncGenerator[Progress]:
        """Upload the original and persist it when this caller owns finalization."""

        write_log(
            "INFO", storage, "UPLOAD", file.username,
            f"Starting original upload name={file.name!r} size={max(0, int(file.size or 0))} "
            f"storage={storage.NAME} intermediate={intermediate}.",
        )


        try:
            write_log("INFO", storage, "UPLOAD", file.username, f"Found local upload source {file_path.name!r}")
            progress: Progress = Progress(file.name, "Uploading File", max(0, int(total_size or 0)))

            async with aclosing(upload_growing_file(
                    file,
                    file_path,
                    storage,
                    progress,
                    upload_task,
                    track_download=track_download,
                    download_total=download_total,
                    total_size=max(0, int(total_size or 0)),
                    download_from_path=download_from_path,
                    pause_check=pause_check,
            )) as upload_progress_stream:
                async for progress_value in upload_progress_stream:
                    yield progress_value

            if not intermediate:
                await file.save()
                write_log(
                    "INFO", storage, "UPLOAD", file.username,
                    f"Original upload completed file_id={file.id} name={file.name!r} "
                    f"size={file.size} chunks={len(file.links)}.",
                )
                progress.message = f"Upload Complete of id={file.id}"
                yield progress
                file_path.unlink(missing_ok=True)

        except Exception as error:
            write_log(
                "ERROR", storage, "UPLOAD", file.username,
                f"Original upload failed file_id={file.id} name={file.name!r}: "
                f"{sanitize_sensitive_urls(str(error) + chr(10) + format_exc())}",
            )
            raise

    try:
        if queue_slot_held:
            # Callers holding the capacity reservation can skip nested admission.
            async for progress in upload_and_finalize():
                yield progress
        else:
            if ticket is None:
                raise RuntimeError("The shared upload queue ticket was not initialized.")
            async with ingestion_upload_slot(ticket):
                async for progress in upload_and_finalize():
                    yield progress
    finally:
        if ticket is not None and not ticket.claimed:
            await cancel_ingestion_upload(ticket)


async def link_upload(
        file: File,
        link: str,
        selected_torrent_files: set[int] | None = None,
        selected_http_files: set[int] | None = None,
        selected_playlist_videos: dict[int, str] | None = None,
        *, group_id: str | None = None, http_listing=None, http_checked: bool = False,
        selected_drive_files: dict[int, tuple[str, str]] | None = None,
    verify_reserved_size: bool = False,
) -> AsyncGenerator[Progress]:
    """Import a direct URL, YouTube link, or selected torrent files into Discord storage."""

    from core.ingestion.sources import download_torrent

    user: User | None = await User.get(file.username)

    if user is None:
        raise ValueError(f"User not found: {file.username}")

    storage = Discord

    progress: Progress = Progress("link", "Uploading File", 0)
    safe_link: str = sanitize_sensitive_urls(link)
    parsed: ParseResult = urlparse(link)
    source_host: str = parsed.hostname or "unknown host"
    write_log("INFO", storage, "DOWNLOAD", user.username, f"Got link from host: {source_host} ({safe_link})")

    try:
        write_log("INFO", storage, "DOWNLOAD", user.username, f"Starting download from `{safe_link}`")
        parsed: ParseResult = urlparse(link)
        host: str = (parsed.hostname or "").lower().removeprefix("www.")
        is_torrent: bool = parsed.scheme.lower() == "magnet"

        if is_google_drive_folder_url(link):
            async with aclosing(download_google_drive_folder(file, link, group_id=group_id, selected_files=selected_drive_files)) as folder_stream:
                async for progress_value in folder_stream:
                    yield progress_value

            # Folder imports create one database file row per child, not a placeholder
            # record for the submitted folder URL.
            return

        if is_torrent:
            exact_topics: list[str | bytes] = parse_qs(parsed.query).get("xt", [])
            has_info_hash: bool = any(topic.lower().startswith(("urn:btih:", "urn:btmh:")) for topic in exact_topics)

            if not link.lower().startswith("magnet:?") or not has_info_hash:
                raise ValueError("Expected a valid torrent magnet URI with an xt info-hash topic")

            # Closing the parent link generator must close the torrent generator too,
            # otherwise its finally block may not pause/remove the libtorrent handle.
            async with aclosing(download_torrent(file, link, selected_torrent_files)) as torrent_stream:
                async for progress_value in torrent_stream:
                    yield progress_value

            write_log("INFO", storage, "DOWNLOAD", user.username, f"Torrent download and upload complete ({sanitize_sensitive_urls(link)})")
            return

        else:
            if parsed.scheme not in {"http", "https"} or not parsed.hostname:
                raise ValueError("Expected a valid HTTP(S) download URL or magnet URI")

            initial_response = None
            if host == "youtu.be" or host == "youtube.com" or host.endswith(".youtube.com"):
                if is_youtube_playlist(link):
                    async with aclosing(download_youtube_playlist(file, link, selected_playlist_videos, group_id=group_id)) as playlist_stream:
                        async for progress_value in playlist_stream:
                            yield progress_value
                    return
                downloader = download_processed_link

            else:
                directory_listing = http_listing
                # The API discovers groups before admission to avoid nested leases.
                if not http_checked and (parsed.path or "").endswith("/"):
                    directory_listing, initial_response = await inspect_http_directory(link)

                if directory_listing is not None:
                    async with aclosing(download_http_directory(file, directory_listing, selected_http_files, group_id=group_id)) as folder_stream:
                        async for progress_value in folder_stream:
                            yield progress_value
                    # A directory import creates one database row per child file.
                    return

                downloader = download_unprocessed_link

        download_stream = (
            downloader(file, link, initial_response=initial_response, verify_reserved_size=verify_reserved_size)
            if downloader is download_unprocessed_link
            else downloader(file, link)
        )
        try:
            async with aclosing(download_stream) as active_stream:
                async for progress_value in active_stream:
                    yield progress_value
        finally:
            if initial_response is not None:
                initial_response.close()

        await file.save()
        write_log("INFO", storage, "DOWNLOAD", user.username, f"Download and upload complete `{file.name}`")
        progress.name = file.name
        progress.total = progress.transfer = max(0, int(file.size or 0))
        progress.download_total = progress.download_transfer = progress.total
        progress.download_active = False
        progress.message = f"Upload Complete of id={file.id}"
        yield progress

    except Exception as error:
        details: str = sanitize_sensitive_urls(f"{error}\n{format_exc()}")
        write_log("ERROR", storage, "DOWNLOAD", user.username, f"Link upload failed: {details}")
        raise
