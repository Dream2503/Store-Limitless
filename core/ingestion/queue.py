"""Machine-wide disk admission for all accounts sharing this backend.

The Redis/SQLite registry orders pending jobs. A short admission lock serializes
capacity decisions, not transfers. Active leases reserve their future disk
growth until producers and staging cleanup have finished.
"""
from __future__ import annotations

import os
from asyncio import Task, CancelledError, TimeoutError as AsyncTimeoutError, Lock, Event as AsyncEvent, Future, create_task, gather, sleep, current_task, to_thread, shield, wait_for, get_running_loop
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
from core.config import TRANSFER_PATH, IS_ANDROID
from filelock import FileLock
from core.storage import Database
from core.utils import write_log

_QUEUE = "ingestion:space:v2:queue"
_ACTIVE = "ingestion:space:v2:active"
_SEQUENCE = "ingestion:space:v2:sequence"
_LOCK = "ingestion:space:v2:admission"
_PREFIX = "ingestion:space:v2:ticket:"
_HEARTBEAT = 5.0
# One API backend owns a transfer filesystem and its Redis registry.
# FileLock lives outside the staging directory so cleanup cannot remove it.
_process_lock = FileLock(str(TRANSFER_PATH.parent / 'disk-scheduler.lock'))
_admission = Lock()
_wakeup = AsyncEvent()
_scheduler: Task | None = None
_scheduler_stopping = False
_waiting: dict[str, IngestionUploadTicket] = {}
_active_leases: dict[str, DiskLease] = {}
# Optional fairness policy; None preserves unrestricted smaller-job bypass.
MAX_BYPASS_WAIT_SECONDS: float | None = None
INSTANCE_ID = uuid4().hex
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
                   active_count: int, *, shared_unknown_ids: set[str] | None = None,
                   unknown_active: bool = False) -> str | None:
    """Oldest job that fits; guarded HTTP may borrow unreserved capacity."""
    for tid, size in waiting:
        if size is None:
            if (not unknown_active and available >= 64 * _MIB
                    and (active_count == 0 or tid in (shared_unknown_ids or ()))):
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
    ready: Future | None = None
    queued_at: float = field(default_factory=time)
    shared_unknown: bool = False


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


class ReservationSizeChanged(OSError):
    """A source needs a different reservation before any payload is staged."""

    def __init__(self, size: int | None, budget: int):
        self.size = size
        super().__init__(f"Source requires {'unknown' if size is None else size} bytes; reserved={budget} bytes")


async def require_staging_size(size: int | None) -> None:
    """Validate the real response against its lease before starting the writer."""
    lease = _held.get()
    if lease is None:
        raise RuntimeError("Download has no disk reservation")
    if size is None:
        if lease.ticket_id not in _unknown_active:
            raise ReservationSizeChanged(None, lease.budget)
    elif reservation_bytes(size) > lease.budget:
        raise ReservationSizeChanged(size, lease.budget)
    elif lease.ticket_id in _unknown_active:
        # Headers now supply a real size. No producer has started, so return
        # unused capacity to the scheduler without releasing this file's lease.
        async with _admission:
            if lease.stop.is_set() or _active_leases.get(lease.ticket_id) is not lease:
                raise OSError("Transfer cancelled")
            budget = reservation_bytes(size)
            await Redis.set_json(_PREFIX + lease.ticket_id, {
                "size": size, "root": str(lease.root), "budget": budget,
                "instance": INSTANCE_ID,
            })
            lease.budget = budget
            _unknown_active.discard(lease.ticket_id)
            _shared_unknown_active.discard(lease.ticket_id)
        _wakeup.set()
        write_log("INFO", Database, "UPLOAD QUEUE", "server",
                  f"Resolved unknown size ticket={lease.ticket_id} reserved_bytes={budget}")


def guarded_write(destination, data: bytes):
    lease = _held.get()
    if lease is None:
        guard_disk_space(len(data))
        return destination.write(data)
    with lease.guard:
        guard_disk_space(len(data))
        if _allocated(lease.root, logical=True) + len(data) > lease.budget:
            raise OSError(f"Source exceeded its reserved disk capacity (required={_allocated(lease.root, logical=True) + len(data)} bytes, reserved={lease.budget} bytes)")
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
        await drain_task(worker)
        raise


