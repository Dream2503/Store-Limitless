from __future__ import annotations

import asyncio
import hashlib
import os
import tempfile
import unittest
from contextlib import ExitStack
from pathlib import Path
from unittest.mock import patch

from core.utils.streaming_upload import (
    AcknowledgementError, ByteBudget, UploadCounters, upload_binary_stream,
)
from core.utils.single_flight import SingleFlight
from core.utils.torrent_rolling_buffer import RollingTorrentBuffer, TorrentDiskBudget
from core.utils.diskless_sources import iter_http_response


async def blocks(data, step):
    for offset in range(0, len(data), step):
        yield data[offset:offset + step]


async def noop_ack(part):
    pass


class DisklessUploadTests(unittest.IsolatedAsyncioTestCase):
    async def test_boundary_reconstruction_and_hash(self):
        for size in [0, 1, 31, 32, 33, 64, 113, 9999]:
            data = bytes(i % 251 for i in range(size))
            stored, journal = [], []
            budget = ByteBudget(1024)
            async def send(index, payload):
                stored.append((index, payload))
                return str(index), f"mock://{index}"
            async def ack(part):
                journal.append(part)
            # Neither assembler nor sender may create a payload file.
            with patch("builtins.open", side_effect=AssertionError("unexpected open")), \
                 patch("tempfile.mkstemp", side_effect=AssertionError("unexpected temporary file")):
                result = await upload_binary_stream(blocks(data, 13), chunk_size=32,
                    block_size=13, send=send, acknowledge=ack, budget=budget,
                    expected_size=size)
            self.assertEqual(b"".join(p for _, p in stored), data)
            self.assertEqual(result.sha256, hashlib.sha256(data).hexdigest())
            self.assertEqual(result.parts, tuple(journal))
            self.assertEqual(result.size, size)
            self.assertEqual(budget.used, 0)
            self.assertTrue(all(len(p) == 32 for _, p in stored[:-1]))

    async def test_early_start_overlap_and_backpressure(self):
        release = asyncio.Event()
        sent = asyncio.Event()
        reads = 0
        counters = UploadCounters()
        async def source():
            nonlocal reads
            for _ in range(25):
                reads += 1
                yield b"a" * 32
        async def send(index, data):
            if index == 1:
                sent.set()
                await release.wait()
            return str(index), "mock://part"
        task = asyncio.create_task(upload_binary_stream(source(), chunk_size=32,
            block_size=32, send=send, acknowledge=noop_ack,
            budget=ByteBudget(1000), counters=counters))
        await asyncio.wait_for(sent.wait(), 2)
        await asyncio.sleep(0.03)
        self.assertFalse(counters.source_finished)
        self.assertEqual(counters.acknowledged, 0)
        self.assertLessEqual(reads, 3)  # one sending, one queued, one waiting
        self.assertGreaterEqual(reads, 2)
        release.set()
        result = await asyncio.wait_for(task, 2)
        self.assertEqual(result.size, 800)
        self.assertEqual(counters.acknowledged, 800)

    async def test_known_length_mismatch_and_oversize_block(self):
        async def send(index, payload):
            return str(index), "mock://part"
        for data, expected, step in [(b"aaa", 4, 3), (b"aaaaa", 4, 3), (b"a" * 12, None, 12)]:
            budget = ByteBudget(1000)
            with self.assertRaises(ExceptionGroup) as ctx:
                await upload_binary_stream(blocks(data, step), chunk_size=16,
                    block_size=4, send=send, acknowledge=noop_ack,
                    budget=budget, expected_size=expected)
            self.assertTrue(any(isinstance(e, ValueError) for e in ctx.exception.exceptions))
            self.assertEqual(budget.used, 0)

    async def test_journal_failure_reports_remote_reference(self):
        async def send(index, payload):
            return "remote-42", "mock://part"
        async def ack(part):
            raise OSError("metadata unavailable")
        budget = ByteBudget(1000)
        counters = UploadCounters()
        with self.assertRaises(ExceptionGroup) as ctx:
            await upload_binary_stream(blocks(b"abcdef", 3), chunk_size=8,
                block_size=3, send=send, acknowledge=ack, budget=budget,
                counters=counters)
        err = next(e for e in ctx.exception.exceptions if isinstance(e, AcknowledgementError))
        self.assertEqual(err.part.message_reference, "remote-42")
        self.assertEqual(counters.acknowledged, 0)
        self.assertEqual(budget.used, 0)

    async def test_cancel_closes_source_and_releases_budget(self):
        closed = asyncio.Event()
        entered = asyncio.Event()
        async def source():
            try:
                while True:
                    yield b"x" * 32
            finally:
                closed.set()
        async def send(index, data):
            entered.set()
            await asyncio.Future()
        budget = ByteBudget(1000)
        task = asyncio.create_task(upload_binary_stream(source(), chunk_size=32,
            block_size=32, send=send, acknowledge=noop_ack, budget=budget))
        await asyncio.wait_for(entered.wait(), 2)
        task.cancel()
        with self.assertRaises(asyncio.CancelledError):
            await task
        self.assertTrue(closed.is_set())
        self.assertEqual(budget.used, 0)

    async def test_global_budget_blocks_other_source_before_read(self):
        budget = ByteBudget(224)  # exactly one 5*32 + 2*32 reservation
        first_started, release = asyncio.Event(), asyncio.Event()
        second_reads = 0
        async def send(index, data):
            first_started.set()
            await release.wait()
            return "part", "mock://part"
        async def other_source():
            nonlocal second_reads
            second_reads += 1
            yield b"b" * 32
        kwargs = dict(chunk_size=32, block_size=32, send=send,
                      acknowledge=noop_ack, budget=budget)
        first = asyncio.create_task(upload_binary_stream(blocks(b"a" * 32, 32), **kwargs))
        await first_started.wait()
        second = asyncio.create_task(upload_binary_stream(other_source(), **kwargs))
        await asyncio.sleep(0.02)
        self.assertEqual(second_reads, 0)
        self.assertEqual(budget.peak, 224)
        release.set()
        await asyncio.gather(first, second)
        self.assertEqual(second_reads, 1)
        self.assertEqual(budget.used, 0)

    async def test_pause_prevents_source_consumption(self):
        paused = True
        reads = 0
        async def pause():
            return paused
        async def source():
            nonlocal reads
            reads += 1
            yield b"x"
        async def send(index, data):
            return "part", "mock://part"
        task = asyncio.create_task(upload_binary_stream(source(), chunk_size=8,
            block_size=1, send=send, acknowledge=noop_ack,
            budget=ByteBudget(100), pause_check=pause))
        await asyncio.sleep(0.02)
        self.assertEqual(reads, 0)
        paused = False
        self.assertEqual((await asyncio.wait_for(task, 1)).size, 1)

    async def test_cancel_after_storage_ack_waits_for_journal(self):
        entered, release = asyncio.Event(), asyncio.Event()
        saved = []
        async def send(index, data):
            return "reference", "mock://part"
        async def ack(part):
            entered.set()
            await release.wait()
            saved.append(part)
        budget = ByteBudget(1000)
        task = asyncio.create_task(upload_binary_stream(blocks(b"x", 1), chunk_size=8,
            block_size=1, send=send, acknowledge=ack, budget=budget))
        await entered.wait()
        task.cancel()
        await asyncio.sleep(0.01)
        self.assertFalse(task.done())
        release.set()
        with self.assertRaises(asyncio.CancelledError):
            await task
        self.assertEqual(len(saved), 1)
        self.assertEqual(budget.used, 0)

    async def test_http_response_adapter_closes_and_streams(self):
        class Response:
            closed = False
            def raise_for_status(self):
                pass
            def iter_content(self, chunk_size):
                for _ in range(6):
                    yield b"x" * chunk_size
            def close(self):
                self.closed = True
        response = Response()
        received = []
        async def send(index, payload):
            received.append(payload)
            return str(index), "mock://part"
        result = await upload_binary_stream(iter_http_response(response, 5),
            chunk_size=16, block_size=5, send=send,
            acknowledge=noop_ack, budget=ByteBudget(1000))
        self.assertEqual(b"".join(received), b"x" * 30)
        self.assertTrue(response.closed)
        self.assertEqual(result.size, 30)


