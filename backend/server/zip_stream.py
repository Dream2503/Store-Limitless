"""ZIP64 archive layout and range-addressable streaming helpers.

The archive is a virtual byte sequence. Local headers, data descriptors, the
central directory, and end records are generated in memory; file data is read
from its original storage provider only for the requested byte ranges.
"""

from __future__ import annotations

import struct
import zlib
from collections.abc import AsyncIterable, AsyncIterator, Callable, Sequence
from dataclasses import dataclass
from typing import Awaitable


@dataclass(frozen=True, slots=True)
class ZipStreamEntry:
    """One file or directory in a ZIP archive.

    source is used for a normal forward-only full download. range_source is a
    reusable inclusive byte-range reader for virtual/range downloads.
    """

    name: str
    source: AsyncIterable[bytes] | None
    size: int = 0
    range_source: Callable[[int, int], AsyncIterable[bytes]] | None = None


@dataclass(frozen=True, slots=True)
class _VirtualEntry:
    """Precomputed offsets and local ZIP header for one virtual archive entry."""

    entry: ZipStreamEntry
    name_bytes: bytes
    local_offset: int
    local_header: bytes
    data_offset: int
    descriptor_offset: int
    central_offset: int


def _dos_date_time() -> tuple[int, int]:
    # ZIP DOS timestamps start at 1980. Use a stable legal timestamp.
    return 0, 0x21


def _normalize_entry_name(value: str) -> str:
    """Normalize a relative ZIP path while rejecting traversal and absolute paths."""

    raw = str(value or "download").replace("\\", "/")
    is_directory = raw.endswith("/")
    if raw.startswith("/") or (len(raw) >= 3 and raw[0].isalpha() and raw[1:3] == ":/"):
        raise ValueError("ZIP entry paths must be relative")

    raw_parts: list[str] = []
    for part in raw.split("/"):
        component = part.strip()
        if component in {"", "."}:
            continue
        if component == "..":
            raise ValueError("ZIP entry path contains an unsafe component")
        raw_parts.append(component)

    if not raw_parts:
        raise ValueError("ZIP entry path cannot be empty")

    safe_parts = [
        "".join("_" if ord(character) < 32 or ord(character) == 127 else character for character in part) or "download"
        for part in raw_parts
    ]
    normalized = "/".join(safe_parts)
    return normalized + "/" if is_directory else normalized


def _entry_name(name: str) -> bytes:
    """Return a safe relative archive path encoded as UTF-8."""

    encoded = _normalize_entry_name(name).encode("utf-8")
    if len(encoded) > 65535:
        raise ValueError("ZIP entry filename is too long")
    return encoded


def _resolved_names(entries: Sequence[ZipStreamEntry]) -> list[bytes]:
    """Resolve duplicate relative paths once for both layout and ZIP output."""

    resolved: list[bytes] = []
    used_names: set[str] = set()

    for entry in entries:
        normalized = _normalize_entry_name(entry.name)
        is_directory = normalized.endswith("/")
        path_without_suffix = normalized[:-1] if is_directory else normalized
        parent, separator, basename = path_without_suffix.rpartition("/")
        raw_basename = basename or "download"
        candidate_basename = raw_basename
        duplicate_index = 1

        def build_name(value: str) -> str:
            prefix = f"{parent}/" if separator else ""
            suffix = "/" if is_directory else ""
            return f"{prefix}{value}{suffix}"

        name = build_name(candidate_basename)
        while name.casefold() in used_names:
            if "." in raw_basename and not raw_basename.startswith(".") and not is_directory:
                stem, extension = raw_basename.rsplit(".", 1)
                candidate_basename = f"{stem} ({duplicate_index}).{extension}"
            else:
                candidate_basename = f"{raw_basename} ({duplicate_index})"
            name = build_name(candidate_basename)
            duplicate_index += 1

        used_names.add(name.casefold())
        resolved.append(_entry_name(name))

    return resolved


def _local_header(name_bytes: bytes) -> bytes:
    """Build a ZIP64 local header with a trailing data descriptor."""

    mod_time, mod_date = _dos_date_time()
    flags = 0x0808  # UTF-8 filename and data descriptor follows the file data.
    method = 0  # STORE: the archive body is the original stored file bytes.
    local_extra = struct.pack("<HHQQ", 0x0001, 16, 0, 0)
    return struct.pack(
        "<IHHHHHIIIHH",
        0x04034B50, 45, flags, method, mod_time, mod_date,
        0, 0xFFFFFFFF, 0xFFFFFFFF, len(name_bytes), len(local_extra),
    ) + name_bytes + local_extra


def _data_descriptor(crc32: int, size: int) -> bytes:
    """Build the ZIP64 data descriptor for one entry."""

    return struct.pack("<IIQQ", 0x08074B50, crc32 & 0xFFFFFFFF, size, size)