async def drain_task(worker: Task) -> None:
    """A second cancellation must not abandon a native producer."""
    while not worker.done():
        try:
            await shield(worker)
        except CancelledError:
            continue
        except Exception:
            break
    if not worker.cancelled():
        worker.exception()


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


@asynccontextmanager
async def cache_disk_space(size: int):
    """Hold admission during a bounded cache write, without claiming upload capacity."""
    async with _admission:
        if _unknown_active - _shared_unknown_active:
            yield False
            return
        active = [(tid, {"root": str(lease.root), "budget": lease.budget})
                  for tid, lease in _active_leases.items()]
        available, _ = await _capacity(active)
        yield size <= available


async def is_active_ticket(ticket_id: str) -> bool:
    lease = _active_leases.get(ticket_id)
    return lease is not None and not lease.stop.is_set()


async def queue_positions() -> dict[str, int]:
    """Snapshot only the live scheduler state; no Redis round trip per rank."""
    return {**{tid: i for i, tid in enumerate(_waiting, 1)},
            **{tid: 0 for tid in _active_leases}}


async def _publish_active(ticket: IngestionUploadTicket, lease: DiskLease) -> None:
    # Active records deliberately have no TTL. Local ownership is retained even
    # when Redis is unavailable, until the producer and cleanup have drained.
    await Redis.set_json(ticket.key, {"size": ticket.size, "root": str(lease.root),
                                     "budget": lease.budget, "instance": INSTANCE_ID})
    await Redis.redis.zadd(_ACTIVE, {ticket.ticket_id: time()})
    await Redis.redis.zrem(_QUEUE, ticket.ticket_id)


async def _schedule() -> None:
    last_blocked_log = 0.0
    while True:
        try:
            async with _admission:
                available = None
                while _waiting:
                    active = [(tid, {"root": str(lease.root), "budget": lease.budget})
                              for tid, lease in _active_leases.items()]
                    if available is None:
                        available, _ = await _capacity(active)
                    # Unguarded/native unknown sources retain exclusive admission.
                    # Guarded HTTP uses a fixed budget drawn from unreserved space.
                    if _unknown_active - _shared_unknown_active:
                        if time() - last_blocked_log >= 30:
                            last_blocked_log = time()
                            write_log("INFO", Database, "UPLOAD QUEUE", "server",
                                      f"Admission waiting: unknown-size active lease; available_bytes={available} waiting={len(_waiting)}")
                        break
                    waiting = [(tid, ticket.size) for tid, ticket in _waiting.items()
                               if not ticket.closed and ticket.ready is not None and not ticket.ready.done()]
                    if not waiting:
                        break
                    oldest = _waiting[waiting[0][0]]
                    if MAX_BYPASS_WAIT_SECONDS is not None and time() - oldest.queued_at >= MAX_BYPASS_WAIT_SECONDS and active:
                        waiting = waiting[:1]
                    candidate = choose_fitting(
                        waiting, available, len(active),
                        shared_unknown_ids={tid for tid, size in waiting
                                            if size is None and _waiting[tid].shared_unknown},
                        unknown_active=bool(_unknown_active),
                    )
                    if candidate is None:
                        if time() - last_blocked_log >= 30:
                            last_blocked_log = time()
                            write_log("INFO", Database, "UPLOAD QUEUE", "server",
                                      f"Admission waiting: available_bytes={available} active={len(active)} "
                                      f"reserved_bytes={sum(int(data['budget']) for _, data in active)} "
                                      f"unknown_waiting={sum(size is None for _, size in waiting)} "
                                      f"smallest_known_required_bytes={min((reservation_bytes(size) for _, size in waiting if size is not None), default=0)}")
                        break
                    ticket = _waiting[candidate]
                    budget = available if ticket.size is None else reservation_bytes(ticket.size)
                    lease = DiskLease(ticket.ticket_id, ticket.root, budget)
                    # Track unknown status separately; its real budget remains usable.
                    await _publish_active(ticket, lease)
                    _active_leases[candidate] = lease
                    _waiting.pop(candidate)
                    ticket.claimed = True
                    ticket.ready.set_result(lease)
                    available -= budget
                    if ticket.size is None:
                        _unknown_active.add(candidate)
                        if ticket.shared_unknown:
                            _shared_unknown_active.add(candidate)
                        break
        except CancelledError:
            raise
        except Exception as error:
            write_log("WARNING", Database, "UPLOAD QUEUE", "server",
                      f"Admission deferred ({type(error).__name__})")
        try:
            await wait_for(_wakeup.wait(), timeout=1.0)
        except AsyncTimeoutError:
            pass
        _wakeup.clear()


