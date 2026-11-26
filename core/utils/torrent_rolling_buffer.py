"""Rolling payload-file primitive, NOT a libtorrent storage backend.

Only a verified piece adapter may write to it. Libtorrent's own filesystem writes
must be independently prevented or counted before integrating this into a torrent.
"""
from __future__ import annotations

import os
import tempfile
from pathlib import Path
from threading import Lock
from collections.abc import Callable


class TorrentDiskBudget:
    def __init__(self, capacity: int):
        if capacity <= 0:
            raise ValueError("Disk budget must be positive")
        self.capacity = capacity
        self.reserved = 0
        self.peak = 0
        self._lock = Lock()

    def reserve(self, size: int) -> None:
        if size <= 0:
            raise ValueError("Invalid reservation")
        with self._lock:
            if self.reserved + size > self.capacity:
                raise BufferError("Torrent disk budget exhausted; wait for a free slot")
            self.reserved += size
            self.peak = max(self.peak, self.reserved)

    def release(self, size: int) -> None:
        with self._lock:
            if not 0 < size <= self.reserved:
                raise RuntimeError("Invalid budget release")
            self.reserved -= size


class RollingTorrentBuffer:
    """One bounded rolling file. All bytes must already be piece-verified.

    Call persist_and_release only with an acknowledged remote part; the supplied
    durable persistence operation must succeed before the buffer can be reused.
    The caller owns piece mapping, re-requests and libtorrent integration.
    """
    def __init__(self, directory: Path, limit: int, budget: TorrentDiskBudget):
        self.limit = limit
        self.budget = budget
        self.size = 0
        self.closed = False
        budget.reserve(limit)
        fd = None
        path = None
        try:
            fd, path = tempfile.mkstemp(prefix="torrent-part-", dir=directory)
            self.path = Path(path)
            self._file = os.fdopen(fd, "r+b", buffering=0)
        except BaseException:
            if fd is not None:
                os.close(fd)
            if path is not None:
                os.unlink(path)
            budget.release(limit)
            raise

    def append_verified(self, data: bytes) -> None:
        if self.closed:
            raise ValueError("Buffer is closed")
        if len(data) > self.limit - self.size:
            raise BufferError("Rolling file capacity exhausted")
        self._file.seek(self.size)
        view = memoryview(data)
        while view:
            written = self._file.write(view)
            if not written:
                raise OSError("Short rolling-buffer write")
            self.size += written
            view = view[written:]

    def read(self) -> bytes:
        self._file.seek(0)
        data = self._file.read(self.size)
        if len(data) != self.size:
            raise OSError("Incomplete rolling payload")
        return data

    def persist_and_release(self, reference: str, persist: Callable[[str, int], None]) -> None:
        if not reference or self.size == 0:
            raise ValueError("Missing acknowledgement or payload")
        persist(reference, self.size)
        self._file.truncate(0)
        self._file.seek(0)
        self.size = 0

    def close(self) -> None:
        if self.closed:
            return
        self._file.close()
        self.path.unlink(missing_ok=True)
        self.budget.release(self.limit)
        self.closed = True

    def __enter__(self):
        return self

    def __exit__(self, *exc):
        self.close()
