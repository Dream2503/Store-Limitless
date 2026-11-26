# Live integration testing

The full release gate (`./run_tests.sh --all`) runs all nine live service checks after the offline regression and web-build stages pass. Use `--offline` or `--python-only` for development without provider access. The live checks in `tests/integration/live_checks.py` use the running StoreLimitless API and FTP server rather than mock provider adapters. They do not start, build, deploy or publish the app.

## Prepare a disposable environment first

1. Run a separate LOCAL StoreLimitless instance on loopback, with a disposable PostgreSQL database, Redis instance and dedicated Discord storage channel/bot configuration. Use the application's existing local-only configuration mechanism. Never point these checks at personal/production data or a shared production Discord channel.
2. Configure two dedicated test account names starting `sltest_` (for example `sltest_primary` and `sltest_other`) and unique test-only passwords. No manual registration is needed. The harness tries login first, registers missing accounts via `/auth/register`, then requires a successful login to the expected username. It prepares the secondary account only when the database test is selected. Existing accounts are reused only if credentials match; passwords are never reset. Use an exclusive test instance with no concurrent users/jobs, because login/refresh intentionally purges expired trash.
3. Keep a private JSON configuration **outside the repository**, with permissions restricted to your user. Save it at `$XDG_CONFIG_HOME/storelimitless/integration.json` (or `$HOME/.config/storelimitless/integration.json` when XDG_CONFIG_HOME is unset). Alternatively set `STORELIMITLESS_TEST_CONFIG` to its absolute path. Only a validated live run reads `DATABASE_URL` from the local `core/utils/env.py` for both database assertions and guarded account cleanup. It does not modify the file, print its contents or load it during offline tests. Redis defaults to `redis://localhost:6379`, matching the application's local Redis endpoint. No `postgres_dsn` or `redis_url` fields are needed in the usual private JSON configuration. The API and both database connections must target the same disposable database. If the local env.py points elsewhere, set `cleanup_postgres_dsn` to the writable disposable database connection; the assertion connection defaults to that same URL and remains transaction-read-only. Optional `postgres_dsn` and `redis_url` overrides are preserved. Redis cleanup requires access to read and delete only the exact test account metadata/index keys. Never commit credentials.
4. Prepare small, authorized, stable source fixtures: an HTTP file and directory listing, a publicly accessible Google Drive file and folder, a short video you own or have permission to download on YouTube, and a seeded torrent of your own files. Use the actual production import output filenames relative to the newly created test folder, including any nested root directory. Record SHA-256 hashes independently from known-good fixture bytes. Use `sha256sum FILE` on Linux. For YouTube the expected hash must be the exact stored container produced by the tested format selection/mux configuration; provider changes or mux output differences require investigating and updating a known-good fixture, not accepting arbitrary bytes.
5. Install the existing requirements and run the test gate from the source checkout. The live tests expect the desktop/Redis backend, not the embedded Android SQLite backend. Each provider must be reachable by the test server, and external tools (e.g. yt-dlp, FFmpeg, libtorrent, Playwright when needed) must already work there.

Example structure of the **private** JSON file. Replace every illustrative URL, password, connection string, serial and hash with your own authorized test fixture values. The placeholder strings are intentionally not valid fixtures.

```json
{
  "disposable": true,
  "api_url": "http://127.0.0.1:8000",
  "account": {"username": "sltest_primary", "password": "REPLACE_TEST_PASSWORD"},
  "other_account": {"username": "sltest_other", "password": "REPLACE_TEST_PASSWORD"},
  "ftp_port": 2121,
  "timeout": 300,
  "fixtures": {
    "http": {"url": "http://127.0.0.1:8765/sample.bin", "sha256": {"sample.bin": "REPLACE_SHA256"}},
    "http_directory": {"url": "http://127.0.0.1:8765/folder/", "sha256": {"folder/sample.bin": "REPLACE_SHA256"}},
    "drive": {"url": "https://drive.google.com/file/d/REPLACE_ID/view", "sha256": {"sample.bin": "REPLACE_SHA256"}},
    "drive_folder": {"url": "https://drive.google.com/drive/folders/REPLACE_ID", "sha256": {"folder/sample.bin": "REPLACE_SHA256"}},
    "youtube": {"url": "https://www.youtube.com/watch?v=REPLACE_ID", "sha256": {"sample.mp4": "REPLACE_SHA256"}},
    "torrent": {"url": "magnet:?xt=urn:btih:REPLACE_HASH", "sha256": {"folder/sample.bin": "REPLACE_SHA256"}, "selected_files": [0]}
  },
  "adb_serial": "REPLACE_DEVICE_SERIAL",
  "android_package": "com.storelimitless.mobile"
}
```

