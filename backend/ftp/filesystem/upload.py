"""File-object adapter that stages FTP uploads locally before handing them to StoreLimitless."""

from __future__ import annotations

from pathlib import Path
from shutil import rmtree
from threading import Lock
from types import TracebackType
from typing import TYPE_CHECKING, IO

from core.storage import Database
from core.utils import sanitize_sensitive_urls, write_log

if TYPE_CHECKING:
    from backend.database.models.file import File
    from backend.ftp.filesystem.filesystem import StoreLimitlessFS


class FTPUploadFile:
    """Wrap a local temporary file with the file methods expected by pyftpdlib."""

    def __init__(self, filesystem: StoreLimitlessFS, file: File, path: Path, mode: str, virtual_name: str | None = None, replacement: File | None = None) -> None:
        """Initialize upload state and open the temporary file in the requested mode."""

        self.filesystem: StoreLimitlessFS = filesystem
        self.file: File = file
        self.replacement = replacement
        self.path: Path = path
        self.mode: str = mode
        self.name: str = virtual_name or file.name
        self.closed: bool = False
        self._lock: Lock = Lock()
        try:
            self.file_object: IO = path.open(mode)
        except BaseException:
            rmtree(path.parent, ignore_errors=True)
            raise
        write_log(
            "INFO",
            Database,
            "FTP UPLOAD",
            file.username,
            f"Opened staging file name={file.name!r} path={path.name!r} mode={mode}",
        )

    def read(self, size: int = -1) -> bytes:
        """Read bytes from the staged file."""

        return self.file_object.read(size)

    def readinto(self, buffer: bytearray | memoryview) -> int:
        """Read bytes into a writable buffer."""

        return self.file_object.readinto(buffer)

    def write(self, data: bytes | bytearray | memoryview) -> int:
        """Write bytes to the staged file unless it has been closed."""

        if self.closed:
            raise ValueError("I/O operation on closed file")

        return self.file_object.write(data)

    def seek(self, offset: int, whence: int = 0) -> int:
        """Move the staged file's read/write position."""

        return self.file_object.seek(offset, whence)

    def tell(self) -> int:
        """Return the staged file's current position."""

        return self.file_object.tell()

    def flush(self) -> None:
        """Flush buffered data to the staged file."""

        return self.file_object.flush()

    def fileno(self) -> int:
        """Return the underlying file descriptor."""

        return self.file_object.fileno()

    def readable(self) -> bool:
        """Report whether the underlying file can be read."""

        return self.file_object.readable()

    def writable(self) -> bool:
        """Report whether the underlying file can be written."""

        return self.file_object.writable()

    def seekable(self) -> bool:
        """Report whether the underlying file supports seeking."""

        return self.file_object.seekable()

    def close(self) -> None:
        """Discard an unconfirmed receive, including ABOR and disconnect paths."""
        with self._lock:
            if self.closed:
                return
            self.closed = True
            try:
                self.file_object.close()
            finally:
                rmtree(self.path.parent, ignore_errors=True)

    def finish(self) -> None:
        """Called only by the data handler after a successful receive."""
        with self._lock:
            if self.closed:
                raise OSError("FTP receive already closed")
            self.closed = True
            try:
                self.file_object.close()
                if self.replacement is None:
                    self.filesystem.finish_upload(self.file, self.path)
                else:
                    self.filesystem.finish_upload(self.file, self.path, replacement=self.replacement)
            except Exception as error:
                write_log("ERROR", Database, "FTP UPLOAD", self.file.username,
                          f"FTP upload not confirmed: {type(error).__name__}: {sanitize_sensitive_urls(str(error))[:200]}")
                raise
            finally:
                rmtree(self.path.parent, ignore_errors=True)

    def __enter__(self) -> FTPUploadFile:
        """Return this upload object for use in a context manager."""

        return self

    def __exit__(self, exc_type: type[BaseException] | None, exc_value: BaseException | None, traceback: TracebackType | None) -> None:
        """Discard unconfirmed staging when leaving a context manager."""

        self.close()
