"""Conservative duration estimates for Matroska files with no declared duration."""
from __future__ import annotations

import io
import struct

CLUSTER = b"\x1f\x43\xb6\x75"
TAIL_BYTES = 8 * 1024 * 1024
TRAILING = {0x1c53bb6b, 0x1254c367, 0x114d9b74, 0x1941a469, 0x1043a770, 0xec, 0xbf}
CLUSTER_CHILDREN = {0xe7, 0xa3, 0xa0, 0xa7, 0xab, 0x5854, 0x9f, 0xec, 0xbf}


def element(stream, limit):
    from core.file_metadata import vint
    tag, length = vint(stream, True), vint(stream)
    start = stream.tell()
    end = limit if length is None else start + length
    if end > limit or end < start:
        raise ValueError("Invalid EBML element boundary")
    return tag, start, end, length is None


def block_timestamp(stream, start, end):
    from core.file_metadata import vint
    stream.seek(start)
    track = vint(stream)
    if not track or stream.tell() + 4 > end:
        raise ValueError("Invalid Matroska block")
    relative = struct.unpack(">h", stream.read(2))[0]
    return relative


def cluster_timestamp(data, start):
    stream = io.BytesIO(data)
    stream.seek(start)
    tag, payload, end, unknown = element(stream, len(data))
    if tag != 0x1f43b675 or unknown:
        return None
    base, latest = None, None
    count = 0
    stream.seek(payload)
    while stream.tell() < end:
        key, offset, stop, indefinite = element(stream, end)
        if indefinite or key not in CLUSTER_CHILDREN:
            return None
        if key == 0xe7:
            if base is not None or not 1 <= stop-offset <= 8:
                return None
            base = int.from_bytes(stream.read(stop-offset), "big")
        elif key == 0xa3:
            ts = block_timestamp(stream, offset, stop)
            latest = ts if latest is None else max(latest, ts)
            count += 1
        elif key == 0xa0:
            relative, duration = None, 0
            while stream.tell() < stop:
                child, child_start, child_end, indefinite = element(stream, stop)
                if indefinite:
                    return None
                if child == 0xa1:
                    relative = block_timestamp(stream, child_start, child_end)
                elif child == 0x9b and 1 <= child_end-child_start <= 8:
                    duration = int.from_bytes(stream.read(child_end-child_start), "big")
                stream.seek(child_end)
            if relative is not None:
                ts = relative + duration
                latest = ts if latest is None else max(latest, ts)
                count += 1
        stream.seek(stop)
    if base is None or count < 1 or latest is None or base + latest <= 0:
        return None
    # A candidate found by searching compressed bytes is not enough. It must
    # have a complete EBML child structure and only valid trailing segment
    # elements after it, all the way to the end of this file.
    while stream.tell() < len(data):
        key, _, stop, indefinite = element(stream, len(data))
        if indefinite or key not in TRAILING:
            return None
        stream.seek(stop)
    return base + latest


def estimate_tail_duration(stream, size, scale):
    if not scale or not 0 < scale <= 10**9:
        return None
    length = min(size, TAIL_BYTES)
    stream.seek(size-length)
    data = stream.read(length)
    if len(data) != length:
        return None
    position = len(data)
    for _ in range(256):
        position = data.rfind(CLUSTER, 0, position)
        if position < 0:
            return None
        try:
            ticks = cluster_timestamp(data, position)
        except (ValueError, EOFError, struct.error):
            continue
        if ticks is not None:
            return ticks * scale / 1e9
    return None