Only selected services' configuration fields are required; for Discord only the disposable acknowledgement, API URL and primary account are needed. All fixtures are required for the full integration group; missing configuration is a failure, not a skip. Omit selected_files to import all files, or supply valid indices for HTTP directories/torrents. Paths in this example are illustrative; consult the actual source listing and expected import layout.

## Run

```bash
export STORELIMITLESS_TEST_CONFIG="$HOME/.config/storelimitless/integration.json"
./run_tests.sh --python-only --integration=discord
./run_tests.sh --python-only --integration=drive
./run_tests.sh --python-only --integration=database
./run_tests.sh --select=unit,discord,ftp,database
./run_tests.sh --all
./run_tests.sh --offline
./run_tests.sh --android --device
```

The bare command opens a test-selection menu in an interactive terminal; choose the desired services or Select full release gate. For the full gate without a menu, use `--all`. Non-interactive/CI bare invocations preserve the full gate. `--select=unit,discord,ftp,database` runs only these checks plus Python runtime validation; the selected live services share one account setup/cleanup cycle and require only their corresponding fixtures. A targeted pass is not a full release pass. The final command additionally selects Android compilation and the physical launch smoke test. The `--offline` command is development-only and cannot be combined with explicit live or device flags. `--device` alone can be used with `--python-only` and a device-only configuration (disposable acknowledgement, ADB serial and optionally package). If a prerequisite check fails, live stages are not started. A selected live check failing or timing out makes the release gate nonzero. No mode invokes build.sh. Integration stage totals are reported separately from Python unittest counts.

## Assertions

| Live check | Real behavior exercised |
|---|---|
| discord | Expanded 14-group live application workflow suite (see below), real Discord upload/download and media range requests, filesystem, share/ZIP, cancellation, clipboard and sessions |
| http | Direct HTTP source import, terminal job status, expected file inventory and downloaded SHA-256 |
| http_directory | HTTP listing import, optional file selection, exact relative file inventory and SHA-256 |
| drive | Google Drive file import and content integrity |
| drive_folder | Drive folder import, nested file inventory and content integrity |
| youtube | YouTube import through configured yt-dlp/media pipeline, expected output inventory and exact SHA-256 |
| torrent | Real magnet import with configured peers, optional selected file indices, expected file inventory and SHA-256 |
| ftp | Incorrect password rejection, real FTP login, STOR, listing, rename, RETR, REST resume, byte-for-byte HTTP download of the FTP-created file |
| database | Invalid password rejection, stored bcrypt hash, PostgreSQL and Redis file-record consistency, second-account access denial, rename, trash, restore, cache rebuild, copy, move, persisted session revocation and private-link invalidation |
| device | Authorized ADB device selected, standard emulator flags rejected, installed package, activity launch, process alive and foreground activity |

