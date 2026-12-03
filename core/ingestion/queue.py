"""Machine-wide disk admission for all accounts sharing this backend.

The Redis/SQLite registry orders pending jobs. A short admission lock serializes
capacity decisions, not transfers. Active leases reserve their future disk
growth until producers and staging cleanup have finished.
"""
from __future__ import annotations

import os
from asyncio import Task, CancelledError, create_task, gather, sleep, current_task, to_thread, shield
from collections.abc import AsyncIterator
from contextlib import asynccontextmanager
from contextvars import ContextVar
from dataclasses import dataclass, field
from pathlib import Path
from shutil import disk_usage
from threading import Event, RLock
from time import time
from uuid import uuid4

from backend.database.redis_server import Redis
from core.config import TRANSFER_PATH
from core.storage import Database
from core.utils import write_log

_QUEUE = "ingestion:space:v2:queue"
_ACTIVE = "ingestion:space:v2:active"
_SEQUENCE = "ingestion:space:v2:sequence"
_LOCK = "ingestion:space:v2:admission"
_PREFIX = "ingestion:space:v2:ticket:"
_TTL = 120
_HEARTBEAT = 5.0
_MIB = 1024 ** 2
_GIB = 1024 ** 3
# Local group worker bound only. Global task admission has no fixed count.
UPLOAD_CONCURRENCY = 4


