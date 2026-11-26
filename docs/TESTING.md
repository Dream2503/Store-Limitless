# StoreLimitless release regression checks

Run the root script from any working directory before building a release:

```bash
./run_tests.sh --all && ./build.sh
```

For Android release preparation, use `./run_tests.sh --android && ./build.sh android`.
The Android option requires the configured SDK, JDK, Gradle, Chaquopy host Python and generated Android workspace. It checks debug Kotlin compilation and Gradle unit tests, not physical-device playback.

## Commands

The default release gate now requires all nine live service checks. Prepare the dedicated test backend and private fixtures in [Live integration testing](INTEGRATION_TESTS.md). Missing configuration or a failed live check blocks the release. `--offline` explicitly runs the former offline gate for development only; `--device` remains optional.

- `./run_tests.sh --all`: Python 3.12+ runtime, Python source syntax, shell syntax, all unittest files under tests/, React lint/build, Next.js proxy lint/build and all nine live service checks.
- `./run_tests.sh`: interactive test selection in a terminal; offline checks are initially selected. Non-interactive/CI invocation retains the full gate.
- `./run_tests.sh --select=unit,discord,ftp,database`: run only those checks plus the mandatory Python runtime check. A targeted pass does not certify the full gate.
- `./run_tests.sh --offline`: previous offline regression and web-build gate; not a live release certification.
- `./run_tests.sh --python-only --integration=SERVICE`: Python regressions plus a selected live service.
- `./run_tests.sh --python-only`: fast Python and shell checks; does not run web or Android checks.
- `./run_tests.sh --android`: default checks plus Android debug checks.
- `./run_tests.sh --coverage`: run the default gate and generate Python branch coverage reports.
- `./run_tests.sh --python-only --coverage`: run Python tests and coverage without web builds.
- `./run_tests.sh --help`: list options.

Select a different interpreter with PYTHON=/path/to/python and an installed Gradle with GRADLE_BIN=/path/to/gradle. The default runner requires installed dependencies and a running disposable test instance; live checks intentionally upload test payloads to Discord and modify test metadata. It never silently installs dependencies, deploys a service or publishes a release. Install Python requirements and run npm ci in frontend/ and backend/storelimitlessbackend/ as needed. A build may need its usual configured environment. Do not publish credentials.

All selected stages report PASS or FAIL. A failing stage, skipped Python test, missing dependency or empty test suite produces a nonzero status. A successful run covers only the selected checks. The script does not invoke build.sh.

The runner reports the selected Python executable and version and stops immediately if Python is older than 3.12.

The Next.js proxy configuration disables interactive agent-upgrade reminders and agent feedback. This prevents a cancelled coding-agent upgrade from failing an otherwise successful build. Review framework security upgrades separately; genuine Next.js build failures remain release-gate failures.

## Coverage reports

Install the optional development tool with `python -m pip install coverage`, then run `./run_tests.sh --python-only --coverage`. The gate writes an HTML report to `build/test-coverage/html/index.html` and JSON to `build/test-coverage/coverage.json`. Reports cover Python application source under core, backend/database, backend/server and backend/ftp; local credential source core/utils/env.py is excluded. Coverage is measured over the source in the checkout, including unexecuted modules, not just the new tests. It is not an end-to-end certification and does not measure JavaScript or Kotlin. No percentage threshold is enforced yet.

## Developer utilities

From the repository root:

```bash
python -m scripts.tools.apply_stream_integration .
python -m scripts.benchmarks.benchmark_diskless
```

The integration utility defaults to a dry run; applying its candidate patch requires `--apply` and the audited source blob. The benchmark is synthetic and uses mock storage. Neither utility publishes releases. Both are included in the Python syntax scan.

## Automated coverage

| Suite | Covered behaviour |
|---|---|
| test_diskless_candidate.py | Diskless upload primitives, bounded memory, backpressure, ordered chunk integrity, cancellation, pause, journal failure, loopback HTTP, rolling torrent buffer and single-flight helpers |
| test_download_manager.py | Priority scheduling, reserved playback capacity, slot lifecycle, cancelled waiters |
| test_download_regressions.py | Ordered reconstruction despite out-of-order completions, bounded prefetch, disconnect cleanup and error propagation |
| test_stream_integration_candidate.py | Candidate Media3 completed-range coalescing wrapper and source guard |
| test_zip_stream.py | ZIP64 extraction, exact length and resume ranges, duplicate/Unicode names, empty files, CRCs, unsafe paths, invalid source lengths |
| test_core_helpers.py | Media MIME types, bounded file reads, credential/query/fragment redaction |
| test_sqlite_metadata.py (10 tests) | Real temporary SQLite Redis adapter: persistence, conditional writes, expiration, atomic counters, locks, sets, sorted queues, metadata updates and account-scoped trees |
| test_transfer_runtime.py (9 tests) | Real production growing-file uploader with mock Discord sink; part ordering, short tail, producer overlap, progress/ETA and API directory, filename and HTTP(S) input validation |
| test_storage_runtime.py (11 tests) | Real streaming and cache modules with isolated services; legacy and Media3 ranges, first-fragment delivery, seek, cache eviction/recovery, cancellation, truncated chunks and playback metrics |
| test_security_ftp.py (8 tests) | Real HMAC signing, tamper and expiration checks, session binding payloads, ZIP selection validation, owner-scoped slug queries with mock database, FTP adapter read/seek/resume and finalize-once with mock transport |

