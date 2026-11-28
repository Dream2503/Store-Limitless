"""WebDAV path, range, authentication and HTTP contract tests with mocked storage."""
from unittest import IsolatedAsyncioTestCase, TestCase
from unittest.mock import AsyncMock, patch
from os import environ
from types import SimpleNamespace
from tempfile import TemporaryDirectory
from datetime import datetime, timezone
from pathlib import Path

from fastapi import FastAPI, HTTPException
from httpx import ASGITransport, AsyncClient
from backend.database.models import File, Directory
from backend.server.routers import webdav as dav


class WebDAVHelpers(TestCase):
    def test_path_is_scoped(self):
        self.assertEqual(dav.normalize("Movies/A & B.mkv"), Path("/home/Movies/A & B.mkv"))
        self.assertEqual(dav.href(Path("/home/Movies/A & B.mkv")), "/webdav/Movies/A%20%26%20B.mkv")
        self.assertEqual(dav.href(Path("/home/Movies/A & B.mkv"), prefix="/"), "/Movies/A%20%26%20B.mkv")
        for value in ("../other", "a/../b", "a\\b", ".clipboard.json"):
            with self.assertRaises(HTTPException):
                dav.normalize(value)

    def test_ranges(self):
        self.assertEqual(dav.byte_range("bytes=50-99", 100), (50, 99))
        self.assertEqual(dav.byte_range("bytes=-10", 100), (90, 99))
        self.assertEqual(dav.byte_range("bytes=2-", 100), (2, 99))
        self.assertEqual(dav.byte_range(None, 0), (0, -1))
        for value in ("bytes=100-", "bytes=8-1", "bytes=0-2,4-5", "bytes=-0"):
            with self.assertRaises(ValueError):
                dav.byte_range(value, 100)

    def test_xml_rejects_entities(self):
        with self.assertRaises(HTTPException):
            dav.requested_properties(b'<!DOCTYPE x [<!ENTITY a "bad">]><x>&a;</x>')


