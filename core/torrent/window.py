"""Bounded torrent staging using verified, independently retired native windows.

Standard libtorrent cannot forget individual downloaded pieces safely from Python.
Never punch holes under an active handle or pretend missing data is seedable.
Each window is retired before its temporary storage is reused. The next window
can download while the previous fixed-size storage part is uploading.
"""
from __future__ import annotations

import asyncio
import os
import shutil
import tempfile
from pathlib import Path
from time import monotonic

MIB = 1024 * 1024
MAX_PIECE_SIZE = 32 * MIB


def piece_window(file_offset, offset, size, piece_length, torrent_size):
    if min(file_offset, offset) < 0 or size <= 0 or not 0 < piece_length <= MAX_PIECE_SIZE:
        raise ValueError("Invalid or unsupported torrent piece window")
    begin = file_offset + offset
    end = begin + size
    if end > torrent_size:
        raise ValueError("Torrent window exceeds metadata size")
    first = begin // piece_length
    last = (end - 1) // piece_length
    staged = min(torrent_size, (last + 1) * piece_length) - first * piece_length
    return first, last, staged


def verified_window_bytes(handle, first, last, begin, end, piece_length):
    return sum(
        max(0, min(end, (piece + 1) * piece_length) - max(begin, piece * piece_length))
        for piece in range(first, last + 1) if handle.have_piece(piece)
    )


def _ram_stage_root():
    root = Path("/dev/shm")
    # Never assume that a directory called /dev/shm is actually RAM-backed.
    try:
        mounts = Path("/proc/self/mountinfo").read_text().splitlines()
        if root.is_dir() and any(
            line.split(" - ", 1)[0].split()[4] == str(root)
            and line.split(" - ", 1)[1].split()[0] == "tmpfs"
            for line in mounts if " - " in line
        ):
            return root
    except (OSError, IndexError):
        pass
    return None


def make_stage_directory(fallback_root, required):
    configured = os.environ.get("STORELIMITLESS_TORRENT_STAGE_ROOT")
    root = Path(configured).expanduser() if configured else _ram_stage_root()
    if root is None:
        root = Path(fallback_root)
    root.mkdir(parents=True, exist_ok=True)
    # Fail rather than silently staging the entire torrent on another volume.
    if shutil.disk_usage(root).free < required + MIB:
        raise OSError("Insufficient space for a bounded torrent window")
    stage = Path(tempfile.mkdtemp(prefix="sl-torrent-window-", dir=root))
    if required and os.name == "posix":
        # A filesystem that eagerly allocates sparse gaps could stage an entire
        # multi-GiB file. Check before handing any payload to the native engine.
        probe = stage / ".sparse-probe"
        try:
            with probe.open("wb") as stream:
                stream.seek(8 * MIB)
                stream.write(b"\0")
            if getattr(probe.stat(), "st_blocks", 0) * 512 > MIB:
                raise OSError("Torrent staging volume does not support sparse files")
        except BaseException:
            shutil.rmtree(stage, ignore_errors=True)
            raise
        finally:
            probe.unlink(missing_ok=True)
    return stage


def metadata_parameters(engine, link, stage):
    params = engine.parse_magnet_uri(link)
    flags = engine.torrent_flags
    params.save_path = str(stage.resolve())
    params.flags = (params.flags | flags.upload_mode | flags.default_dont_download) & ~flags.auto_managed & ~flags.paused
    return params


def window_parameters(engine, link, info, stage, priorities, peers):
    params = engine.parse_magnet_uri(link)
    flags = engine.torrent_flags
    params.ti = info
    params.save_path = str(stage.resolve())
    # Never let the default auto-manager resume a torrent before priorities
    # have been checked. No full-file allocation and no forged resume data.
    params.flags = (params.flags | flags.paused) & ~flags.auto_managed & ~flags.upload_mode & ~flags.default_dont_download
    params.storage_mode = engine.storage_mode_t.storage_mode_sparse
    for name in ("seed_mode", "no_verify_files"):
        flag = getattr(flags, name, None)
        if flag is not None:
            params.flags &= ~flag
    if hasattr(params, "piece_priorities"):
        params.piece_priorities = priorities
    if hasattr(params, "peers"):
        try:
            params.peers = peers
        except (TypeError, ValueError, RuntimeError):
            pass
    return params


