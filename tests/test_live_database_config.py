"""Database defaults are resolved only in validated live runs, without real secrets."""
from contextlib import redirect_stderr, redirect_stdout
import io
from pathlib import Path
import sys
import unittest
from unittest.mock import Mock, patch

from test_live_harness import live


class DatabaseConfigTests(unittest.TestCase):
    def test_defaults_use_local_database_and_redis(self):
        config = {}
        with patch.object(Path, "is_file", return_value=True), patch.object(live.runpy, "run_path", return_value={"DATABASE_URL": "local-test-dsn"}) as read:
            self.assertEqual(live.resolve_database_settings(config), "local-test-dsn")
        self.assertEqual(config, {"postgres_dsn": "local-test-dsn", "redis_url": "redis://localhost:6379"})
        read.assert_called_once()
        self.assertTrue(read.call_args.args[0].endswith("core/utils/env.py"))

    def test_explicit_overrides_are_preserved(self):
        config = {"cleanup_postgres_dsn": "write-test-dsn", "postgres_dsn": "read-test-dsn", "redis_url": "redis://localhost:6380"}
        with patch.object(live.runpy, "run_path") as read:
            self.assertEqual(live.resolve_database_settings(config), "write-test-dsn")
        read.assert_not_called()
        self.assertEqual(config["postgres_dsn"], "read-test-dsn")
        self.assertEqual(config["redis_url"], "redis://localhost:6380")

    def test_cleanup_override_also_supplies_missing_read_dsn(self):
        config = {"cleanup_postgres_dsn": "write-test-dsn"}
        with patch.object(live.runpy, "run_path") as read:
            self.assertEqual(live.resolve_database_settings(config), "write-test-dsn")
        read.assert_not_called()
        self.assertEqual(config["postgres_dsn"], "write-test-dsn")
        self.assertEqual(config["redis_url"], "redis://localhost:6379")

    def test_invalid_explicit_connection_settings_fail(self):
        for key in ("postgres_dsn", "redis_url"):
            for value in (None, "", "  ", 123):
                with self.subTest(key=key, value=value), self.assertRaisesRegex(live.CheckFailed, f"Invalid {key}"), patch.object(live, "cleanup_dsn", return_value="fixture-dsn"):
                    live.resolve_database_settings({key: value})

    def test_database_main_passes_resolved_settings_to_service_and_cleanup(self):
        config = {"disposable": True, "api_url": "http://127.0.0.1:8000", "account": {"username": "sltest_primary", "password": "fixture"}, "other_account": {"username": "sltest_other", "password": "other-fixture"}}
        created = [("sltest_primary", "proof")]
        with patch.dict(sys.modules, {"psycopg": Mock(), "redis": Mock()}), patch.object(sys, "argv", ["live_checks.py", "database"]), patch.object(live, "load_config", return_value=config), patch.object(live, "cleanup_dsn", return_value="local-test-dsn") as resolve, patch.object(live, "prepare_accounts", return_value=created), patch.object(live, "run_service") as service, patch.object(live, "cleanup_created_account") as cleanup, redirect_stdout(io.StringIO()) as output, redirect_stderr(io.StringIO()):
            self.assertEqual(live.main(), 0)
        resolve.assert_called_once()
        service.assert_called_once_with(config, "database")
        cleanup.assert_called_once_with(config, "local-test-dsn", "sltest_primary", "proof")
        self.assertEqual(config["postgres_dsn"], "local-test-dsn")
        self.assertEqual(config["redis_url"], "redis://localhost:6379")
        self.assertNotIn("local-test-dsn", output.getvalue())

    def test_invalid_api_or_device_mode_does_not_load_database_credentials(self):
        for mode, config, expected in (("discord", {"disposable": True, "api_url": "https://example.invalid"}, 1), ("device", {"disposable": True}, 0)):
            with self.subTest(mode=mode), patch.object(sys, "argv", ["live_checks.py", mode]), patch.object(live, "load_config", return_value=config), patch.object(live, "cleanup_dsn") as read, patch.object(live, "device_check"), redirect_stdout(io.StringIO()), redirect_stderr(io.StringIO()):
                self.assertEqual(live.main(), expected)
                read.assert_not_called()

    def test_missing_local_database_fails_before_registration(self):
        config = {"disposable": True, "api_url": "http://127.0.0.1:8000", "account": {"username": "sltest_primary", "password": "fixture"}}
        with patch.object(sys, "argv", ["live_checks.py", "discord"]), patch.object(live, "load_config", return_value=config), patch.object(Path, "is_file", return_value=False), patch.object(live, "prepare_accounts") as prepare, redirect_stdout(io.StringIO()), redirect_stderr(io.StringIO()) as output:
            self.assertEqual(live.main(), 1)
        prepare.assert_not_called()
        self.assertIn("Account cleanup requires local core/utils/env.py", output.getvalue())
