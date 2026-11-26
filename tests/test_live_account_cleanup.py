"""Account deletion guards and ordering, with fake database/Redis boundaries."""
import base64
from contextlib import redirect_stdout, redirect_stderr
import io
import json
from pathlib import Path
import sys
from types import SimpleNamespace
import unittest
from unittest.mock import MagicMock, Mock, patch

from test_live_harness import live


class AccountCleanupTests(unittest.TestCase):
    def setUp(self):
        self.username = "sltest_primary"
        payload = base64.urlsafe_b64encode(json.dumps({"sub": self.username, "jti": "test-session"}).encode()).decode().rstrip("=")
        self.token = "header." + payload + ".signature"
        self.config = {"redis_url": "redis://localhost:6379"}
        self.db = MagicMock()
        self.cache = MagicMock()
        self.pipe = self.cache.pipeline.return_value.__enter__.return_value
        self.pipe.hget.side_effect = lambda key, field: {"username": self.username, "password": "hash"}[field]
        self.pipe.scard.return_value = 0
        self.proof = (True,)
        self.active = None
        self.directories = [(7, "/home", None)]
        self.files = [(".clipboard.json", 7)]
        self.row = ("hash", "Integration", "Test")
        self.db.execute.side_effect = self.execute
        pg = MagicMock()
        pg.connect.return_value.__enter__.return_value = self.db
        redis = MagicMock()
        redis.Redis.from_url.return_value.__enter__.return_value = self.cache
        scope = patch.dict(sys.modules, {"psycopg": pg, "redis": redis})
        scope.start()
        self.addCleanup(scope.stop)

    def execute(self, sql, params):
        result = Mock()
        if sql.startswith("SELECT password"):
            result.fetchone.return_value = self.row
        elif sql.startswith("SELECT revoked_at"):
            result.fetchone.return_value = self.proof
        elif sql.startswith("SELECT 1 FROM auth_sessions"):
            result.fetchone.return_value = self.active
        elif sql.startswith("SELECT id, path"):
            result.fetchall.return_value = self.directories
        elif sql.startswith("SELECT name, directory_id"):
            result.fetchall.return_value = self.files
        elif sql.startswith("DELETE FROM users"):
            result.fetchone.return_value = (self.username,)
        return result

    def cleanup(self):
        live.cleanup_created_account(self.config, "fixture-dsn", self.username, self.token)

    def assert_no_deletion(self):
        self.assertFalse(any(call.args[0].startswith("DELETE") for call in self.db.execute.call_args_list))
        self.pipe.delete.assert_not_called()
        self.db.commit.assert_not_called()

    def test_only_exact_test_account_and_cache_keys_deleted(self):
        self.cleanup()
        deletes = [c.args for c in self.db.execute.call_args_list if c.args[0].startswith("DELETE")]
        self.assertEqual([params for _, params in deletes], [(self.username, 7, ".clipboard.json"), (self.username, 7), (self.username,)])
        self.pipe.delete.assert_called_once_with("user:sltest_primary", "user:sltest_primary:directories", "user:sltest_primary:files", "upload:user:sltest_primary:jobs", "upload:user:sltest_primary:batches")
        self.db.commit.assert_called_once()

    def test_wrong_database_is_rejected(self):
        self.proof = None
        with self.assertRaisesRegex(live.CheckFailed, "revoked test session"):
            self.cleanup()
        self.assert_no_deletion()

    def test_active_session_prevents_deletion(self):
        self.active = (1,)
        with self.assertRaisesRegex(live.CheckFailed, "active session"):
            self.cleanup()
        self.assert_no_deletion()

    def test_unexpected_directory_prevents_deletion(self):
        self.directories.append((8, "/home/user-data", None))
        with self.assertRaisesRegex(live.CheckFailed, "remaining directories"):
            self.cleanup()
        self.assert_no_deletion()

    def test_unexpected_file_prevents_deletion(self):
        self.files.append(("user-data.bin", 7))
        with self.assertRaisesRegex(live.CheckFailed, "remaining files"):
            self.cleanup()
        self.assert_no_deletion()

    def test_wrong_redis_prevents_deletion(self):
        self.pipe.hget.side_effect = None
        self.pipe.hget.return_value = "other"
        with self.assertRaisesRegex(live.CheckFailed, "Redis account identity"):
            self.cleanup()
        self.assert_no_deletion()

    def test_queued_work_prevents_deletion(self):
        self.pipe.scard.return_value = 1
        with self.assertRaisesRegex(live.CheckFailed, "queued work"):
            self.cleanup()
        self.assert_no_deletion()

    def test_redis_failure_does_not_commit_database(self):
        self.pipe.execute.side_effect = RuntimeError("fixture failure")
        with self.assertRaises(RuntimeError):
            self.cleanup()
        self.db.commit.assert_not_called()
        self.assertIsNotNone(sys.modules["psycopg"].connect.return_value.__exit__.call_args.args[0])

    def test_ordinary_username_rejected(self):
        with self.assertRaisesRegex(live.CheckFailed, "Unsafe cleanup username"):
            live.cleanup_created_account(self.config, "fixture-dsn", "ordinary", self.token)
        self.assert_no_deletion()


class CleanupOrchestrationTests(unittest.TestCase):
    def run_main(self, created, failure=None, cleanup_failure=None):
        config = {"disposable": True, "api_url": "http://127.0.0.1:8000", "account": {"username": "sltest_primary", "password": "fixture"}}
        with patch.object(sys, "argv", ["live_checks.py", "discord"]), patch.object(live, "load_config", return_value=config), patch.object(live, "cleanup_dsn", return_value="fixture-dsn"), patch.object(live, "prepare_accounts", return_value=created), patch.object(live, "run_service", side_effect=failure), patch.object(live, "cleanup_created_account", side_effect=cleanup_failure) as cleanup, redirect_stdout(io.StringIO()), redirect_stderr(io.StringIO()):
            code = live.main()
        return code, cleanup

    def test_success_deletes_only_created_accounts(self):
        code, cleanup = self.run_main([("sltest_primary", "proof")])
        self.assertEqual(code, 0)
        self.assertEqual(cleanup.call_args.args[1:], ("fixture-dsn", "sltest_primary", "proof"))

    def test_reused_account_is_not_deleted(self):
        code, cleanup = self.run_main([])
        self.assertEqual(code, 0)
        cleanup.assert_not_called()

    def test_failed_live_check_retains_account(self):
        code, cleanup = self.run_main([("sltest_primary", "proof")], failure=live.CheckFailed("fixture"))
        self.assertEqual(code, 1)
        cleanup.assert_not_called()

    def test_failed_cleanup_blocks_release(self):
        code, cleanup = self.run_main([("sltest_primary", "proof")], cleanup_failure=live.CheckFailed("fixture"))
        self.assertEqual(code, 1)
        cleanup.assert_called_once()

    def test_local_database_url_loaded_only_when_no_override(self):
        with patch.object(Path, "is_file", return_value=True), patch.object(live.runpy, "run_path", return_value={"DATABASE_URL": "local-fixture"}) as read:
            self.assertEqual(live.cleanup_dsn({"cleanup_postgres_dsn": "explicit-fixture"}), "explicit-fixture")
            read.assert_not_called()
            self.assertEqual(live.cleanup_dsn({}), "local-fixture")
            self.assertTrue(read.call_args.args[0].endswith("core/utils/env.py"))
