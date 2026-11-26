"""Regression tests for ordinary ZIP downloads and seekable ZIP64 archives."""
import io
import unittest
import zipfile
import zlib

from backend.server.zip_stream import (
    VirtualZip64Archive, ZipStreamEntry, stream_zip64, zip64_stored_content_length,
)


async def chunks(data):
    for offset in range(0, len(data), 3):
        yield data[offset:offset + 3]


async def collect(iterator):
    return b"".join([part async for part in iterator])


class ZipDownloadTests(unittest.IsolatedAsyncioTestCase):
    async def test_archive_round_trip_nested_unicode_and_empty(self):
        files = {"folder/a.txt": b"hello", "folder/\u03bb.bin": bytes(range(64)), "empty": b""}
        entries = [ZipStreamEntry("folder/", None)]
        entries.extend(ZipStreamEntry(name, chunks(data), len(data)) for name, data in files.items())
        checksums = {}

        async def record(index, entry, crc):
            checksums[entry.name] = crc

        raw = await collect(stream_zip64(entries, record))
        self.assertEqual(len(raw), zip64_stored_content_length(entries))
        with zipfile.ZipFile(io.BytesIO(raw)) as archive:
            self.assertIsNone(archive.testzip())
            self.assertTrue(archive.getinfo("folder/").is_dir())
            for name, data in files.items():
                self.assertEqual(archive.read(name), data)
                self.assertEqual(checksums[name], zlib.crc32(data))

    async def test_duplicate_names_preserve_both_payloads(self):
        entries = [ZipStreamEntry("A.txt", chunks(b"first"), 5),
                   ZipStreamEntry("a.txt", chunks(b"second"), 6)]
        raw = await collect(stream_zip64(entries))
        with zipfile.ZipFile(io.BytesIO(raw)) as archive:
            self.assertEqual(len(archive.namelist()), 2)
            self.assertEqual(len({name.casefold() for name in archive.namelist()}), 2)
            self.assertEqual([archive.read(name) for name in archive.namelist()], [b"first", b"second"])

    async def test_unsafe_paths_are_rejected(self):
        for name in ("../outside", "dir/../../outside", "/absolute", "C:\\outside", "..\\escape"):
            with self.subTest(name=name), self.assertRaises(ValueError):
                await collect(stream_zip64([ZipStreamEntry(name, None)]))

    async def test_short_and_overlong_sources_are_rejected(self):
        for data, declared in ((b"abc", 4), (b"abc", 2)):
            with self.subTest(declared=declared), self.assertRaises(OSError):
                await collect(stream_zip64([ZipStreamEntry("file", chunks(data), declared)]))

    async def test_virtual_archive_exact_ranges_and_resume(self):
        files = [bytes(range(40)), b"another file", b""]
        reads = []
        entries = []
        for index, data in enumerate(files):
            async def read(start, end, *, index=index, data=data):
                reads.append((index, start, end))
                async for block in chunks(data[start:end + 1]):
                    yield block
            entries.append(ZipStreamEntry(f"dir/file{index}", chunks(data), len(data), read))
        archive = VirtualZip64Archive(entries)

        async def crc(index, entry):
            return zlib.crc32(files[index])

        full = await collect(stream_zip64(entries))
        self.assertEqual(archive.length, len(full))
        pieces = []
        for start in range(0, len(full), 17):
            end = min(len(full) - 1, start + 16)
            segment = await collect(archive.stream_range(start, end, crc))
            self.assertEqual(segment, full[start:end + 1])
            pieces.append(segment)
        self.assertEqual(b"".join(pieces), full)
        reads.clear()
        offset = archive.entries[1].data_offset
        self.assertEqual(await collect(archive.stream_range(offset + 2, offset + 4, crc)), files[1][2:5])
        self.assertEqual(reads, [(1, 2, 4)])
        reads.clear()
        self.assertEqual(await collect(archive.stream_range(0, 3, crc)), full[:4])
        self.assertEqual(reads, [])

    async def test_invalid_virtual_ranges_and_bad_source(self):
        async def short(start, end):
            yield b"x"
        archive = VirtualZip64Archive([ZipStreamEntry("file", None, 5, short)])
        async def crc(index, entry):
            return 0
        for start, end in ((-1, 1), (2, 1), (0, archive.length)):
            with self.subTest(start=start, end=end), self.assertRaises(ValueError):
                await collect(archive.stream_range(start, end, crc))
        offset = archive.entries[0].data_offset
        with self.assertRaises(OSError):
            await collect(archive.stream_range(offset, offset + 4, crc))

    def test_invalid_layout(self):
        for entries in ([], [ZipStreamEntry("file", None, -1)], [ZipStreamEntry("file", None, 1)]):
            with self.subTest(entries=entries), self.assertRaises(ValueError):
                VirtualZip64Archive(entries)