Each service creates its own unique /home/sltest-UUID workspace. The runner normally dismisses terminal jobs and deletes only that workspace through the application's trash/permanent-delete routes, and logs out. If a job remains active it requests cancellation and retains the workspace for inspection rather than racing deletion. A failure during cleanup is a failed check. After all selected live checks succeed, only accounts registered during that invocation are eligible for automatic deletion. The cleanup locks the PostgreSQL user row, checks the revoked session from the API against the same database, rejects active sessions, remaining directories/files (other than the default home and hidden clipboard), queued uploads/batches and mismatched Redis identity. It uses parameterized SQL and exact Redis keys, and the SQL transaction rolls back if the Redis operation fails before commit. Existing accounts and accounts from failed/partially completed runs are retained for inspection; a cleanup failure blocks the release. PostgreSQL and Redis are not a distributed atomic transaction: if the final SQL commit fails after cache removal, a login can rebuild the retained account cache. Logout revocation markers are not purged. Do not run concurrent live gates against the same test account. The current application deletes file metadata, not necessarily remote Discord attachment messages: test uploads may leave remote attachments. Clean the dedicated Discord channel yourself after confirming no remaining references. Never run this suite against your real storage account. The download verifier limits each file to 128 MiB and has a read deadline; the production import itself may download more before verification, so choose small fixtures in advance.

## Automatic registration and account cleanup

The first live run creates the configured missing test accounts, and subsequent successful runs can register them again after cleanup. Use the same private configuration as before. The local `DATABASE_URL` is loaded only during validated live setup, and is reused for guarded account deletion and read-only database assertions. If your API uses a different dedicated database, override it with `cleanup_postgres_dsn` rather than reusing production credentials. This connection needs SELECT and DELETE permissions on the relevant disposable tables. Optionally set `postgres_dsn` to a separate read-only connection to the same disposable database; otherwise assertions reuse the resolved cleanup URL with read-only transaction options. Redis defaults to `redis://localhost:6379` and may be explicitly overridden. Delete any obsolete placeholder connection fields from the private JSON to enable automatic defaults.

Example output for a successful new-account run:

```text
PASS: test account registered and authenticated
PASS: live discord
Live checks: 1 | passed: 1 | failed: 0
PASS: newly registered test account removed
```

The harness will not delete pre-existing accounts, even if their names start with sltest_. If a run fails, inspect the retained accounts/workspaces and their jobs in the disposable environment before any manual deletion. No remote Discord messages are deleted automatically by this account cleanup.

## Physical Android verification beyond launch

Enable USB debugging on a disposable, authorized phone, connect it, install the intended test APK separately, and use `adb devices` locally to get its serial. The runner does not install APKs, clear app data, enter credentials or force-stop other apps. Unlock the test phone and allow debugging. The automated check is **only** a real launch smoke test, not a Media3 instrumentation suite.

Before shipping, perform these additional checks on the installed test APK with the test account and real test media:

- Sign in, browse folders, upload and download a file and compare its hash with the original; background and resume a transfer; cancel a transfer and check cleanup.
- Play a known MP4 and MKV with multiple audio and subtitle tracks; verify first-frame latency, seeking across storage parts, playback controls, subtitle selection, audio switching, fullscreen and Back behavior. Inspect first-frame/byte metrics without exposing signed URLs. Measure actual bytes at first frame rather than assuming 10 MiB is sufficient for every media container.
- Test network loss/recovery, rotation, WebView/native state restoration, notifications and the Android cache-clear action, verifying that active transfers and metadata survive.
- Check PDF/image/text previews and supported device codecs. Record APK version, Android API level, fixture identity and observed result. A successful launch alone is not proof of playback.

Still not covered by this suite: physical UI automation and native media assertions, browser end-to-end tests, actual diskless production limits or rolling libtorrent storage reclamation, CDN expiry/retry stress, and full PostgreSQL backup/restore. These require additional targeted integration or performance work.

## Validation

The six new offline harness tests and all 74 existing unit/regression tests passed (80 total) in the reconstructed local Python checkout. The updated runner's Python-only path passed and selecting integration without configuration failed as intended. Eight subsequent release-gate dispatch regressions also passed (88 offline tests total), checking that the non-interactive plain command selects all live services, missing configuration is a failure and offline modes do not contact services. The actual live fixtures, disposable service configuration and authorized ADB device are not available in the coding environment, so none of the nine live checks or the physical launch check has been executed against real services/device here. Run them in the configured test environment to obtain actual results.

## Registration and cleanup validation

