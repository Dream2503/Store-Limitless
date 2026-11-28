"""Shared helpers for the StoreLimitless FTP filesystem and download adapter."""

from __future__ import annotations

from contextlib import aclosing, asynccontextmanager
from tempfile import mkdtemp
from collections.abc import Coroutine
from datetime import datetime, timezone
from pathlib import Path
from typing import TYPE_CHECKING, TypeVar, cast

from backend.ftp.bridge import wait_on_loop
from core.stream import Stream

from backend.database.models import Directory, File
from backend.database.models.file import SYSTEM_CLIPBOARD_FILE_NAME
from core.config import TRANSFER_PATH
from core.transfer import file_upload
from core.utils.upload_manager import enqueue_ingestion_upload, ingestion_upload_slot, cancel_ingestion_upload

if TYPE_CHECKING:
    from backend.ftp.filesystem.download import FTPDownloadFile
    from backend.ftp.filesystem.filesystem import StoreLimitlessFS

T = TypeVar("T")


async def request_async(self: FTPDownloadFile, start: int, end: int) -> bytes:
    """Read the authenticated file directly through the common storage engine."""
    await self.file.ensure_links()
    stream = await Stream.prepare(self.file, f"bytes={start}-{end}", progressive=True)
    expected = end - start + 1
    data = bytearray()
    async with aclosing(stream.stream()) as chunks:
        async for chunk in chunks:
            if len(data) + len(chunk) > expected:
                raise OSError("Storage returned excess range data")
            data.extend(chunk)
    if len(data) != expected:
        raise OSError("Storage returned incomplete range data")
    return bytes(data)


def request(self: FTPDownloadFile, start: int, end: int) -> bytes:
    if self.closed:
        raise ValueError("I/O operation on closed file")
    try:
        return wait_on_loop(request_async(self, start, end), self.event_loop,
                            stop_event=self.stop_event, timeout=300)
    except OSError:
        raise
    except Exception as error:
        raise OSError("FTP storage read failed") from error


def fill_buffer(self: FTPDownloadFile, start: int) -> None:
    """Fetch a bounded byte range starting at the current file position."""

    end: int = min(start + self.RANGE_CHUNK_SIZE, self.file.size) - 1

    if end < start:
        self._buffer_start = start
        self._buffer = b""
        return

    data = request(self, start, end)
    self._buffer_start = start
    self._buffer = data


