"""Bounded adapters for existing synchronous source APIs.

These are transport primitives. Source authorization, redirects, content identity,
resumption, and format-specific metadata resolution remain the caller's job.
"""
from __future__ import annotations

import asyncio
from collections.abc import AsyncGenerator

_EOF = object()


async def iter_http_response(response, block_size: int = 256 * 1024) -> AsyncGenerator[bytes, None]:
    """Adapt an already validated requests.Response without any payload files.

    Read only when the downstream consumer asks for another block. The caller
    must configure finite read/connect timeouts on the original HTTP request.
    On cancellation, wait for the outstanding bounded read before closing the
    synchronous response; do not race close() against a running iterator read.
    An interrupted source is reported to the caller, not silently restarted.
    """
    if block_size <= 0:
        raise ValueError("Invalid HTTP block size")
    try:
        response.raise_for_status()
        iterator = iter(response.iter_content(chunk_size=block_size))
        while True:
            pending = asyncio.create_task(asyncio.to_thread(next, iterator, _EOF))
            try:
                block = await asyncio.shield(pending)
            except asyncio.CancelledError:
                await asyncio.gather(pending, return_exceptions=True)
                raise
            if block is _EOF:
                return
            if not isinstance(block, bytes) or len(block) > block_size:
                raise ValueError("HTTP response violated bounded block contract")
            if block:
                yield block
    finally:
        await asyncio.to_thread(response.close)
