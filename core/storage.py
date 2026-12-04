"""Discord storage interface and bounded on-disk cache for remote file chunks."""

from __future__ import annotations

import os
from asyncio import to_thread
from pathlib import Path
from typing import TYPE_CHECKING
from uuid import uuid4

from core.config import TRANSFER_PATH
from core.cache import CACHE_IO_LOCK, clear_cache_directory, part_path, restore_cache_index, update_cache_entry

if TYPE_CHECKING:
    from core.transfers.progress import Progress


class Storage:
    """Storage interface and owner of the shared chunk cache."""

    NAME: str
    TOKEN: str
    FILE_DUMP_IDS: tuple[int, ...]
    MAX_SIZE: int = 10 * 1024 * 1024
    MAX_PARALLEL_DOWNLOADS: int = 1
    MAX_PARALLEL_UPLOADS: int
    CACHE_DIR: Path = TRANSFER_PATH / "cached"
    # Keep up to 2 GiB of recently fetched Discord chunks on local SSD.
    CACHE_LIMIT: int = 2 * 1024 * 1024 * 1024

    @staticmethod
    async def cache_part(fid: str, part: int, data: bytes) -> Path | None:
        """Atomically write a downloaded part and account for it in the LRU cache."""

        path: Path = part_path(Storage.CACHE_DIR, fid, part)
        temp: Path = path.with_name(f"{path.name}.{uuid4().hex}.tmp")

        # Clearing reusable chunks must not remove the parent directory between
        # the temporary write and its final atomic replacement.
        from core.ingestion.queue import cache_disk_space, drain_task
        from core.cache import evict, lock
        from asyncio import create_task, shield, CancelledError
        async with CACHE_IO_LOCK:
            for attempt in range(2):
                async with cache_disk_space(len(data)) as allowed:
                    if allowed:
                        path.parent.mkdir(parents=True, exist_ok=True)
                        try:
                            worker = create_task(to_thread(temp.write_bytes, data))
                            try:
                                await shield(worker)
                            except CancelledError:
                                await drain_task(worker)
                                raise
                            os.replace(temp, path)
                        finally:
                            temp.unlink(missing_ok=True)
                        await update_cache_entry(str(path), len(data), Storage.CACHE_LIMIT)
                        return path
                if attempt == 0:
                    async with lock():
                        await evict(0)
            # Streaming callers already own the downloaded bytes; the cache is optional.
            return None

    @staticmethod
    async def get_cached_part(fid: str, part: int) -> bytes | None:
        """Read a cached part and refresh its recency in the LRU index."""

        path: Path = part_path(Storage.CACHE_DIR, fid, part)

        # Keep an in-progress cache read from racing an explicit cache clear.
        async with CACHE_IO_LOCK:
            try:
                stat_result = await to_thread(path.stat)

            except FileNotFoundError:
                await Storage.touch_cache(str(path))
                return None

            if stat_result.st_size <= 0:
                await Storage.touch_cache(str(path))
                return None

            try:
                data: bytes = await to_thread(path.read_bytes)

            except FileNotFoundError:
                await Storage.touch_cache(str(path))
                return None

            await update_cache_entry(str(path), len(data), Storage.CACHE_LIMIT)
            return data

    @staticmethod
    async def get_cached_part_range(
            fid: str,
            part: int,
            start: int,
            end: int,
            expected_size: int,
    ) -> bytes | None:
        """Read only an inclusive byte range from a cached part.

        PDF and media range requests are much smaller than a complete Discord
        storage part. Reading the whole cached part for every request wastes
        disk I/O and memory, especially on Android.
        """

        if expected_size <= 0 or start < 0 or end < start or end >= expected_size:
            raise ValueError("Invalid cached-part byte range")

        path: Path = part_path(Storage.CACHE_DIR, fid, part)
        requested_size = end - start + 1

        # Serialize with cache writes/eviction so a range is never read from a
        # file while it is being atomically replaced or removed.
        async with CACHE_IO_LOCK:
            try:
                stat_result = await to_thread(path.stat)
            except FileNotFoundError:
                await Storage.touch_cache(str(path))
                return None

            if stat_result.st_size != expected_size:
                await to_thread(path.unlink, missing_ok=True)
                await Storage.touch_cache(str(path))
                return None

            def read_range() -> bytes:
                with path.open("rb") as source:
                    source.seek(start)
                    return source.read(requested_size)

            try:
                data = await to_thread(read_range)
            except FileNotFoundError:
                await Storage.touch_cache(str(path))
                return None

            if len(data) != requested_size:
                await to_thread(path.unlink, missing_ok=True)
                await Storage.touch_cache(str(path))
                return None

            await update_cache_entry(str(path), stat_result.st_size, Storage.CACHE_LIMIT)
            return data

    @staticmethod
    async def has_cached_part(fid: str, part: int) -> bool:
        """Return whether a non-empty cached part exists and refresh its recency."""

        path: Path = part_path(Storage.CACHE_DIR, fid, part)

        async with CACHE_IO_LOCK:
            if not path.is_file() or path.stat().st_size <= 0:
                await Storage.touch_cache(str(path))
                return False

            return await Storage.touch_cache(str(path))

    @staticmethod
    async def touch_cache(path: str) -> bool:
        """Refresh or remove one cache-index entry and enforce the configured size limit."""

        cache_path: Path = Path(path)

        if not cache_path.is_file():
            await update_cache_entry(path, None, Storage.CACHE_LIMIT)
            return False

        await update_cache_entry(path, cache_path.stat().st_size, Storage.CACHE_LIMIT)
        return cache_path.is_file()

    @staticmethod
    async def initialize_cache() -> None:
        """Restore chunk-cache bookkeeping while preserving reusable cached parts."""

        await restore_cache_index(Storage.CACHE_DIR, Storage.CACHE_LIMIT)

    @staticmethod
    async def clear_cache() -> tuple[int, int]:
        """Clear only reusable downloaded Discord chunks under TRANSFER_PATH/cached."""

        return await clear_cache_directory(Storage.CACHE_DIR)

    @staticmethod
    async def upload(
            chunk: bytes,
            filename: str,
            progress: Progress,
    ) -> tuple[str, str]:
        """Upload a chunk and return its Discord message reference and CDN URL."""

        raise NotImplementedError("Storage implementations must implement upload().")

    @staticmethod
    async def download(flink: str) -> bytes:
        """Download one chunk by its Discord message reference."""

        raise NotImplementedError("Storage implementations must implement download().")

    @classmethod
    async def download_with_cdn(
            cls,
            message_reference: str,
            cdn_url: str | None,
            expected_size: int | None = None,
    ) -> tuple[bytes, str | None]:
        """Download from the Discord message and refresh its CDN URL when necessary.

        The Discord client overrides this method to use the CDN first and refresh stale links from the source message.
        """

        data = await cls.download(message_reference)
        if expected_size is not None and len(data) != expected_size:
            raise OSError(
                f"{cls.NAME} returned {len(data)} bytes; expected {expected_size}"
            )
        return data, None


class ConfigMeta(type):
    """Display storage and service marker classes by their configured names in logs and diagnostics."""

    def __str__(cls) -> str:
        """Return the class name as its display value."""

        return cls.__name__

    def __repr__(cls) -> str:
        """Return the class name as its representation."""

        return cls.__name__


class Database(Storage, metaclass=ConfigMeta):
    """Marker class representing database-backed operations."""

    NAME: str = "Database"


class BackEnd(Database, metaclass=ConfigMeta):
    """Marker class used for backend-owned files and operations."""

    NAME: str = "BackEnd"


class Binaries(Database, metaclass=ConfigMeta):
    """Log source for dependency installers and system binary management."""

    NAME: str = "Binaries"
