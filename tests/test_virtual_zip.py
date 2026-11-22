from __future__ import annotations

import io
import zlib
import unittest
import zipfile

from backend.server.zip_stream import ZipStreamEntry, VirtualZip64Archive, stream_zip64


class VirtualZip64ArchiveTests(unittest.IsolatedAsyncioTestCase):
    def setUp(self) -> None:
        self.payloads = {
            "part-1.bin": bytes((index % 251 for index in range(500))),
            "part-2.bin": bytes((index % 239 for index in range(300))),
            "part-3.bin": bytes((index % 223 for index in range(400))),
        }
        self.range_reads: list[tuple[str, int, int]] = []

    def make_entries(self) -> list[ZipStreamEntry]:
        entries: list[ZipStreamEntry] = []

        for name, payload in self.payloads.items():
            async def full_source(data: bytes = payload):
                yield data

            async def range_source(start: int, end: int, entry_name: str = name, data: bytes = payload):
                self.range_reads.append((entry_name, start, end))
                yield data[start:end + 1]

            entries.append(ZipStreamEntry(
                name=name,
                source=full_source(),
                size=len(payload),
                range_source=range_source,
            ))

        return entries

    async def collect(self, source) -> bytes:
        return b"".join([chunk async for chunk in source])

    async def test_full_stream_is_a_valid_zip64_archive(self) -> None:
        entries = self.make_entries()
        archive_bytes = await self.collect(stream_zip64(entries))
        virtual_archive = VirtualZip64Archive(entries)

        self.assertEqual(len(archive_bytes), virtual_archive.length)
        with zipfile.ZipFile(io.BytesIO(archive_bytes), "r") as archive:
            self.assertEqual(set(archive.namelist()), set(self.payloads))
            for name, expected in self.payloads.items():
                self.assertEqual(archive.read(name), expected)

    async def test_full_stream_rejects_source_chunks_larger_than_declared_file_size(self) -> None:
        emitted: list[bytes] = []

        async def oversized_source():
            yield b"valid"
            yield b"extra"

        entries = [
            ZipStreamEntry(
                name="limited.bin",
                source=oversized_source(),
                size=5,
            ),
        ]

        with self.assertRaisesRegex(OSError, "more than its declared size"):
            async for chunk in stream_zip64(entries):
                emitted.append(chunk)

        self.assertNotIn(b"extra", emitted)
        self.assertNotIn(b"validextra", emitted)

    async def test_range_maps_directly_to_third_file(self) -> None:
        entries = self.make_entries()
        archive = VirtualZip64Archive(entries)
        third_entry = archive.entries[2]
        range_start = third_entry.data_offset + 200
        range_end = range_start + 10

        async def unexpected_crc(index: int, entry: ZipStreamEntry) -> int:
            self.fail("A range fully inside file data must not require a ZIP checksum")
            return 0

        result = await self.collect(archive.stream_range(range_start, range_end, unexpected_crc))

        self.assertEqual(result, self.payloads["part-3.bin"][200:211])
        self.assertEqual(self.range_reads, [("part-3.bin", 200, 210)])

    async def test_all_archive_byte_ranges_match_full_stream(self) -> None:
        entries = self.make_entries()
        full_bytes = await self.collect(stream_zip64(entries))
        archive = VirtualZip64Archive(entries)
        checksums = {
            index: zlib.crc32(self.payloads[entry.name]) & 0xFFFFFFFF
            for index, entry in enumerate(entries)
        }

        async def get_crc(index: int, entry: ZipStreamEntry) -> int:
            return checksums[index]

        test_ranges = [
            (0, 49),
            (250, 389),
            (archive.entries[1].data_offset + 123, archive.entries[1].data_offset + 222),
            (archive.entries[2].descriptor_offset, archive.entries[2].descriptor_offset + 23),
            (archive.central_directory_offset, archive.length - 1),
            (archive.length - 40, archive.length - 1),
        ]

        for start, end in test_ranges:
            with self.subTest(start=start, end=end):
                actual = await self.collect(archive.stream_range(start, end, get_crc))
                self.assertEqual(actual, full_bytes[start:end + 1])

        self.assertEqual(archive.length, len(full_bytes))

    async def test_virtual_layout_preserves_nested_names_and_empty_files(self) -> None:
        empty = ZipStreamEntry(name="folder/empty.txt", source=None, size=0)
        payload = b"nested content"

        async def full_source():
            yield payload

        async def range_source(start: int, end: int):
            yield payload[start:end + 1]

        nested = ZipStreamEntry(
            name="folder/nested/data.txt",
            source=full_source(),
            size=len(payload),
            range_source=range_source,
        )
        entries = [ZipStreamEntry(name="folder/", source=None, size=0), empty, nested]
        archive_bytes = await self.collect(stream_zip64(entries))

        with zipfile.ZipFile(io.BytesIO(archive_bytes), "r") as archive:
            self.assertIn("folder/", archive.namelist())
            self.assertEqual(archive.read("folder/empty.txt"), b"")
            self.assertEqual(archive.read("folder/nested/data.txt"), payload)


if __name__ == "__main__":
    unittest.main()