def safety_bytes(total: int) -> int:
    return min(2 * _GIB, max(512 * _MIB, total // 50))


def reservation_bytes(size: int) -> int:
    # File-system allocation, temporary metadata and modest rounding overhead.
    return max(0, size) + max(16 * _MIB, max(0, size) // 100)


def choose_fitting(waiting: list[tuple[str, int | None]], available: int,
                   active_count: int) -> str | None:
    """Oldest job that fits; unknown-size sources require exclusive capacity."""
    for tid, size in waiting:
        if size is None:
            if active_count == 0 and available >= 64 * _MIB:
                return tid
        elif reservation_bytes(size) <= available:
            return tid
    return None


def _allocated(root: Path, *, logical: bool = False) -> int:
    total = 0
    try:
        for parent, _, names in os.walk(root):
            for name in names:
                try:
                    st = (Path(parent) / name).stat(follow_symlinks=False)
                    total += st.st_size if logical else getattr(st, "st_blocks", (st.st_size + 511) // 512) * 512
                except FileNotFoundError:
                    continue
    except FileNotFoundError:
        pass
    return total


@dataclass(slots=True)
class DiskLease:
    ticket_id: str
    root: Path
    budget: int
    stop: Event = field(default_factory=Event)
    guard: RLock = field(default_factory=RLock)


_held: ContextVar[DiskLease | None] = ContextVar("disk_upload_lease", default=None)


@dataclass(slots=True)
class IngestionUploadTicket:
    ticket_id: str
    key: str
    label: str = "upload"
    username: str = ""
    size: int | None = None
    root: Path | None = None
    heartbeat: Task[None] | None = None
    claimed: bool = False
    closed: bool = False
    inherited: bool = False


def staging_root(fallback: Path) -> Path:
    lease = _held.get()
    return lease.root if lease is not None else fallback


def stop_staging() -> None:
    lease = _held.get()
    if lease is not None:
        lease.stop.set()


def _check_disk_space(extra: int = 0) -> None:
    usage = disk_usage(TRANSFER_PATH)
    if usage.free - extra < safety_bytes(usage.total):
        raise OSError("Server disk safety reserve reached; transfer stopped")


def guard_disk_space(extra: int = 0) -> None:
    lease = _held.get()
    if lease is not None and lease.stop.is_set():
        raise OSError("Transfer cancelled")
    _check_disk_space(extra)


def guard_reserved_space() -> None:
    guard_disk_space()
    lease = _held.get()
    if lease is not None and _allocated(lease.root) > lease.budget:
        raise OSError("Native download exceeded reserved disk capacity")


def guard_media_progress(*, merging: bool = False) -> None:
    """Keep room for media muxing (input and output coexist temporarily)."""
    lease = _held.get()
    guard_disk_space()
    if lease is None:
        return
    with lease.guard:
        used = _allocated(lease.root, logical=True)
        # Reserve an additional copy plus modest mux/container overhead.
        needed = used + max(16 * _MIB, used // 20)
        if used + needed > lease.budget:
            raise OSError("Media download exceeds reserved disk capacity including merge workspace")
        guard_disk_space(needed)


def guarded_write(destination, data: bytes):
    lease = _held.get()
    if lease is None:
        guard_disk_space(len(data))
        return destination.write(data)
    with lease.guard:
        guard_disk_space(len(data))
        if _allocated(lease.root, logical=True) + len(data) > lease.budget:
            raise OSError("Source exceeded its reserved disk capacity")
        return destination.write(data)


class GuardedWriter:
    """A file-like destination used by gdown so writes remain bounded."""
    def __init__(self, destination):
        self.destination = destination

    def write(self, data):
        return guarded_write(self.destination, data)

    def __getattr__(self, name):
        return getattr(self.destination, name)


async def run_staging_thread(func, *args, **kwargs):
    """Do not release a reservation while a cancelled thread can still write."""
    worker = create_task(to_thread(func, *args, **kwargs))
    try:
        return await shield(worker)
    except CancelledError:
        stop_staging()
        await gather(worker, return_exceptions=True)
        raise


async def _meta(tid: str) -> dict | None:
    value = await Redis.get_json(_PREFIX + tid)
    return value if isinstance(value, dict) else None


async def _snapshot_locked():
    waiting = []
    active = []
    for tid in await Redis.redis.zrange(_QUEUE, 0, -1):
        data = await _meta(str(tid))
        if data is None:
            await Redis.redis.zrem(_QUEUE, tid)
        else:
            waiting.append((str(tid), data))
    for tid in await Redis.redis.zrange(_ACTIVE, 0, -1):
        data = await _meta(str(tid))
        if data is None:
            await Redis.redis.zrem(_ACTIVE, tid)
        else:
            active.append((str(tid), data))
    return waiting, active


async def _capacity(active: list[tuple[str, dict]]) -> tuple[int, int]:
    def sample():
        # Files may grow or be removed between sampling free space and allocation.
        # Use lower observed values on both sides instead of crediting all bytes
        # from one potentially optimistic measurement.
        before = disk_usage(TRANSFER_PATH)
        first = [_allocated(Path(str(data["root"]))) for _, data in active]
        second = [_allocated(Path(str(data["root"]))) for _, data in active]
        after = disk_usage(TRANSFER_PATH)
        outstanding = sum(max(0, int(data["budget"]) - min(a, b))
                          for (_, data), a, b in zip(active, first, second))
        return max(0, min(before.free, after.free) - safety_bytes(after.total) - outstanding), after.total
    return await to_thread(sample)


async def is_active_ticket(ticket_id: str) -> bool:
    return (await Redis.redis.zscore(_ACTIVE, ticket_id)) is not None and bool(
        await Redis.redis.exists(_PREFIX + ticket_id))


async def queue_positions() -> dict[str, int]:
    """Return 1-based ranks of live waiting tickets; active jobs have rank 0."""
    result = {}
    for tid in await Redis.redis.zrange(_QUEUE, 0, -1):
        if await Redis.redis.exists(_PREFIX + str(tid)):
            result[str(tid)] = len(result) + 1
    for tid in await Redis.redis.zrange(_ACTIVE, 0, -1):
        if await Redis.redis.exists(_PREFIX + str(tid)):
            result[str(tid)] = 0
    return result


async def _heartbeat(ticket: IngestionUploadTicket, owner: Task | None = None):
    try:
        while not ticket.closed:
            await sleep(_HEARTBEAT)
            if not await Redis.redis.expire(ticket.key, _TTL):
                if owner is not None:
                    owner.cancel()
                return
    except CancelledError:
        raise
    except Exception:
        if owner is not None:
            owner.cancel()


async def enqueue_ingestion_upload(label: str = "upload", username: str = "",
                                   *, size: int | None = None, ticket_id: str | None = None,
                                   root: Path | None = None) -> IngestionUploadTicket:
    inherited = _held.get()
    if inherited is not None:
        return IngestionUploadTicket(inherited.ticket_id, _PREFIX + inherited.ticket_id,
                                     claimed=True, inherited=True)
    tid = ticket_id or uuid4().hex
    root = (root or (TRANSFER_PATH / "reserved-imports" / tid)).resolve()
    if not root.is_relative_to(TRANSFER_PATH.resolve()):
        raise ValueError("Invalid transfer staging directory")
    size = None if size is None else max(0, int(size))
    ticket = IngestionUploadTicket(tid, _PREFIX + tid, label=str(label)[:160],
                                   username=username, size=size, root=root)
    async with Redis.redis.lock(_LOCK, timeout=60, blocking_timeout=30):
        usage = disk_usage(TRANSFER_PATH)
        if size is not None and reservation_bytes(size) > usage.total - safety_bytes(usage.total):
            raise OSError("Transfer is larger than this server's usable disk capacity")
        await Redis.set_json(ticket.key, {"size": size, "root": str(root)}, ex=_TTL)
        sequence = await Redis.redis.incr(_SEQUENCE)
        await Redis.redis.zadd(_QUEUE, {tid: sequence})
    ticket.heartbeat = create_task(_heartbeat(ticket))
    write_log("INFO", Database, "UPLOAD QUEUE", username or "system",
              f"Queued ticket={tid} name={ticket.label!r} expected_bytes={size if size is not None else 'unknown'}")
    return ticket


async def cancel_ingestion_upload(ticket: IngestionUploadTicket) -> None:
    if ticket.closed or ticket.claimed:
        return
    ticket.closed = True
    if ticket.heartbeat is not None:
        ticket.heartbeat.cancel()
        await gather(ticket.heartbeat, return_exceptions=True)
    async with Redis.redis.lock(_LOCK, timeout=60, blocking_timeout=30):
        await Redis.redis.zrem(_QUEUE, ticket.ticket_id)
        await Redis.delete_key(ticket.key)


@asynccontextmanager
async def ingestion_upload_slot(ticket: IngestionUploadTicket) -> AsyncIterator[None]:
    if ticket.inherited:
        yield
        return
    lease = None
    token = None
    owner = current_task()
    try:
        while lease is None:
            async with Redis.redis.lock(_LOCK, timeout=60, blocking_timeout=30):
                waiting, active = await _snapshot_locked()
                if ticket.closed or not any(tid == ticket.ticket_id for tid, _ in waiting):
                    raise RuntimeError("Disk queue reservation expired or was cancelled")
                available, _ = await _capacity(active)
                candidate = None if any(data.get("size") is None for _, data in active) else choose_fitting(
                    [(tid, data.get("size")) for tid, data in waiting], available, len(active))
                if candidate == ticket.ticket_id:
                    budget = available if ticket.size is None else reservation_bytes(ticket.size)
                    lease = DiskLease(ticket.ticket_id, ticket.root, budget)
                    await Redis.set_json(ticket.key, {"size": ticket.size, "root": str(ticket.root),
                                                      "budget": budget}, ex=_TTL)
                    await Redis.redis.zadd(_ACTIVE, {ticket.ticket_id: time()})
                    await Redis.redis.zrem(_QUEUE, ticket.ticket_id)
                    ticket.claimed = True
            if lease is None:
                await sleep(0.35)
        if ticket.heartbeat is not None:
            ticket.heartbeat.cancel()
            await gather(ticket.heartbeat, return_exceptions=True)
        ticket.heartbeat = create_task(_heartbeat(ticket, owner))
        token = _held.set(lease)
        write_log("INFO", Database, "UPLOAD QUEUE", ticket.username or "system",
                  f"Admitted ticket={ticket.ticket_id} reserved_bytes={lease.budget}")
        yield
    finally:
        if lease is not None:
            lease.stop.set()
        if token is not None:
            _held.reset(token)
        ticket.closed = True
        if ticket.heartbeat is not None:
            ticket.heartbeat.cancel()
            await gather(ticket.heartbeat, return_exceptions=True)
        async with Redis.redis.lock(_LOCK, timeout=60, blocking_timeout=30):
            await Redis.redis.zrem(_QUEUE, ticket.ticket_id)
            await Redis.redis.zrem(_ACTIVE, ticket.ticket_id)
            await Redis.delete_key(ticket.key)
        if lease is not None:
            write_log("INFO", Database, "UPLOAD QUEUE", ticket.username or "system",
                      f"Released disk reservation ticket={ticket.ticket_id}")
