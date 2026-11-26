"""Production transfer helpers with temporary files and a fake Discord sink."""
import asyncio
import tempfile
import unittest
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import patch

from core.utils.progress import Progress, ProgressStream, TransferRateTracker, upload_growing_file
from backend.server.utils import perform_validation
from fastapi import HTTPException


class ValidationTests(unittest.TestCase):
    def test_directory_normalization(self):
        self.assertEqual(perform_validation(" home/docs/ ", "directory"), "/home/docs")

    def test_directory_rejects_traversal_and_empty_segments(self):
        for value in ("/home/../x", "/home/./x", "/home//x", "/home/a\\b"):
            with self.subTest(value=value), self.assertRaises(HTTPException) as error:
                perform_validation(value, "directory")
            self.assertEqual(error.exception.status_code, 400)

    def test_file_names_preserve_unicode_and_reject_paths(self):
        self.assertEqual(perform_validation(" résumé.pdf ", "file_name"), "résumé.pdf")
        for value in ("", ".", "..", "a/b", "a\\b"):
            with self.subTest(value=value), self.assertRaises(HTTPException):
                perform_validation(value, "file_name")

    def test_link_schemes(self):
        self.assertEqual(perform_validation(" https://example.invalid/file ", "link"), "https://example.invalid/file")
        for value in ("file:///etc/passwd", "ftp://example.invalid", "https:///file", "javascript:alert(1)"):
            with self.subTest(value=value), self.assertRaises(HTTPException):
                perform_validation(value, "link")


class TransferProgressTests(unittest.TestCase):
    def test_rate_and_eta(self):
        tracker = TransferRateTracker()
        self.assertEqual(tracker.sample(0, 1000, now=0), (0.0, None))
        self.assertEqual(tracker.sample(100, 1000, now=1), (0.0, None))
        self.assertEqual(tracker.sample(300, 1000, now=2), (200.0, 3.5))
        self.assertEqual(tracker.sample(1000, 1000, now=3), (0.0, None))

    def test_idle_pause_reset_and_unknown_total(self):
        tracker = TransferRateTracker()
        tracker.sample(0, 0, now=0)
        tracker.sample(100, 0, now=1)
        self.assertEqual(tracker.sample(200, 0, now=2), (100.0, None))
        self.assertEqual(tracker.sample(200, 0, now=6), (0.0, None))
        self.assertEqual(tracker.sample(300, 0, now=7, active=False), (0.0, None))
        self.assertEqual(tracker.sample(0, 0, now=8), (0.0, None))

    def test_progress_stream_counts_reads_not_requested_size(self):
        progress = Progress("sample", "upload", 5)
        stream = ProgressStream(b"abcde", progress)
        self.assertEqual(stream.read(2), b"ab")
        self.assertEqual(stream.read(100), b"cde")
        self.assertEqual(stream.read(), b"")
        self.assertEqual(progress.transfer, 5)


class GrowingUploadTests(unittest.IsolatedAsyncioTestCase):
    async def asyncSetUp(self):
        directory = tempfile.TemporaryDirectory()
        self.addCleanup(directory.cleanup)
        self.path = Path(directory.name) / "file.bin"
        self.file = SimpleNamespace(name="file.bin", username="test", size=0, links=[])
        self.progress = Progress("file.bin", "upload", 0)
        log = patch("core.utils.progress.write_log")
        log.start()
        self.addCleanup(log.stop)

    async def run_upload(self, storage, **kwargs):
        async def consume():
            async for _ in upload_growing_file(self.file, self.path, storage, self.progress, **kwargs):
                pass
        await asyncio.wait_for(consume(), 5)

    async def test_real_uploader_orders_parallel_parts_and_short_tail(self):
        data = b"abcdefghijk"
        self.path.write_bytes(data)
        sent = {}
        completed = []
        second_done = asyncio.Event()

        class Sink:
            MAX_SIZE = 4
            MAX_PARALLEL_UPLOADS = 2
            NAME = "fake"

            @staticmethod
            async def upload(chunk, name, progress):
                if name.endswith("001"):
                    await asyncio.wait_for(second_done.wait(), 2)
                sent[name] = chunk
                completed.append(name)
                progress.transfer += len(chunk)
                if name.endswith("002"):
                    second_done.set()
                return name, "https://example.invalid/" + name

        await self.run_upload(Sink)
        self.assertEqual(b"".join(sent[name] for name in sorted(sent)), data)
        self.assertTrue(completed[0].endswith("002"))
        self.assertEqual([link[0] for link in self.file.links], sorted(sent))
        self.assertEqual(self.file.size, len(data))

    async def test_growing_source_uploads_before_producer_finishes(self):
        first_sent = asyncio.Event()
        sent = []
        self.path.write_bytes(b"abcd")
        async def produce():
            await asyncio.wait_for(first_sent.wait(), 2)
            with self.path.open("ab") as handle:
                handle.write(b"efg")
        producer = asyncio.create_task(produce())
        self.addAsyncCleanup(self._finish_task, producer)

        class Sink:
            MAX_SIZE = 4
            MAX_PARALLEL_UPLOADS = 1
            NAME = "fake"
            @staticmethod
            async def upload(chunk, name, progress):
                sent.append(chunk)
                first_sent.set()
                progress.transfer += len(chunk)
                return name, "https://example.invalid/" + name

        await self.run_upload(Sink, producer=producer, track_download=True, download_from_path=True)
        self.assertEqual(sent, [b"abcd", b"efg"])
        self.assertEqual(self.progress.download_transfer, 7)
        self.assertFalse(self.progress.download_active)

    async def _finish_task(self, task):
        if not task.done():
            task.cancel()
        await asyncio.gather(task, return_exceptions=True)