class SingleFlightTests(unittest.IsolatedAsyncioTestCase):
    async def test_identical_loads_and_cancel_one_waiter(self):
        flight = SingleFlight()
        entered, release = asyncio.Event(), asyncio.Event()
        calls = 0
        async def load():
            nonlocal calls
            calls += 1
            entered.set()
            await release.wait()
            return b"verified"
        first = asyncio.create_task(flight.run(("user", 1, 0, 10), load))
        await entered.wait()
        second = asyncio.create_task(flight.run(("user", 1, 0, 10), load))
        await asyncio.sleep(0)
        first.cancel()
        with self.assertRaises(asyncio.CancelledError):
            await first
        release.set()
        self.assertEqual(await second, b"verified")
        self.assertEqual(calls, 1)

    async def test_last_cancel_closes_upstream(self):
        flight = SingleFlight()
        entered, closed = asyncio.Event(), asyncio.Event()
        async def load():
            entered.set()
            try:
                await asyncio.Future()
            finally:
                closed.set()
        task = asyncio.create_task(flight.run("key", load))
        await entered.wait()
        task.cancel()
        with self.assertRaises(asyncio.CancelledError):
            await task
        self.assertTrue(closed.is_set())

    async def test_failure_is_not_cached_and_different_keys_are_isolated(self):
        flight = SingleFlight()
        async def fail():
            raise OSError("network")
        with self.assertRaises(OSError):
            await flight.run("key", fail)
        async def good():
            return b"new"
        self.assertEqual(await flight.run("key", good), b"new")
        self.assertEqual(await flight.run("other-user", good), b"new")


