"""Exercise real bounded download scheduling, including disconnect and failures."""
import asyncio
import unittest
from contextlib import aclosing
from unittest.mock import patch

from core.utils.download_manager import (
    PRIORITY_PLAYBACK_REQUEST, _PriorityDownloadSlots,
    download_with_slot, ordered_parallel_downloads,
)


class OrderedDownloadTests(unittest.IsolatedAsyncioTestCase):
    async def test_out_of_order_completion_preserves_file_order_and_bounds(self):
        slots = _PriorityDownloadSlots(3)
        started = []
        finished = []
        release_first = asyncio.Event()
        second_done = asyncio.Event()
        active = peak = 0

        async def fetch(index):
            nonlocal active, peak
            active += 1
            peak = max(peak, active)
            started.append(index)
            try:
                if index == 0:
                    await release_first.wait()
                finished.append(index)
                if index == 1:
                    second_done.set()
                return bytes([index])
            finally:
                active -= 1

        async def consume():
            async with aclosing(ordered_parallel_downloads(range(8), fetch,
                    concurrency=3, priority=PRIORITY_PLAYBACK_REQUEST)) as stream:
                return [part async for part in stream]

        with patch("core.utils.download_manager._get_download_slot", return_value=slots):
            task = asyncio.create_task(consume())
            try:
                await asyncio.wait_for(second_done.wait(), 2)
                self.assertNotIn(0, finished)
                self.assertLessEqual(len(started), 3)
                release_first.set()
                self.assertEqual(await asyncio.wait_for(task, 2), [bytes([i]) for i in range(8)])
            finally:
                release_first.set()
                if not task.done():
                    task.cancel()
                await asyncio.gather(task, return_exceptions=True)
        self.assertLessEqual(peak, 3)
        self.assertEqual(slots.active, 0)

    async def test_disconnect_cancels_unneeded_prefetch(self):
        slots = _PriorityDownloadSlots(2)
        second_started = asyncio.Event()
        second_closed = asyncio.Event()

        async def fetch(index):
            if index == 0:
                await second_started.wait()
                return b"first"
            try:
                second_started.set()
                await asyncio.Future()
            finally:
                second_closed.set()

        with patch("core.utils.download_manager._get_download_slot", return_value=slots):
            async with aclosing(ordered_parallel_downloads(range(10), fetch,
                    concurrency=2, priority=PRIORITY_PLAYBACK_REQUEST)) as stream:
                self.assertEqual(await asyncio.wait_for(anext(stream), 2), b"first")
        self.assertTrue(second_closed.is_set())
        self.assertEqual(slots.active, 0)

    async def test_failed_download_releases_slot_and_propagates(self):
        slots = _PriorityDownloadSlots(1)
        async def fail():
            raise OSError("simulated CDN failure")
        async def succeed():
            return b"ok"
        with patch("core.utils.download_manager._get_download_slot", return_value=slots):
            with self.assertRaises(OSError):
                await download_with_slot(fail, concurrency=1)
            self.assertEqual(slots.active, 0)
            self.assertEqual(await download_with_slot(succeed, concurrency=1), b"ok")
        self.assertEqual(slots.active, 0)

    async def test_empty_range_never_invokes_storage(self):
        async def fetch(index):
            self.fail("empty range must not access storage")
        self.assertEqual([x async for x in ordered_parallel_downloads(range(0), fetch)], [])
