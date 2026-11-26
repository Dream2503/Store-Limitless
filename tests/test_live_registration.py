"""Account provisioning regressions using a loopback HTTP fixture, not real users."""
from contextlib import redirect_stderr, redirect_stdout
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
import io
import json
import sys
import threading
import unittest
from unittest.mock import patch

from test_live_harness import live


class RegistrationTests(unittest.TestCase):
    def setUp(self):
        self.account = {"username": "sltest_primary", "password": "fixture-only"}
        self.other = {"username": "sltest_other", "password": "other-fixture-only"}
        self.users = {}
        self.calls = []
        self.login_error = None
        self.register_error = None
        self.race = False
        self.wrong_identity = False
        self.refuse_new_login = False
        fixture = self

        class Handler(BaseHTTPRequestHandler):
            def log_message(self, *args):
                pass

            def do_POST(self):
                data = json.loads(self.rfile.read(int(self.headers.get("Content-Length", 0))) or b"{}")
                fixture.calls.append((self.path, data, self.headers.get("Authorization")))
                username = data.get("username")
                if self.path == "/auth/login":
                    if fixture.login_error:
                        status, result = fixture.login_error, {"detail": "unavailable"}
                    elif fixture.users.get(username) == data.get("password") and username in fixture.users and not fixture.refuse_new_login:
                        status, result = 200, [{"access_token": "fixture-token"}, {"username": "wrong" if fixture.wrong_identity else username}, {"path": "/home"}]
                    else:
                        status, result = 401, {"detail": "Invalid username or password"}
                elif self.path == "/auth/register":
                    if fixture.register_error:
                        status, result = fixture.register_error
                    elif username in fixture.users or fixture.race:
                        if fixture.race:
                            fixture.users[username] = data["password"]
                        status, result = 400, {"detail": "Username already registered"}
                    elif data.get("first_name") == "Integration" and data.get("last_name") == "Test":
                        fixture.users[username] = data["password"]
                        status, result = 200, {"message": "User registered successfully"}
                    else:
                        status, result = 400, {"detail": "Invalid name"}
                elif self.path == "/auth/logout":
                    status, result = (200, {"message": "Signed out"}) if self.headers.get("Authorization") == "Bearer fixture-token" else (401, {})
                else:
                    status, result = 404, {}
                body = json.dumps(result).encode()
                self.send_response(status)
                self.send_header("Content-Type", "application/json")
                self.send_header("Content-Length", str(len(body)))
                self.end_headers()
                self.wfile.write(body)

        server = ThreadingHTTPServer(("127.0.0.1", 0), Handler)
        thread = threading.Thread(target=server.serve_forever, kwargs={"poll_interval": 0.02}, daemon=True)
        thread.start()
        self.addCleanup(server.server_close)
        self.addCleanup(thread.join, 2)
        self.addCleanup(server.shutdown)
        self.config = {"api_url": f"http://127.0.0.1:{server.server_port}", "disposable": True,
                       "account": self.account, "other_account": self.other}
        self.api = live.API(self.config)
        self.addCleanup(self.api.session.close)

    def paths(self):
        return [path for path, _, _ in self.calls]

    def test_missing_account_is_registered_then_authenticated(self):
        self.assertTrue(self.api.ensure_account(self.account))
        self.assertEqual(self.api.token, "fixture-token")
        self.assertEqual(self.paths(), ["/auth/login", "/auth/register", "/auth/login"])
        self.assertEqual(self.calls[1][1], {**self.account, "first_name": "Integration", "last_name": "Test"})
        self.assertIsNone(self.calls[1][2])

    def test_existing_account_is_reused_without_registration(self):
        self.users[self.account["username"]] = self.account["password"]
        self.assertFalse(self.api.ensure_account(self.account))
        self.assertEqual(self.paths(), ["/auth/login"])

    def test_concurrent_registration_duplicate_is_reused(self):
        self.race = True
        self.assertFalse(self.api.ensure_account(self.account))
        self.assertEqual(self.paths(), ["/auth/login", "/auth/register", "/auth/login"])

    def test_wrong_existing_password_fails_without_changing_user(self):
        self.users[self.account["username"]] = "existing-password"
        with self.assertRaisesRegex(live.CheckFailed, "Existing passwords are not changed"):
            self.api.ensure_account(self.account)
        self.assertIsNone(self.api.token)
        self.assertEqual(self.users[self.account["username"]], "existing-password")
        self.assertEqual(self.paths(), ["/auth/login", "/auth/register", "/auth/login"])

    def test_server_error_never_triggers_registration(self):
        self.login_error = 503
        with self.assertRaises(live.HTTPStatusFailed) as error:
            self.api.ensure_account(self.account)
        self.assertEqual(error.exception.status, 503)
        self.assertEqual(self.paths(), ["/auth/login"])

    def test_unrelated_registration_rejection_is_not_duplicate(self):
        self.register_error = (400, {"detail": "Invalid name"})
        with self.assertRaisesRegex(live.CheckFailed, "registration was rejected"):
            self.api.ensure_account(self.account)
        self.assertEqual(self.paths(), ["/auth/login", "/auth/register"])

    def test_successful_registration_requires_successful_login(self):
        self.refuse_new_login = True
        with self.assertRaisesRegex(live.CheckFailed, "credentials rejected"):
            self.api.ensure_account(self.account)
        self.assertIsNone(self.api.token)

    def test_mismatched_login_identity_is_not_accepted(self):
        self.users[self.account["username"]] = self.account["password"]
        self.wrong_identity = True
        with self.assertRaisesRegex(live.CheckFailed, "unexpected account"):
            self.api.ensure_account(self.account)
        self.assertEqual(self.paths(), ["/auth/login"])
        self.assertIsNone(self.api.token)

    def test_preflight_registers_both_accounts_and_reuses_on_next_run(self):
        with redirect_stdout(io.StringIO()) as output:
            live.prepare_accounts(self.config, ("discord", "database"))
            live.prepare_accounts(self.config, ("discord", "database"))
        self.assertEqual(set(self.users), {self.account["username"], self.other["username"]})
        self.assertEqual(self.paths().count("/auth/register"), 2)
        self.assertEqual(self.paths().count("/auth/logout"), 4)
        self.assertIn("other_account registered", output.getvalue())
        self.assertIn("other_account reused", output.getvalue())
        self.assertNotIn(self.account["password"], output.getvalue())
        self.assertNotIn("fixture-token", output.getvalue())

    def test_single_service_only_prepares_primary_account(self):
        with redirect_stdout(io.StringIO()):
            live.prepare_accounts(self.config, ("discord",))
        self.assertEqual(set(self.users), {self.account["username"]})
        self.assertEqual(self.paths().count("/auth/logout"), 1)

    def test_failed_preflight_prevents_all_service_checks(self):
        with patch.object(sys, "argv", ["live_checks.py", "discord"]), patch.object(live, "load_config", return_value=self.config), patch.object(live, "cleanup_dsn", return_value="fixture-dsn"), patch.object(live, "prepare_accounts", side_effect=live.CheckFailed("fixture failure")), patch.object(live, "run_service") as run, redirect_stderr(io.StringIO()) as output:
            self.assertEqual(live.main(), 1)
        run.assert_not_called()
        self.assertIn("Test account setup failed", output.getvalue())

    def test_invalid_config_prevents_registration_and_service_checks(self):
        config = {**self.config, "account": {"username": "ordinary", "password": "fixture"}}
        with patch.object(sys, "argv", ["live_checks.py", "discord"]), patch.object(live, "load_config", return_value=config), patch.object(live, "prepare_accounts") as prepare, patch.object(live, "run_service") as run, redirect_stderr(io.StringIO()):
            self.assertEqual(live.main(), 1)
        prepare.assert_not_called()
        run.assert_not_called()
