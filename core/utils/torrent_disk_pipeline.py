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

    def take(self, have_piece, capacity, scan_limit=512):
        ready = []
        checked = {}
        def verified(index):
            if index not in checked:
                checked[index] = bool(have_piece(index))
            return checked[index]
        for _ in range(min(len(self.pending), scan_limit)):
            if len(ready) >= capacity:
                break
            part = self.pending.popleft()
            if all(verified(index) for index in range(part.first_piece, part.last_piece + 1)):
                ready.append(part)
            else:
                self.pending.append(part)
        return ready
