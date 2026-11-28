"""Nonblocking, bounded range producer for FTP binary downloads."""

from __future__ import annotations

from asyncio import run_coroutine_threadsafe, wait_for
from concurrent.futures import Future

from backend.ftp.filesystem.download import FTPDownloadFile
from backend.ftp.filesystem.utils import request_async


class FTPRangeProducer:
    """One independent, cancellable storage range at a time per RETR."""

    FIRST_RANGE_SIZE = 256 * 1024
    RANGE_SIZE = 4 * 1024 * 1024
    RANGE_TIMEOUT = 120

    def __init__(self, file: FTPDownloadFile) -> None:
        self.file = file
        self._future: Future[bytes] | None = None
        self._expected = 0
        self._first = True

    async def _fetch(self, start: int, end: int) -> bytes:
        # A timed-out or cancelled request must never be mistaken for EOF.
        return await wait_for(request_async(self.file, start, end), self.RANGE_TIMEOUT)

    def prepare(self) -> bool:
        """Start a range if necessary; return True only for ready data or EOF."""
        if self.file.closed or (self.file.stop_event is not None and self.file.stop_event.is_set()):
            raise OSError("FTP download cancelled")
        if self._future is not None:
            return self._future.done()
        start = self.file.tell()
        if start >= self.file.file.size:
            return True
        loop = self.file.event_loop
        if not loop.is_running():
            raise OSError("FTP storage loop is unavailable")
        size = self.FIRST_RANGE_SIZE if self._first else self.RANGE_SIZE
        end = min(start + size, self.file.file.size) - 1
        self._expected = end - start + 1
        coro = self._fetch(start, end)
        try:
            self._future = run_coroutine_threadsafe(coro, loop)
        except RuntimeError as error:
            coro.close()
            raise OSError("FTP storage loop is unavailable") from error
        return self._future.done()

    def more(self) -> bytes:
        """Return validated bytes without ever blocking the FTP I/O thread."""
        if self._future is None:
            if self.file.tell() >= self.file.file.size:
                return b""
            raise OSError("FTP storage read was not scheduled")
        if not self._future.done():
            raise OSError("FTP storage read is not ready")
        future, self._future = self._future, None
        try:
            data = future.result()
        except Exception as error:
            raise OSError("FTP storage range failed") from error
        if len(data) != self._expected:
            raise OSError("FTP storage returned an invalid range length")
        self.file.seek(len(data), 1)
        self._first = False
        return data

    def cancel(self) -> None:
        if self._future is not None:
            self._future.cancel()
            self._future = None
