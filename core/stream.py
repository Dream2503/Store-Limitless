"""Serve seekable HTTP byte ranges from Discord-stored file chunks."""

from __future__ import annotations

import asyncio
from asyncio import Queue, Task, create_task, sleep, wait_for
from bisect import bisect_right
from collections import OrderedDict
from collections.abc import AsyncGenerator, AsyncIterator
from dataclasses import dataclass
from re import Match, fullmatch
from time import perf_counter
from typing import Any

from backend.database.models.file import File
from core.storage import Storage, Database
from core.utils import sanitize_sensitive_urls, write_log
from core.utils_ import part_path


_PLAYBACK_SESSION_TTL_SECONDS = 30 * 60
_MAX_PLAYBACK_SESSIONS = 256
_PLAYBACK_SESSIONS: OrderedDict[tuple[int, str], dict[str, Any]] = OrderedDict()

# Shared by watch streams in this worker. Memory is bounded independently of
# the existing on-disk cache. In-flight reads are retained only while requested.
_WATCH_CACHE_LIMIT = 64 * 1024 * 1024
_WATCH_MAX_FLIGHTS = 64
_WATCH_CACHE: OrderedDict[tuple, bytes] = OrderedDict()
_WATCH_CACHE_BYTES = 0
_WATCH_FLIGHTS: dict[tuple, tuple[Task, int]] = {}


async def _watch_shared_read(key, operation):
    global _WATCH_CACHE_BYTES
    cached = _WATCH_CACHE.get(key)
    if cached is not None:
        _WATCH_CACHE.move_to_end(key)
        return cached
    entry = _WATCH_FLIGHTS.get(key)
    if entry is None:
        if len(_WATCH_FLIGHTS) >= _WATCH_MAX_FLIGHTS:
            # Backpressure instead of creating unbounded tasks on a busy server.
            raise OSError("Watch party media read queue is full")
        task = create_task(operation())
        count = 0
    else:
        task, count = entry
    _WATCH_FLIGHTS[key] = (task, count + 1)
    try:
        data = await asyncio.shield(task)
        if key not in _WATCH_CACHE:
            _WATCH_CACHE[key] = data
            _WATCH_CACHE_BYTES += len(data)
            while _WATCH_CACHE_BYTES > _WATCH_CACHE_LIMIT:
                _, evicted = _WATCH_CACHE.popitem(last=False)
                _WATCH_CACHE_BYTES -= len(evicted)
        return data
    finally:
        current = _WATCH_FLIGHTS.get(key)
        if current is not None and current[0] is task:
            if current[1] > 1:
                _WATCH_FLIGHTS[key] = (task, current[1] - 1)
            else:
                _WATCH_FLIGHTS.pop(key, None)
                if not task.done():
                    task.cancel()
                await asyncio.gather(task, return_exceptions=True)



def _add_unique_interval(
    intervals: list[tuple[int, int]],
    start: int,
    end: int,
) -> int:
    """Merge one inclusive interval and return the number of newly covered bytes."""

    if end < start:
        return 0
    total = end - start + 1
    covered = sum(max(0, min(end, right) - max(start, left) + 1) for left, right in intervals)
    merged: list[tuple[int, int]] = []
    for left, right in sorted([*intervals, (start, end)]):
        if merged and left <= merged[-1][1] + 1:
            merged[-1] = (merged[-1][0], max(merged[-1][1], right))
        else:
            merged.append((left, right))
    intervals[:] = merged
    return max(0, total - covered)


def _normalize_playback_id(value: str | None) -> str | None:
    """Accept only bounded non-secret correlation identifiers."""

    candidate = (value or "").strip()
    return candidate if fullmatch(r"[A-Za-z0-9_-]{1,64}", candidate) else None


