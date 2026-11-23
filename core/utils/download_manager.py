"""Centralized concurrency limits for Discord-stored chunk downloads.

Concurrent streams share one bounded semaphore. Each stream still prefetches
chunks concurrently and yields them in their original file order.
"""

from __future__ import annotations

from asyncio import Semaphore, Task, create_task, gather
from collections.abc import AsyncGenerator, Awaitable, Callable
from typing import TypeVar

T = TypeVar("T")

DOWNLOAD_CONCURRENCY = 1
_DOWNLOAD_SLOT: Semaphore | None = None
_DOWNLOAD_SLOT_LIMIT: int | None = None


def _get_download_slot(concurrency: int) -> Semaphore:
    """Return the process-wide Discord download semaphore."""

    global _DOWNLOAD_SLOT, _DOWNLOAD_SLOT_LIMIT

    if concurrency < 1:
        raise ValueError("Download concurrency must be at least one")

    if _DOWNLOAD_SLOT is None:
        _DOWNLOAD_SLOT = Semaphore(concurrency)
        _DOWNLOAD_SLOT_LIMIT = concurrency
    elif _DOWNLOAD_SLOT_LIMIT != concurrency:
        raise ValueError(
            f"Discord download concurrency was already initialized as "
            f"{_DOWNLOAD_SLOT_LIMIT}, not {concurrency}"
        )

    return _DOWNLOAD_SLOT


async def download_with_slot(
    operation: Callable[[], Awaitable[T]],
    *,
    concurrency: int = DOWNLOAD_CONCURRENCY,
) -> T:
    """Run one Discord chunk download under the shared concurrency limit."""

    slot = _get_download_slot(concurrency)
    async with slot:
        return await operation()


async def ordered_parallel_downloads(
    indices: range,
    operation: Callable[[int], Awaitable[T]],
    *,
    concurrency: int = DOWNLOAD_CONCURRENCY,
) -> AsyncGenerator[T]:
    """Fetch chunks concurrently and yield them in index order."""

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
                    )
                )
                next_index = next(iterator, None)

    finally:
        for task in pending.values():
            if not task.done():
                task.cancel()

        if pending:
            await gather(*pending.values(), return_exceptions=True)
