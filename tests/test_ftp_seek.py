"""FTP REST/RETR and ABOR regressions with real local FTP sockets, fake storage."""

import asyncio
import ftplib
import io
import tempfile
import threading
import unittest
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import patch

from pyftpdlib.authorizers import DummyAuthorizer
from pyftpdlib.filesystems import AbstractedFS
from pyftpdlib.servers import ThreadedFTPServer

from backend.ftp.filesystem.download import FTPDownloadFile
from backend.ftp.handler import StoreLimitlessHandler


class FTPSeekTests(unittest.TestCase):
    def setUp(self):
        self.root = tempfile.TemporaryDirectory()
        self.addCleanup(self.root.cleanup)
        self.payload = bytes(range(251)) * 1200
        Path(self.root.name, "movie.mp4").write_bytes(self.payload)
        self.started = threading.Event()
        self.cancelled = threading.Event()
        self.stall = False
        self.ranges = []
        self.loop = asyncio.new_event_loop()
        self.loop_thread = threading.Thread(target=self.loop.run_forever, daemon=True)
        self.loop_thread.start()
        self.addCleanup(self.stop_loop)
        case = self

        async def fetch(file, start, end):
            self.ranges.append((start, end))
            if self.stall:
                self.started.set()
                try:
                    await asyncio.sleep(30)
                finally:
                    self.cancelled.set()
            return self.payload[start:end + 1]

        patcher = patch("backend.ftp.range_producer.request_async", side_effect=fetch)
        patcher.start()
        self.addCleanup(patcher.stop)

        class FS(AbstractedFS):
            def open(self, filename, mode):
                if mode != "rb":
                    raise OSError("read only")
                return FTPDownloadFile(
                    SimpleNamespace(name=filename, size=len(case.payload)),
                    case.loop, self.cmd_channel.stop_event,
                )

        class Handler(StoreLimitlessHandler):
            abstracted_fs = FS
            stop_event = threading.Event()

            def on_logout(self, username):
                pass

        Handler.authorizer = DummyAuthorizer()
        Handler.authorizer.add_user("test", "test", self.root.name, perm="elr")
        self.server = ThreadedFTPServer(("127.0.0.1", 0), Handler)
        self.server_thread = threading.Thread(
            target=self.server.serve_forever,
            kwargs={"timeout": .05, "handle_exit": False}, daemon=True,
        )
        self.server_thread.start()
        self.addCleanup(self.stop_server)
        self.ftp = ftplib.FTP()
        self.ftp.connect(*self.server.socket.getsockname(), timeout=5)
        self.addCleanup(self.ftp.close)
        self.ftp.login("test", "test")
        self.ftp.voidcmd("TYPE I")

    def stop_loop(self):
        self.loop.call_soon_threadsafe(self.loop.stop)
        self.loop_thread.join(5)
        self.loop.close()

    def stop_server(self):
        self.server.close_all()
        self.server_thread.join(5)

    def retrieve(self, offset):
        data = io.BytesIO()
        self.ftp.retrbinary("RETR movie.mp4", data.write, rest=offset)
        return data.getvalue()

    def test_repeated_forward_backward_and_eof_seeks(self):
        for offset in (0, 275000, 1900, 262143, len(self.payload) - 1, len(self.payload)):
            with self.subTest(offset=offset):
                self.assertEqual(self.retrieve(offset), self.payload[offset:])
        self.assertEqual(self.ftp.size("movie.mp4"), len(self.payload))
        self.assertIn((275000, len(self.payload) - 1), self.ranges)
        with self.assertRaises(ftplib.error_perm):
            self.retrieve(len(self.payload) + 1)
        self.assertEqual(self.retrieve(11), self.payload[11:])

    def test_abort_before_first_byte_then_seek_same_session(self):
        self.stall = True
        data_socket = self.ftp.transfercmd("RETR movie.mp4", rest=10)
        try:
            self.assertTrue(self.started.wait(3))
            self.ftp.putcmd("ABOR")
            with self.assertRaises(ftplib.error_temp) as error:
                self.ftp.getresp()
            self.assertTrue(str(error.exception).startswith("426"))
            self.assertTrue(self.ftp.getresp().startswith("226"))
            self.assertTrue(self.cancelled.wait(3))
        finally:
            data_socket.close()
            self.stall = False
        self.assertEqual(self.retrieve(275000), self.payload[275000:])
        self.assertEqual(self.retrieve(100), self.payload[100:])

    def test_closed_data_socket_can_seek_again(self):
        self.stall = True
        data_socket = self.ftp.transfercmd("RETR movie.mp4", rest=100)
        self.assertTrue(self.started.wait(3))
        data_socket.close()
        try:
            with self.assertRaises(ftplib.error_temp) as error:
                self.ftp.voidresp()
            self.assertTrue(str(error.exception).startswith("426"))
            self.assertTrue(self.cancelled.wait(3))
        finally:
            self.stall = False
        self.assertEqual(self.retrieve(7000), self.payload[7000:])


if __name__ == "__main__":
    unittest.main()
