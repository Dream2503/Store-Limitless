import unittest
from core.utils.torrent_disk_pipeline import ReadyParts


class ReadyPartsTests(unittest.TestCase):
    def test_later_parts_and_other_files_do_not_wait_for_first_part(self):
        scheduler = ReadyParts([(0, 0, 30), (1, 30, 20)], 10, 5)
        have = {2, 3, 6, 7, 8, 9}
        ready = scheduler.take(have.__contains__, 2)
        self.assertEqual([(p.file_index, p.number) for p in ready], [(1, 1), (0, 2)])
        ready = scheduler.take(have.__contains__, 2)
        self.assertEqual([(p.file_index, p.number) for p in ready], [(1, 2)])
        have.update(range(10))
        self.assertEqual(sorted((p.file_index, p.number) for p in scheduler.take(have.__contains__, 4)), [(0, 1), (0, 3)])
        self.assertFalse(scheduler.pending)

    def test_shared_capacity_and_exact_short_part(self):
        scheduler = ReadyParts([(0, 3, 12), (1, 15, 9), (2, 24, 0)], 10, 4)
        ready = scheduler.take(lambda _: True, 1)
        self.assertEqual(len(ready), 1)
        self.assertEqual((ready[0].first_piece, ready[0].last_piece), (0, 3))
        ready = scheduler.take(lambda _: True, 4)
        self.assertEqual([(p.file_index, p.number, p.size) for p in ready], [(1, 1, 9), (0, 2, 2)])
        self.assertFalse(scheduler.pending)

    def test_missing_boundary_piece_blocks_part_and_scan_rotates(self):
        scheduler = ReadyParts([(0, 3, 20)], 10, 4)
        self.assertEqual(scheduler.take(lambda n: n != 3, 1, scan_limit=1), [])
        self.assertEqual(scheduler.take(lambda n: n != 3, 1, scan_limit=1), [])
        self.assertEqual(len(scheduler.take(lambda _: True, 4)), 2)


    def test_completed_files_get_next_free_workers(self):
        scheduler = ReadyParts([(0, 0, 100), (1, 100, 20), (2, 120, 10)], 10, 5)
        ready = scheduler.take(lambda _: True, 3, completed_files={1, 2})
        self.assertEqual([(p.file_index, p.number) for p in ready], [(1, 1), (2, 1), (1, 2)])
        self.assertEqual(len(scheduler.pending), 10)
        self.assertFalse(scheduler.completed_pending)
        self.assertEqual(len(scheduler.take(lambda _: True, 4, completed_files={1, 2})), 4)

    def test_new_completion_bypasses_scan_limit_and_still_verifies(self):
        scheduler = ReadyParts([(0, 0, 10000), (1, 10000, 5)], 10, 5)
        self.assertEqual(scheduler.take(lambda _: False, 1, scan_limit=1), [])
        ready = scheduler.take(lambda n: n == 2000, 1, scan_limit=1, completed_files={1})
        self.assertEqual([(p.file_index, p.size) for p in ready], [(1, 5)])
        scheduler = ReadyParts([(0, 0, 10), (1, 10, 10)], 10, 5)
        ready = scheduler.take(lambda n: n < 2, 1, completed_files={1})
        self.assertEqual([p.file_index for p in ready], [0])
        self.assertEqual(len(scheduler.completed_pending), 1)

    def test_completion_regression_returns_part_to_normal_queue(self):
        scheduler = ReadyParts([(0, 0, 10), (1, 10, 10)], 10, 5)
        self.assertEqual(scheduler.take(lambda _: False, 1, completed_files={1}), [])
        self.assertEqual(len(scheduler.completed_pending), 1)
        self.assertEqual(scheduler.take(lambda _: False, 1, completed_files=set()), [])
        self.assertFalse(scheduler.completed_pending)
        self.assertEqual(len(scheduler.pending), 2)


if __name__ == "__main__":
    unittest.main()