The newly added ZIP tests reproduced a bug in virtual ZIP range reads. Central-directory records were placed at per-file end offsets instead of after all local entries. The production fix advances a cursor starting at central_directory_offset. The regression compares every 17-byte resumed segment with the corresponding bytes of a complete archive and verifies exact reconstruction.

## Feature verification matrix

| Feature | Automated coverage now | Remaining verification |
|---|---|---|
| Accounts, authentication, sessions | Signed download/stream link payloads and HMAC | Registration, password hashing, JWT login/logout, durable session revocation |
| File and directory management, trash | Path/name validation, SQLite account-scoped file trees and deleted metadata | CRUD API routes, rename, move, copy, trash, restore, permanent deletion against test PostgreSQL |
| Public/private sharing, ZIP | Signature, expiration, selection limits, owner-scoped query arguments, ZIP64 integrity/ranges | Real share routes, permission enforcement and session revocation across accounts |
| Browser, desktop, SDK, Android upload | Production uploader chunk ordering and growing input, isolated upload primitives, progress | Client workflows and live Discord upload/download, retries, full production diskless migration |
| HTTP file/directory and Drive file/folder import | HTTP source primitive and growing-file uploader | Production adapters, redirects, interrupted transfers, directory recursion, Drive API |
| Torrent and YouTube import | Rolling buffer primitive and generic uploader | Real peers, piece verification, storage budget, video/audio selection, muxing and cleanup |
| FTP | Production file adapters using temporary staging and mock transport | Live login, REST resume, uploads/downloads, folder and file commands, disconnect behavior |
| Download and streaming | Real range orchestration with fake storage, ordered downloads, priority scheduler, cache, metrics | Live CDN refresh, HTTP route headers, actual bytes and first-frame performance |
| Media and previews | MIME selection and stream ranges | Browser playback, PDF/image/text previews, Media3 tracks, subtitles, seek and device rendering |
| PostgreSQL/Redis and Android SQLite | Real temporary SQLite adapter primitives and file-tree projection | PostgreSQL transactions and recovery, Redis server, ingestion Lua/lease parity and backup/restore |
| React and Next.js | Existing lint/build gates | Browser E2E, proxy requests, tunnel failover and client auth state |
| Android, desktop, SDK and release | Optional Android debug build and JVM task, existing source/build syntax | Physical devices, Linux/Windows packaged variants, SDK API, license/artifact integrity and release smoke tests |

A feature listed with remaining verification is not certified. These tests intentionally use temporary paths and fake service boundaries; they do not read user credentials or alter live data.

## Remaining integration checks

Before publication, use a disposable account/test database and authorized sample files. Check sign-in/sign-out, ownership isolation, directory and file create/rename/move/trash/restore, browser and Android uploads, HTTP and Drive imports, FTP, torrent selection and integrity, YouTube merging, download/resume, share links, and Android video seeking, multiple audio tracks and subtitles. Verify bytes and hashes, cancellation cleanup, storage limits, and actual first-frame measurements.

The diskless and torrent-buffer tests cover isolated primitives only; they do not certify that live production routes have been migrated or libtorrent storage is bounded. The offline unit test stage does not perform live provider or device integration. The default release gate invokes the separate live service harness after offline checks pass. The physical device option verifies launch only; actual live validation and full media/UI verification remain necessary. Frontend build/lint does not replace browser end-to-end testing. Never interpret a green gate as proof that every feature works.

## Validation of previous offline expansion

74 Python tests passed (36 existing + 38 new) in a locally reconstructed subset of main at f2b77bf. The production source modules used by the new tests and the committed test contents were matched by Git blob hashes. The Python-only coverage gate generated HTML and JSON reports successfully. Coverage percentages from this subset do not represent the complete repository. Full checkout, web dependencies, Android toolchain and live integrations were unavailable; only runner syntax, not the full release scripts, was independently verified here. Run the complete gate in your configured checkout before publishing.

## Live integration harness expansion

Six new offline harness regression tests passed with the existing 74 (80 total). The live service and device checks are implemented but have not run against real providers/devices in the coding environment. See [Live integration testing](INTEGRATION_TESTS.md) for instructions and scope.

## Default live release gate

Eight runner dispatch regressions passed, bringing the offline suite to 88 cases in the reconstructed Python checkout. They verify default all-service dispatch, configuration fallback/override, missing config, propagation of failure, offline and Python-only modes, conflicting flags, prerequisite failure and optional device selection using stub commands. Actual live services and full web builds were not executed for this change. The default path uses `$XDG_CONFIG_HOME/storelimitless/integration.json` or `$HOME/.config/storelimitless/integration.json`; `STORELIMITLESS_TEST_CONFIG` overrides it. Keep this file outside Git. An offline-only pass is not a live release pass.

