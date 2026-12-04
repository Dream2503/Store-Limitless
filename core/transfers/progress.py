"""Upload progress tracking and bounded Discord-backed transfer of growing files."""

from __future__ import annotations

from asyncio import FIRST_COMPLETED, Task, Semaphore, create_task, gather, sleep, to_thread, wait, get_running_loop
from contextlib import asynccontextmanager
from pathlib import Path
from time import monotonic
from typing import TYPE_CHECKING
from collections.abc import AsyncGenerator, Awaitable, Callable

from core.utils import write_log, read_chunk

if TYPE_CHECKING:
    from core.storage import Storage
    from backend.database.models.file import File


_payload_slots: dict = {}


@asynccontextmanager
async def chunk_payload_slot(storage):
    """Cap in-memory chunk payloads across all concurrent ingestion jobs."""
    loop = get_running_loop()
    key = (loop, storage)
    semaphore = _payload_slots.get(key)
    if semaphore is None:
        semaphore = Semaphore(max(1, int(storage.MAX_PARALLEL_UPLOADS)))
        _payload_slots[key] = semaphore
    async with semaphore:
        yield


RATE_MEMORY_SECONDS = 8.0
RATE_MIN_INTERVAL = 0.35


def rate_eta(transferred: int, total: int, speed: float) -> float | None:
    remaining = max(0, total - transferred)
    return remaining / speed if remaining and speed > 0 else None


def sample_transfer_rate(previous: dict | None, transferred: int, total: int, now: float,
                         *, active: bool = True, memory: float = RATE_MEMORY_SECONDS,
                         min_interval: float = RATE_MIN_INTERVAL,
                         initial_speed: float = 0.0) -> tuple[dict, float, float | None]:
    """Time-weighted throughput with idle decay, independent of polling frequency.

    Keep the rate at the last measured byte advance as an anchor. During a
    gap, increase its effective measurement duration, rather than throwing
    away the estimate. The next byte advance includes the entire idle interval.
    """
    current = max(0, int(transferred))
    total = max(0, int(total))
    memory = max(0.1, float(memory))
    baseline = {"sample_at": now, "sample_bytes": current, "anchor_speed": 0.0}
    if not active or (total > 0 and current >= total):
        return baseline, 0.0, None

    if not isinstance(previous, dict) or "anchor_speed" not in previous:
        baseline["anchor_speed"] = max(0.0, float(initial_speed)) if current else 0.0
        return baseline, baseline["anchor_speed"], rate_eta(current, total, baseline["anchor_speed"])

    at = float(previous["sample_at"])
    before = max(0, int(previous["sample_bytes"]))
    anchor = max(0.0, float(previous["anchor_speed"]))
    if now < at:
        return baseline, 0.0, None

    elapsed = now - at
    if current < before:
        # In-flight bytes may roll back after a retry. Rebase the byte counter
        # but retain the existing estimate, including the idle time so far.
        anchor *= memory / (memory + elapsed)
        state = {"sample_at": now, "sample_bytes": current, "anchor_speed": anchor}
        return state, anchor, rate_eta(current, total, anchor)

    delta = current - before
    if delta > 0 and (elapsed >= min_interval or anchor <= 0):
        duration = max(min_interval, elapsed)
        measured = delta / duration
        anchor = measured if anchor <= 0 else (anchor * memory + delta) / (memory + duration)
        state = {"sample_at": now, "sample_bytes": current, "anchor_speed": anchor}
        return state, anchor, rate_eta(current, total, anchor)

    # Do not re-anchor on idle polls; that would make decay depend on how
    # often the tray refreshes. The previous speed remains positive.
    speed = anchor * memory / (memory + elapsed)
    return dict(previous), speed, rate_eta(current, total, speed)


class TransferRateTracker:
    """Measure cumulative bytes while retaining and decaying the last estimate."""

    def __init__(self, window_seconds: float = 2.0, min_sample_interval: float = 0.35,
                 stale_after_seconds: float = 3.0) -> None:
        # Retain the existing constructor interface for all ingestion sources.
        self.window_seconds = max(0.5, float(window_seconds))
        self.min_sample_interval = max(0.1, float(min_sample_interval))
        self.stale_after_seconds = max(self.window_seconds, float(stale_after_seconds))
        self.memory = max(RATE_MEMORY_SECONDS, self.window_seconds)
        self.state: dict | None = None
        self.speed = 0.0

    def sample(self, transferred: int, total: int, *, active: bool = True,
               now: float | None = None) -> tuple[float, float | None]:
        timestamp = monotonic() if now is None else float(now)
        self.state, self.speed, eta = sample_transfer_rate(
            self.state, transferred, total, timestamp, active=active,
            memory=self.memory, min_interval=self.min_sample_interval,
        )
        return self.speed, eta

    def reset(self, transferred: int = 0, now: float | None = None) -> None:
        timestamp = monotonic() if now is None else float(now)
        self.state = {"sample_at": timestamp, "sample_bytes": max(0, int(transferred)),
                      "anchor_speed": 0.0}
        self.speed = 0.0