def _get_playback_session(file_id: int, playback_id: str) -> dict[str, Any]:
    """Create or reuse a bounded, expiring in-memory playback metrics record."""

    now = perf_counter()
    expired = [
        key for key, value in _PLAYBACK_SESSIONS.items()
        if now - float(value["last_seen"]) > _PLAYBACK_SESSION_TTL_SECONDS
    ]
    for key in expired:
        _PLAYBACK_SESSIONS.pop(key, None)

    key = (file_id, playback_id)
    record = _PLAYBACK_SESSIONS.get(key)
    if record is None:
        while len(_PLAYBACK_SESSIONS) >= _MAX_PLAYBACK_SESSIONS:
            _PLAYBACK_SESSIONS.popitem(last=False)
        record = {
            "last_seen": now,
            "request_count": 0,
            "remote_bytes": 0,
            "remote_unique_bytes": 0,
            "cdn_requests": 0,
            "cache_hits": 0,
            "cache_misses": 0,
            "delivered_bytes": 0,
            "remote_intervals": {},
        }
        _PLAYBACK_SESSIONS[key] = record
    else:
        record["last_seen"] = now
        _PLAYBACK_SESSIONS.move_to_end(key)
    return record


def get_playback_metrics(playback_id: str, file_id: int) -> dict[str, int] | None:
    """Return a safe playback metrics snapshot for Android's first-frame report."""

    normalized = _normalize_playback_id(playback_id)
    if normalized is None:
        return None
    key = (int(file_id), normalized)
    record = _PLAYBACK_SESSIONS.get(key)
    if record is None:
        return None
    if perf_counter() - float(record["last_seen"]) > _PLAYBACK_SESSION_TTL_SECONDS:
        _PLAYBACK_SESSIONS.pop(key, None)
        return None
    record["last_seen"] = perf_counter()
    _PLAYBACK_SESSIONS.move_to_end(key)
    return {
        name: int(record[name])
        for name in (
            "request_count",
            "remote_bytes",
            "remote_unique_bytes",
            "cdn_requests",
            "cache_hits",
            "cache_misses",
            "delivered_bytes",
        )
    }