## Automatic live test accounts

Live setup now registers missing configured sltest_ accounts through the API and authenticates them before transfers. After all selected live checks succeed, newly created accounts are removed through guarded PostgreSQL/Redis cleanup using the local DATABASE_URL (or explicit private cleanup_postgres_dsn). Pre-existing accounts and failed-run accounts are preserved; cleanup failures block the gate. See [Live integration testing](INTEGRATION_TESTS.md). The offline suite now has 114 passing tests in the reconstructed source environment; registration tests use a loopback HTTP fixture, and database cleanup tests use mocked database/Redis boundaries. Actual deletion on the disposable server remains unverified.

## Local database defaults

The live harness automatically reuses local `DATABASE_URL` for PostgreSQL assertions and account cleanup, unless explicit private overrides are supplied. Redis defaults to `redis://localhost:6379`. Database assertions retain read-only transaction settings. No secrets are loaded during offline checks. Seven new regression tests passed, making 121 offline tests in the reconstructed checkout. See [Live integration testing](INTEGRATION_TESTS.md) for disposable configuration requirements.

## Interactive test selection

Run `./run_tests.sh` in a real terminal to display the dependency-free inline terminal menu. It uses ANSI cursor movement and POSIX terminal input, never an alternate screen or full-screen clear. The highlight starts on **Run selected tests**; Enter immediately starts the default offline selection. Up/Down moves the highlight, Enter or Space toggles checks, Home/End jumps to the top/bottom, and Esc/q cancels without running any tests. Return to **Run selected tests** and press Enter after making changes. The initial selection is offline syntax, Python unit tests and both web projects' lint/build checks. Live Discord, HTTP file/directory, Drive file/folder, YouTube, torrent, FTP and database checks can be selected independently. Android compilation, physical Android launch and Python coverage are optional; selecting coverage also selects unit tests. Python runtime validation always runs. Clear selection, Select full release gate and Select everything are available at the bottom. The full release selection maps to `--all`; use `--all` explicitly in unattended release commands. A partial selection is a development result only, even when successful.

Example targeted command without the menu: `./run_tests.sh --select=unit,discord,ftp,database`. Selected live services execute in one harness invocation, validating only their fixtures and sharing account setup/cleanup. Existing flags and non-interactive default behavior are retained. No npm package installation is needed for the menu; platforms without compatible POSIX terminal input can use explicit flags. The suite passed 134 offline Python tests (13 new), including selection, dispatch and multi-service validation; actual curses keyboard dispatch and cancellation were also verified with a Linux pseudo-terminal and harmless stub runner. Live providers, Android hardware and full web builds were not exercised by this change.

### Inline terminal menu

The selector stays in the normal terminal buffer, redraws only its own rows, and leaves the selected menu above subsequent test output. It starts with the Run selected tests row highlighted; Home jumps to the first test, and Up/Down still navigates and Enter/Space toggles. Terminal settings are restored before execution or cancellation. Short terminals show a scrolling viewport, and resizing starts a fresh menu block to avoid overwriting reflowed shell output. All 138 Python tests passed in the reconstructed checkout, including four additional inline menu regressions. Real Linux pseudo-terminal tests verified initial Enter dispatch, cursor navigation, cancellation, preservation of prior output and restoration of terminal input settings. No live providers or full release builds were executed.

## Expanded live application workflows

The `discord` service is now labeled **Live: Discord + application workflows**. Its 14 mandatory workflow groups exercise real API transfers with resume and cancellation, checksums, range/HEAD/ETag behavior, file editing, WAV preview and Media3-style seek, folder/file CRUD, search, anonymous public sharing, ZIP extraction/resume, trash/restore, private-link revocation, and clipboard persistence. No additional external fixtures are needed for this service. Each group prints its result and duration; failures name the group and block a passing service result. Run `./run_tests.sh --select=discord`. See [Live integration testing](INTEGRATION_TESTS.md). Nine new offline harness regressions passed (147 total); the expanded actual live workflow has not yet run on the disposable backend. Browser DOM interaction and native playback remain unverified.

## Compact category selection

The inline menu groups the 19 check IDs into seven selectable categories: Python & shell regressions (3), web frontend/proxy lint/build (4), live application/Discord/FTP/database (3), live external imports (6), Android build/JVM tests (1), physical Android launch (1), and Python branch coverage (1). Python and web remain initially selected, with Run selected tests focused. The core live category uses generated fixtures; external imports require all six configured provider fixtures. Select coverage to enable the Python regression category automatically; deselecting Python also deselects coverage. Existing `--select=...` individual IDs, `--all`, other explicit flags and strict noninteractive release behavior are unchanged. Three category regression tests were added: 150 offline Python tests and 4/4 Python-only gate stages passed in the reconstructed checkout. No live services or full web/Android builds were run for this menu-only change.