class Progress:
    """Mutable progress record shared between transfer workers and API status polling."""

    def __init__(self, name: str, message: str, total: int) -> None:
        """Initialize progress state for a file or an individual transfer phase."""

        self.name: str = name
        self.message: str = message
        self.transfer: int = 0
        self.total: int = total
        # Some imports receive bytes while storing completed chunks at the same time.
        # These fields track that incoming/download side independently of upload progress.
        self.download_transfer: int = 0
        self.download_total: int = 0
        self.download_active: bool = False
        self.download_speed: float = 0.0
        self.upload_speed: float = 0.0
        self.download_eta: float | None = None
        self.upload_eta: float | None = None
        self.ingestion_type: str = ""
        self.file_counts: dict[str, int] = {}
        self.last_updated_at: float = 0.0
        self.torrent_items: list[dict[str, object]] = []

    @property
    def value(self) -> tuple[str, str, int, int]:
        """Return the progress fields as an immutable tuple."""

        return self.name, self.message, self.transfer, self.total


async def upload_growing_file(
        file: File,
        path: Path,
        storage: type[Storage],
        progress: Progress,
        producer: Task[None] | None = None,
        total_size: int = 0,
        start_part: int = 1,
        track_download: bool = False,
        download_total: int = 0,
        download_from_path: bool = False,
        pause_check: Callable[[], Awaitable[bool]] | None = None,
) -> AsyncGenerator[Progress]:
    """Upload completed chunks as a file grows, bounded by Discord's configured parallelism."""

    chunk_size: int = int(storage.MAX_SIZE)

    if chunk_size <= 0:
        raise ValueError(f"{storage.__name__}.MAX_SIZE must be greater than zero")

    upload_tasks: set[Task[tuple[int, int, str, str | None]]] = set()
    results: dict[int, tuple[str, str | None]] = {}
    download_rate = TransferRateTracker()
    upload_rate = TransferRateTracker()
    part: int = start_part

    if track_download:
        progress.download_active = True
        progress.download_total = max(0, int(download_total))

    def update_download_progress() -> None:
        """Publish bytes received from the source independently of storage upload bytes."""

        if not track_download:
            return

        if download_from_path:
            try:
                received = path.stat().st_size
            except FileNotFoundError:
                received = 0
        else:
            # For browser uploads, wait_for_all_chunks updates file.size to the
            # contiguous byte count received from the browser.
            received = max(0, int(file.size or 0))

        progress.download_transfer = min(received, progress.download_total) if progress.download_total > 0 else received

    async def upload_part(index: int, size: int) -> tuple[int, int, str, str | None]:
        """Read one chunk and retain its Discord message reference and CDN URL."""

        while True:
            async with chunk_payload_slot(storage):
                # Read the local staging file outside the Discord retry handler. A
                # missing/removed source is a terminal local-file error, never a network retry.
                offset: int = (index - start_part) * chunk_size
                chunk: bytes = await to_thread(read_chunk, path, offset, size)
                if len(chunk) != size:
                    raise OSError(f"Incomplete local chunk {index}: expected {size}, got {len(chunk)}")

                try:
                    upload_result = await storage.upload(chunk, f"{file.name}.part{index:03d}", progress)
                    if not isinstance(upload_result, tuple) or len(upload_result) != 2:
                        raise RuntimeError(
                            f"{storage.NAME} must return both a message reference and CDN URL for uploaded parts"
                        )
                    message_id, cdn_url = upload_result
                    if not message_id or not cdn_url:
                        raise RuntimeError(
                            f"{storage.NAME} returned an incomplete message/CDN pair "
                            f"for {file.name}.part{index:03d}"
                        )
                    message_id = str(message_id)
                    cdn_url = str(cdn_url)

                    if total_size:
                        total_parts: int = (total_size + chunk_size - 1) // chunk_size
                        write_log("INFO", storage, "UPLOAD", file.username, f"Uploaded part {index}/{total_parts}")

                    else:
                        write_log("INFO", storage, "UPLOAD", file.username, f"Uploaded part {index}")

                    return index, size, message_id, cdn_url

                except OSError as error:
                    # A cancelled child job raises from pause_check(), ending this retry
                    # loop even if cancellation races with a Discord/network failure.
                    if pause_check is not None:
                        await pause_check()

                    write_log("ERROR", storage, "UPLOAD", file.username, f"Discord upload error for part {index}, retrying: {error}")
                    del chunk

            await sleep(2)

    async def collect_done() -> None:
        """Record completed uploads without changing the order of the final chunk links."""

        nonlocal upload_tasks
        if not upload_tasks:
            return

        done, pending = await wait(upload_tasks, timeout=0)
        upload_tasks = set(pending)

        failure: BaseException | None = None
        for task in done:
            try:
                index, size, message_id, cdn_url = task.result()
                if index in results:
                    raise RuntimeError(f"Duplicate acknowledged upload part {index}")
                results[index] = (message_id, cdn_url)
                # Only the owner event loop counts each successful response once.
                # Discord.py may rewind and re-read the same HTTP body on retries.
                progress.transfer += size
            except BaseException as error:
                if failure is None:
                    failure = error
        if failure is not None:
            raise failure

    async def honor_pause() -> None:
        """Stop scheduling new Discord chunks while paused, draining only in-flight uploads."""

        while pause_check is not None and await pause_check():
            if upload_tasks:
                await wait(upload_tasks, timeout=0.2, return_when=FIRST_COMPLETED)
                await collect_done()
            else:
                await sleep(0.2)

    def update_progress(current_size: int) -> None:
        """Keep the shared progress record aligned with known or discovered file size."""

        progress.total = total_size or current_size

    def update_transfer_metrics() -> None:
        """Measure source receive and storage send rates from independent counters."""

        expected_download = max(0, int(progress.download_total or 0))
        expected_upload = max(
            0,
            int(total_size or (download_total if track_download else progress.total) or 0),
        )
        progress.download_speed, progress.download_eta = download_rate.sample(
            progress.download_transfer,
            expected_download,
            active=bool(track_download and progress.download_active),
        )
        progress.upload_speed, progress.upload_eta = upload_rate.sample(
            progress.transfer,
            expected_upload,
            # Treat the upload phase as active until its byte counter reaches the
            # expected size. Individual Discord part tasks can briefly drain between
            # producer writes; those gaps should not reset a still-running rate.
            # With no advertised total, keep sampling while the stream is active;
            # idle gaps lower the estimated rate without clearing it.
            active=expected_upload <= 0 or progress.transfer < expected_upload,
        )

    update_transfer_metrics()
    try:
        while producer is not None and not producer.done():
            await honor_pause()
            while not path.exists() and not producer.done():
                await honor_pause()
                await sleep(0.1)

            if producer.done():
                break

            size: int = path.stat().st_size
            if producer is not None and track_download and not download_from_path:
                # Browser chunks arrive concurrently and can extend the physical file
                # beyond a gap at the beginning. Only schedule complete chunks that are
                # fully inside the contiguous prefix confirmed by Redis.
                size = min(size, max(0, int(file.size or 0)))

            while size >= (part - start_part + 1) * chunk_size and len(upload_tasks) < max(1, int(storage.MAX_PARALLEL_UPLOADS)):
                await honor_pause()
                upload_tasks.add(create_task(upload_part(part, chunk_size)))
                part += 1

            await collect_done()
            update_progress(size)
            update_download_progress()
            update_transfer_metrics()
            yield progress
            await sleep(0.1)

        if producer is not None:
            await honor_pause()
            await producer

        try:
            size = path.stat().st_size

        except FileNotFoundError:
            candidates: list[Path] = [candidate for candidate in path.parent.iterdir() if candidate.is_file()]

            if not candidates:
                raise FileNotFoundError(f"Upload source file does not exist: {path}")

            path = candidates[0]
            size = path.stat().st_size

        total_size = size

        # The producer has finished writing the source file, even though storage
        # uploads may still be draining below. Publish the final source size now so
        # callers can mark the download complete independently of upload completion.
        if track_download and producer is not None:
            progress.download_total = size
            progress.download_transfer = size
            progress.download_active = False

        offset: int = (part - start_part) * chunk_size

        while size >= offset + chunk_size:
            await honor_pause()
            while len(upload_tasks) >= max(1, int(storage.MAX_PARALLEL_UPLOADS)):
                await honor_pause()
                await collect_done()
                update_progress(size)
                update_download_progress()
                update_transfer_metrics()
                yield progress
                await sleep(0.1)

            upload_tasks.add(create_task(upload_part(part, chunk_size)))
            part += 1
            offset += chunk_size

        if size > offset:
            await honor_pause()
            while len(upload_tasks) >= max(1, int(storage.MAX_PARALLEL_UPLOADS)):
                await honor_pause()
                await collect_done()
                update_progress(size)
                update_download_progress()
                update_transfer_metrics()
                yield progress
                await sleep(0.1)

            upload_tasks.add(create_task(upload_part(part, size - offset)))
            part += 1

        while upload_tasks:
            await honor_pause()
            await collect_done()
            update_progress(size)
            update_download_progress()
            update_transfer_metrics()
            yield progress
            await sleep(0.1)

        await honor_pause()
        update_progress(size)
        update_download_progress()
        if track_download and download_from_path and progress.download_total <= 0:
            progress.download_total = size
            progress.download_transfer = size
        if progress.transfer != size or len(results) != part - start_part:
            raise RuntimeError("Upload ended without all chunk acknowledgements")
        update_transfer_metrics()
        progress.message = "Finalizing upload"
        yield progress
        file.size = size
        # Keep each Discord message reference beside the CDN URL returned by
        # that same upload response. Sort by original chunk index, not completion
        # order, so parallel uploads still reconstruct the file correctly.
        file.links = [results[index] for index in sorted(results)]
        # Inspect the completed local source before callers delete their staging file.
        from core.file_metadata import describe_local
        file.description = await describe_local(path, file.name, file.type, file.size)
        file.metadata_checked = True

    finally:
        pending_tasks: list[Task[tuple[int, int, str, str | None]]] = list(upload_tasks)

        for task in pending_tasks:
            task.cancel()

        if pending_tasks:
            await gather(*pending_tasks, return_exceptions=True)
