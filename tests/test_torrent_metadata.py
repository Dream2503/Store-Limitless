import asyncio
import tempfile
import unittest
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import patch

from core.utils.torrent_metadata import MetadataDiscovery, CACHE_ENTRIES


class Handle:
    def __init__(self, info):
        self.info = info
    def status(self):
        return SimpleNamespace(has_metadata=True)
    def torrent_file(self):
        return self.info
    def get_peer_info(self):
        return [SimpleNamespace(ip=("127.0.0.1", 1234))]
    def pause(self):
        pass


class Session:
    def __init__(self):
        self.added = 0
        self.removed = 0
    def pop_alerts(self):
        return []
    def add_torrent(self, params):
        self.added += 1
        return Handle(object())
    def remove_torrent(self, handle):
        self.removed += 1


class MetadataTests(unittest.IsolatedAsyncioTestCase):
    async def test_warm_session_and_duplicate_cache(self):
        with tempfile.TemporaryDirectory() as root:
            session = Session()
            service = MetadataDiscovery(None, root, lambda status: None)
            with patch("core.utils.torrent_metadata.create_torrent_session", return_value=session) as create, patch("core.utils.torrent_metadata.metadata_parameters"):
                self.assertIs(service.warm(), session)
                self.assertEqual(session.added, 0)
                one, two = await asyncio.gather(service.resolve("magnet:a"), service.resolve("magnet:a"))
                self.assertIs(one[0], two[0])
                self.assertEqual(session.added, 1)
                self.assertEqual(service.cached("magnet:a"), one)
                await service.resolve("magnet:b")
                self.assertEqual(session.added, 2)
                self.assertEqual(session.removed, 2)
                self.assertEqual(create.call_count, 1)
                self.assertEqual(list(Path(root).iterdir()), [])

    async def test_cache_expiry_and_bound(self):
        now = [0]
        service = MetadataDiscovery(None, ".", lambda status: None, clock=lambda: now[0])
        for n in range(CACHE_ENTRIES + 1):
            service.remember(str(n), n, [])
        self.assertIsNone(service.cached("0"))
        self.assertEqual(service.cached(str(CACHE_ENTRIES)), (CACHE_ENTRIES, ()))
        now[0] = 901
        self.assertIsNone(service.cached(str(CACHE_ENTRIES)))

    async def test_timeout_removes_handle(self):
        with tempfile.TemporaryDirectory() as root:
            session = Session()
            handle = Handle(None)
            handle.status = lambda: SimpleNamespace(has_metadata=False)
            session.add_torrent = lambda params: handle
            service = MetadataDiscovery(None, root, lambda status: None)
            with patch("core.utils.torrent_metadata.create_torrent_session", return_value=session), patch("core.utils.torrent_metadata.metadata_parameters"):
                with self.assertRaises(TimeoutError):
                    await service.resolve("magnet:slow", .02)
            self.assertEqual(session.removed, 1)
            self.assertEqual(service.pending, 0)
            self.assertEqual(list(Path(root).iterdir()), [])
