"""Menu state, selective gate dispatch, and keyboard navigation."""
from contextlib import redirect_stderr, redirect_stdout
import importlib.util
import io
import os
from pathlib import Path
import subprocess
import sys
import unittest
from unittest.mock import patch

from test_live_harness import live
import test_release_gate

ROOT = Path(__file__).resolve().parents[1]
spec = importlib.util.spec_from_file_location("test_menu_ui", ROOT / "scripts/tools/test_menu.py")
menu = importlib.util.module_from_spec(spec)
spec.loader.exec_module(menu)


class MenuStateTests(unittest.TestCase):
    def activate(self, state, key):
        state.cursor = next(i for i, row in enumerate(menu.ROWS) if row[0] == key)
        return state.activate()

    def test_defaults_are_offline_only(self):
        state = menu.Selection()
        self.assertEqual(state.selected, menu.OFFLINE)
        self.assertTrue(state.arguments()[0].startswith("--select="))
        self.assertNotIn("discord", state.arguments()[0])

    def test_toggle_and_run_selected(self):
        state = menu.Selection()
        self.activate(state, "clear")
        for key in ("discord", "ftp", "unit", "unit"):
            self.activate(state, key)
        self.assertEqual(self.activate(state, "run"), ["--select=discord,ftp"])

    def test_empty_selection_does_not_run(self):
        state = menu.Selection()
        self.activate(state, "clear")
        self.assertIsNone(self.activate(state, "run"))
        self.assertIn("at least one", state.message)

    def test_coverage_requires_unit(self):
        state = menu.Selection()
        self.activate(state, "clear")
        self.activate(state, "coverage")
        self.assertEqual(state.selected, {"unit", "coverage"})
        self.activate(state, "unit")
        self.assertEqual(state.selected, set())

    def test_release_and_everything_actions(self):
        state = menu.Selection()
        self.activate(state, "full")
        self.assertEqual(self.activate(state, "run"), ["--all"])
        self.activate(state, "all")
        self.assertEqual(self.activate(state, "run"), ["--all", "--android", "--device", "--coverage"])

    def test_keyboard_navigation_and_enter(self):
        class Curses:
            A_BOLD = 1
            A_REVERSE = 2
            KEY_UP, KEY_DOWN, KEY_HOME, KEY_END, KEY_ENTER = range(100, 105)
            class error(Exception):
                pass
            def curs_set(self, _):
                pass
        class Screen:
            def __init__(self, keys):
                self.keys = iter(keys)
            def keypad(self, _):
                pass
            def erase(self):
                pass
            def getmaxyx(self):
                return 12, 80
            def addnstr(self, *_):
                pass
            def refresh(self):
                pass
            def getch(self):
                return next(self.keys)
        c = Curses()
        # Deselect first row, move down then back up and reselect it, jump to run.
        screen = Screen([10, c.KEY_DOWN, c.KEY_UP, 10, c.KEY_END, 10])
        self.assertEqual(menu.menu(screen, c), menu.Selection().arguments())
        self.assertIsNone(menu.menu(Screen([27]), c))


class SelectionDispatchTests(unittest.TestCase):
    def setUp(self):
        # Reuse existing isolated shell fixture without inheriting its test methods.
        self.gate = test_release_gate.ReleaseGateTests(methodName="test_default_runs_all_with_default_private_config")
        self.gate.setUp()
        self.addCleanup(self.gate.doCleanups)
        self.gate.command('python-stub', '''if [[ "$1" == tests/integration/live_checks.py ]]; then
    shift
    printf 'live:%s\\n' "$*" >> "$TEST_CALLS"
    exit "$LIVE_EXIT"
fi
if [[ "$1" == - ]]; then cat >/dev/null; fi
exit 0
''')
        self.gate.command('npm', '''printf 'npm:%s:%s\\n' "${PWD##*/}" "$*" >> "$TEST_CALLS"
exit "$NPM_EXIT"
''')

    def test_only_selected_checks_run(self):
        code, output = self.gate.run_gate("--select=react-lint,discord,ftp,database")
        self.assertEqual(code, 0, output)
        self.assertEqual(self.gate.calls(), ["npm:frontend:run lint", "live:discord ftp database"])
        self.assertIn("Checks: 3 | passed: 3 | failed: 0", output)
        self.assertIn("targeted run", output)
        self.assertNotIn("Python unit and regression tests", output)

    def test_all_preserves_full_gate(self):
        code, output = self.gate.run_gate("--all")
        self.assertEqual(code, 0, output)
        self.assertIn("live:all", self.gate.calls())
        self.assertIn("Checks: 9 | passed: 9 | failed: 0", output)

    def test_invalid_selections_fail_before_execution(self):
        for args in (("--select=",), ("--select=unknown",), ("--select=unit,,ftp",), ("--select=ftp,ftp",), ("--select=coverage",), ("--select=unit", "--offline"), ("--all", "--integration=ftp")):
            with self.subTest(args=args):
                code, output = self.gate.run_gate(*args)
                self.assertEqual(code, 2, output)
        self.assertEqual(self.gate.calls(), [])

    def test_prerequisite_failure_blocks_selected_live_services(self):
        self.gate.env['NPM_EXIT'] = '1'
        code, output = self.gate.run_gate("--select=react-build,discord,ftp")
        self.assertEqual(code, 1, output)
        self.assertEqual(self.gate.calls(), ["npm:frontend:run build"])
        self.assertIn("earlier checks failed", output)

    def test_multi_service_failure_is_not_a_pass(self):
        self.gate.env['LIVE_EXIT'] = '1'
        code, output = self.gate.run_gate("--select=discord,ftp")
        self.assertEqual(code, 1, output)
        self.assertEqual(self.gate.calls(), ["live:discord ftp"])
        self.assertNotIn("Selected checks passed", output)


class MultiLiveTests(unittest.TestCase):
    def test_selected_services_share_one_provisioning_and_cleanup(self):
        config = {"disposable": True, "api_url": "http://127.0.0.1:8000", "account": {"username": "sltest_primary", "password": "fixture"}}
        with patch.object(sys, "argv", ["live_checks.py", "discord", "ftp"]), patch.object(live, "load_config", return_value=config), patch.object(live, "resolve_database_settings", return_value="fixture-dsn"), patch.object(live, "prepare_accounts", return_value=[("sltest_primary", "proof")]) as prepare, patch.object(live, "run_service") as service, patch.object(live, "cleanup_created_account") as cleanup, redirect_stdout(io.StringIO()), redirect_stderr(io.StringIO()):
            self.assertEqual(live.main(), 0)
        prepare.assert_called_once_with(config, ("discord", "ftp"))
        self.assertEqual([call.args[1] for call in service.call_args_list], ["discord", "ftp"])
        cleanup.assert_called_once()

    def test_invalid_service_combinations_fail_before_config(self):
        for names in (("discord", "discord"), ("all", "ftp"), ("discord", "device")):
            with self.subTest(names=names), patch.object(sys, "argv", ["live_checks.py", *names]), patch.object(live, "load_config") as load, redirect_stderr(io.StringIO()), self.assertRaises(SystemExit) as error:
                live.main()
            self.assertEqual(error.exception.code, 2)
            load.assert_not_called()