class Stream:
    """Map a requested HTTP byte range onto Discord parts and yield bytes progressively."""

    @dataclass(frozen=True)
    class FileChunk:
        """Describe one remote Discord attachment and its byte offsets."""

        message_reference: str
        cdn_url: str | None
        start: int
        end: int

    @dataclass(frozen=True)
    class ByteRange:
        """Represent one inclusive byte range."""

        start: int
        end: int

    @classmethod
    async def prepare(
        cls,
        file: File,
        range_header: str | None = None,
        *,
        is_media3: bool = False,
        playback_id: str | None = None,
        is_watch_party: bool = False,
    ) -> Stream:
        """Build a range stream using persisted file metadata only."""

        if not file.links:
            raise OSError("File has no stored data parts")
        return cls(file, range_header, is_media3=is_media3, playback_id=playback_id, is_watch_party=is_watch_party)

    def __init__(
        self,
        file: File,
        range_header: str | None = None,
        *,
        is_media3: bool = False,
        playback_id: str | None = None,
        is_watch_party: bool = False,
    ) -> None:
        self.file = file
        from core.utils.discord_ import Discord
        self.storage = Discord
        self.chunk_size = int(self.storage.MAX_SIZE)
        self.is_media3 = bool(is_media3)
        self.is_watch_party = bool(is_watch_party)
        self.playback_id = _normalize_playback_id(playback_id) if self.is_media3 else None
        self.started_at = perf_counter()
        self.first_index = 0
        self._metrics: dict[str, int | None] = {
            "remote_bytes": 0,
            "remote_unique_bytes": 0,
            "cdn_requests": 0,
            "cache_hits": 0,
            "cache_misses": 0,
            "delivered_bytes": 0,
            "first_cdn_byte_ms": None,
            "first_yield_ms": None,
        }
        self._remote_intervals: dict[int, list[tuple[int, int]]] = {}
        self._session_metrics: dict[str, Any] | None = None

        if self.chunk_size <= 0:
            raise ValueError("Discord storage chunk size must be positive")
        if self.file.size <= 0:
            raise ValueError("Cannot stream an empty file")

        total_chunks = (self.file.size + self.chunk_size - 1) // self.chunk_size
        if len(self.file.links) != total_chunks:
            raise OSError(
                f"Verified size requires {total_chunks} chunks, but metadata contains {len(self.file.links)}"
            )

        self.chunks = [
            Stream.FileChunk(
                message_reference=message_reference,
                cdn_url=cdn_url,
                start=index * self.chunk_size,
                end=min((index + 1) * self.chunk_size, self.file.size) - 1,
            )
            for index, (message_reference, cdn_url) in enumerate(self.file.links)
        ]
        self._chunk_starts = [chunk.start for chunk in self.chunks]

        if range_header is None:
            self.byte_range = Stream.ByteRange(0, self.file.size - 1)
        else:
            match: Match[str] | None = fullmatch(r"bytes=(\d*)-(\d*)", range_header.strip())
            if match is None:
                raise ValueError("Invalid Range header")
            raw_start, raw_end = match.groups()
            start = int(raw_start) if raw_start else None
            end = int(raw_end) if raw_end else None
            if start is None:
                if end is None or end <= 0:
                    raise ValueError("Invalid suffix range")
                self.byte_range = Stream.ByteRange(max(self.file.size - end, 0), self.file.size - 1)
            else:
                if start >= self.file.size:
                    raise ValueError("Range outside file")
                if end is not None and end < start:
                    raise ValueError("Invalid range")
                self.byte_range = Stream.ByteRange(
                    start,
                    self.file.size - 1 if end is None else min(end, self.file.size - 1),
                )

        if self.is_media3:
            if self.playback_id is not None and self.file.id is not None:
                self._session_metrics = _get_playback_session(int(self.file.id), self.playback_id)
                self._session_metrics["request_count"] += 1
            self._log_event(
                "request_received",
                f"range=bytes={self.byte_range.start}-{self.byte_range.end} "
                f"file_size={self.file.size} playback_id={self.playback_id or 'untracked'}",
            )

    def _log_event(self, event: str, detail: str = "") -> None:
        if not self.is_media3:
            return
        elapsed = int((perf_counter() - self.started_at) * 1000)
        write_log(
            "INFO",
            Database,
            "STREAM METRIC",
            self.file.username,
            f"event={event} file_id={self.file.id} "
            f"playback_id={self.playback_id or 'untracked'} elapsed_ms={elapsed} {detail}",
        )

    def _record_cdn_request(self, index: int) -> None:
        self._metrics["cdn_requests"] = int(self._metrics["cdn_requests"] or 0) + 1
        if self._session_metrics is not None:
            self._session_metrics["cdn_requests"] += 1
            self._session_metrics["last_seen"] = perf_counter()
        if int(self._metrics["cdn_requests"] or 0) == 1:
            self._log_event("cdn_request_started", f"chunk_index={index}")

    def _record_remote_bytes(self, index: int, offset: int, byte_count: int) -> None:
        if byte_count <= 0:
            return
        if self._metrics["first_cdn_byte_ms"] is None:
            self._metrics["first_cdn_byte_ms"] = int((perf_counter() - self.started_at) * 1000)
            self._log_event("cdn_first_byte", f"chunk_index={index} bytes={byte_count}")

        self._metrics["remote_bytes"] = int(self._metrics["remote_bytes"] or 0) + byte_count
        self._metrics["remote_unique_bytes"] = int(self._metrics["remote_unique_bytes"] or 0) + _add_unique_interval(
            self._remote_intervals.setdefault(index, []),
            offset,
            offset + byte_count - 1,
        )
        if self._session_metrics is not None:
            self._session_metrics["remote_bytes"] += byte_count
            intervals = self._session_metrics["remote_intervals"].setdefault(
                (int(self.file.id or 0), index),
                [],
            )
            self._session_metrics["remote_unique_bytes"] += _add_unique_interval(
                intervals,
                offset,
                offset + byte_count - 1,
            )
            self._session_metrics["last_seen"] = perf_counter()

    def _record_cache(self, hit: bool) -> None:
        key = "cache_hits" if hit else "cache_misses"
        self._metrics[key] = int(self._metrics[key] or 0) + 1
        if self._session_metrics is not None:
            self._session_metrics[key] += 1
            self._session_metrics["last_seen"] = perf_counter()

    def _record_delivered(self, size: int) -> None:
        if size <= 0:
            return
        if self._metrics["first_yield_ms"] is None:
            self._metrics["first_yield_ms"] = int((perf_counter() - self.started_at) * 1000)
            self._log_event("first_response_byte", f"bytes={size}")
        self._metrics["delivered_bytes"] = int(self._metrics["delivered_bytes"] or 0) + size
        if self._session_metrics is not None:
            self._session_metrics["delivered_bytes"] += size
            self._session_metrics["last_seen"] = perf_counter()

    def _record_chunk_completed(self, index: int, source: str) -> None:
        if index == self.first_index:
            self._log_event(
                "first_requested_storage_range_completed",
                f"chunk_index={index} source={source}",
            )

    def _emit_summary(self, event: str) -> None:
        if not self.is_media3:
            return
        session = self._session_metrics or {}
        pairs = {
            "request_remote_bytes": self._metrics["remote_bytes"],
            "request_remote_unique_bytes": self._metrics["remote_unique_bytes"],
            "request_cdn_requests": self._metrics["cdn_requests"],
            "request_cache_hits": self._metrics["cache_hits"],
            "request_cache_misses": self._metrics["cache_misses"],
            "request_delivered_bytes": self._metrics["delivered_bytes"],
            "session_remote_bytes": session.get("remote_bytes", 0),
            "session_remote_unique_bytes": session.get("remote_unique_bytes", 0),
            "session_cdn_requests": session.get("cdn_requests", 0),
            "session_cache_hits": session.get("cache_hits", 0),
            "session_cache_misses": session.get("cache_misses", 0),
            "session_delivered_bytes": session.get("delivered_bytes", 0),
            "first_cdn_byte_ms": self._metrics["first_cdn_byte_ms"],
            "first_yield_ms": self._metrics["first_yield_ms"],
        }
        counters = " ".join(f"{name}={value}" for name, value in pairs.items())
        self._log_event(event, f"range=bytes={self.byte_range.start}-{self.byte_range.end} {counters}")

    def _callbacks(self, index: int) -> tuple[Any, Any]:
        return (
            lambda: self._record_cdn_request(index),
            lambda offset, count: self._record_remote_bytes(index, offset, count),
        )

    async def _load_chunk(
        self,
        index: int,
        local_start: int = 0,
        local_end: int | None = None,
    ) -> bytes:
        """Load one subsequent part, fetching only the requested slice when partial."""

        chunk = self.chunks[index]
        expected_size = chunk.end - chunk.start + 1
        end = expected_size - 1 if local_end is None else min(local_end, expected_size - 1)
        if local_start < 0 or local_start > end:
            raise ValueError("Requested storage-part byte range is invalid")
        requested_size = end - local_start + 1
        file_id = str(self.file.id)

        data = await Storage.get_cached_part(file_id, index)
        if data is not None and len(data) != expected_size:
            cache_path = part_path(Storage.CACHE_DIR, file_id, index)
            cache_path.unlink(missing_ok=True)
            await Storage.touch_cache(str(cache_path))
            data = None
        if data is not None:
            self._record_cache(True)
            return data[local_start:end + 1]

        self._record_cache(False)
        request_started, bytes_received = self._callbacks(index)
        complete_part = local_start == 0 and end == expected_size - 1
        for attempt in range(5):
            try:
                if complete_part:
                    data = await wait_for(
                        self.file.download_part(
                            index,
                            expected_size,
                            on_request_started=request_started,
                            on_bytes_received=bytes_received,
                        ),
                        timeout=300,
                    )
                    if len(data) != expected_size:
                        raise OSError("Stored chunk has an unexpected size")
                    await Storage.cache_part(file_id, index, data)
                    return data

                collected = bytearray()
                iterator = self.file.stream_part(
                    index,
                    expected_size,
                    local_start,
                    end,
                    on_request_started=request_started,
                    on_bytes_received=bytes_received,
                )
                try:
                    async for part in iterator:
                        collected.extend(part)
                finally:
                    await iterator.aclose()
                if len(collected) != requested_size:
                    raise OSError(
                        f"Stored range returned {len(collected)} bytes; expected {requested_size}"
                    )
                return bytes(collected)
            except Exception as error:
                if attempt == 4:
                    raise OSError(
                        f"Could not retrieve storage chunk {index + 1}/{len(self.chunks)} after 5 attempts"
                    ) from error
                await sleep(min(2 ** attempt, 16))
        raise OSError("Storage chunk download loop ended without a result")

    async def _stream_priority_chunk(
        self,
        index: int,
        local_start: int,
        local_end: int,
    ) -> AsyncGenerator[bytes]:
        """Yield the first required storage-part range as soon as CDN bytes arrive."""

        chunk = self.chunks[index]
        expected_size = chunk.end - chunk.start + 1
        requested_size = local_end - local_start + 1
        file_id = str(self.file.id)

        data = await Storage.get_cached_part(file_id, index)
        if data is not None and len(data) != expected_size:
            cache_path = part_path(Storage.CACHE_DIR, file_id, index)
            cache_path.unlink(missing_ok=True)
            await Storage.touch_cache(str(cache_path))
            data = None

        if data is not None:
            self._record_cache(True)
            selected = data[local_start:local_end + 1]
            for offset in range(0, len(selected), 256 * 1024):
                part = selected[offset:offset + 256 * 1024]
                if part:
                    yield part
            self._record_chunk_completed(index, "cache")
            return

        self._record_cache(False)
        cache_complete_part = local_start == 0 and local_end == expected_size - 1
        cached_bytes = bytearray() if cache_complete_part else None
        received = 0
        request_started, bytes_received = self._callbacks(index)
        from core.utils.download_manager import (
            PRIORITY_PLAYBACK_REQUEST,
            iter_with_download_slot,
        )

        source_iterator = self.file.stream_part(
            index,
            expected_size,
            local_start,
            local_end,
            on_request_started=request_started,
            on_bytes_received=bytes_received,
        )
        priority_iterator = iter_with_download_slot(
            source_iterator,
            concurrency=self.storage.MAX_PARALLEL_DOWNLOADS,
            priority=PRIORITY_PLAYBACK_REQUEST,
        )
        try:
            async for part in priority_iterator:
                received += len(part)
                if cached_bytes is not None:
                    cached_bytes.extend(part)
                yield part
        finally:
            await priority_iterator.aclose()

        if received != requested_size:
            raise OSError(
                f"First storage-part range returned {received} bytes; expected {requested_size}"
            )
        if cached_bytes is not None:
            await Storage.cache_part(file_id, index, bytes(cached_bytes))
        self._record_chunk_completed(index, "cdn")

    async def _stream_legacy_range(self) -> AsyncGenerator[bytes]:
        """Retain the original whole-part ordered path for non-Media3 clients."""

        from core.utils.download_manager import (
            PRIORITY_PLAYBACK_REQUEST,
            ordered_parallel_downloads,
        )

        requested = self.byte_range
        first_index = bisect_right(self._chunk_starts, requested.start) - 1
        last_index = bisect_right(self._chunk_starts, requested.end) - 1
        position = requested.start
        bytes_yielded = 0

        try:
            async for index, data in _indexed_parallel_chunks(
                ordered_parallel_downloads(
                    range(first_index, last_index + 1),
                    self._load_chunk,
                    concurrency=self.storage.MAX_PARALLEL_DOWNLOADS,
                    priority=PRIORITY_PLAYBACK_REQUEST,
                ),
                first_index,
            ):
                chunk = self.chunks[index]
                expected_size = chunk.end - chunk.start + 1
                if len(data) != expected_size:
                    raise OSError("Stored chunk has an unexpected size")

                local_start = max(0, position - chunk.start)
                local_end = min(requested.end, chunk.end) - chunk.start
                remaining = local_end - local_start + 1
                while remaining > 0:
                    size = min(1024 * 1024, remaining)
                    part = data[local_start:local_start + size]
                    if not part:
                        raise OSError("Chunk ended before the requested byte range was complete")
                    bytes_yielded += len(part)
                    yield part
                    local_start += len(part)
                    remaining -= len(part)

                position = chunk.end + 1

        except Exception as error:
            cause = error.__cause__
            detail = f"{type(error).__name__}: {sanitize_sensitive_urls(str(error))[:250]}"
            if cause is not None:
                detail += (
                    f"; cause={type(cause).__name__}: "
                    f"{sanitize_sensitive_urls(str(cause))[:200]}"
                )
            write_log(
                "ERROR",
                Database,
                "STREAM",
                self.file.username,
                f"Stream failed file_id={self.file.id} name={self.file.name!r} "
                f"bytes_yielded={bytes_yielded} "
                f"expected_bytes={requested.end - requested.start + 1} error={detail}",
            )
            raise

    async def _watch_read(self, index: int, start: int, end: int) -> bytes:
        """Coalesce concurrent reads and avoid full attachment reads for small ranges."""
        from core.utils.download_manager import PRIORITY_PLAYBACK_REQUEST, download_with_slot

        chunk = self.chunks[index]
        size = chunk.end - chunk.start + 1
        # Full chunks share a cache entry across host and guests. First and
        # partial ranges use aligned 2 MiB windows, avoiding a 10 MiB startup fetch.
        key = (self.file.username, str(self.file.id), chunk.message_reference, index, start, end)

        async def load():
            async def fetch():
                return await self._load_chunk(index, start, end)
            data = await download_with_slot(fetch, concurrency=self.storage.MAX_PARALLEL_DOWNLOADS,
                                            priority=PRIORITY_PLAYBACK_REQUEST)
            if len(data) != end - start + 1:
                raise OSError("Incomplete watch party media range")
            return data

        # Prefer a previously cached complete part, including when a later
        # Shaka request only needs a small subrange.
        full_key = (self.file.username, str(self.file.id), chunk.message_reference, index, 0, size - 1)
        full = _WATCH_CACHE.get(full_key)
        if full is not None:
            _WATCH_CACHE.move_to_end(full_key)
            return full[start:end + 1]
        return await _watch_shared_read(key, load)

    async def _stream_watch_range(self) -> AsyncGenerator[bytes]:
        """One-window lookahead, exact HTTP output, shared host/guest media reads."""
        requested = self.byte_range
        first = bisect_right(self._chunk_starts, requested.start) - 1
        last = bisect_right(self._chunk_starts, requested.end) - 1
        window = 2 * 1024 * 1024

        def ranges():
            for index in range(first, last + 1):
                chunk = self.chunks[index]
                start = max(0, requested.start - chunk.start)
                end = min(requested.end, chunk.end) - chunk.start
                size = chunk.end - chunk.start + 1
                # Use aligned small reads for narrow or unaligned segments.
                # Whole chunks remain reusable through the ordinary disk cache.
                if index != first and start == 0 and end == size - 1:
                    yield index, 0, end, 0, end
                else:
                    pos = start
                    while pos <= end:
                        low = pos // window * window
                        high = min(size - 1, low + window - 1)
                        yield index, low, high, pos - low, min(end, high) - low
                        pos = high + 1

        iterator = iter(ranges())
        pending = []
        def schedule():
            item = next(iterator, None)
            if item is not None:
                index, start, end, low, high = item
                pending.append((create_task(self._watch_read(index, start, end)), low, high))

        expected = requested.end - requested.start + 1
        sent = 0
        try:
            schedule()
            while pending:
                task, low, high = pending[0]
                # Do not allow speculative reads to run ahead of the first request.
                data = await task
                pending.pop(0)
                schedule()
                for offset in range(low, high + 1, 256 * 1024):
                    part = data[offset:min(high + 1, offset + 256 * 1024)]
                    sent += len(part)
                    self._record_delivered(len(part))
                    yield part
            if sent != expected:
                raise OSError(f"Watch stream yielded {sent} bytes; expected {expected}")
        finally:
            for task, _, _ in pending:
                task.cancel()
            if pending:
                await asyncio.gather(*(task for task, _, _ in pending), return_exceptions=True)

    async def stream(self) -> AsyncGenerator[bytes]:
        """Yield the first requested range immediately, then prefetch in a bounded window."""

        if self.is_watch_party:
            iterator = self._stream_watch_range()
            try:
                async for part in iterator:
                    yield part
            finally:
                await iterator.aclose()
            return

        # Only opt in Android Media3. Browser, FTP, SDK and ordinary download clients
        # keep the existing complete-part cache and ordered download behaviour.
        if not self.is_media3:
            async for part in self._stream_legacy_range():
                yield part
            return

        from core.utils.download_manager import (
            PRIORITY_NEXT_CHUNK,
            ordered_parallel_downloads,
        )

        requested = self.byte_range
        first_index = bisect_right(self._chunk_starts, requested.start) - 1
        last_index = bisect_right(self._chunk_starts, requested.end) - 1
        self.first_index = first_index
        expected_bytes = requested.end - requested.start + 1
        yielded_bytes = 0
        prefetch_task: Task[None] | None = None
        queue: Queue[tuple[int | None, bytes | None, Exception | None]] = Queue(maxsize=1)

        async def prefetch_into_queue() -> None:
            iterator = _indexed_parallel_chunks(
                ordered_parallel_downloads(
                    range(first_index + 1, last_index + 1),
                    lambda index: self._load_chunk(
                        index,
                        max(0, requested.start - self.chunks[index].start),
                        min(requested.end, self.chunks[index].end) - self.chunks[index].start,
                    ),
                    concurrency=self.storage.MAX_PARALLEL_DOWNLOADS,
                    priority=PRIORITY_NEXT_CHUNK,
                ),
                first_index + 1,
            )
            try:
                async for index, data in iterator:
                    await queue.put((index, data, None))
            except asyncio.CancelledError:
                raise
            except Exception as error:
                await queue.put((None, None, error))
            else:
                await queue.put((None, None, None))
            finally:
                await iterator.aclose()

        try:
            first_chunk = self.chunks[first_index]
            local_start = max(0, requested.start - first_chunk.start)
            local_end = min(requested.end, first_chunk.end) - first_chunk.start

            # Prioritize this foreground range and yield CDN body fragments
            # directly, rather than assembling a complete 10 MiB storage part.
            # _stream_priority_chunk releases the priority slot after each awaited
            # CDN read and before yielding, so slow HTTP client writes cannot hold it.
            first_iterator = self._stream_priority_chunk(first_index, local_start, local_end)
            try:
                async for part in first_iterator:
                    if part:
                        yielded_bytes += len(part)
                        self._record_delivered(len(part))
                        yield part
                        # Start prefetch only once the first fragment has been
                        # handed to Starlette and the consumer requests more.
                        if prefetch_task is None and first_index < last_index:
                            prefetch_task = create_task(prefetch_into_queue())
            finally:
                await first_iterator.aclose()

            if prefetch_task is not None:
                expected_index = first_index + 1
                while True:
                    index, data, error = await queue.get()
                    if error is not None:
                        raise error
                    if index is None:
                        break
                    if index != expected_index or data is None:
                        raise OSError("Background stream prefetch returned chunks out of order")
                    expected_index += 1
                    for offset in range(0, len(data), 256 * 1024):
                        part = data[offset:offset + 256 * 1024]
                        if part:
                            yielded_bytes += len(part)
                            self._record_delivered(len(part))
                            yield part

            if yielded_bytes != expected_bytes:
                raise OSError(f"Stream yielded {yielded_bytes} bytes; expected {expected_bytes}")
            self._emit_summary("response_complete")
        except Exception as error:
            cause = error.__cause__
            detail = f"{type(error).__name__}: {sanitize_sensitive_urls(str(error))[:250]}"
            if cause is not None:
                detail += (
                    f"; cause={type(cause).__name__}: "
                    f"{sanitize_sensitive_urls(str(cause))[:200]}"
                )
            write_log(
                "ERROR",
                Database,
                "STREAM",
                self.file.username,
                f"Stream failed file_id={self.file.id} name={self.file.name!r} "
                f"bytes_yielded={yielded_bytes} expected_bytes={expected_bytes} error={detail}",
            )
            self._emit_summary("response_failed")
            raise
        finally:
            if prefetch_task is not None and not prefetch_task.done():
                prefetch_task.cancel()
            if prefetch_task is not None:
                await asyncio.gather(prefetch_task, return_exceptions=True)


async def _indexed_parallel_chunks(
    stream: AsyncIterator[bytes],
    first_index: int,
) -> AsyncGenerator[tuple[int, bytes]]:
    """Attach ordered part indexes and close the wrapped generator on cancellation."""

    index = first_index
    try:
        async for data in stream:
            yield index, data
            index += 1
    finally:
        await stream.aclose()