class TorrentWindowReader:
    def __init__(self, engine, session, link, info, root, check_error):
        self.engine = engine
        self.session = session
        self.link = link
        self.info = info
        self.files = info.files()
        self.root = root
        self.check_error = check_error
        self.handle = None
        self.stage = None
        self.prepared = None
        self.retire_task = None
        self.peers = []
        self.piece_length = int(info.piece_length())
        self.torrent_size = int(info.total_size())
        self.piece_count = int(info.num_pieces())
        if not 0 < self.piece_length <= MAX_PIECE_SIZE:
            raise ValueError("Torrent piece size exceeds the bounded reader's 32 MiB limit")
        categories = engine.alert.category_t
        mask = int(session.get_settings()["alert_mask"])
        session.apply_settings({"alert_mask": mask | int(categories.storage_notification) | int(categories.error_notification)})
        options = getattr(engine, "options_t", None)
        self.delete_files = getattr(options, "delete_files", getattr(type(session), "delete_files", 1))

    async def _wait_alert(self, success, failure=None, timeout=30):
        deadline = monotonic() + timeout
        while monotonic() < deadline:
            for alert in self.session.pop_alerts():
                name = type(alert).__name__
                if name == failure:
                    raise OSError("Torrent window storage operation failed: " + str(alert))
                if name == success:
                    return
            await asyncio.sleep(.05)
        raise TimeoutError("Torrent window storage operation timed out: " + success)

    async def prepare(self, index, offset, size, on_download):
        if self.handle is not None or self.stage is not None or self.retire_task is not None:
            raise RuntimeError("Previous torrent window has not been retired")
        base = int(self.files.file_offset(index))
        first, last, staged = piece_window(base, offset, size, self.piece_length, self.torrent_size)
        if not 0 <= first <= last < self.piece_count:
            raise ValueError("Torrent piece indexes outside metadata")
        self.stage = make_stage_directory(self.root, staged)
        priorities = [0] * self.piece_count
        priorities[first:last + 1] = [7] * (last - first + 1)
        self.session.pop_alerts()
        self.handle = self.session.add_torrent(window_parameters(
            self.engine, self.link, self.info, self.stage, priorities, self.peers))
        handle = self.handle
        # Check effective priorities while paused. Fail closed on incompatible
        # bindings instead of allowing an uncontrolled full torrent download.
        handle.prioritize_pieces(priorities)
        deadline = monotonic() + 10
        while list(map(int, handle.get_piece_priorities())) != priorities:
            self.check_error(handle.status())
            if monotonic() >= deadline:
                raise RuntimeError("Could not install bounded torrent piece priorities")
            await asyncio.sleep(.05)
        handle.resume()
        for peer in self.peers:
            try:
                handle.connect_peer(peer)
            except (RuntimeError, TypeError, ValueError):
                pass
        last_progress = -1
        stalled_at = monotonic()
        next_space_check = 0.0
        while True:
            status = handle.status()
            self.check_error(status)
            if os.name == "posix" and monotonic() >= next_space_check:
                next_space_check = monotonic() + 1
                allocated = sum(p.stat().st_blocks * 512 for p in self.stage.rglob("*")
                                if p.is_file() and not p.is_symlink())
                if allocated > staged + MIB:
                    raise OSError("Native torrent storage exceeded its rolling-window allowance")
            verified = verified_window_bytes(handle, first, last, base + offset, base + offset + size, self.piece_length)
            on_download(verified, status)
            if verified == size:
                break
            if verified != last_progress:
                last_progress = verified
                stalled_at = monotonic()
            elif monotonic() - stalled_at > 600:
                raise TimeoutError("No verified progress in the current torrent window for 10 minutes")
            await asyncio.sleep(.1)
        # Verify cached writes have settled before opening the source range.
        handle.flush_cache()
        await self._wait_alert("cache_flushed_alert", "file_error_alert")
        self.prepared = (index, offset, size)

    async def take(self):
        if self.prepared is None or self.stage is None:
            raise RuntimeError("Torrent window is not ready")
        index, offset, size = self.prepared
        path = self.stage / str(self.files.file_path(index))
        if not path.resolve().is_relative_to(self.stage.resolve()) or path.is_symlink():
            raise ValueError("Unsafe torrent staging path")
        def read():
            with path.open("rb") as source:
                source.seek(offset)
                payload = source.read(size)
            if len(payload) != size:
                raise OSError("Verified torrent window returned a short read")
            return payload
        payload = await asyncio.to_thread(read)
        await self.retire()
        return payload

    async def _retire(self):
        if self.handle is not None:
            handle = self.handle
            try:
                connected = [peer.ip for peer in handle.get_peer_info()]
                self.peers = list(dict.fromkeys(tuple(peer) for peer in connected + self.peers))[:128]
            except (AttributeError, RuntimeError, TypeError):
                pass
            self.session.pop_alerts()
            self.session.remove_torrent(handle, self.delete_files)
            self.handle = None
            # Do not reuse or remove the directory while native disk jobs own it.
            await self._wait_alert("torrent_deleted_alert", "torrent_delete_failed_alert")
        if self.stage is not None:
            if self.stage.exists():
                await asyncio.to_thread(shutil.rmtree, self.stage)
            self.stage = None
        self.prepared = None

    async def retire(self):
        # Cancellation must not interrupt native deletion and then let another
        # window reuse its storage. Retain a failed task to fail closed.
        if self.retire_task is None:
            self.retire_task = asyncio.create_task(self._retire())
        task = self.retire_task
        try:
            await asyncio.shield(task)
        except asyncio.CancelledError:
            await task
            raise
        finally:
            if task.done() and not task.cancelled() and task.exception() is None:
                self.retire_task = None

    async def close(self):
        await self.retire()


