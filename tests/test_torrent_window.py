import asyncio
import unittest
from core.utils.torrent_window import MIB, piece_window, stream_windowed_file

class WindowTests(unittest.IsolatedAsyncioTestCase):
    def test_piece_bounds(self):
        self.assertEqual(piece_window(3, 0, 10, 4, 100), (0, 3, 16))
        self.assertEqual(piece_window(0, 10, 10, 4, 20), (2, 4, 12))
        self.assertEqual(piece_window(0, 0, 10*MIB, 16*MIB, 50*MIB), (0, 0, 16*MIB))
        with self.assertRaises(ValueError):
            piece_window(0, 90, 20, 4, 100)

    async def test_overlap_and_exact_ack(self):
        uploading = asyncio.Event()
        next_prepared = asyncio.Event()
        downloaded, acked, requests = [], [], []
        class Reader:
            pending = None
            async def prepare(self, index, offset, size, callback):
                self.pending = bytes([offset]) * size
                requests.append((offset,size))
                if offset == 10:
                    await uploading.wait()
                    next_prepared.set()
                callback(size, None)
            async def take(self):
                payload, self.pending = self.pending, None
                return payload
        async def send(index, data):
            if index == 1:
                uploading.set()
                await next_prepared.wait()
                self.assertEqual(acked, [])
            return str(index), "https://example.test/" + str(index)
        links = await asyncio.wait_for(stream_windowed_file(
            Reader(), 0, 23, 10, send, lambda n,_:downloaded.append(n), acked.append), 2)
        self.assertEqual(requests, [(0,10),(10,10),(20,3)])
        self.assertEqual(downloaded, [10,20,23])
        self.assertEqual(acked, [10,20,23])
        self.assertEqual([part[0] for part in links], ["1","2","3"])

    async def test_failed_ack_never_advances(self):
        class Reader:
            async def prepare(self, index, offset, size, callback):
                callback(size, None)
            async def take(self): return b"1234"
        async def send(index, data): return "", ""
        acked = []
        with self.assertRaises(RuntimeError):
            await stream_windowed_file(Reader(), 0, 4, 4, send, lambda *_:None, acked.append)
        self.assertEqual(acked, [])

if __name__ == "__main__":
    unittest.main()
