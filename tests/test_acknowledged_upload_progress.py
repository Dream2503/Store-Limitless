"""Regression tests: only storage acknowledgements advance upload progress."""
import asyncio
from contextlib import aclosing
from io import BytesIO
from pathlib import Path
from tempfile import TemporaryDirectory
from types import SimpleNamespace
import unittest
from unittest.mock import patch

from core.utils.progress import Progress, upload_growing_file


class AcknowledgedProgressTests(unittest.IsolatedAsyncioTestCase):
    async def test_retries_and_out_of_order_acknowledgements(self):
        with TemporaryDirectory() as directory:
            path = Path(directory) / "sample.bin"
            path.write_bytes(b"abcdefghij")
            progress = Progress("sample.bin", "Uploading File", 10)
            file = SimpleNamespace(name="sample.bin", username="test", size=0, links=[])
            release_first = asyncio.Event()
            release_last = asyncio.Event()
            attempts = {}

            class Storage:
                MAX_SIZE = 4
                MAX_PARALLEL_UPLOADS = 2
                NAME = "Fake storage"

                @staticmethod
                async def upload(chunk, filename, state):
                    index = int(filename.rsplit("part", 1)[-1])
                    attempts[index] = attempts.get(index, 0) + 1
                    # Simulate an HTTP client's repeated reads and rewinds.
                    body = BytesIO(chunk)
                    body.read()
                    body.seek(0)
                    body.read()
                    if index == 1 and attempts[index] == 1:
                        raise OSError("simulated retry")
                    if index == 1:
                        await release_first.wait()
                    if index == 3:
                        await release_last.wait()
                    return str(index), f"https://example.test/{index}"

            async def run():
                seen = []
                async with aclosing(upload_growing_file(file, path, Storage, progress, total_size=10)) as stream:
                    async for snapshot in stream:
                        seen.append(snapshot.transfer)
                        if snapshot.transfer == 4:
                            # The second part succeeded, first retried and third is pending.
                            self.assertEqual(file.links, [])
                            release_first.set()
                        if snapshot.transfer == 8:
                            release_last.set()
                        if snapshot.message == "Finalizing upload":
                            self.assertEqual(snapshot.transfer, 10)
                return seen

            with patch("core.utils.progress.write_log"):
                seen = await asyncio.wait_for(run(), 12)
            self.assertIn(4, seen)
            self.assertIn(8, seen)
            self.assertEqual(seen, sorted(seen))
            self.assertEqual(progress.transfer, 10)
            self.assertEqual(file.size, 10)
            self.assertEqual([ref for ref, _ in file.links], ["1", "2", "3"])
            self.assertEqual(attempts, {1: 2, 2: 1, 3: 1})

    async def test_incomplete_storage_response_does_not_count(self):
        with TemporaryDirectory() as directory:
            path = Path(directory) / "sample.bin"
            path.write_bytes(b"abcd")
            progress = Progress("sample.bin", "Uploading File", 4)
            file = SimpleNamespace(name="sample.bin", username="test", size=0, links=[])

            class Storage:
                MAX_SIZE = 4
                MAX_PARALLEL_UPLOADS = 1
                NAME = "Fake storage"

                @staticmethod
                async def upload(chunk, filename, state):
                    return "message-id", ""

            with patch("core.utils.progress.write_log"):
                with self.assertRaises(RuntimeError):
                    async for _ in upload_growing_file(file, path, Storage, progress, total_size=4):
                        pass
            self.assertEqual(progress.transfer, 0)
            self.assertEqual(file.links, [])


if __name__ == "__main__":
    unittest.main()
