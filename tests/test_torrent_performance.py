"""Mock tests need no network, Discord or database; optional local binding smoke test."""
import unittest
from types import SimpleNamespace
from unittest.mock import patch

from core.utils.torrent_performance import (
    MIB, DISK_QUEUE_FLOOR, TorrentPerformanceMonitor,
    create_torrent_session, torrent_performance_settings,
)


class FakeSession:
    def __init__(self, settings, disk_queue):
        self.settings = dict(settings, max_queued_disk_bytes=disk_queue, alert_mask=1)
        self.alerts = []
    def get_settings(self):
        return dict(self.settings)
    def apply_settings(self, changes):
        self.settings.update(changes)
    def pop_alerts(self):
        alerts, self.alerts = self.alerts, []
        return alerts


def engine(queue):
    return SimpleNamespace(
        session=lambda settings: FakeSession(settings, queue),
        alert=SimpleNamespace(category_t=SimpleNamespace(performance_warning=512)),
    )


class TorrentPerformanceTests(unittest.TestCase):
    def test_fast_profile_is_unlimited_and_bounded(self):
        settings = torrent_performance_settings(profile="fast")
        self.assertEqual(settings["download_rate_limit"], 0)
        self.assertEqual(settings["connections_limit"], 320)
        self.assertEqual(settings["max_out_request_queue"], 1024)
        self.assertEqual(settings["request_queue_time"], 5)
        self.assertTrue(settings["enable_dht"])

    def test_balanced_and_metadata_discovery_profiles(self):
        baseline = torrent_performance_settings(profile="balanced")
        self.assertNotIn("connections_limit", baseline)
        metadata = torrent_performance_settings(metadata_only=True, profile="fast")
        self.assertEqual(metadata["connections_limit"], 160)
        self.assertTrue(metadata["announce_to_all_trackers"])
        self.assertTrue(metadata["announce_to_all_tiers"])
        self.assertNotIn("max_out_request_queue", metadata)
        with patch.dict("os.environ", {"STORELIMITLESS_TORRENT_PROFILE": "balanced"}):
            self.assertEqual(torrent_performance_settings(), baseline)

    def test_disk_queue_increased_only_if_small(self):
        old = create_torrent_session(engine(MIB), profile="fast")
        new = create_torrent_session(engine(100 * MIB), profile="fast")
        self.assertEqual(old.settings["max_queued_disk_bytes"], DISK_QUEUE_FLOOR)
        self.assertEqual(new.settings["max_queued_disk_bytes"], 100 * MIB)
        self.assertEqual(old.settings["alert_mask"], 513)

    def test_optional_binding_apis_are_not_required(self):
        minimal = SimpleNamespace(session=lambda settings: SimpleNamespace(settings=settings))
        self.assertEqual(create_torrent_session(minimal, profile="fast").settings["download_rate_limit"], 0)
        without_alerts = SimpleNamespace(session=lambda settings: FakeSession(settings, MIB))
        self.assertEqual(create_torrent_session(without_alerts, profile="fast").settings["max_queued_disk_bytes"], DISK_QUEUE_FLOOR)

    def test_real_binding_if_installed(self):
        # No magnet, trackers, downloads or external network: initialize the
        # installed engine with loopback-only discovery disabled.
        try:
            import libtorrent
        except ImportError:
            self.skipTest("libtorrent is not installed")
        def local_session(settings):
            return libtorrent.session(dict(settings, listen_interfaces="127.0.0.1:0",
                                          enable_dht=False, enable_lsd=False,
                                          enable_upnp=False, enable_natpmp=False))
        real = SimpleNamespace(session=local_session, alert=libtorrent.alert)
        session = create_torrent_session(real, profile="fast")
        settings = session.get_settings()
        self.assertEqual(settings["download_rate_limit"], 0)
        self.assertEqual(settings["connections_limit"], 320)
        self.assertEqual(settings["max_out_request_queue"], 1024)
        self.assertGreaterEqual(settings["max_queued_disk_bytes"], DISK_QUEUE_FLOOR)

    def test_diagnostics_report_separate_rates_and_warning_codes(self):
        now = [0.0]
        monitor = TorrentPerformanceMonitor(clock=lambda: now[0])
        session = FakeSession({}, MIB)
        warning = type("performance_alert", (), {"warning_code": 0})()
        session.alerts.append(warning)
        status = SimpleNamespace(download_payload_rate=12*MIB, upload_payload_rate=MIB,
                                 num_peers=30, num_seeds=10)
        self.assertIsNone(monitor.sample(session, status, 4*MIB, 5*MIB))
        now[0] = 15
        result = monitor.sample(session, status, 4*MIB, 5*MIB)
        for value in ("native=12.00 MiB/s", "selected=4.00 MiB/s", "Discord=5.00 MiB/s",
                      "peer_upload=1.00 MiB/s", "peers=30", "seeds=10", "warnings=disk_queue"):
            self.assertIn(value, result)
        self.assertIsNone(monitor.sample(session, status, 4*MIB, 5*MIB))


if __name__ == "__main__":
    unittest.main()
