from __future__ import annotations

import asyncio
import unittest
from unittest.mock import patch

from core.utils.download_manager import (
    PRIORITY_NEXT_CHUNK,
    PRIORITY_PLAYBACK_REQUEST,
    _PriorityDownloadSlots,
    iter_with_download_slot,
)


class PriorityDownloadSlotsTests(unittest.IsolatedAsyncioTestCase):
    async def test_foreground_waiter_jumps_queued_prefetch(self) -> None:
        slots = _PriorityDownloadSlots(1)
        order: list[str] = []
        await slots.acquire(PRIORITY_PLAYBACK_REQUEST)

        async def run(name: str, priority: int) -> None:
            await slots.acquire(priority)
            try:
                order.append(name)
            finally:
                await slots.release(priority)

        prefetch = asyncio.create_task(run("prefetch", PRIORITY_NEXT_CHUNK))
        await asyncio.sleep(0)
        playback = asyncio.create_task(run("playback", PRIORITY_PLAYBACK_REQUEST))
        await asyncio.sleep(0)
        await slots.release(PRIORITY_PLAYBACK_REQUEST)
        await asyncio.gather(playback, prefetch)
        self.assertEqual(order, ["playback", "prefetch"])

    async def test_reserved_capacity_allows_foreground_while_prefetch_waits(self) -> None:
        slots = _PriorityDownloadSlots(2)
        await slots.acquire(PRIORITY_NEXT_CHUNK)
        background = asyncio.create_task(slots.acquire(PRIORITY_NEXT_CHUNK))
        await asyncio.sleep(0)
        await asyncio.wait_for(slots.acquire(PRIORITY_PLAYBACK_REQUEST), timeout=0.2)
        await slots.release(PRIORITY_PLAYBACK_REQUEST)
        await slots.release(PRIORITY_NEXT_CHUNK)
        await asyncio.wait_for(background, timeout=0.2)
        await slots.release(PRIORITY_NEXT_CHUNK)

    async def test_stream_slot_is_released_before_downstream_delivery(self) -> None:
        slots = _PriorityDownloadSlots(1)
        source_closed = False

        async def source():
            nonlocal source_closed
            try:
                yield b"first"
                yield b"second"
            finally:
                source_closed = True

        with patch(
            "core.utils.download_manager._get_download_slot",
            return_value=slots,
        ):
            iterator = iter_with_download_slot(
                source(),
                concurrency=1,
                priority=PRIORITY_PLAYBACK_REQUEST,
            )
            self.assertEqual(await anext(iterator), b"first")
            # The consumer is now holding the yielded bytes. It must not keep a
            # scarce CDN slot while Starlette writes those bytes to the client.
            self.assertEqual(slots.active, 0)

            await asyncio.wait_for(
                slots.acquire(PRIORITY_NEXT_CHUNK),
                timeout=0.2,
            )
            await slots.release(PRIORITY_NEXT_CHUNK)
            await iterator.aclose()

        self.assertTrue(source_closed)

    async def test_cancelled_waiter_is_removed_from_priority_queue(self) -> None:
        slots = _PriorityDownloadSlots(1)
        await slots.acquire(PRIORITY_PLAYBACK_REQUEST)

        async def wait_for_slot() -> None:
            await slots.acquire(PRIORITY_NEXT_CHUNK)
            await slots.release(PRIORITY_NEXT_CHUNK)

        waiting = asyncio.create_task(wait_for_slot())
        await asyncio.sleep(0)
        waiting.cancel()
        with self.assertRaises(asyncio.CancelledError):
            await waiting
        await slots.release(PRIORITY_PLAYBACK_REQUEST)
        await slots.acquire(PRIORITY_PLAYBACK_REQUEST)
        await slots.release(PRIORITY_PLAYBACK_REQUEST)


if __name__ == "__main__":
    unittest.main()