def _central_record(name_bytes: bytes, crc32: int, size: int, local_offset: int) -> bytes:
    """Build one ZIP64 central-directory record."""

    mod_time, mod_date = _dos_date_time()
    flags = 0x0808
    method = 0
    central_extra = struct.pack("<HHQQQ", 0x0001, 24, size, size, local_offset)
    return struct.pack(
        "<IHHHHHHIIIHHHHHII",
        0x02014B50, 45, 45, flags, method, mod_time, mod_date, crc32 & 0xFFFFFFFF,
        0xFFFFFFFF, 0xFFFFFFFF, len(name_bytes), len(central_extra), 0, 0, 0, 0, 0xFFFFFFFF,
    ) + name_bytes + central_extra


def _zip64_end_records(entry_count: int, central_size: int, central_offset: int) -> tuple[bytes, bytes, bytes]:
    """Build the ZIP64 EOCD, locator, and classic EOCD records."""

    zip64_end = struct.pack(
        "<IQHHIIQQQQ", 0x06064B50, 44, 45, 45, 0, 0,
        entry_count, entry_count, central_size, central_offset,
    )
    zip64_eocd_offset = central_offset + central_size
    locator = struct.pack("<IIQI", 0x07064B50, 0, zip64_eocd_offset, 1)
    end = struct.pack("<IHHHHIIH", 0x06054B50, 0, 0, 0xFFFF, 0xFFFF, 0xFFFFFFFF, 0xFFFFFFFF, 0)
    return zip64_end, locator, end


def zip64_stored_content_length(entries: Sequence[ZipStreamEntry]) -> int:
    """Calculate the exact ZIP64 response length without reading source streams."""

    total = 56 + 20 + 22  # ZIP64 EOCD, locator, and classic EOCD.
    names = _resolved_names(entries)

    for entry, name_bytes in zip(entries, names):
        size = int(entry.size)
        if size < 0:
            raise ValueError("ZIP entry size cannot be negative")
        total += 30 + len(name_bytes) + 20 + size + 24 + 46 + len(name_bytes) + 28

    return total


class VirtualZip64Archive:
    """Represent a ZIP64 file as offsets and source-file range readers, not a ZIP on disk."""

    def __init__(self, entries: Sequence[ZipStreamEntry]) -> None:
        if not entries:
            raise ValueError("A ZIP archive must contain at least one entry")

        names = _resolved_names(entries)
        cursor = 0
        layout: list[_VirtualEntry] = []

        for entry, name_bytes in zip(entries, names):
            size = int(entry.size)
            if size < 0:
                raise ValueError("ZIP entry size cannot be negative")
            if size and entry.range_source is None:
                raise ValueError(f'Entry "{entry.name}" has no range reader')

            local = _local_header(name_bytes)
            local_offset = cursor
            data_offset = local_offset + len(local)
            descriptor_offset = data_offset + size
            central_offset = descriptor_offset + 24
            layout.append(_VirtualEntry(
                entry=entry,
                name_bytes=name_bytes,
                local_offset=local_offset,
                local_header=local,
                data_offset=data_offset,
                descriptor_offset=descriptor_offset,
                central_offset=central_offset,
            ))
            cursor = central_offset

        self.entries = tuple(layout)
        self.central_directory_offset = cursor
        self.central_directory_size = sum(46 + len(item.name_bytes) + 28 for item in layout)
        self.zip64_end, self.locator, self.end = _zip64_end_records(
            len(layout), self.central_directory_size, self.central_directory_offset,
        )
        self.zip64_end_offset = self.central_directory_offset + self.central_directory_size
        self.locator_offset = self.zip64_end_offset + len(self.zip64_end)
        self.end_offset = self.locator_offset + len(self.locator)
        self.length = self.end_offset + len(self.end)

        calculated_length = zip64_stored_content_length(entries)
        if calculated_length != self.length:
            raise AssertionError(f"ZIP64 layout length mismatch: {self.length} != {calculated_length}")

    @staticmethod
    def _static_slice(data: bytes, offset: int, start: int, end: int) -> bytes | None:
        """Return the overlap between one static ZIP region and the requested range."""

        overlap_start = max(offset, start)
        overlap_end = min(offset + len(data) - 1, end)
        if overlap_start > overlap_end:
            return None
        return data[overlap_start - offset:overlap_end - offset + 1]

    async def stream_range(
            self,
            start: int,
            end: int,
            get_crc32: Callable[[int, ZipStreamEntry], Awaitable[int]],
    ) -> AsyncIterator[bytes]:
        """Yield only requested archive bytes, reading only overlapping file ranges."""

        if start < 0 or end < start or end >= self.length:
            raise ValueError("Requested ZIP byte range is outside the archive")

        bytes_yielded = 0

        async def emit_static(data: bytes, offset: int) -> AsyncIterator[bytes]:
            nonlocal bytes_yielded
            part = self._static_slice(data, offset, start, end)
            if part:
                bytes_yielded += len(part)
                yield part

        for index, item in enumerate(self.entries):
            async for part in emit_static(item.local_header, item.local_offset):
                yield part

            entry_size = int(item.entry.size)
            if entry_size:
                data_start = max(start, item.data_offset)
                data_end = min(end, item.data_offset + entry_size - 1)
                if data_start <= data_end:
                    if item.entry.range_source is None:
                        raise OSError(f'Entry "{item.entry.name}" cannot be range-read')

                    source_start = data_start - item.data_offset
                    source_end = data_end - item.data_offset
                    expected = source_end - source_start + 1
                    source_bytes = 0
                    async for chunk in item.entry.range_source(source_start, source_end):
                        if not chunk:
                            continue
                        source_bytes += len(chunk)
                        bytes_yielded += len(chunk)
                        if source_bytes > expected:
                            raise OSError(f'Entry "{item.entry.name}" returned more bytes than requested')
                        yield chunk

                    if source_bytes != expected:
                        raise OSError(
                            f'Entry "{item.entry.name}" returned {source_bytes} bytes; expected {expected}'
                        )

            if not (end < item.descriptor_offset or start >= item.descriptor_offset + 24):
                crc32 = 0 if entry_size == 0 else await get_crc32(index, item.entry)
                descriptor = _data_descriptor(crc32, entry_size)
                async for part in emit_static(descriptor, item.descriptor_offset):
                    yield part

        record_cursor = self.central_directory_offset
        for index, item in enumerate(self.entries):
            record_offset = record_cursor
            record_length = 46 + len(item.name_bytes) + 28
            record_cursor += record_length
            if end < record_offset or start >= record_offset + record_length:
                continue

            crc32 = 0 if int(item.entry.size) == 0 else await get_crc32(index, item.entry)
            record = _central_record(
                item.name_bytes,
                crc32,
                int(item.entry.size),
                item.local_offset,
            )
            async for part in emit_static(record, record_offset):
                yield part

        for data, offset in (
            (self.zip64_end, self.zip64_end_offset),
            (self.locator, self.locator_offset),
            (self.end, self.end_offset),
        ):
            async for part in emit_static(data, offset):
                yield part

        expected_total = end - start + 1
        if bytes_yielded != expected_total:
            raise OSError(f"Virtual ZIP yielded {bytes_yielded} bytes; expected {expected_total}")


