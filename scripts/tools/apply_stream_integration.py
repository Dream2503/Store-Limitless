"""Create the narrow Media3 completed-range coalescing change in an existing checkout.

This script checks the original Git blob and works only against the audited file.
It never creates branches, commits, pushes, or publishes releases. Run tests and
review the diff before deployment. First-fragment progressive sharing is not
implemented by this patch.
"""
from __future__ import annotations
import argparse
import hashlib
from pathlib import Path

BASE_BLOB = "d2a40a0aa7baa7f8bccb70f7acf70c1cc8185682"
IMPORT_ANCHOR = "from core.utils_ import part_path\n"
METHOD_ANCHOR = '''    async def _load_chunk(
        self,
        index: int,
        local_start: int = 0,
        local_end: int | None = None,
    ) -> bytes:
        """Load one subsequent part, fetching only the requested slice when partial."""
'''
WRAPPER = '''    async def _load_chunk(
        self,
        index: int,
        local_start: int = 0,
        local_end: int | None = None,
    ) -> bytes:
        """Coalesce identical completed-range loads on the Android path."""
        if not self.is_media3 or self.file.id is None:
            return await self._load_chunk_uncached(index, local_start, local_end)
        chunk = self.chunks[index]
        size = chunk.end - chunk.start + 1
        end = size - 1 if local_end is None else min(local_end, size - 1)
        if local_start < 0 or local_start > end:
            raise ValueError("Requested storage-part byte range is invalid")
        # Never key by a signed CDN URL. Include the owner, file ID and immutable
        # attachment reference, so unrelated files and versions cannot coalesce.
        key = (self.file.username, self.file.id, chunk.message_reference,
               size, index, local_start, end)
        # The initiating request owns physical CDN counters. Joined requests
        # receive the same bytes without attributing a second network transfer.
        return await _COMPLETED_RANGE_FLIGHTS.run(
            key, lambda: self._load_chunk_uncached(index, local_start, end)
        )

'''


def git_blob_sha(data: bytes) -> str:
    return hashlib.sha1(f"blob {len(data)}\0".encode() + data).hexdigest()


def rewrite_stream_source(source: str) -> str:
    if source.count(IMPORT_ANCHOR) != 1 or source.count(METHOD_ANCHOR) != 1:
        raise ValueError("Audited integration anchors missing or ambiguous")
    result = source.replace(IMPORT_ANCHOR,
        IMPORT_ANCHOR + "from core.utils.single_flight import SingleFlight\n\n"
        + "_COMPLETED_RANGE_FLIGHTS = SingleFlight[bytes]()\n", 1)
    result = result.replace(METHOD_ANCHOR,
        WRAPPER + METHOD_ANCHOR.replace("def _load_chunk(", "def _load_chunk_uncached(", 1), 1)
    compile(result, "core/stream.py", "exec")
    return result


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("checkout", type=Path)
    parser.add_argument("--apply", action="store_true", help="Write files locally; default is a dry run")
    args = parser.parse_args()
    root = args.checkout.resolve()
    stream_path = root / "core/stream.py"
    helper_path = root / "core/utils/single_flight.py"
    original = stream_path.read_bytes()
    if git_blob_sha(original) != BASE_BLOB:
        raise SystemExit("Refusing to change core/stream.py: audited blob SHA does not match.")
    helper = (Path(__file__).resolve().parents[2] / "core/utils/single_flight.py").read_bytes()
    if helper_path.exists() and helper_path.read_bytes() != helper:
        raise SystemExit("Refusing to overwrite an existing single_flight.py")
    updated = rewrite_stream_source(original.decode("utf-8")).encode("utf-8")
    if not args.apply:
        print("Dry run: source hash, exact anchors, and syntax verified; no files written.")
        return
    # No network operations or Git ref writes. Preserve original content if a
    # later write fails. The user must still review and test the full checkout.
    helper_existed = helper_path.exists()
    try:
        helper_path.write_bytes(helper)
        stream_path.write_bytes(updated)
    except BaseException:
        stream_path.write_bytes(original)
        if not helper_existed:
            helper_path.unlink(missing_ok=True)
        raise
    print("Updated core/stream.py and core/utils/single_flight.py locally. No commit/push performed.")

if __name__ == "__main__":
    main()