_unknown_active: set[str] = set()
_shared_unknown_active: set[str] = set()


def disk_scheduler_running() -> bool:
    """Check readiness on the event loop that owns disk admission."""
    return (
        _scheduler is not None
        and not _scheduler.done()
        and not _scheduler_stopping
        and not getattr(_scheduler, "cancelling", lambda: 0)()
        and _scheduler.get_loop() is get_running_loop()
    )


async def start_disk_scheduler() -> None:
    global _scheduler, _scheduler_stopping, _admission, _wakeup
    if disk_scheduler_running():
        return
    if _scheduler is not None or _active_leases or _waiting:
        # Never reset reservations to recover a dead scheduler while writers
        # may still be alive. Require a clean shutdown/restart instead.
        raise RuntimeError("Previous disk scheduler has not shut down cleanly")
    # Android can restart its embedded server on a fresh asyncio event loop.
    _admission = Lock()
    _wakeup = AsyncEvent()
    if not IS_ANDROID:
        # The supported architecture is one backend process per local Redis/
        # transfer filesystem. Refuse a second writer rather than overcommit.
        _process_lock.acquire(timeout=0)
    try:
        # The exclusive process lock proves the previous backend has exited.
        # Its old reservations are no longer eligible; user job history is
        # reconciled separately against this new instance ID.
        for key in (_QUEUE, _ACTIVE):
            for tid in await Redis.redis.zrange(key, 0, -1):
                await Redis.delete_key(_PREFIX + str(tid))
            await Redis.delete_key(key)
        _scheduler_stopping = False
        _scheduler = create_task(_schedule(), name="disk-admission-scheduler")
        write_log("INFO", Database, "UPLOAD QUEUE", "server",
                  "Disk scheduler initialized; global capacity admission ready")
    except BaseException:
        if _scheduler is not None:
            _scheduler.cancel()
            await gather(_scheduler, return_exceptions=True)
            _scheduler = None
        if not IS_ANDROID:
            _process_lock.release()
        raise


async def stop_disk_scheduler() -> None:
    global _scheduler, _scheduler_stopping
    if _scheduler is None:
        return
    _scheduler_stopping = True
    _scheduler.cancel()
    await gather(_scheduler, return_exceptions=True)
    # Caller must first drain all background jobs. Keep the scheduler reference
    # and ownership lock if a writer survives; do not allow unsafe reinitialization.
    if _active_leases:
        write_log("ERROR", Database, "UPLOAD QUEUE", "server",
                  "Disk scheduler stopped with active reservations; restart required")
        return
    for ticket in list(_waiting.values()):
        await _release(ticket)
    _scheduler = None
    _scheduler_stopping = False
    if not IS_ANDROID:
        _process_lock.release()


async def _heartbeat(ticket: IngestionUploadTicket, owner: Task, lease: DiskLease):
    try:
        while not ticket.closed:
            await sleep(_HEARTBEAT)
            if not await Redis.redis.exists(ticket.key):
                raise RuntimeError("Disk reservation lost")
    except CancelledError:
        raise
    except Exception:
        lease.stop.set()
        if not owner.done() and not getattr(owner, "cancelling", lambda: 0)():
            owner.cancel()


