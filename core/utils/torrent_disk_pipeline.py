"""Schedule verified disk-backed torrent parts across all selected files.

The scheduler is independent of libtorrent and Discord for regression testing.
One torrent owns the outer FIFO lease; the part limit is shared by every file.
"""
from collections import deque
from dataclasses import dataclass


@dataclass(frozen=True)
class Part:
    file_index: int
    number: int
    offset: int
    size: int
    first_piece: int
    last_piece: int


class ReadyParts:
    def __init__(self, files, chunk_size, piece_length):
        if chunk_size <= 0 or piece_length <= 0:
            raise ValueError("Invalid torrent chunk or piece size")
        self.pending = deque()
        for index, offset, size in files:
            if offset < 0 or size < 0:
                raise ValueError("Invalid torrent file range")
            for start in range(0, size, chunk_size):
                length = min(chunk_size, size - start)
                self.pending.append(Part(index, start // chunk_size + 1, start, length,
                                         (offset + start) // piece_length,
                                         (offset + start + length - 1) // piece_length))
        # Interleave files rather than allowing the first large file to
        # monopolize the ready queue.
        self.pending = deque(sorted(self.pending, key=lambda part: (part.number, part.file_index)))
        self.completed_pending = deque()
        self.completed_files = frozenset()

    def _promote(self, completed_files):
        """Move finished files to the front without waiting for missing parts elsewhere."""
        completed_files = frozenset(completed_files)
        if completed_files == self.completed_files:
            return
        pending = list(self.completed_pending) + list(self.pending)
        self.completed_pending = deque(sorted(
            (part for part in pending if part.file_index in completed_files),
            key=lambda part: (part.number, part.file_index)))
        self.pending = deque(part for part in pending if part.file_index not in completed_files)
        self.completed_files = completed_files

    def take(self, have_piece, capacity, scan_limit=512, *, completed_files=()):
        if capacity <= 0:
            return []
        self._promote(completed_files)
        ready = []
        checked = {}
        def verified(index):
            if index not in checked:
                checked[index] = bool(have_piece(index))
            return checked[index]
        # A finished file receives the next free workers, but in-flight
        # requests are never preempted. Recheck even promoted pieces; native
        # availability may change between progress and scheduling snapshots.
        for queue in (self.completed_pending, self.pending):
            for _ in range(min(len(queue), scan_limit)):
                if len(ready) >= capacity:
                    break
                part = queue.popleft()
                if all(verified(index) for index in range(part.first_piece, part.last_piece + 1)):
                    ready.append(part)
                else:
                    queue.append(part)
            if len(ready) >= capacity:
                break
        return ready
