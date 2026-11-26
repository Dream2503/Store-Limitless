"""Actual range streaming and cache code with isolated service dependencies."""
import asyncio
import importlib.util
import os
import sys
import tempfile
import unittest
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import AsyncMock, patch

from core.utils.download_manager import _PriorityDownloadSlots

ROOT = Path(__file__).resolve().parents[1]


def load_source(case, relative, dependencies):
    name = "_test_" + relative.replace("/", "_").removesuffix(".py")
    spec = importlib.util.spec_from_file_location(name, ROOT / relative)
    module = importlib.util.module_from_spec(spec)
    scope = patch.dict(sys.modules, {**dependencies, name: module})
    scope.start()
    case.addCleanup(scope.stop)
    spec.loader.exec_module(module)
    return module


def load_cache(case):
    return load_source(case, "core/utils_.py", {
        "core.utils.env": SimpleNamespace(STORELIMITLESS_PROXY_TOKEN="test-only"),
    })


class CacheTests(unittest.IsolatedAsyncioTestCase):
    async def asyncSetUp(self):
        directory = tempfile.TemporaryDirectory()
        self.addCleanup(directory.cleanup)
        self.root = Path(directory.name)
        self.cache_dir = self.root / "cached"
        self.cache = load_cache(self)

    def part(self, index, data):
        path = self.cache.part_path(self.cache_dir, "123", index)
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_bytes(data)
        return path

    async def test_cache_evicts_least_recently_used(self):
        a, b, c = [self.part(i, b"abc") for i in range(3)]
        for path in (a, b, a, c):
            await self.cache.update_cache_entry(str(path), 3, 6)
        self.assertTrue(a.exists())
        self.assertFalse(b.exists())
        self.assertTrue(c.exists())
        self.assertEqual(self.cache.CACHE_SIZE, 6)

    async def test_restore_cache_from_disk_respects_limit(self):
        a, b = self.part(0, b"abc"), self.part(1, b"def")
        os.utime(a, (1, 1))
        os.utime(b, (2, 2))
        await self.cache.restore_cache_index(self.cache_dir, 3)
        self.assertFalse(a.exists())
        self.assertTrue(b.exists())
        self.assertEqual(self.cache.CACHE_SIZE, 3)

    async def test_clear_cache_preserves_sibling_metadata_and_uploads(self):
        self.part(0, b"abc")
        self.part(1, b"de")
        await self.cache.restore_cache_index(self.cache_dir, 100)
        database = self.root / "redis.sqlite3"
        upload = self.root / "pending.upload"
        database.write_bytes(b"database")
        upload.write_bytes(b"upload")
        self.assertEqual(await self.cache.clear_cache_directory(self.cache_dir), (2, 5))
        self.assertEqual(database.read_bytes(), b"database")
        self.assertEqual(upload.read_bytes(), b"upload")
        self.assertEqual(self.cache.CACHE_SIZE, 0)

    async def test_cache_path_rejects_traversal(self):
        for file_id in ("", "..", ".", "a/b"):
            with self.subTest(file_id=file_id), self.assertRaises(ValueError):
                self.cache.part_path(self.cache_dir, file_id, 0)
        with self.assertRaises(ValueError):
            self.cache.part_path(self.cache_dir, "1", -1)


