"""Check release-gate dispatch with stub commands; no provider is contacted."""
import os
from pathlib import Path
import shutil
import subprocess
import tempfile
import unittest


class ReleaseGateTests(unittest.TestCase):
    def setUp(self):
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        base = Path(temp.name)
        self.root = base / 'checkout'
        self.root.mkdir()
        shutil.copyfile(Path(__file__).resolve().parents[1] / 'run_tests.sh', self.root / 'run_tests.sh')
        for relative in ('scripts/internal/build-test.sh', 'build.sh'):
            target = self.root / relative
            target.parent.mkdir(parents=True, exist_ok=True)
            target.write_text('#!/usr/bin/env bash\n', encoding='utf-8')
        for relative in ('frontend', 'backend/storelimitlessbackend'):
            folder = self.root / relative
            (folder / 'node_modules').mkdir(parents=True)
            (folder / 'package.json').write_text('{}', encoding='utf-8')
        self.bin = base / 'bin'
        self.bin.mkdir()
        self.config = base / 'config' / 'storelimitless' / 'integration.json'
        self.config.parent.mkdir(parents=True)
        self.config.write_text('{}', encoding='utf-8')
        self.log = base / 'calls'
        self.env = dict(os.environ, PATH=str(self.bin) + os.pathsep + os.environ['PATH'],
                        PYTHON=str(self.bin / 'python-stub'), XDG_CONFIG_HOME=str(base / 'config'),
                        TEST_CALLS=str(self.log), LIVE_EXIT='0', NPM_EXIT='0')
        self.env.pop('STORELIMITLESS_TEST_CONFIG', None)
        self.command('python-stub', '''if [[ "$1" == tests/integration/live_checks.py ]]; then
    printf 'live:%s:%s\\n' "$2" "$STORELIMITLESS_TEST_CONFIG" >> "$TEST_CALLS"
    exit "$LIVE_EXIT"
fi
if [[ "$1" == - ]]; then cat >/dev/null; fi
exit 0
''')
        self.command('npm', 'exit "$NPM_EXIT"\n')

    def command(self, name, body):
        target = self.bin / name
        target.write_text('#!/usr/bin/env bash\n' + body, encoding='utf-8')
        target.chmod(0o755)

    def run_gate(self, *args):
        result = subprocess.run(['bash', str(self.root / 'run_tests.sh'), *args],
                                cwd=self.root.parent, env=self.env, capture_output=True,
                                text=True, timeout=15)
        return result.returncode, result.stdout + result.stderr

    def calls(self):
        return self.log.read_text().splitlines() if self.log.exists() else []

    def test_default_runs_all_with_default_private_config(self):
        code, output = self.run_gate()
        self.assertEqual(code, 0, output)
        self.assertEqual(self.calls(), [f'live:all:{self.config}'])
        self.assertIn('Checks: 9 | passed: 9 | failed: 0', output)

    def test_missing_config_fails_default(self):
        self.config.unlink()
        code, output = self.run_gate()
        self.assertEqual(code, 1, output)
        self.assertIn('configuration missing or unreadable', output)
        self.assertIn('RELEASE GATE FAILED', output)
        self.assertEqual(self.calls(), [])

    def test_live_failure_blocks_release(self):
        self.env['LIVE_EXIT'] = '1'
        code, output = self.run_gate()
        self.assertEqual(code, 1, output)
        self.assertIn('FAIL: Live service integration (all)', output)
        self.assertNotIn('All nine live service checks', output)

    def test_offline_and_python_only_do_not_call_live_services(self):
        self.config.unlink()
        for args in (('--offline',), ('--python-only',)):
            with self.subTest(args=args):
                code, output = self.run_gate(*args)
                self.assertEqual(code, 0, output)
                self.assertIn('Live service release gate NOT RUN', output)
        self.assertEqual(self.calls(), [])

    def test_explicit_service_and_config_override(self):
        override = self.config.parent / 'override.json'
        override.write_text('{}', encoding='utf-8')
        self.env['STORELIMITLESS_TEST_CONFIG'] = str(override)
        code, output = self.run_gate('--python-only', '--integration=drive')
        self.assertEqual(code, 0, output)
        self.assertEqual(self.calls(), [f'live:drive:{override}'])
        self.assertIn('Other live services were not tested', output)

    def test_offline_conflicting_flags_are_rejected(self):
        for flag in ('--integration', '--integration=ftp', '--device'):
            with self.subTest(flag=flag):
                code, output = self.run_gate('--offline', flag)
                self.assertEqual(code, 2, output)
        self.assertEqual(self.calls(), [])

    def test_web_failure_prevents_live_mutations(self):
        self.env['NPM_EXIT'] = '1'
        code, output = self.run_gate()
        self.assertEqual(code, 1, output)
        self.assertIn('Live integration not run because earlier checks failed', output)
        self.assertEqual(self.calls(), [])

    def test_device_remains_explicit_and_can_run_alone(self):
        code, output = self.run_gate('--python-only', '--device')
        self.assertEqual(code, 0, output)
        self.assertEqual(self.calls(), [f'live:device:{self.config}'])
