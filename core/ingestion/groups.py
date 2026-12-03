"""Independent file workers for grouped imports.

A parent is a UI/lifecycle grouping only, not a disk reservation. Each member
holds its own lease through download, storage commit and staging cleanup.
"""
from __future__ import annotations

from asyncio import CancelledError, Semaphore, Task, create_task, get_running_loop, to_thread
from contextlib import asynccontextmanager
from dataclasses import dataclass
from uuid import uuid4
from weakref import WeakKeyDictionary

from core.ingestion.queue import enqueue_ingestion_upload, ingestion_upload_slot, cancel_ingestion_upload, drain_task
from core.utils import sanitize_sensitive_urls


def new_group_id() -> str:
    return uuid4().hex


def member_ticket_id(group_id: str, index: int) -> str:
    # Ticket IDs are also used as directory names, including on Windows.
    return f"{group_id}-member-{index}"


# Metadata probes are not payload transfers. Bound their request fan-out
# independently of the number of admitted downloads.
_probe_limits = WeakKeyDictionary()


async def probe_size(func, *args):
    loop = get_running_loop()
    limit = _probe_limits.setdefault(loop, Semaphore(8))
    async with limit:
        # Keep a metadata request's permit until the thread exits even when
        # the user cancels. It does not write any payload to disk.
        probe = create_task(to_thread(func, *args))
        from asyncio import shield
        try:
            return await shield(probe)
        except CancelledError:
            await drain_task(probe)
            raise


@dataclass
class Member:
    item: dict
    task: Task | None = None
    cancel_status: str | None = None
    cancel_message: str = ""


_members: dict[tuple[str, int], Member] = {}
_TERMINAL = {"completed", "error", "failed", "cancelled", "skipped"}


def _finish_cancel(member: Member):
    if member.item.get("status") in _TERMINAL:
        return
    member.item.update(status=member.cancel_status or "error",
                       message=member.cancel_message or "Disk reservation interrupted",
                       download_speed=0, upload_speed=0, download_eta=None, upload_eta=None)


def start_group_member(group_id: str, item: dict, run) -> Task:
    key = (group_id, int(item["file_index"]))
    if key in _members:
        raise RuntimeError("Duplicate group member")
    member = Member(item)
    _members[key] = member

    async def worker():
        try:
            await run()
        except CancelledError:
            _finish_cancel(member)
            raise
        except Exception as error:
            item.update(status="error", message=sanitize_sensitive_urls(str(error))[:250],
                        download_speed=0, upload_speed=0, download_eta=None, upload_eta=None)
        finally:
            if item.get("status") not in _TERMINAL:
                _finish_cancel(member)

    task = create_task(worker(), name=f"import-{group_id}-{key[1]}")
    member.task = task

    def finished(done):
        if done.cancelled():
            _finish_cancel(member)
        _members.pop(key, None)
    task.add_done_callback(finished)
    return task


def _cancel(member: Member, status: str, message: str) -> str:
    task = member.task
    if member.item.get("status") in _TERMINAL:
        return str(member.item["status"])
    if task is None or task.done() or member.item.get("_finalizing"):
        return "unavailable"
    member.cancel_status = status
    member.cancel_message = message
    if not getattr(task, "cancelling", lambda: 0)():
        task.cancel()
    return status


def request_group_cancel(group_id: str, index: int) -> str:
    member = _members.get((group_id, index))
    return _cancel(member, "cancelled", "Cancelled by you") if member else "unavailable"


def skip_pending_members(group_id: str, message: str) -> None:
    for (parent, _), member in list(_members.items()):
        if parent == group_id and member.item.get("status") in {"queued", "waiting_slot", "connecting"}:
            _cancel(member, "skipped", message)


async def drain_group_members(tasks: list[Task]) -> None:
    for task in tasks:
        if not task.done() and not getattr(task, "cancelling", lambda: 0)():
            task.cancel()
    for task in tasks:
        await drain_task(task)


@asynccontextmanager
async def group_file_slot(group_id: str, item: dict, username: str, size: int | None,
                          *, shared_unknown: bool = False):
    ticket = None
    try:
        item.update(status="waiting_slot", message="Waiting for disk space",
                    download_speed=0, upload_speed=0, download_eta=None, upload_eta=None)
        ticket = await enqueue_ingestion_upload(
            str(item.get("name") or "File"), username, size=size,
            ticket_id=member_ticket_id(group_id, int(item["file_index"])),
            shared_unknown=shared_unknown,
        )
        if ticket.inherited:
            raise RuntimeError("Grouped imports must not inherit a parent disk reservation")
        async with ingestion_upload_slot(ticket):
            item.update(status="connecting", message="Preparing to download")
            yield
    finally:
        if ticket is not None and not ticket.closed:
            cleanup = create_task(cancel_ingestion_upload(ticket))
            await drain_task(cleanup)