async def enqueue_ingestion_upload(label: str = "upload", username: str = "",
                                   *, size: int | None = None, ticket_id: str | None = None,
                                   root: Path | None = None,
                                   shared_unknown: bool = False) -> IngestionUploadTicket:
    inherited = _held.get()
    if inherited is not None:
        return IngestionUploadTicket(inherited.ticket_id, _PREFIX + inherited.ticket_id,
                                     claimed=True, inherited=True)
    if not disk_scheduler_running():
        raise RuntimeError("Disk scheduler is unavailable; restart the backend")
    tid = ticket_id or uuid4().hex
    root = (root or (TRANSFER_PATH / "reserved-imports" / tid)).resolve()
    if not root.is_relative_to(TRANSFER_PATH.resolve()):
        raise ValueError("Invalid transfer staging directory")
    size = None if size is None else max(0, int(size))
    ticket = IngestionUploadTicket(tid, _PREFIX + tid, label=str(label)[:160],
                                   username=username, size=size, root=root,
                                   shared_unknown=shared_unknown)
    ticket.ready = get_running_loop().create_future()
    async with _admission:
        usage = disk_usage(TRANSFER_PATH)
        if size is not None and reservation_bytes(size) > usage.total - safety_bytes(usage.total):
            raise OSError("Transfer is larger than this server's usable disk capacity")
        if tid in _waiting or tid in _active_leases:
            raise RuntimeError("Duplicate disk reservation")
        await Redis.set_json(ticket.key, {"size": size, "root": str(root), "instance": INSTANCE_ID})
        sequence = await Redis.redis.incr(_SEQUENCE)
        await Redis.redis.zadd(_QUEUE, {tid: sequence})
        _waiting[tid] = ticket
    _wakeup.set()
    write_log("INFO", Database, "UPLOAD QUEUE", username or "system",
              f"Queued ticket={tid} name={ticket.label!r} expected_bytes={size if size is not None else 'unknown'}")
    return ticket


async def _release(ticket: IngestionUploadTicket) -> None:
    async with _admission:
        ticket.closed = True
        _waiting.pop(ticket.ticket_id, None)
        _active_leases.pop(ticket.ticket_id, None)
        _unknown_active.discard(ticket.ticket_id)
        _shared_unknown_active.discard(ticket.ticket_id)
        if ticket.ready is not None and not ticket.ready.done():
            ticket.ready.cancel()
        try:
            await Redis.redis.zrem(_QUEUE, ticket.ticket_id)
            await Redis.redis.zrem(_ACTIVE, ticket.ticket_id)
            await Redis.delete_key(ticket.key)
        except Exception as error:
            # Stale Redis entries are display-independent and removed on restart.
            write_log("WARNING", Database, "UPLOAD QUEUE", ticket.username or "system",
                      f"Reservation registry cleanup deferred ({type(error).__name__})")
    _wakeup.set()


async def cancel_ingestion_upload(ticket: IngestionUploadTicket) -> None:
    if not ticket.inherited and not ticket.closed:
        # A job can be granted before its coroutine first runs. Its done
        # callback may release that unused grant, but never an entered lease.
        if ticket.heartbeat is None:
            await _release(ticket)


@asynccontextmanager
async def ingestion_upload_slot(ticket: IngestionUploadTicket) -> AsyncIterator[None]:
    if ticket.inherited:
        yield
        return
    token = None
    lease = None
    try:
        lease = await shield(ticket.ready)
        if ticket.closed:
            raise RuntimeError("Disk queue reservation cancelled")
        ticket.heartbeat = create_task(_heartbeat(ticket, current_task(), lease))
        token = _held.set(lease)
        write_log("INFO", Database, "UPLOAD QUEUE", ticket.username or "system",
                  f"Admitted ticket={ticket.ticket_id} reserved_bytes={lease.budget}")
        yield
    finally:
        if lease is not None:
            lease.stop.set()
        if token is not None:
            _held.reset(token)
        if ticket.heartbeat is not None:
            ticket.heartbeat.cancel()
            await drain_task(ticket.heartbeat)
        release = create_task(_release(ticket))
        await drain_task(release)
        if lease is not None:
            write_log("INFO", Database, "UPLOAD QUEUE", ticket.username or "system",
                      f"Released disk reservation ticket={ticket.ticket_id}")