async def stream_windowed_file(reader, index, size, chunk_size, send, on_download, on_ack):
    """One payload in flight; one native lookahead window, no whole-file staging."""
    if size < 0 or chunk_size <= 0:
        raise ValueError("Invalid file or storage chunk size")
    if size == 0:
        return []
    links = []
    offset = 0
    length = min(chunk_size, size)
    await reader.prepare(index, offset, length, lambda count, status: on_download(count, status))
    while offset < size:
        length = min(chunk_size, size - offset)
        payload = await reader.take()
        if len(payload) != length:
            raise OSError("Unexpected torrent part size")
        next_offset = offset + length
        part = len(links) + 1

        async def upload_current(data, part_number, end_offset):
            reference, url = await send(part_number, data)
            if not reference or not url:
                raise RuntimeError("Incomplete torrent storage acknowledgement")
            links.append((str(reference), str(url)))
            on_ack(end_offset)

        upload = asyncio.create_task(upload_current(payload, part, next_offset))
        del payload
        next_window = None
        try:
            if next_offset < size:
                next_length = min(chunk_size, size - next_offset)
                next_window = asyncio.create_task(reader.prepare(
                    index, next_offset, next_length,
                    lambda count, status, start=next_offset: on_download(start + count, status)))
                await asyncio.gather(upload, next_window)
            else:
                await upload
        finally:
            tasks = [task for task in (upload, next_window) if task is not None]
            for task in tasks:
                if not task.done():
                    task.cancel()
            await asyncio.gather(*tasks, return_exceptions=True)
        offset = next_offset
    return links
