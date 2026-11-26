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
        for key in ("live-core", "python", "python"):
            self.activate(state, key)
        self.assertEqual(self.activate(state, "run"), ["--select=discord,ftp,database"])

    def test_categories_partition_all_checks(self):
        check_ids = [key for key, _ in menu.CHECKS]
        grouped = [check for _, _, checks in menu.CATEGORIES for check in checks]
        self.assertCountEqual(grouped, check_ids)
        self.assertEqual(len(menu.CATEGORIES), 7)

    def test_external_imports_are_independent_of_core_live_checks(self):
        state = menu.Selection()
        self.activate(state, "clear")
        self.activate(state, "live-imports")
        self.assertEqual(self.activate(state, "run"), ["--select=http,http_directory,drive,drive_folder,youtube,torrent"])
        self.activate(state, "live-core")
        self.assertEqual(self.activate(state, "run"), ["--select=discord,http,http_directory,drive,drive_folder,youtube,torrent,ftp,database"])
        self.activate(state, "live-imports")
        self.assertEqual(self.activate(state, "run"), ["--select=discord,ftp,database"])

    def test_compact_menu_renders_categories_not_individual_checks(self):
        output = io.StringIO()
        menu.menu(output, lambda: "cancel", lambda: (100, 24))
        screen = output.getvalue()
        self.assertIn("2 categories selected (7 checks)", screen)
        self.assertIn("[x] Python & shell regression tests", screen)
        self.assertIn("[x] Web frontend & proxy (lint/build)", screen)
        self.assertIn("[ ] Live application, Discord, FTP & database", screen)
        self.assertIn("fixtures required", screen)
        self.assertNotIn("[ ] Live: Google Drive file import", screen)

    def test_empty_selection_does_not_run(self):
        state = menu.Selection()
        self.activate(state, "clear")
        self.assertIsNone(self.activate(state, "run"))
        self.assertIn("at least one", state.message)

    def test_coverage_requires_unit(self):
        state = menu.Selection()
        self.activate(state, "clear")
        self.activate(state, "coverage")
        self.assertEqual(state.selected, set(menu.CATEGORY_CHECKS["python"]) | {"coverage"})
        self.activate(state, "python")
        self.assertEqual(state.selected, set())

    def test_release_and_everything_actions(self):
        state = menu.Selection()
        self.activate(state, "full")
        self.assertEqual(self.activate(state, "run"), ["--all"])
        self.activate(state, "all")
        self.assertEqual(self.activate(state, "run"), ["--all", "--android", "--device", "--coverage"])

    def test_default_cursor_is_run_and_enter_starts(self):
        self.assertEqual(menu.ROWS[menu.Selection().cursor][0], "run")
        output = io.StringIO()
        self.assertEqual(menu.menu(output, lambda: "enter", lambda: (100, 40)), menu.Selection().arguments())
        self.assertIn("\x1b[7m>     Run selected tests\x1b[0m", output.getvalue())

    def test_keyboard_navigation_and_enter(self):
        keys = iter(["home", "enter", "down", "up", "enter", "end", "enter"])
        output = io.StringIO()
        self.assertEqual(menu.menu(output, lambda: next(keys), lambda: (80, 12)), menu.Selection().arguments())
        self.assertIn("\x1b[11A", output.getvalue())
        self.assertIsNone(menu.menu(io.StringIO(), lambda: "cancel", lambda: (80, 12)))

    def test_inline_redraw_preserves_existing_terminal_content(self):
        output = io.StringIO()
        output.write("previous shell output\n")
        keys = iter(["up", "cancel"])
        menu.menu(output, lambda: next(keys), lambda: (80, 40))
        content = output.getvalue()
        self.assertTrue(content.startswith("previous shell output\n"))
        for forbidden in ("\x1b[?1049h", "\x1b[?47h", "\x1b[2J", "\x1b[H"):
            self.assertNotIn(forbidden, content)
        self.assertIn("\x1b[15A", content)

    def test_resize_does_not_rewind_old_terminal_block(self):
        output = io.StringIO()
        keys = iter(["up", "cancel"])
        sizes = iter([(80, 40), (55, 12)])
        menu.menu(output, lambda: next(keys), lambda: next(sizes))
        self.assertNotIn("\x1b[15A", output.getvalue())
        self.assertEqual(output.getvalue().count("StoreLimitless | Select tests"), 2)

    def test_ansi_key_decoding(self):
        for data, expected in ((b"\x1b[A", "up"), (b"\x1bOB", "down"), (b"\x1b[1~", "home"), (b"\x1b[F", "end"), (b"\r", "enter"), (b"q", "cancel"), (b"\x1b", "cancel")):
            with self.subTest(data=data):
                reader, writer = os.pipe()
                try:
                    os.write(writer, data)
                    os.close(writer)
                    writer = None
                    self.assertEqual(menu.read_key(reader), expected)
                finally:
                    os.close(reader)
                    if writer is not None:
                        os.close(writer)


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
