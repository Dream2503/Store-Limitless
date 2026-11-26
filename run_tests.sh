#!/usr/bin/env bash
# Non-publishing regression gate. Run from any working directory.
set -Eeuo pipefail
ROOT="$(cd -- "$(dirname -- "${BASH_SOURCE[0]}")" && pwd)"
cd "$ROOT"

usage() {
    cat <<'EOF'
Usage: ./run_tests.sh [--all | --select=CHECKS] [--python-only] [--android] [--coverage] [--integration[=SERVICE] | --offline] [--device]

Interactive terminal with no arguments: arrow-key test selection menu.
--all          Run the full default release gate without a menu.
--select=CHECKS Run comma-separated check IDs (see below); runtime always runs.
  python-syntax,shell-syntax,unit,react-lint,react-build,next-lint,next-build,
  discord,http,http_directory,drive,drive_folder,youtube,torrent,ftp,database,
  android,device,coverage (coverage requires unit).
Non-interactive default: Python unit tests, Python/shell syntax, React lint/build,
         Next.js proxy lint/build, and all nine live service checks.
         Requires a disposable configured test backend. No release publishing.
--python-only  Run Python tests and source/shell syntax checks only, unless
               live checks are explicitly requested.
--offline      Run offline regression and build checks only (no live checks).
--coverage     Generate Python branch coverage reports (requires coverage.py).
--integration  Run all nine live provider/FTP/database checks (default).
--integration=SERVICE  Run one live check (discord, http, http_directory,
               drive, drive_folder, youtube, torrent, ftp, database).
--device       Run installed Android app launch smoke check via physical ADB.
               Live modes use STORELIMITLESS_TEST_CONFIG, or by default
               $XDG_CONFIG_HOME/storelimitless/integration.json
               ($HOME/.config when XDG_CONFIG_HOME is unset).
--android      Also compile Android debug Kotlin and run Gradle debug unit tests.
               Requires an already configured Android toolchain/workspace.
Environment: PYTHON (Python executable), GRADLE_BIN (Gradle executable).
Exit status: 0 only when every selected check passes; otherwise nonzero.
EOF
}

SELECT=""
ALL=0
PYTHON_ONLY=0
ANDROID=0
COVERAGE=0
INTEGRATION=""
OFFLINE=0
DEVICE=0
for arg in "$@"; do
    case "$arg" in
        --all) ALL=1 ;;
        --select=*) SELECT="${arg#*=}"; [[ -n "$SELECT" ]] || { echo "Empty test selection" >&2; exit 2; } ;;
        --python-only) PYTHON_ONLY=1 ;;
        --android) ANDROID=1 ;;
        --coverage) COVERAGE=1 ;;
        --offline) OFFLINE=1 ;;
        --integration) INTEGRATION=all ;;
        --integration=discord|--integration=http|--integration=http_directory|--integration=drive|--integration=drive_folder|--integration=youtube|--integration=torrent|--integration=ftp|--integration=database) INTEGRATION="${arg#*=}" ;;
        --device) DEVICE=1 ;;
        -h|--help) usage; exit 0 ;;
        *) printf 'Unknown option: %s\n' "$arg" >&2; usage >&2; exit 2 ;;
    esac
done
if [[ -n "$SELECT" ]] && { (( ALL || PYTHON_ONLY || ANDROID || COVERAGE || OFFLINE || DEVICE )) || [[ -n "$INTEGRATION" ]]; }; then
    echo "--select cannot be combined with other test flags." >&2; exit 2
fi
if (( ALL && (PYTHON_ONLY || OFFLINE) )) || { (( ALL )) && [[ -n "$INTEGRATION" && "$INTEGRATION" != all ]]; }; then
    echo "--all cannot be combined with a partial gate." >&2; exit 2
fi
if (( PYTHON_ONLY && ANDROID )); then
    printf '%s\n' '--python-only and --android cannot be combined.' >&2
    exit 2
fi

