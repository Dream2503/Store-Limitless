"""Shared helpers used by previews, downloads and application logging."""
import tempfile
import unittest
from pathlib import Path

from core.utils import get_file_mime_type, read_chunk, sanitize_sensitive_urls


class CoreHelperTests(unittest.TestCase):
    def test_media_and_preview_mime_types(self):
        for name, expected in {
            "MOVIE.MKV": "video/x-matroska",
            "movie.mp4": "video/mp4",
            "audio.AC3": "audio/ac3",
            "audio.opus": "audio/ogg",
            "picture.HEIC": "image/heic",
            "document.pdf": "application/pdf",
            "file.storelimitless-test-unknown": "application/octet-stream",
        }.items():
            with self.subTest(name=name):
                self.assertEqual(get_file_mime_type(name), expected)
        self.assertEqual(get_file_mime_type("no-extension", "custom/type"), "custom/type")

    def test_signed_urls_never_expose_query_fragment_or_credentials(self):
        message = "Failure (https://fakeuser:fakepassword@example.invalid:8443/data?token=fake-secret#fragment)."
        safe = sanitize_sensitive_urls(message)
        for secret in ("fakeuser", "fakepassword", "fake-secret", "fragment", "token="):
            self.assertNotIn(secret, safe)
        self.assertIn("https://example.invalid:8443/data?<redacted>", safe)
        self.assertTrue(safe.endswith(")."))

    def test_ipv6_and_multiple_urls_are_redacted(self):
        safe = sanitize_sensitive_urls("http://[::1]:8080/a?key=abc, https://example.invalid/b?token=def")
        self.assertIn("http://[::1]:8080/a?<redacted>,", safe)
        self.assertIn("https://example.invalid/b?<redacted>", safe)
        self.assertNotIn("abc", safe)
        self.assertNotIn("def", safe)

    def test_read_chunk_respects_offset_size_and_eof(self):
        with tempfile.TemporaryDirectory() as directory:
            path = Path(directory) / "source.bin"
            path.write_bytes(bytes(range(32)))
            self.assertEqual(read_chunk(path, 3, 5), bytes(range(3, 8)))
            self.assertEqual(read_chunk(path, 30, 8), bytes(range(30, 32)))
            self.assertEqual(read_chunk(path, 32, 8), b"")