class StreamRuntimeTests(unittest.IsolatedAsyncioTestCase):
    async def asyncSetUp(self):
        directory = tempfile.TemporaryDirectory()
        self.addCleanup(directory.cleanup)
        cache = load_cache(self)
        self.cached = {}
        self.requests = []
        self.closed = []
        self.data = b"abcdefghijklmnopqrst"
        self.parts = [self.data[i:i+8] for i in range(0, len(self.data), 8)]
        storage = SimpleNamespace(
            CACHE_DIR=Path(directory.name),
            get_cached_part=AsyncMock(side_effect=lambda fid, i: self.cached.get((fid, i))),
            cache_part=AsyncMock(side_effect=lambda fid, i, data: self.cached.__setitem__((fid, i), data)),
            touch_cache=AsyncMock(),
        )
        discord = SimpleNamespace(MAX_SIZE=8, MAX_PARALLEL_DOWNLOADS=2)
        self.stream = load_source(self, "core/stream.py", {
            "core.utils_": cache,
            "backend.database.models.file": SimpleNamespace(File=object),
            "core.storage": SimpleNamespace(Storage=storage, Database=object),
            "core.utils.discord_": SimpleNamespace(Discord=discord),
        })
        self.stream.write_log = lambda *args: None
        self.slots = _PriorityDownloadSlots(2)
        scheduler = patch("core.utils.download_manager._get_download_slot", return_value=self.slots)
        scheduler.start()
        self.addCleanup(scheduler.stop)
        self.file = SimpleNamespace(id=123, username="test", name="sample.bin", size=len(self.data),
                                    links=[(str(i), None) for i in range(len(self.parts))],
                                    stream_part=self.stream_part, download_part=self.download_part)

    async def stream_part(self, index, size, start, end, *, on_request_started, on_bytes_received):
        self.requests.append((index, start, end))
        on_request_started()
        try:
            for offset in range(start, end + 1, 2):
                data = self.parts[index][offset:min(offset + 2, end + 1)]
                on_bytes_received(offset, len(data))
                yield data
        finally:
            self.closed.append(index)

    async def download_part(self, index, size, *, on_request_started, on_bytes_received):
        self.requests.append((index, 0, size - 1))
        on_request_started()
        data = self.parts[index]
        on_bytes_received(0, len(data))
        return data

    async def read(self, header, media3=False, playback_id=None):
        stream = await self.stream.Stream.prepare(self.file, header, is_media3=media3, playback_id=playback_id)
        async def consume():
            return b"".join([part async for part in stream.stream()])
        return await asyncio.wait_for(consume(), 5)

    async def test_legacy_cross_chunk_range(self):
        self.assertEqual(await self.read("bytes=6-18"), self.data[6:19])
        self.assertEqual(len(self.requests), 3)
        self.assertEqual(self.slots.active, 0)

    async def test_media3_progressive_partial_range_and_metrics(self):
        self.assertEqual(await self.read("bytes=6-18", True, "session-1"), self.data[6:19])
        self.assertEqual(set(self.requests), {(0, 6, 7), (1, 0, 7), (2, 0, 2)})
        metrics = self.stream.get_playback_metrics("session-1", 123)
        self.assertEqual(metrics["delivered_bytes"], 13)
        self.assertEqual(metrics["remote_bytes"], 13)
        self.assertEqual(metrics["remote_unique_bytes"], 13)
        self.assertEqual(metrics["cdn_requests"], 3)
        self.assertNotIn(("123", 0), self.cached)
        self.assertEqual(self.cached[("123", 1)], self.parts[1])
        self.assertNotIn(("123", 2), self.cached)

    async def test_first_fragment_arrives_before_complete_part(self):
        stream = await self.stream.Stream.prepare(self.file, None, is_media3=True)
        iterator = stream.stream()
        try:
            self.assertEqual(await asyncio.wait_for(anext(iterator), 2), b"ab")
            self.assertEqual(self.requests, [(0, 0, 7)])
            self.assertEqual(self.cached, {})
            self.assertEqual(self.slots.active, 0)
        finally:
            await iterator.aclose()
        self.assertEqual(self.closed, [0])
        self.assertEqual(self.cached, {})

    async def test_seek_suffix_open_end_and_cache_reuse(self):
        self.assertEqual(await self.read(None), self.data)
        self.requests.clear()
        self.assertEqual(await self.read("bytes=-5", True), self.data[-5:])
        self.assertEqual(await self.read("bytes=10-", True), self.data[10:])
        self.assertEqual(self.requests, [])

    async def test_invalid_ranges_and_metadata(self):
        for header in ("bytes=20-", "bytes=5-2", "bytes=-0", "bytes=0-1,3-4", "items=0-1", "bytes=-"):
            with self.subTest(header=header), self.assertRaises(ValueError):
                await self.stream.Stream.prepare(self.file, header)
        self.file.links.pop()
        with self.assertRaises(OSError):
            await self.stream.Stream.prepare(self.file)

    async def test_short_first_part_fails_and_is_not_cached(self):
        self.parts[0] = b"ab"
        with self.assertRaises(OSError):
            await self.read("bytes=0-7", True)
        self.assertNotIn(("123", 0), self.cached)
        self.assertEqual(self.slots.active, 0)

    async def test_repeated_ranges_count_unique_bytes_only_once(self):
        await self.read("bytes=1-4", True, "same")
        await self.read("bytes=3-6", True, "same")
        metrics = self.stream.get_playback_metrics("same", 123)
        self.assertEqual(metrics["request_count"], 2)
        self.assertEqual(metrics["remote_bytes"], 8)
        self.assertEqual(metrics["remote_unique_bytes"], 6)
        self.assertIsNone(self.stream.get_playback_metrics("same", 999))
