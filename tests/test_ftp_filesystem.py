"""FTP lifecycle tests using mocked storage and metadata, no external services."""
import tempfile
import threading
import unittest
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import AsyncMock, Mock, patch

from pyftpdlib.handlers import DTPHandler
from backend.ftp.handler import StoreLimitlessDTPHandler
from backend.ftp.filesystem.upload import FTPUploadFile
from backend.ftp.filesystem.download import FTPDownloadFile
from backend.ftp.filesystem.utils import FilesystemUtils, request_async, fill_buffer


class FTPStagingTests(unittest.TestCase):
    def make_upload(self, root):
        stage = Path(tempfile.mkdtemp(dir=root))
        fs = SimpleNamespace(finish_upload=Mock())
        model = SimpleNamespace(name="file.bin", username="test")
        with patch("backend.ftp.filesystem.upload.write_log"):
            upload = FTPUploadFile(fs, model, stage / "payload", "wb", "/file.bin")
        upload.write(b"test")
        return upload, fs, stage

    def test_abort_never_publishes(self):
        with tempfile.TemporaryDirectory() as root:
            upload, fs, stage = self.make_upload(root)
            upload.close()
            upload.close()
            fs.finish_upload.assert_not_called()
            self.assertFalse(stage.exists())

    def test_success_finishes_exactly_once(self):
        with tempfile.TemporaryDirectory() as root:
            upload, fs, stage = self.make_upload(root)
            fs.finish_upload.side_effect = lambda file,path: self.assertEqual(path.read_bytes(), b"test")
            upload.finish()
            upload.close()
            fs.finish_upload.assert_called_once()
            self.assertFalse(stage.exists())

    def test_replacement_staged_until_successful_receive(self):
        with tempfile.TemporaryDirectory() as root:
            stage = Path(tempfile.mkdtemp(dir=root))
            fs = SimpleNamespace(finish_upload=Mock())
            model = SimpleNamespace(name="manifest.txt", username="test")
            original = SimpleNamespace(id=42)
            with patch("backend.ftp.filesystem.upload.write_log"):
                upload = FTPUploadFile(fs, model, stage / "payload", "wb",
                                       "/manifest.txt", replacement=original)
                upload.write(b"new text")
                fs.finish_upload.assert_not_called()
                upload.finish()
                fs.finish_upload.assert_called_once_with(model, stage / "payload",
                                                        replacement=original)
            self.assertFalse(stage.exists())

    def test_aborted_replacement_never_publishes(self):
        with tempfile.TemporaryDirectory() as root:
            stage = Path(tempfile.mkdtemp(dir=root))
            fs = SimpleNamespace(finish_upload=Mock())
            model = SimpleNamespace(name="manifest.txt", username="test")
            with patch("backend.ftp.filesystem.upload.write_log"):
                upload = FTPUploadFile(fs, model, stage / "payload", "wb",
                                       replacement=SimpleNamespace(id=42))
                upload.write(b"partial")
                upload.close()
            fs.finish_upload.assert_not_called()
            self.assertFalse(stage.exists())

    def test_dtp_failure_cannot_send_success(self):
        with tempfile.TemporaryDirectory() as root:
            upload, fs, stage = self.make_upload(root)
            fs.finish_upload.side_effect = OSError("failed")
            # Avoid sockets, exercise the real close override and pending reply.
            dtp = object.__new__(StoreLimitlessDTPHandler)
            dtp._closed = False
            dtp.file_obj = upload
            dtp.receive = True
            dtp.transfer_finished = True
            dtp.cmd_channel = SimpleNamespace(stop_event=threading.Event())
            dtp._resp = ("226 Transfer complete.", Mock())
            with patch.object(DTPHandler,"close") as close, patch("backend.ftp.filesystem.upload.write_log"):
                dtp.close()
                close.assert_called_once()
            self.assertFalse(dtp.transfer_finished)
            self.assertTrue(dtp._resp[0].startswith("451"))
            self.assertFalse(stage.exists())

    def test_ranges_can_seek_and_resume(self):
        model = SimpleNamespace(name="file.bin", size=10)
        data = b"abcdefghij"
        file = FTPDownloadFile(model, None)
        file.RANGE_CHUNK_SIZE = 4
        with patch("backend.ftp.filesystem.utils.request", side_effect=lambda _,s,e:data[s:e+1]):
            self.assertEqual(file.read(6), b"abcdef")
            file.seek(3)
            self.assertEqual(file.read(5), b"defgh")
            file.seek(-2,2)
            self.assertEqual(file.read(10), b"ij")
            self.assertEqual(file.read(1), b"")
        file.close()

    def test_failed_refill_preserves_old_buffer_offset(self):
        file = SimpleNamespace(file=SimpleNamespace(size=10), RANGE_CHUNK_SIZE=4,
                               _buffer_start=0, _buffer=b"abcd")
        with patch("backend.ftp.filesystem.utils.request", side_effect=OSError("range failure")):
            with self.assertRaises(OSError):
                fill_buffer(file,4)
        self.assertEqual((file._buffer_start,file._buffer),(0,b"abcd"))

    def test_reserved_names_rejected(self):
        for name in ("", ".", "..", ".clipboard.json", "a/b", "a\\b", "a\x00b"):
            with self.subTest(name=name), self.assertRaises(OSError):
                FilesystemUtils.validate_name(name)


class FTPRangeTests(unittest.IsolatedAsyncioTestCase):
    async def test_short_and_excess_range_are_errors(self):
        file = SimpleNamespace(file=SimpleNamespace(ensure_links=AsyncMock()))
        for payload in (b"ab", b"abcd", b"abc"):
            async def chunks():
                yield payload
            with patch("backend.ftp.filesystem.utils.Stream.prepare", new=AsyncMock(
                    return_value=SimpleNamespace(stream=chunks))):
                if len(payload)==3:
                    self.assertEqual(await request_async(file,0,2),payload)
                else:
                    with self.assertRaises(OSError):
                        await request_async(file,0,2)


if __name__ == "__main__":
    unittest.main()
