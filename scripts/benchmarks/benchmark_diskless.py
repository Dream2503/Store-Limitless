"""Repeatable synthetic benchmark; no Discord or repository services required."""
from __future__ import annotations
import asyncio
import hashlib
import json
import os
import resource
import sys
import time
import tracemalloc
from pathlib import Path

# Support both module invocation and direct execution from any working directory.
if __package__ in {None, ""}:
    sys.path.insert(0, str(Path(__file__).resolve().parents[2]))

from core.utils.streaming_upload import ByteBudget, UploadCounters, upload_binary_stream

MIB = 1024 * 1024
TOTAL = 10 * 1024 * MIB
CHUNK = 10 * MIB
BLOCK = 256 * 1024

async def main():
    digest = hashlib.sha256()
    counts = UploadCounters()
    budget = ByteBudget(128 * MIB)
    first_send = None
    acked = 0
    write_opens = 0
    armed = False
    def audit(event, args):
        nonlocal write_opens
        if armed and event == 'open':
            path, mode, flags = args
            if isinstance(flags, int) and flags & (os.O_WRONLY | os.O_RDWR | os.O_CREAT | os.O_TRUNC | os.O_APPEND):
                write_opens += 1
                raise AssertionError('Unexpected file write during synthetic transfer')
    sys.addaudithook(audit)
    async def source():
        for n in range(TOTAL // BLOCK):
            yield n.to_bytes(8, 'little') * (BLOCK // 8)
    async def send(index, data):
        nonlocal first_send
        if first_send is None:
            first_send = time.perf_counter() - started
        digest.update(data)
        return str(index), f'mock://{index}'
    async def ack(part):
        nonlocal acked
        acked += part.size
    started = time.perf_counter()
    tracemalloc.start()
    armed = True
    result = await upload_binary_stream(source(), chunk_size=CHUNK, block_size=BLOCK,
        expected_size=TOTAL, send=send, acknowledge=ack, counters=counts, budget=budget)
    armed = False
    elapsed = time.perf_counter() - started
    _, peak = tracemalloc.get_traced_memory()
    tracemalloc.stop()
    assert result.size == TOTAL == acked
    assert result.sha256 == digest.hexdigest()
    assert write_opens == 0
    print(json.dumps({
        'scope': 'synthetic 10 GiB source, mock storage and acknowledgement; not live Discord or full application',
        'bytes': result.size, 'parts': len(result.parts), 'chunk_size_bytes': CHUNK,
        'time_to_first_mock_upload_seconds': round(first_send, 4),
        'elapsed_seconds': round(elapsed, 3),
        'throughput_mib_per_second': round(TOTAL / MIB / elapsed, 2),
        'peak_traced_python_memory_bytes': peak,
        'peak_process_rss_kib_linux': resource.getrusage(resource.RUSAGE_SELF).ru_maxrss,
        'peak_reserved_payload_bytes': budget.peak, 'write_open_attempts': write_opens,
        'sha256_match': result.sha256 == digest.hexdigest(), 'sha256': result.sha256,
        'final_budget_used': budget.used,
    }, indent=2))

if __name__ == '__main__':
    asyncio.run(main())