async def stream_zip64(
        entries: Sequence[ZipStreamEntry],
        on_crc32: Callable[[int, ZipStreamEntry, int], Awaitable[None]] | None = None,
) -> AsyncIterator[bytes]:
    """Yield a valid ZIP64 archive incrementally using STORE entries.

    This forward-only path calculates each file's CRC while its content is being
    streamed. It never stages the archive on disk. on_crc32 can cache compact
    checksum metadata for later byte-range resume requests.
    """

    offset = 0
    central_records: list[bytes] = []
    resolved_names = _resolved_names(entries)

    for index, (entry, name_bytes) in enumerate(zip(entries, resolved_names)):
        local_header = _local_header(name_bytes)
        local_offset = offset
        offset += len(local_header)
        yield local_header

        crc32 = 0
        uncompressed_size = 0
        expected_size = int(entry.size)
        if expected_size < 0:
            raise ValueError("ZIP entry size cannot be negative")

        if entry.source is not None:
            async for source_chunk in entry.source:
                if not source_chunk:
                    continue
                next_size = uncompressed_size + len(source_chunk)
                if next_size > expected_size:
                    raise OSError(
                        f'File "{entry.name}" streamed more than its declared size '
                        f"({next_size} > {expected_size} bytes)"
                    )
                crc32 = zlib.crc32(source_chunk, crc32)
                uncompressed_size = next_size
                offset += len(source_chunk)
                yield source_chunk

        if uncompressed_size != expected_size:
            raise OSError(
                f'File "{entry.name}" streamed {uncompressed_size} bytes; expected {expected_size}'
            )

        crc32 &= 0xFFFFFFFF
        if on_crc32 is not None:
            await on_crc32(index, entry, crc32)

        descriptor = _data_descriptor(crc32, uncompressed_size)
        offset += len(descriptor)
        yield descriptor

        central_records.append(_central_record(
            name_bytes,
            crc32,
            uncompressed_size,
            local_offset,
        ))

    central_offset = offset
    for record in central_records:
        offset += len(record)
        yield record
    central_size = offset - central_offset

    zip64_end, locator, end = _zip64_end_records(
        len(central_records), central_size, central_offset,
    )
    yield zip64_end
    yield locator
    yield end