class FilesystemUtils:
    """Provide shared database, transfer, and path operations for the FTP filesystem."""

    def run(self: StoreLimitlessFS, coro: Coroutine[object, object, T]) -> T:
        """Run an asynchronous database operation and wait for its result."""

        try:
            return wait_on_loop(coro, self.event_loop, stop_event=self.stop_event)
        except OSError:
            raise
        except Exception as error:
            raise OSError("FTP metadata operation failed") from error

    @staticmethod
    def validate_name(name: str) -> None:
        if not name or name in {".", "..", SYSTEM_CLIPBOARD_FILE_NAME} or any(
            ord(char) < 32 or char in "/\\\x7f" for char in name
        ):
            raise OSError("Invalid or reserved file name")

    def get_directory(self: StoreLimitlessFS, path: str) -> Directory | None:
        """Resolve a normalized virtual path to a directory owned by the authenticated user."""

        path: str = self.ftpnorm(path)

        if path == "/":
            return self.run(self.user.home)

        directories = self.run(Directory.get_all(self.user.username))
        by_path = {directory.path: directory for directory in directories}
        candidate = Path("/home")
        if candidate not in by_path:
            return None
        for name in path.strip("/").split("/"):
            candidate /= name
            if candidate not in by_path:
                return None
        return by_path.get(candidate)

    def get_file(self: StoreLimitlessFS, path: str) -> File | None:
        """Resolve a normalized virtual path to a file owned by the authenticated user."""

        path: str = self.ftpnorm(path)

        if path == "/":
            return None

        parent: str
        name: str
        parent, _, name = path.rpartition("/")
        parent = parent or "/"
        directory: Directory | None = self.get_directory(parent)

        if directory is None:
            return None

        if name == SYSTEM_CLIPBOARD_FILE_NAME:
            return None
        return self.run(File.get(self.user.username, did=directory.id, name=name, load_links=False))

    def get_transfer_path(self: StoreLimitlessFS, file: File) -> Path:
        """Build the temporary local path used while receiving an uploaded file."""

        directory = TRANSFER_PATH / "ftp"
        directory.mkdir(parents=True, exist_ok=True)
        # An isolated random directory per transfer; never interpolate user
        # names or remote file names into a physical filesystem path.
        return Path(mkdtemp(prefix="receive-", dir=directory)) / "payload"

    def finish_upload(self: StoreLimitlessFS, file: File, path: Path, *, replacement: File | None = None) -> None:
        file.size = path.stat().st_size
        file.modified_at = datetime.now(timezone.utc)
        # Unlike a metadata lookup, a whole-file upload can legitimately
        # wait in the shared FIFO for minutes. Shutdown still cancels it.
        wait_on_loop(self.upload_file(file, path, replacement=replacement), self.event_loop,
                     stop_event=self.stop_event, timeout=None)

    @staticmethod
    async def upload_file(file: File, path: Path, *, replacement: File | None = None) -> None:
        # Match web text edits: small replacements should not sit behind a
        # multi-gigabyte torrent in the ingestion FIFO. Large edits use the queue.
        interactive = replacement is not None and file.size <= 5 * 1024 * 1024
        ticket = None if interactive else await enqueue_ingestion_upload(file.name, file.username)

        @asynccontextmanager
        async def admission():
            if ticket is None:
                yield
            else:
                async with ingestion_upload_slot(ticket):
                    yield

        try:
            async with admission():
                # Recheck after admission: a different upload might have
                # created this filename while the FTP client was receiving.
                directory = await Directory.get(file.username, did=file.directory_id)
                existing = await File.get(file.username, did=file.directory_id, name=file.name, load_links=False)
                if directory is None:
                    raise OSError("FTP upload destination changed")
                if replacement is None:
                    if existing is not None:
                        raise OSError("FTP upload destination already exists")
                elif (existing is None or existing.id != replacement.id
                      or existing.modified_at != replacement.modified_at):
                    raise OSError("FTP file changed while it was being edited; reopen and retry")
                folders = await Directory.get_all(file.username)
                active_paths = {item.path for item in folders}
                if directory.path not in active_paths or any(
                    parent not in active_paths for parent in directory.path.parents
                    if parent == Path("/home") or Path("/home") in parent.parents
                ):
                    raise OSError("FTP destination is no longer active")
                if directory.path / file.name in active_paths:
                    raise OSError("A directory already uses this filename")
                original_name = file.name
                # Keep existing content intact while uploading fresh chunks.
                async with aclosing(file_upload(
                    file, path, total_size=file.size,
                    intermediate=replacement is not None,
                    queue_slot_held=ticket is not None, bypass_queue=interactive,
                )) as stream:
                    async for _ in stream:
                        pass
                if replacement is not None:
                    await replacement.replace_uploaded_content(file)
                    return
                if file.id is None:
                    raise OSError("FTP file metadata was not saved")
                if file.name != original_name:
                    raise OSError("Concurrent filename conflict; upload saved with a unique suffix")
        finally:
            if ticket is not None and not ticket.claimed:
                await cancel_ingestion_upload(ticket)

    def get_descendant_directories(self: StoreLimitlessFS, path: Path) -> list[Directory]:
        """Collect descendants before a directory path is changed."""

        directories = self.run(Directory.get_all(self.user.username))
        # Use one cache read instead of rescanning the whole account per child.
        return [directory for directory in directories if path in directory.path.parents]

    def rename_path(self: StoreLimitlessFS, src: str, dst: str) -> None:
        """Rename or move a file or directory while updating all affected directory paths."""

        src: str = self.ftpnorm(src)
        dst: str = self.ftpnorm(dst)

        if src == "/" or dst == "/":
            raise OSError(1, "Permission denied", src)

        if src == dst:
            if not self.lexists(src):
                raise OSError(2, "No such file or directory", src)
            return
        if self.lexists(dst):
            raise OSError(17, "File exists", dst)

        parent: str
        name: str
        parent, _, name = dst.rpartition("/")
        parent = parent or "/"
        self.validate_name(name)
        destination_directory: Directory | None = self.get_directory(parent)

        if destination_directory is None:
            raise OSError(2, "No such file or directory", parent)

        file: File | None = self.get_file(src)

        if file is not None:
            file.name = name
            file.directory_id = cast("int", destination_directory.id)
            file.modified_at = datetime.now(timezone.utc)
            self.run(file.update(include_links=False))
            return

        source_directory: Directory | None = self.get_directory(src)

        if source_directory is None:
            raise OSError(2, "No such file or directory", src)

        old_path: Path = source_directory.path
        new_path: Path = destination_directory.path / name
        if new_path == old_path or old_path in new_path.parents:
            raise OSError(22, "Cannot move a directory into itself", dst)
        descendants: list[Directory] = self.get_descendant_directories(old_path)
        source_directory.path = new_path
        source_directory.modified_at = datetime.now(timezone.utc)
        self.run(source_directory.update())

        for descendant in descendants:
            relative_path: Path = descendant.path.relative_to(old_path)
            descendant.path = new_path / relative_path
            descendant.modified_at = datetime.now(timezone.utc)
            self.run(descendant.update())
