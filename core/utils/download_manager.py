"""Priority-aware concurrency limits for Discord storage-part downloads."""

from __future__ import annotations

from asyncio import Condition, Task, create_task, gather
from collections.abc import AsyncGenerator, Awaitable, Callable
from contextlib import asynccontextmanager
from heapq import heapify, heappop, heappush
from itertools import count
from typing import TypeVar

T = TypeVar("T")

DOWNLOAD_CONCURRENCY = 1
PRIORITY_PLAYBACK_REQUEST = 0
PRIORITY_REQUIRED_METADATA = 0
PRIORITY_NEXT_CHUNK = 10
PRIORITY_BACKGROUND_PREFETCH = 20


class _PriorityDownloadSlots:
    """Bound active requests and let urgent playback work jump queued prefetch."""

    def __init__(self, limit: int) -> None:
        if limit < 1:
            raise ValueError("Download concurrency must be at least one")
        self.limit = limit
        self.active = 0
        self.active_background = 0
        self._sequence = count()
        self._waiters: list[tuple[int, int, object]] = []
        self._condition = Condition()

    async def acquire(self, priority: int) -> None:
        token = object()
        background = priority > PRIORITY_REQUIRED_METADATA
        async with self._condition:
            heappush(self._waiters, (priority, next(self._sequence), token))
            self._condition.notify_all()
            try:
                while True:
                    # Keep one slot available for foreground ranges while other
                    # work is active. A single-slot deployment cannot reserve one.
                    background_limit = max(1, self.limit - 1)
                    capacity_available = (
                        self.active < self.limit
                        and (not background or self.active_background < background_limit)
                    )
                    if capacity_available and self._waiters and self._waiters[0][2] is token:
                        heappop(self._waiters)
                        self.active += 1
                        if background:
                            self.active_background += 1
                        self._condition.notify_all()
                        return
                    await self._condition.wait()
            except BaseException:
                self._waiters = [item for item in self._waiters if item[2] is not token]
                heapify(self._waiters)
                self._condition.notify_all()
                raise

    async def release(self, priority: int) -> None:
        async with self._condition:
            if self.active <= 0:
                raise RuntimeError("Download slot released without a matching acquire")
            self.active -= 1
            if priority > PRIORITY_REQUIRED_METADATA:
                self.active_background -= 1
            self._condition.notify_all()


_DOWNLOAD_SLOT: _PriorityDownloadSlots | None = None
_DOWNLOAD_SLOT_LIMIT: int | None = None


def _get_download_slot(concurrency: int) -> _PriorityDownloadSlots:
    """Return the process-wide scheduler and enforce its single concurrency limit."""

    global _DOWNLOAD_SLOT, _DOWNLOAD_SLOT_LIMIT
    if concurrency < 1:
        raise ValueError("Download concurrency must be at least one")
    if _DOWNLOAD_SLOT is None:
        _DOWNLOAD_SLOT = _PriorityDownloadSlots(concurrency)
        _DOWNLOAD_SLOT_LIMIT = concurrency
    elif _DOWNLOAD_SLOT_LIMIT != concurrency:
        raise ValueError(
            f"Discord download concurrency was already initialized as "
            f"{_DOWNLOAD_SLOT_LIMIT}, not {concurrency}"
        )
    return _DOWNLOAD_SLOT


@asynccontextmanager
async def download_slot(
    *,
    concurrency: int = DOWNLOAD_CONCURRENCY,
    priority: int = PRIORITY_BACKGROUND_PREFETCH,
) -> AsyncGenerator[None, None]:
    """Hold one slot for a complete byte-stream operation."""

    slot = _get_download_slot(concurrency)
    await slot.acquire(priority)
    try:
        yield
    finally:
        await slot.release(priority)


async def download_with_slot(
    operation: Callable[[], Awaitable[T]],
    *,
    concurrency: int = DOWNLOAD_CONCURRENCY,
    priority: int = PRIORITY_BACKGROUND_PREFETCH,
) -> T:
    """Run one Discord chunk operation under the shared priority limit."""

    async with download_slot(concurrency=concurrency, priority=priority):
        return await operation()


async def iter_with_download_slot(
    source: AsyncGenerator[T, None],
    *,
    concurrency: int = DOWNLOAD_CONCURRENCY,
    priority: int = PRIORITY_BACKGROUND_PREFETCH,
) -> AsyncGenerator[T, None]:
    """Advance a remote byte stream under priority, releasing before downstream delivery.

    A slot is held while waiting for each source fragment, so active CDN reads remain
    bounded and foreground requests can jump queued prefetch work. The slot is released
    before yielding the fragment to the HTTP response writer; a slow client therefore
    cannot monopolize a remote-download slot.
    """

    iterator = source.__aiter__()
    try:
        while True:
            try:
                async with download_slot(concurrency=concurrency, priority=priority):
                    item = await anext(iterator)
            except StopAsyncIteration:
                return
            yield item
    finally:
        await iterator.aclose()


async def ordered_parallel_downloads(
    indices: range,
    operation: Callable[[int], Awaitable[T]],
    *,
    concurrency: int = DOWNLOAD_CONCURRENCY,
    priority: int = PRIORITY_NEXT_CHUNK,
) -> AsyncGenerator[T]:
    """Download a bounded look-ahead window and yield each result in index order."""

    if concurrency < 1:
        raise ValueError("Download concurrency must be at least one")
    iterator = iter(indices)
    pending: dict[int, Task[T]] = {}
    next_index = next(iterator, None)

    while next_index is not None and len(pending) < concurrency:
        pending[next_index] = create_task(
            download_with_slot(
                lambda index=next_index: operation(index),
                concurrency=concurrency,
                priority=priority,
            )
        )
        next_index = next(iterator, None)

    try:
        for index in indices:
            task = pending.pop(index, None)
            if task is None:
                raise RuntimeError(f"Download window lost item {index}")
            result = await task
            yield result
            if next_index is not None:
                pending[next_index] = create_task(
                    download_with_slot(
                        lambda item=next_index: operation(item),
                        concurrency=concurrency,
                        priority=priority,
                    )
                )
                next_index = next(iterator, None)
    finally:
        for task in pending.values():
            if not task.done():
                task.cancel()
        if pending:
            await gather(*pending.values(), return_exceptions=True)
