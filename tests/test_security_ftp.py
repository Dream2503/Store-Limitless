"""Signed-link security and FTP adapter regressions without live credentials."""
import hashlib
import tempfile
import unittest
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import MagicMock, Mock, patch

from test_storage_runtime import load_source


class SignedLinkTests(unittest.TestCase):
    def setUp(self):
        self.pool = MagicMock()
        self.connection = self.pool.connection.return_value.__enter__.return_value
        # Only the password-context constructor is stubbed; these tests execute
        # the real HMAC signing/verification code, not password hashing or JWT.
        self.security = load_source(self, "backend/server/security.py", {
            "passlib.context": SimpleNamespace(CryptContext=Mock()),
            "backend.database.models": SimpleNamespace(Directory=object, File=object),
            "backend.database.connection": SimpleNamespace(POOL=self.pool),
            "backend.server.jwt_handler": SimpleNamespace(SECRET_KEY="test-only-hmac-key"),
        })
        self.file = SimpleNamespace(id=17)

    def test_public_stream_roundtrip(self):
        token = self.security.create_public_stream_token(self.file, "alice")
        self.assertEqual(self.security.verify_public_stream_token(token), {"file_id": 17, "username": "alice"})

    def test_forged_signature_is_rejected(self):
        token = self.security.create_public_stream_token(self.file, "alice")
        payload, signature = token.split(".")
        forged = payload + "." + ("A" if signature[0] != "A" else "B") + signature[1:]
        for value in (forged, "invalid", "a.b"):
            with self.subTest(value=value), self.assertRaises(ValueError):
                self.security.verify_public_stream_token(value)

    def test_private_stream_and_download_bind_session_and_expire(self):
        with patch.object(self.security, "time", return_value=100) as clock:
            for kind in ("private-stream", "private-download"):
                clock.return_value = 100
                token = self.security.create_session_bound_stream_token(self.file, "alice", "session", token_type=kind, expires_in=60)
                payload = self.security.verify_public_stream_token(token)
                self.assertEqual(payload["session_hash"], hashlib.sha256(b"session").hexdigest())
                self.assertEqual(payload["type"], kind)
                self.assertEqual(payload["file_id"], 17)
                clock.return_value = 160
                with self.assertRaises(ValueError):
                    self.security.verify_public_stream_token(token)
        with self.assertRaises(ValueError):
            self.security.create_session_bound_stream_token(self.file, "alice", "session", token_type="unknown")

    def test_zip_selection_deduplicates_and_binds_session(self):
        token = self.security.create_public_zip_token([1, 1, 2], "alice", folder_ids=[3, 3], session_token="session")
        result = self.security.verify_public_zip_token(token)
        self.assertEqual(result["file_ids"], [1, 2])
        self.assertEqual(result["folder_ids"], [3])
        self.assertEqual(result["username"], "alice")
        self.assertEqual(result["session_hash"], hashlib.sha256(b"session").hexdigest())

    def test_zip_rejects_empty_invalid_oversize_and_expired_selections(self):
        for ids in ([], [-1], list(range(1, 502))):
            with self.subTest(ids=len(ids)), self.assertRaises(ValueError):
                self.security.verify_public_zip_token(self.security.create_public_zip_token(ids, "alice"))
        with patch.object(self.security, "time", return_value=100) as clock:
            token = self.security.create_public_zip_token([1], "alice", expires_in=60)
            clock.return_value = 161
            with self.assertRaises(ValueError):
                self.security.verify_public_zip_token(token)

    def test_public_slug_lookup_is_owner_scoped(self):
        self.connection.execute.return_value.fetchone.return_value = {"public_slug": "share"}
        for method in (self.security.create_public_share_id, self.security.create_public_directory_share_id):
            self.assertEqual(method(self.file, "alice"), "share")
            query, params = self.connection.execute.call_args.args
            self.assertIn("username = %s", query)
            self.assertEqual(params, (17, "alice"))
        self.connection.execute.return_value.fetchone.return_value = None
        with self.assertRaises(ValueError):
            self.security.create_public_share_id(self.file, "bob")


class FTPAdapterTests(unittest.TestCase):
    def test_upload_resume_and_finalize_only_once(self):
        module = load_source(self, "backend/ftp/filesystem/upload.py", {"core.storage": SimpleNamespace(Database=object)})
        module.write_log = Mock()
        filesystem = SimpleNamespace(finish_upload=Mock())
        file = SimpleNamespace(name="test.bin", username="alice")
        with tempfile.TemporaryDirectory() as directory:
            path = Path(directory) / "staging"
            with module.FTPUploadFile(filesystem, file, path, "w+b") as handle:
                self.assertEqual(handle.write(b"abcdef"), 6)
                handle.seek(3)
                handle.write(b"XYZ")
                self.assertEqual(handle.tell(), 6)
                handle.seek(0)
                self.assertEqual(handle.read(), b"abcXYZ")
            handle.close()
            filesystem.finish_upload.assert_called_once_with(file, path)
            self.assertEqual(path.read_bytes(), b"abcXYZ")
            with self.assertRaises(ValueError):
                handle.write(b"late")

    def test_download_ranges_readinto_and_resume(self):
        data = b"abcdefghijkl"
        requests = []
        def fill_buffer(handle, start):
            requests.append(start)
            handle._buffer_start = start
            handle._buffer = data[start:start+4]
        module = load_source(self, "backend/ftp/filesystem/download.py", {
            "backend.database.models.file": SimpleNamespace(File=object),
            "backend.ftp.filesystem.utils": SimpleNamespace(fill_buffer=fill_buffer),
            "backend.server.security": SimpleNamespace(create_public_stream_token=lambda **kwargs: "test-token"),
        })
        file = SimpleNamespace(name="sample.bin", username="alice", size=len(data))
        with module.FTPDownloadFile(file, None) as handle:
            self.assertEqual(handle.read(3), b"abc")
            self.assertEqual(handle.read(3), b"def")
            self.assertEqual(requests, [0, 4])
            self.assertEqual(handle.seek(-2, 1), 4)
            target = bytearray(4)
            self.assertEqual(handle.readinto(target), 4)
            self.assertEqual(target, b"efgh")
            self.assertEqual(requests, [0, 4])
            self.assertEqual(handle.seek(-2, 2), 10)
            self.assertEqual(handle.read(), b"kl")
            self.assertEqual(handle.read(), b"")
            with self.assertRaises(ValueError):
                handle.seek(-1)
        with self.assertRaises(ValueError):
            handle.read(1)