class RollingTorrentBufferTests(unittest.TestCase):
    def test_five_files_rolling_limit_and_reconstruction(self):
        size = 10 * 1024 * 1024
        budget = TorrentDiskBudget(5 * size)
        block = b"t" * (256 * 1024)
        with tempfile.TemporaryDirectory() as directory, ExitStack() as stack:
            root = Path(directory)
            buffers = [stack.enter_context(RollingTorrentBuffer(root, size, budget)) for _ in range(5)]
            with self.assertRaises(BufferError):
                RollingTorrentBuffer(root, size, budget)
            for cycle in range(2):
                for buffer in buffers:
                    for _ in range(size // len(block)):
                        buffer.append_verified(block)
                        allocated = sum(p.stat().st_blocks * 512 for p in root.iterdir())
                        self.assertLessEqual(allocated, 5 * size)
                    with self.assertRaises(BufferError):
                        buffer.append_verified(b"x")
                self.assertEqual(sum(p.stat().st_size for p in root.iterdir()), 5 * size)
                for index, buffer in enumerate(buffers):
                    self.assertEqual(hashlib.sha256(buffer.read()).digest(),
                                     hashlib.sha256(block * (size // len(block))).digest())
                    buffer.persist_and_release(f"{cycle}-{index}", lambda ref, length: None)
                self.assertEqual(sum(p.stat().st_size for p in root.iterdir()), 0)
            self.assertEqual(budget.peak, 5 * size)
        self.assertEqual(budget.reserved, 0)

    def test_journal_failure_keeps_payload(self):
        with tempfile.TemporaryDirectory() as directory:
            budget = TorrentDiskBudget(1024)
            with RollingTorrentBuffer(Path(directory), 1024, budget) as buffer:
                buffer.append_verified(b"abc")
                def fail(ref, size):
                    raise OSError("journal failed")
                with self.assertRaises(OSError):
                    buffer.persist_and_release("remote", fail)
                self.assertEqual(buffer.read(), b"abc")
                self.assertEqual(buffer.size, 3)
            self.assertEqual(budget.reserved, 0)


class RealHttpAdapterTests(unittest.IsolatedAsyncioTestCase):
    async def test_local_http_stream_starts_storage_before_source_finishes(self):
        import threading
        import requests
        from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

        chunk = 10 * 1024 * 1024
        block = b"0123456789abcdef" * (256 * 1024 // 16)
        first_sent = threading.Event()
        source_finished = threading.Event()
        server_errors = []
        class Handler(BaseHTTPRequestHandler):
            def log_message(self, *args):
                pass
            def do_GET(self):
                try:
                    self.send_response(200)
                    self.send_header("Content-Length", str(2 * chunk + len(block)))
                    self.end_headers()
                    for _ in range(chunk // len(block)):
                        self.wfile.write(block)
                    self.wfile.flush()
                    if not first_sent.wait(5):
                        raise RuntimeError("Storage did not start before remaining HTTP bytes")
                    for _ in range(chunk // len(block) + 1):
                        self.wfile.write(block)
                    source_finished.set()
                except Exception as exc:
                    server_errors.append(exc)
        server = ThreadingHTTPServer(("127.0.0.1", 0), Handler)
        thread = threading.Thread(target=server.serve_forever, daemon=True)
        thread.start()
        try:
            response = await asyncio.to_thread(requests.get,
                f"http://127.0.0.1:{server.server_port}/media", stream=True, timeout=(2, 5))
            stored_digest = hashlib.sha256()
            async def send(index, data):
                if index == 1:
                    self.assertFalse(source_finished.is_set())
                    first_sent.set()
                stored_digest.update(data)
                return str(index), "mock://part"
            result = await asyncio.wait_for(upload_binary_stream(iter_http_response(response),
                chunk_size=chunk, send=send, acknowledge=noop_ack,
                expected_size=2 * chunk + len(block), budget=ByteBudget(128 * 1024 * 1024)), 15)
            self.assertFalse(server_errors)
            self.assertEqual(result.size, 2 * chunk + len(block))
            self.assertEqual([part.size for part in result.parts], [chunk, chunk, len(block)])
            self.assertEqual(result.sha256, stored_digest.hexdigest())
        finally:
            first_sent.set()
            await asyncio.to_thread(server.shutdown)
            server.server_close()
            thread.join(timeout=2)
