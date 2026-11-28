"""Bounded warm magnet metadata discovery; no payload requests or disk cache."""
from __future__ import annotations

import asyncio
from collections import OrderedDict
from hashlib import sha256
from pathlib import Path
from shutil import rmtree
from time import monotonic
from uuid import uuid4

from core.utils.torrent_performance import create_torrent_session
from core.utils.torrent_window import metadata_parameters

CACHE_TTL = 900
CACHE_ENTRIES = 8
MAX_PENDING = 4
POLL_INTERVAL = .15


class MetadataDiscovery:
    def __init__(self, engine, root, check_error, clock=monotonic):
        self.engine = engine
        self.root = Path(root)
        self.check_error = check_error
        self.clock = clock
        self.session = None
        self.lock = asyncio.Lock()
        self.pending = 0
        self.cache = OrderedDict()

    def warm(self):
        if self.session is None:
            self.session = create_torrent_session(self.engine, metadata_only=True)
        return self.session

    def _key(self, link):
        # Include the complete magnet, including tracker options. Never log or
        # cache raw magnet strings, which can include private tracker tokens.
        return sha256(link.encode("utf-8")).digest()

    def cached(self, link):
        key = self._key(link)
        entry = self.cache.get(key)
        if entry is None:
            return None
        expires, info, peers = entry
        if expires <= self.clock():
            self.cache.pop(key, None)
            return None
        self.cache.move_to_end(key)
        return info, peers

    def remember(self, link, info, peers):
        self.cache[self._key(link)] = (self.clock() + CACHE_TTL, info, tuple(peers)[:128])
        self.cache.move_to_end(self._key(link))
        while len(self.cache) > CACHE_ENTRIES:
            self.cache.popitem(last=False)

    async def resolve(self, link, timeout=120):
        cached = self.cached(link)
        if cached is not None:
            return cached
        if self.pending >= MAX_PENDING:
            raise RuntimeError("Torrent metadata discovery is busy; retry shortly")
        self.pending += 1
        try:
            return await asyncio.wait_for(self._resolve(link), timeout)
        except asyncio.TimeoutError as error:
            raise TimeoutError("Timed out while retrieving torrent metadata; no usable metadata received from peers") from error
        finally:
            self.pending -= 1

    async def _resolve(self, link):
        # A single warm discovery session is deliberately serialized: adding
        # different magnet variants for the same hash concurrently can return
        # the same native handle, so one request could remove another's torrent.
        async with self.lock:
            cached = self.cached(link)
            if cached is not None:
                return cached
            session = self.warm()
            stage = self.root / uuid4().hex
            stage.mkdir(parents=True, exist_ok=False)
            handle = None
            try:
                session.pop_alerts()
                handle = session.add_torrent(metadata_parameters(self.engine, link, stage))
                while True:
                    status = handle.status()
                    self.check_error(status)
                    if bool(getattr(status, "has_metadata", False)):
                        info = handle.torrent_file()
                        if info is None:
                            await asyncio.sleep(POLL_INTERVAL)
                            continue
                        # The engine verifies the info hash before exposing
                        # metadata. Keep the metadata and a bounded peer hint list.
                        try:
                            peers = [peer.ip for peer in handle.get_peer_info()][:128]
                        except (AttributeError, RuntimeError, TypeError):
                            peers = []
                        self.remember(link, info, peers)
                        return info, tuple(peers)
                    # Keep the native alert queue bounded on long searches.
                    session.pop_alerts()
                    await asyncio.sleep(POLL_INTERVAL)
            finally:
                if handle is not None:
                    try:
                        handle.pause()
                        session.remove_torrent(handle)
                    except Exception:
                        # Never reuse a session containing an uncertain handle.
                        self.session = None
                rmtree(stage, ignore_errors=True)
