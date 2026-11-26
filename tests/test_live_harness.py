"""Test the opt-in harness without accessing real accounts or services."""
import importlib.util
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
import json
from pathlib import Path
import threading
import unittest
from unittest.mock import Mock, patch

spec = importlib.util.spec_from_file_location("live_checks", Path(__file__).parent / "integration/live_checks.py")
live = importlib.util.module_from_spec(spec)
spec.loader.exec_module(live)


class HarnessTests(unittest.TestCase):
    def config(self):
        return {"api_url": "http://127.0.0.1:8000", "account": {"username": "sltest_one", "password": "fake"}, "fixtures": {"drive": {"url": "https://drive.google.com/file/d/example/view", "sha256": {"a.bin": live.digest(b"abc")}}}}

    def test_validation_rejects_production_hosts_and_accounts(self):
        config = self.config()
        live.validate(config, ("drive",))
        for url in ("https://example.com", "http://127.0.0.1.evil.test", "http://name@localhost", "http://localhost/api"):
            with self.subTest(url=url), self.assertRaises(live.CheckFailed):
                live.validate({**config, "api_url": url}, ("discord",))
        config["account"]["username"] = "ordinary_user"
        with self.assertRaises(live.CheckFailed):
            live.validate(config, ("discord",))

    def test_fixture_validation_rejects_missing_and_unsafe_expected_paths(self):
        config = self.config()
        with self.assertRaises(live.CheckFailed):
            live.validate(config, ("youtube",))
        config["fixtures"]["drive"]["sha256"] = {"../escape": live.digest(b"abc")}
        with self.assertRaises(live.CheckFailed):
            live.validate(config, ("drive",))

    def test_fixture_verifies_inventory_and_bytes(self):
        api = Mock()
        api.call.return_value = {"job_id": "test-job"}
        api.download.return_value = b"abc"
        w = live.Workspace(api, self.config())
        w.finish = Mock()
        w.files = Mock(return_value={"a.bin": {"id": 1}})
        w.import_fixture("drive")
        w.finish.assert_called_once_with("test-job")
        api.download.assert_called_once_with(1)
        api.download.return_value = b"bad"
        with self.assertRaises(live.CheckFailed):
            w.import_fixture("drive")
        w.files.return_value["unexpected"] = {"id": 2}
        with self.assertRaises(live.CheckFailed):
            w.import_fixture("drive")

    def test_active_job_cleanup_requests_cancel_without_deleting_folder(self):
        api = Mock()
        api.call.return_value = {"status": "uploading"}
        w = live.Workspace(api, self.config())
        w.folder_id = 1
        w.jobs.add("active")
        with self.assertRaises(live.CheckFailed):
            w.cleanup()
        api.call.assert_any_call("POST", "/auth/upload-jobs/active/cancel")
        self.assertFalse(any(c.args[0] == "DELETE" for c in api.call.call_args_list))

    def test_http_client_uses_real_loopback_and_rejects_redirect_and_oversize(self):
        seen = []
        class Handler(BaseHTTPRequestHandler):
            def log_message(self, *args):
                pass
            def do_GET(self):
                seen.append((self.path, self.headers.get("Authorization")))
                if self.path == "/redirect":
                    self.send_response(302)
                    self.send_header("Location", "/data")
                    self.end_headers()
                    return
                body = b"abc"
                self.send_response(200)
                self.send_header("Content-Length", str(len(body)))
                self.end_headers()
                self.wfile.write(body)
        server = ThreadingHTTPServer(("127.0.0.1", 0), Handler)
        thread = threading.Thread(target=server.serve_forever, daemon=True)
        thread.start()
        self.addCleanup(server.server_close)
        self.addCleanup(thread.join, 2)  # shutdown executes first (LIFO)
        self.addCleanup(server.shutdown)
        api = live.API({"api_url": f"http://127.0.0.1:{server.server_port}"})
        self.addCleanup(api.session.close)
        api.token = "fake-token"
        self.assertEqual(api.call("GET", "/data", binary=True)[0], b"abc")
        with self.assertRaises(live.CheckFailed):
            api.call("GET", "/redirect", binary=True)
        self.assertEqual(seen, [("/data", "Bearer fake-token"), ("/redirect", "Bearer fake-token")])
        with patch.object(live, "LIMIT", 2), self.assertRaises(live.CheckFailed):
            api.call("GET", "/data", binary=True)

    def test_device_check_rejects_emulator(self):
        outputs = [Mock(returncode=0, stdout="device"), Mock(returncode=0, stdout="1")]
        with patch.object(live.subprocess, "run", side_effect=outputs), self.assertRaises(live.CheckFailed):
            live.device_check({"adb_serial": "test-device"})
