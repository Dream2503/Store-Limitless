"""Bounded, diskless ingestion primitives; independent of Discord and database imports.

A caller supplies an authenticated source, a storage send callback and a durable
acknowledgement callback. Do not finalize a file unless upload_binary_stream returns.
The source must provide bounded blocks and close its upstream resource on aclose.
"""
from __future__ import annotations

import asyncio
import hashlib
from collections.abc import AsyncIterator, Awaitable, Callable
from contextlib import asynccontextmanager, aclosing
from dataclasses import dataclass

MIB = 1024 * 1024
READ_BLOCK_SIZE = 256 * 1024
DEFAULT_PAYLOAD_BUDGET = 128 * MIB


class ByteBudget:
    """Shared reservation budget for transfers on the application's event loop."""

    def __init__(self, capacity: int):
        if capacity <= 0:
            raise ValueError("Memory budget must be positive")
        self.capacity = capacity
        self.used = 0
        self.peak = 0
        self._condition = asyncio.Condition()

    @asynccontextmanager
    async def reserve(self, amount: int):
        if not 0 < amount <= self.capacity:
            raise ValueError("Transfer reservation exceeds configured budget")
        async with self._condition:
            await self._condition.wait_for(lambda: self.used + amount <= self.capacity)
            self.used += amount
            self.peak = max(self.peak, self.used)
        try:
            yield
        finally:
            async with self._condition:
                self.used -= amount
                self._condition.notify_all()


@dataclass(frozen=True, slots=True)
class AcknowledgedPart:
    index: int
    size: int
    message_reference: str
    cdn_url: str


@dataclass(frozen=True, slots=True)
class UploadResult:
    size: int
    sha256: str
    parts: tuple[AcknowledgedPart, ...]


@dataclass(slots=True)
class UploadCounters:
    received: int = 0
    acknowledged: int = 0
    source_finished: bool = False


class AcknowledgementError(RuntimeError):
    """Storage responded successfully but metadata persistence failed.

    The caller must reconcile this specific remote reference rather than resend
    blindly. It is not safe to assume a failed upload has no remote side effect.
    """
    def __init__(self, part: AcknowledgedPart):
        super().__init__(f"Could not persist acknowledgement for part {part.index}")
        self.part = part


async def upload_binary_stream(
    source: AsyncIterator[bytes],
    *,
    chunk_size: int,
    send: Callable[[int, bytes], Awaitable[tuple[str, str]]],
    acknowledge: Callable[[AcknowledgedPart], Awaitable[None]],
    budget: ByteBudget,
    expected_size: int | None = None,
    block_size: int = READ_BLOCK_SIZE,
    pause_check: Callable[[], Awaitable[bool]] | None = None,
    counters: UploadCounters | None = None,
) -> UploadResult:
    """Overlap source reads with one ordered storage send, without payload files.

    One queued part, one consumer part, one assembling/blocked producer part,
    plus conversion/transport headroom are reserved before reading. The reservation
    is a conservative application payload budget, not a hard limit on native SDK
    buffers, process RSS, or OS memory. No additional outer retry is performed:
    the storage callback must handle bounded retries and ambiguous sends safely.
    """
    if chunk_size <= 0 or block_size <= 0 or block_size > chunk_size:
        raise ValueError("Invalid block or chunk size")
    if expected_size is not None and expected_size < 0:
        raise ValueError("Expected size cannot be negative")
    if counters is None:
        counters = UploadCounters()
    if counters.received or counters.acknowledged or counters.source_finished:
        raise ValueError("Counters must be fresh for this transfer")
    parts: list[AcknowledgedPart] = []
    digest = hashlib.sha256()
    queue: asyncio.Queue[tuple[int, bytes] | None] = asyncio.Queue(maxsize=1)

    async def honor_pause() -> None:
        while pause_check is not None and await pause_check():
            await asyncio.sleep(0.1)

    async def produce() -> None:
        buffer = bytearray()
        index = 1
        async with aclosing(source):
            while True:
                await honor_pause()
                try:
                    incoming = await anext(source)
                except StopAsyncIteration:
                    break
                if not isinstance(incoming, bytes) or len(incoming) > block_size:
                    raise ValueError("Source must yield bounded bytes blocks")
                if not incoming:
                    continue
                new_total = counters.received + len(incoming)
                if expected_size is not None and new_total > expected_size:
                    raise ValueError("Source exceeded expected size")
                digest.update(incoming)
                counters.received = new_total
                view = memoryview(incoming)
                offset = 0
                while offset < len(view):
                    take = min(chunk_size - len(buffer), len(view) - offset)
                    buffer.extend(view[offset:offset + take])
                    offset += take
                    if len(buffer) == chunk_size:
                        payload = bytes(buffer)
                        buffer.clear()
                        await queue.put((index, payload))
                        del payload
                        index += 1
                del view, incoming
            if expected_size is not None and counters.received != expected_size:
                raise ValueError("Source ended before expected size")
            counters.source_finished = True
            if buffer:
                await queue.put((index, bytes(buffer)))
                buffer.clear()
            await queue.put(None)

    async def consume() -> None:
        while True:
            item = await queue.get()
            if item is None:
                return
            index, payload = item
            del item
            await honor_pause()
            reference, url = await send(index, payload)
            if not reference or not url:
                raise RuntimeError(f"Incomplete storage response for part {index}")
            part = AcknowledgedPart(index, len(payload), str(reference), str(url))
            # Shield journal persistence once the remote send is acknowledged.
            # Do not release this part and claim success until the journal settles.
            journal = asyncio.create_task(acknowledge(part))
            try:
                await asyncio.shield(journal)
            except asyncio.CancelledError:
                try:
                    await journal
                except Exception as error:
                    raise AcknowledgementError(part) from error
                raise
            except Exception as error:
                raise AcknowledgementError(part) from error
            parts.append(part)
            counters.acknowledged += part.size
            del payload

    # Reserve before either task reads any payload. A single session has a bounded
    # producer/consumer pipeline even when the source is much faster than Discord.
    async with budget.reserve(5 * chunk_size + 2 * block_size):
        try:
            task_group = getattr(asyncio, "TaskGroup", None)
            if task_group is not None:
                async with task_group() as tasks:
                    tasks.create_task(produce())
                    tasks.create_task(consume())
            else:
                # Bundled Linux builds may still run Python 3.10. Keep
                # structured cancellation: a failed producer or consumer
                # must not leave its sibling blocked on the bounded queue.
                workers = (asyncio.create_task(produce()), asyncio.create_task(consume()))
                group = asyncio.gather(*workers)
                try:
                    # Do not cascade a parent cancellation through gather
                    # and then cancel the same worker a second time below.
                    await asyncio.shield(group)
                except BaseException:
                    for worker in workers:
                        if not worker.done():
                            worker.cancel()
                    cleanup = asyncio.gather(*workers, return_exceptions=True)
                    while not cleanup.done():
                        try:
                            await asyncio.shield(cleanup)
                        except asyncio.CancelledError:
                            # Keep the memory reservation until cleanup and
                            # any shielded acknowledgement have settled.
                            continue
                    cleanup.result()
                    # Retrieve the original gather's exception as well if
                    # the parent was cancelled before it completed.
                    if group.done() and not group.cancelled():
                        group.exception()
                    raise
        finally:
            while not queue.empty():
                queue.get_nowait()
    if counters.received != counters.acknowledged:
        raise RuntimeError("Upload ended without complete durable acknowledgements")
    return UploadResult(counters.received, digest.hexdigest(), tuple(parts))
