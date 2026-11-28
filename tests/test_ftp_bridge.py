"""Dependency-free tests for the actual synchronous FTP event-loop bridge."""
import asyncio
import threading
import unittest

from backend.ftp.bridge import wait_on_loop


class FTPBridgeTests(unittest.TestCase):
    def setUp(self):
        self.loop = asyncio.new_event_loop()
        self.started = threading.Event()

        def run():
            asyncio.set_event_loop(self.loop)
            self.loop.call_soon(self.started.set)
            self.loop.run_forever()
            pending = asyncio.all_tasks(self.loop)
            for task in pending:
                task.cancel()
            if pending:
                self.loop.run_until_complete(asyncio.gather(*pending, return_exceptions=True))
            self.loop.close()

        self.thread = threading.Thread(target=run)
        self.thread.start()
        self.assertTrue(self.started.wait(2))

    def tearDown(self):
        self.loop.call_soon_threadsafe(self.loop.stop)
        self.thread.join(3)
        self.assertFalse(self.thread.is_alive())

    def test_success(self):
        self.assertEqual(wait_on_loop(asyncio.sleep(0, result=42), self.loop), 42)

    def test_backend_timeout_not_misclassified(self):
        async def fail():
            raise TimeoutError("storage timeout")
        with self.assertRaisesRegex(TimeoutError, "storage timeout"):
            wait_on_loop(fail(), self.loop)

    def test_stop_cancels_pending_operation(self):
        cancelled = threading.Event()
        started = threading.Event()
        stop = threading.Event()
        async def pending():
            started.set()
            try:
                await asyncio.sleep(60)
            finally:
                cancelled.set()
        def signal():
            started.wait(2)
            stop.set()
        trigger = threading.Thread(target=signal)
        trigger.start()
        try:
            with self.assertRaisesRegex(OSError, "stopping"):
                wait_on_loop(pending(), self.loop, stop_event=stop, timeout=None)
            self.assertTrue(cancelled.wait(2))
        finally:
            trigger.join(2)

    def test_stopped_loop_rejects_without_leaking_coroutine(self):
        stopped = asyncio.new_event_loop()
        try:
            coro = asyncio.sleep(0)
            with self.assertRaises(OSError):
                wait_on_loop(coro, stopped)
            self.assertIsNone(coro.cr_frame)
        finally:
            stopped.close()


if __name__ == "__main__":
    unittest.main()