if (( OFFLINE )) && { [[ -n "$INTEGRATION" ]] || (( DEVICE )); }; then
    printf '%s\n' '--offline cannot be combined with --integration or --device.' >&2
    exit 2
fi
if (( ! OFFLINE && ! PYTHON_ONLY )) && [[ -z "$INTEGRATION" && -z "$SELECT" ]]; then
    INTEGRATION=all
fi

if [[ -n "${PYTHON:-}" ]]; then
    PY="$PYTHON"
elif [[ -n "${VIRTUAL_ENV:-}" ]] && command -v python >/dev/null 2>&1; then
    PY=python
elif [[ -x "$ROOT/.venv/bin/python" ]]; then
    PY="$ROOT/.venv/bin/python"
elif [[ -x "$ROOT/venv/bin/python" ]]; then
    PY="$ROOT/venv/bin/python"
elif [[ -x "$ROOT/.venv/Scripts/python.exe" ]]; then
    PY="$ROOT/.venv/Scripts/python.exe"
elif [[ -x "$ROOT/venv/Scripts/python.exe" ]]; then
    PY="$ROOT/venv/Scripts/python.exe"
elif command -v python3 >/dev/null 2>&1; then
    PY=python3
else
    PY=python
fi
command -v "$PY" >/dev/null 2>&1 || { echo "Python executable not found: $PY" >&2; exit 1; }