class WebDAVHTTPTests(IsolatedAsyncioTestCase):
    async def asyncSetUp(self):
        self.app = FastAPI()
        self.app.include_router(dav.router)
        self.client = AsyncClient(transport=ASGITransport(app=self.app), base_url="http://test")
        self.file = File(id=12, directory_id=1, username="alice", name="movie.mkv",
                         type="video/x-matroska", size=100, links=[],
                         modified_at=datetime.now(timezone.utc))

    async def asyncTearDown(self):
        await self.client.aclose()

    async def test_auth_required(self):
        with patch.object(dav, "cloud_mode", return_value=False):
            result = await self.client.request("PROPFIND", "/webdav/", headers={"Depth": "0"})
        self.assertEqual(result.status_code, 401)
        self.assertIn("Basic", result.headers["www-authenticate"])

    async def test_head_and_range(self):
        with patch.object(dav, "cloud_mode", return_value=False), \
             patch.object(dav, "authenticate", new=AsyncMock(return_value=object())), \
             patch.object(dav, "lookup", new=AsyncMock(return_value=self.file)):
            result = await self.client.head("/webdav/movie.mkv", headers={"Range": "bytes=50-"})
            self.assertEqual(result.status_code, 206)
            self.assertEqual(result.headers["content-range"], "bytes 50-99/100")
            self.assertEqual(result.headers["content-length"], "50")
            result = await self.client.get("/webdav/movie.mkv", headers={"Range": "bytes=101-"})
            self.assertEqual(result.status_code, 416)

    async def test_directory_propfind(self):
        directory = Directory(id=1, path=Path("/home"), username="alice")
        with patch.object(dav, "cloud_mode", return_value=False), \
             patch.object(dav, "authenticate", new=AsyncMock(return_value=object())), \
             patch.object(dav, "lookup", new=AsyncMock(return_value=directory)):
            result = await self.client.request("PROPFIND", "/webdav/", headers={"Depth": "0"})
            self.assertEqual(result.status_code, 207)
            self.assertIn("/webdav/", result.text)
            self.assertIn("collection", result.text)

    async def test_cloud_rejects_plain_http(self):
        with patch.object(dav, "cloud_mode", return_value=True):
            result = await self.client.request("PROPFIND", "/webdav/", headers={"Depth": "0"})
        self.assertEqual(result.status_code, 403)

    async def test_progressive_range_body(self):
        async def chunks():
            yield b"abcd"
            yield b"ef"
        source = SimpleNamespace(stream=chunks)
        with patch.object(dav, "cloud_mode", return_value=False), \
             patch.object(dav, "authenticate", new=AsyncMock(return_value=object())), \
             patch.object(dav, "lookup", new=AsyncMock(return_value=self.file)), \
             patch.object(File, "ensure_links", new=AsyncMock()), \
             patch.object(dav.Stream, "prepare", new=AsyncMock(return_value=source)) as prepare:
            result = await self.client.get("/webdav/movie.mkv", headers={"Range": "bytes=10-15"})
        self.assertEqual(result.status_code, 206)
        self.assertEqual(result.content, b"abcdef")
        prepare.assert_awaited_once_with(self.file, "bytes=10-15", progressive=True)

    async def test_put_replacement_and_failed_save(self):
        directory = Directory(id=1, path=Path("/home"), username="alice")
        user = SimpleNamespace(username="alice")
        async def resolve(_user, path):
            return directory if path == Path("/home") else self.file
        async def publish(staged, payload, *, replacement):
            self.assertEqual(payload.read_bytes(), b"new text")
            self.assertEqual(staged.size, 8)
            self.assertIs(replacement, self.file)
        with TemporaryDirectory() as folder, \
             patch.object(dav, "TRANSFER_PATH", Path(folder)), \
             patch.object(dav, "cloud_mode", return_value=False), \
             patch.object(dav, "authenticate", new=AsyncMock(return_value=user)), \
             patch.object(dav, "lookup", side_effect=resolve), \
             patch.object(dav.FilesystemUtils, "upload_file", side_effect=publish) as upload:
            result = await self.client.put("/webdav/movie.mkv", content=b"new text")
            self.assertEqual(result.status_code, 204)
            upload.assert_awaited_once()
            self.assertEqual(list((Path(folder) / "webdav").iterdir()), [])
            upload.side_effect = OSError("mock storage error")
            result = await self.client.put("/webdav/movie.mkv", content=b"new text")
            self.assertEqual(result.status_code, 502)
            self.assertEqual(list((Path(folder) / "webdav").iterdir()), [])

    async def test_stable_cdn_options_and_destination(self):
        stable = "https://webdav.storelimitless.workers.dev"
        tunnel = "https://current-example.trycloudflare.com"
        async with AsyncClient(transport=ASGITransport(app=self.app), base_url=tunnel) as client:
            with patch.dict(environ, {"STORELIMITLESS_API_URL": tunnel}):
                options = await client.options("/webdav/")
                self.assertEqual(options.status_code, 200)
                self.assertEqual(options.headers["dav"], "1")
                self.assertIn("PROPFIND", options.headers["allow"])
                self.assertEqual(options.headers["cdn-cache-control"], "no-store")
                request = SimpleNamespace(headers={"destination": stable + "/webdav/My%20Movie.mkv"})
                self.assertEqual(dav.destination(request), Path("/home/My Movie.mkv"))
                request.headers["destination"] = tunnel + "/webdav/movie.mkv"
                self.assertEqual(dav.destination(request), Path("/home/movie.mkv"))
                for invalid in ("https://other.example/webdav/movie.mkv",
                                "http://webdav.storelimitless.workers.dev/webdav/movie.mkv",
                                stable + "/auth/movie.mkv"):
                    request.headers["destination"] = invalid
                    with self.assertRaises(HTTPException):
                        dav.destination(request)

    async def test_stable_origin_writes_allowed_but_other_origins_rejected(self):
        stable = "https://webdav.storelimitless.workers.dev"
        tunnel = "https://current-example.trycloudflare.com"
        async with AsyncClient(transport=ASGITransport(app=self.app), base_url=tunnel) as client:
            with patch.dict(environ, {"STORELIMITLESS_API_URL": tunnel}), \
                 patch.object(dav, "authenticate", new=AsyncMock(return_value=object())), \
                 patch.object(dav, "lookup", new=AsyncMock(return_value=self.file)), \
                 patch.object(dav, "put", new=AsyncMock(return_value=dav.response(204))) as put:
                result = await client.put("/webdav/movie.mkv", headers={"Origin": stable}, content=b"ok")
                self.assertEqual(result.status_code, 204)
                result = await client.put("/webdav/movie.mkv", headers={"Origin": "https://other.example"}, content=b"no")
                self.assertEqual(result.status_code, 403)
                put.assert_awaited_once()