The new loopback HTTP registration tests and isolated PostgreSQL/Redis cleanup tests passed together with the existing offline suite: 114 tests total (88 existing, 12 registration, 14 cleanup). Real provider calls, database deletion and Redis transactions have not been run against the user's live environment; a successful configured live run is required to verify those operations.

## Database connection defaults validation

Seven new configuration regressions passed with the existing 114 offline tests (121 total). The tests use stub connection settings and verify default resolution, explicit overrides, invalid values, device/invalid-config isolation, and propagation to the database check and cleanup. Live provider and database execution remain unverified in the coding environment.

## Live application usage workflows

Selecting **Live: Discord + application workflows** (the existing `discord` service ID) now exercises 14 distinct real-API workflow groups rather than only a storage round trip. Run `./run_tests.sh --select=discord` or select this row in the interactive menu. The suite generates its own binary, Unicode text and valid WAV fixtures; no external fixture URLs or additional configuration are required for this selection. The running disposable backend, Discord channel, PostgreSQL and Redis must still be configured. Account registration, guarded account cleanup and workspace cleanup remain in effect. Each group prints RUN/PASS with elapsed seconds, or a named FAIL without credentials or signed URLs.

1. Discord readiness, invalid credentials rejection and account storage metadata.
2. Real 10 MiB + 4 byte upload, new login session midway, resumed byte offsets, multipart completion and storage-usage delta.
3. Full download SHA-256, HEAD length and range support, cross-chunk range, suffix and unsatisfiable range.
4. Unicode text upload, actual edit endpoint, metadata and private text preview including a partial range.
5. Generated WAV audio upload and Media3-style streaming: HEAD metadata, ETag, exact header/seek ranges and stale If-Range full-body behavior. This does not decode/play audio on a physical device.
6. Nested folder creation and forced metadata cache refresh.
7. File copy, rename and move; folder rename/move with descendant IDs, paths and file bytes preserved.
8. Real directory browsing and search.
9. Anonymous authentication rejection and intentional public file/folder shares with exact manifest and file content.
10. Private selection ZIP and public folder ZIP downloads, exact archive inventory, extracted bytes, CRC and resumed tail range.
11. File/folder trash and restore, public share visibility, and permanent deletion.
12. Logout revokes private file and ZIP links while intentional public shares continue working.
13. Partial upload cancellation, rejection of subsequent chunk requests and no saved cancelled file.
14. Text and binary clipboard entries persist across requests; delete only created entries and verify all pre-existing entries remain unchanged.

All subchecks are mandatory when the Discord service is selected; a failed assertion stops that workflow and identifies the failing group. Other provider service IDs are unchanged. Tests use the real app API, not mocked provider adapters, during live execution. Workspace and job cleanup runs in finally; if a service fails, newly created accounts are retained per existing safeguards. The fixtures can leave remote Discord attachment messages as before. Full browser DOM/UI automation, multi-file browser batch controls, native device playback and physical UI testing are still separate coverage gaps.

Local validation: nine new offline tests passed, bringing the reconstructed checkout to 147 passing Python tests and 4/4 Python-only gate stages. The complete new workflow was exercised with scripted API boundary responses, not real providers; ZIP byte checks, resumed offsets, error reporting and protection of existing clipboard entries were verified. The user's previous real Discord round trip/account cleanup passed on the earlier version, but this expanded live workflow still needs to run on the configured backend.

### Category menu configuration

The **Live application, Discord, FTP & database** category selects `discord,ftp,database` together; the existing private JSON needs `disposable`, `api_url`, `account` and `other_account`, with optional `timeout` and `ftp_port`. Local DATABASE_URL and localhost Redis are resolved automatically. No external `fixtures` object is required for that category. **Live external imports (fixtures required)** selects all six provider import checks and requires their six fixture entries as shown in the configuration example. To run one provider independently, use `--select=http` (or the appropriate existing check ID). Selecting the full release gate still requires all live fixtures and fails if any are missing. The Android device category additionally requires a physical device serial. Keep all credentials and configuration outside Git.
