# StoreLimitless release regression checks

Run the root script from any working directory before building a release:

```bash
./run_tests.sh && ./build.sh
```

For Android release preparation, use `./run_tests.sh --android && ./build.sh android`.
The Android option requires the configured SDK, JDK, Gradle, Chaquopy host Python and generated Android workspace. It checks debug Kotlin compilation and Gradle unit tests, not physical-device playback.

## Commands

- `./run_tests.sh`: Python 3.12+ runtime, Python source syntax, shell syntax, all unittest files under tests/, React lint/build, Next.js proxy lint/build.
- `./run_tests.sh --python-only`: fast Python and shell checks; does not run web or Android checks.
- `./run_tests.sh --android`: default checks plus Android debug checks.
- `./run_tests.sh --help`: list options.

Select a different interpreter with PYTHON=/path/to/python and an installed Gradle with GRADLE_BIN=/path/to/gradle. The default runner requires installed dependencies; it never silently installs them, deploys a service, publishes a release or uploads any payload to Discord. Install Python requirements and run npm ci in frontend/ and backend/storelimitlessbackend/ as needed. A build may need its usual configured environment. Do not publish credentials.

All selected stages report PASS or FAIL. A failing stage, skipped Python test, missing dependency or empty test suite produces a nonzero status. A successful run covers only the selected checks. The script does not invoke build.sh.

The runner reports the selected Python executable and version and stops immediately if Python is older than 3.12.

The Next.js proxy configuration disables interactive agent-upgrade reminders and agent feedback. This prevents a cancelled coding-agent upgrade from failing an otherwise successful build. Review framework security upgrades separately; genuine Next.js build failures remain release-gate failures.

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

The newly added ZIP tests reproduced a bug in virtual ZIP range reads. Central-directory records were placed at per-file end offsets instead of after all local entries. The production fix advances a cursor starting at central_directory_offset. The regression compares every 17-byte resumed segment with the corresponding bytes of a complete archive and verifies exact reconstruction.

## Remaining integration checks

Before publication, use a disposable account/test database and authorized sample files. Check sign-in/sign-out, ownership isolation, directory and file create/rename/move/trash/restore, browser and Android uploads, HTTP and Drive imports, FTP, torrent selection and integrity, YouTube merging, download/resume, share links, and Android video seeking, multiple audio tracks and subtitles. Verify bytes and hashes, cancellation cleanup, storage limits, and actual first-frame measurements.

The diskless and torrent-buffer tests cover isolated primitives only; they do not certify that live production routes have been migrated or libtorrent storage is bounded. No device, live Discord, Google Drive, YouTube, torrent peer, PostgreSQL/Redis or FTP integration is performed by the unit test runner. Frontend build/lint does not replace browser end-to-end testing. Never interpret a green gate as proof that every feature works.

## Validation of this change

36 Python tests passed in a local subset of the pinned repository, with the tested existing module/test files matched by Git blob hashes. The runner's Python-only path and failure/argument handling were exercised in that subset. The full repository could not be cloned in the execution environment; shell syntax of the runner was checked, not every release script. Web dependencies, full release build, Android and live integrations were unavailable and were not certified. Run the complete gate in your configured checkout before publishing.
