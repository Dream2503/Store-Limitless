"""Tests for byte-delta transfer speed and ETA measurement."""

from __future__ import annotations

import unittest

from core.utils.progress import TransferRateTracker


class TransferRateTrackerTests(unittest.TestCase):
    """Verify stable rates, stale samples, unknown totals, and resets."""

    def test_rate_and_eta_use_elapsed_byte_delta(self) -> None:
        tracker = TransferRateTracker(
            window_seconds=2.0,
            min_sample_interval=0.25,
            stale_after_seconds=3.0,
        )

        self.assertEqual(tracker.sample(0, 1000, now=0.0), (0.0, None))
        self.assertEqual(tracker.sample(100, 1000, now=0.1), (0.0, None))
        speed, eta = tracker.sample(350, 1000, now=0.35)

        self.assertAlmostEqual(speed, 1000.0)
        self.assertAlmostEqual(eta or 0.0, 0.65)

        speed, eta = tracker.sample(600, 1000, now=0.6)
        self.assertAlmostEqual(speed, 1000.0)
        self.assertAlmostEqual(eta or 0.0, 0.4)

    def test_unknown_total_reports_speed_without_eta(self) -> None:
        tracker = TransferRateTracker(min_sample_interval=0.25)

        tracker.sample(0, 0, now=0.0)
        tracker.sample(100, 0, now=0.1)
        speed, eta = tracker.sample(600, 0, now=0.6)

        self.assertAlmostEqual(speed, 1000.0)
        self.assertIsNone(eta)

    def test_stale_transfer_drops_rate_and_eta(self) -> None:
        tracker = TransferRateTracker(
            min_sample_interval=0.25,
            stale_after_seconds=2.0,
        )

        tracker.sample(0, 1000, now=0.0)
        tracker.sample(100, 1000, now=0.5)
        speed, eta = tracker.sample(100, 1000, now=2.6)

        self.assertEqual(speed, 0.0)
        self.assertIsNone(eta)

    def test_first_bytes_after_long_initial_wait_start_a_fresh_window(self) -> None:
        tracker = TransferRateTracker(
            min_sample_interval=0.25,
            stale_after_seconds=2.0,
        )

        tracker.sample(0, 1000, now=0.0)
        speed, eta = tracker.sample(500, 1000, now=10.0)

        self.assertEqual(speed, 0.0)
        self.assertIsNone(eta)

        speed, eta = tracker.sample(750, 1000, now=10.5)
        self.assertAlmostEqual(speed, 500.0)
        self.assertAlmostEqual(eta or 0.0, 0.5)

    def test_resumed_transfer_does_not_average_over_idle_gap(self) -> None:
        tracker = TransferRateTracker(
            min_sample_interval=0.25,
            stale_after_seconds=2.0,
        )

        tracker.sample(0, 1000, now=0.0)
        tracker.sample(250, 1000, now=0.5)
        speed, eta = tracker.sample(250, 1000, now=3.0)

        self.assertEqual(speed, 0.0)
        self.assertIsNone(eta)

        speed, eta = tracker.sample(500, 1000, now=3.1)
        self.assertEqual(speed, 0.0)
        self.assertIsNone(eta)

        speed, eta = tracker.sample(750, 1000, now=3.6)
        self.assertAlmostEqual(speed, 500.0)
        self.assertAlmostEqual(eta or 0.0, 0.5)

    def test_completed_transfer_clears_rate_and_eta(self) -> None:
        tracker = TransferRateTracker(min_sample_interval=0.25)

        tracker.sample(0, 1000, now=0.0)
        tracker.sample(500, 1000, now=0.5)
        speed, eta = tracker.sample(1000, 1000, now=1.0)

        self.assertEqual(speed, 0.0)
        self.assertIsNone(eta)

    def test_counter_reset_does_not_create_negative_speed(self) -> None:
        tracker = TransferRateTracker(min_sample_interval=0.25)

        tracker.sample(0, 1000, now=0.0)
        tracker.sample(500, 1000, now=0.5)
        speed, eta = tracker.sample(100, 1000, now=0.75)

        self.assertEqual(speed, 0.0)
        self.assertIsNone(eta)


if __name__ == "__main__":
    unittest.main()