# A bare invocation in a terminal opens the menu. Piped/CI runs retain the
# historical strict default, and explicit flags never open an interactive UI.
if (( $# == 0 )) && [[ -t 0 && -t 1 && -z "${CI:-}" ]]; then
    exec "$PY" "$ROOT/scripts/tools/test_menu.py"
fi

SELECTED=()
LIVE_SELECTED=()
selected() {
    local item
    for item in "${SELECTED[@]}"; do [[ "$item" == "$1" ]] && return 0; done
    return 1
}
if [[ -n "$SELECT" ]]; then
    if [[ "$SELECT" == ,* || "$SELECT" == *, || "$SELECT" == *,,* ]]; then
        echo 'Invalid empty check ID.' >&2; exit 2
    fi
    IFS=, read -r -a SELECTED <<< "$SELECT"
    SEEN=,
    for item in "${SELECTED[@]}"; do
        if [[ "$SEEN" == *",$item,"* ]]; then
            printf 'Duplicate check ID: %s\n' "$item" >&2; exit 2
        fi
        SEEN+="$item,"
        case "$item" in
            python-syntax|shell-syntax|unit|react-lint|react-build|next-lint|next-build) ;;
            discord|http|http_directory|drive|drive_folder|youtube|torrent|ftp|database) LIVE_SELECTED+=("$item") ;;
            android) ANDROID=1 ;;
            device) DEVICE=1 ;;
            coverage) COVERAGE=1 ;;
            *) printf 'Unknown check ID: %s\n' "$item" >&2; exit 2 ;;
        esac
    done
    if (( COVERAGE )) && ! selected unit; then
        echo 'Coverage requires the Python unit test selection.' >&2; exit 2
    fi
    if (( ${#LIVE_SELECTED[@]} )); then
        INTEGRATION="$(IFS=,; echo "${LIVE_SELECTED[*]}")"
    fi
fi

failures=0
checks=0
check() {
    local label="$1" status
    shift
    checks=$((checks + 1))
    printf '\n==> %s\n' "$label"
    if "$@"; then
        printf 'PASS: %s\n' "$label"
    else
        status=$?
        printf 'FAIL: %s (exit %s)\n' "$label" "$status" >&2
        failures=$((failures + 1))
    fi
}

syntax_python() {
    # Compile source in memory: never import services, start Discord, or write pyc.
    "$PY" - <<'PY'
from pathlib import Path
import os
import sys
roots = [Path(name) for name in ('core', 'backend', 'tests', 'android', 'scripts')]
excluded = {'node_modules', '__pycache__', '.git', '.gradle', 'build', 'dist', '.venv', 'venv'}
files = []
for root in roots:
    for directory, dirs, names in os.walk(root):
        dirs[:] = [name for name in dirs if name not in excluded]
        for name in names:
            path = Path(directory) / name
            # Local credential source is intentionally outside the tracked code.
            if path.suffix == '.py' and path != Path('core/utils/env.py'):
                files.append(path)
files.extend(Path('.').glob('*.py'))
if not files:
    sys.exit('No Python source files found')
failed = 0
for path in sorted(set(files)):
    try:
        compile(path.read_bytes(), str(path), 'exec')
    except (SyntaxError, OSError) as error:
        print(f'{path}: {error}', file=sys.stderr)
        failed += 1
print(f'Checked {len(set(files))} Python source files; {failed} failures')
sys.exit(bool(failed))
PY
}

syntax_shell() {
    local script
    for script in "$ROOT/run_tests.sh" "$ROOT/build.sh" "$ROOT"/scripts/internal/*.sh; do
        [[ -f "$script" ]] || { printf 'Missing shell script: %s\n' "$script" >&2; return 1; }
        bash -n "$script" || return 1
    done
}

unit_tests() {
    # unittest discovery can report success with zero tests. Treat that as failure.
    STORELIMITLESS_TEST_COVERAGE="$COVERAGE" "$PY" - <<'PY'
import os
from pathlib import Path
import sys
import unittest

cov = None
if os.environ.get("STORELIMITLESS_TEST_COVERAGE") == "1":
    try:
        import coverage
    except ImportError:
        sys.exit("Coverage requires coverage.py. Install it with: python -m pip install coverage")
    output = Path("build/test-coverage")
    output.mkdir(parents=True, exist_ok=True)
    cov = coverage.Coverage(
        branch=True, config_file=False, data_file=str(output / ".coverage"),
        source=["core", "backend/database", "backend/server", "backend/ftp"],
        omit=["*/core/utils/env.py"],
    )
    cov.set_option("report:include_namespace_packages", True)
    cov.start()
suite = unittest.defaultTestLoader.discover('tests', pattern='test_*.py')
if not suite.countTestCases():
    sys.exit('No tests discovered')
result = unittest.TextTestRunner(verbosity=2).run(suite)
if cov is not None:
    cov.stop()
    cov.save()
    cov.report(show_missing=True)
    cov.html_report(directory=str(output / "html"))
    cov.json_report(outfile=str(output / "coverage.json"))
    print(f"Python branch coverage: {output / 'html' / 'index.html'}")
# Do not silently accept skipped regression checks in a release gate.
if result.skipped:
    print(f'{len(result.skipped)} tests skipped; release gate is incomplete.', file=sys.stderr)
sys.exit(0 if result.wasSuccessful() and not result.skipped else 1)
PY
}

npm_check() {
    local directory="$1" task="$2"
    if ! command -v npm >/dev/null 2>&1; then
        echo 'npm is required for web checks.' >&2
        return 1
    fi
    if [[ ! -f "$directory/package.json" || ! -d "$directory/node_modules" ]]; then
        printf 'Missing project or dependencies: %s. Install with npm ci in that directory.\n' "$directory" >&2
        return 1
    fi
    (cd "$directory" && npm run "$task")
}

android_check() {
    local gradle="${GRADLE_BIN:-gradle}"
    command -v "$gradle" >/dev/null 2>&1 || { echo "Gradle not found: $gradle" >&2; return 1; }
    # Do not call build.sh: it can publish release assets.
    "$gradle" -p "$ROOT/android" :app:compileDebugKotlin :app:testDebugUnitTest
}

live_check() {
    local config="${STORELIMITLESS_TEST_CONFIG:-${XDG_CONFIG_HOME:-${HOME:-}/.config}/storelimitless/integration.json}"
    if [[ ! -f "$config" || ! -r "$config" ]]; then
        printf '%s\n' 'Live test configuration missing or unreadable. Set STORELIMITLESS_TEST_CONFIG or create the default private config; see docs/INTEGRATION_TESTS.md. Use --offline for development only.' >&2
        return 1
    fi
    STORELIMITLESS_TEST_CONFIG="$config" "$PY" tests/integration/live_checks.py "$@"
}

check 'Python 3.12+ runtime' "$PY" -c 'import sys; print(sys.executable, sys.version.split()[0]); sys.exit(sys.version_info < (3, 12))'
if (( failures )); then
    echo 'Python 3.12+ is required. Activate a compatible virtual environment or set PYTHON to its interpreter.' >&2
    exit 1
fi
if [[ -n "$SELECT" ]]; then
    if selected python-syntax; then check 'Python syntax' syntax_python; fi
    if selected shell-syntax; then check 'Shell syntax' syntax_shell; fi
    if selected unit; then check 'Python unit and regression tests' unit_tests; fi
    if selected react-lint; then check 'React frontend lint' npm_check "$ROOT/frontend" lint; fi
    if selected react-build; then check 'React frontend build' npm_check "$ROOT/frontend" build; fi
    if selected next-lint; then check 'Next.js proxy lint' npm_check "$ROOT/backend/storelimitlessbackend" lint; fi
    if selected next-build; then check 'Next.js proxy build' npm_check "$ROOT/backend/storelimitlessbackend" build; fi
else
check 'Python syntax' syntax_python
check 'Shell syntax' syntax_shell
check 'Python unit and regression tests' unit_tests
if (( ! PYTHON_ONLY )); then
    check 'React frontend lint' npm_check "$ROOT/frontend" lint
    check 'React frontend build' npm_check "$ROOT/frontend" build
    check 'Next.js proxy lint' npm_check "$ROOT/backend/storelimitlessbackend" lint
    check 'Next.js proxy build' npm_check "$ROOT/backend/storelimitlessbackend" build
else
    printf '\nWeb checks not selected (--python-only).\n'
fi
fi
if (( ANDROID )); then
    check 'Android debug compilation and Gradle tests' android_check
else
    printf '\nAndroid compilation not selected (use --android with a configured toolchain).\n'
fi

if [[ -n "$INTEGRATION" ]]; then
    if (( failures )); then
        echo 'Live integration not run because earlier checks failed.' >&2
    else
        if [[ -n "$SELECT" ]]; then
            check "Live service integration ($INTEGRATION)" live_check "${LIVE_SELECTED[@]}"
        else
            check "Live service integration ($INTEGRATION)" live_check "$INTEGRATION"
        fi
    fi
else
    printf '\nLive service integration NOT RUN (offline/development mode).\n'
fi
if (( DEVICE )); then
    if (( failures )); then
        echo 'Physical-device check not run because earlier checks failed.' >&2
    else
        check 'Physical Android launch smoke test' live_check device
    fi
else
    printf '\nPhysical-device launch check not selected (use --device).\n'
fi

printf '\nChecks: %s | passed: %s | failed: %s\n' "$checks" "$((checks - failures))" "$failures"
printf '%s\n' 'See docs/INTEGRATION_TESTS.md for live fixtures and remaining manual device checks.'
if (( failures )); then
    printf '%s\n' 'RELEASE GATE FAILED. Do not build or publish release files.' >&2
    exit 1
fi
if [[ -n "$SELECT" ]]; then
    printf '%s\n' 'Selected checks passed. This is a targeted run, not certification of the full release gate. Use --all for the full gate.'
elif [[ "$INTEGRATION" == all ]]; then
    printf '%s\n' 'All nine live service checks and selected regression checks passed. Device/media and other untested workflows are not certified.'
elif [[ -n "$INTEGRATION" ]]; then
    printf '%s\n' 'Selected service and regression checks passed. Other live services were not tested.'
else
    printf '%s\n' 'Offline regression checks passed. Live service release gate NOT RUN.'
fi
