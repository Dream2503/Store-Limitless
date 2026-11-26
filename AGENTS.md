# StoreLimitless Agent Instructions

> **Purpose:** Give every coding agent a reliable starting point for understanding, changing, testing, and documenting StoreLimitless.
>
> **Last reviewed:** 2026-11-26 against the repository's `main` branch.
>
> These instructions apply to the whole repository. Read this file before making changes. Then inspect the current source code and the relevant parts of `README.md`; this file is a map and a set of rules, not a substitute for investigating the implementation.

## 1. Non-negotiable working rules

1. **Understand before editing.** Do not start changing files based only on a user description, filename, old conversation, or assumption. Inspect the current implementation first.
2. **Trace the complete feature path.** Follow callers, callees, data structures, API contracts, persistence, background tasks, UI state, cancellation, and error handling that participate in the requested behavior. A feature can span the frontend, API, core transfer code, database, Redis, Discord, and Android.
3. **Treat current code as the implementation source of truth.** Use tests, schemas, configuration, and runtime/build scripts to confirm behavior. Documentation can lag. When you find a mismatch, verify which behavior is current and update the documentation in the same task.
4. **Preserve unrelated work.** Inspect `git status` and the diff before editing. Do not discard, overwrite, stash, reset, clean, or reformat unrelated user changes. Never use destructive Git operations unless the user explicitly requests them.
5. **Keep changes focused and complete.** Prefer a small end-to-end implementation over a broad rewrite. Do not leave placeholder functions, fake success paths, commented-out alternatives, or TODOs in place of requested functionality.
6. **Preserve compatibility deliberately.** Before changing a database field, API payload, serialized Redis value, persisted file format, URL, or frontend/backend contract, find every reader and writer and decide how existing data and clients remain compatible.
7. **Do not invent project facts.** If a path, command, feature, dependency, test, or behavior is uncertain, inspect it. Clearly distinguish verified facts from assumptions.
8. **Report validation honestly.** State exactly which checks were run and their results. Never say a build or test passed if it was not run. Explain environmental blockers such as missing local credentials or unavailable external services.
9. **Do not deploy or publish accidentally.** Some build modes deploy to Vercel and publish GitHub release assets. Do not run deployment or release-publishing workflows unless the user requested that outcome.
10. **Do not expose secrets.** Never print credentials, tokens, signed URLs, private configuration, or secret-bearing generated files in logs, responses, tests, commits, or documentation.

## 2. Mandatory project-context workflow

For every non-trivial task, use this workflow:

### Before editing

1. Read this `AGENTS.md` and the relevant `README.md` sections.
2. Inspect the current branch, working tree, and recent relevant history. Preserve the user's current changes.
3. Search for the feature's entry points, definitions, imports, call sites, routes, models, serializers, frontend consumers, and tests.
4. Trace the request from the initiating UI/API/runtime entry point through all affected layers to its storage or external-service boundary and back.
5. Inspect adjacent error handling, concurrency, retries, cancellation, cleanup, resource ownership, and security checks. These are common sources of regressions.
6. Identify the intended behavior and compatibility constraints before choosing an implementation.

### While editing

1. Keep existing architecture and naming conventions unless the task requires a deliberate architectural change.
2. Change all affected layers together. Do not make the frontend expect a new response while leaving the backend contract unchanged, or vice versa.
3. Preserve asynchronous behavior correctly. Do not block the event loop with long synchronous I/O or CPU work; use the project's existing offloading/concurrency patterns where appropriate.
4. Treat upload/download progress, queue ordering, cancellation, partial files, retries, and final database commits as correctness requirements, not cosmetic details.
5. Avoid unnecessary dependencies and do not silently replace an existing subsystem with a different service or provider.
6. Add or update tests for the changed behavior when the project has an appropriate test location or harness.

### Before finishing

1. Review the complete diff, not just the files you remember editing.
2. Run the most relevant tests, lint checks, type checks, syntax checks, and/or builds that are practical.
3. Check that no secrets, generated files, caches, local configuration, build outputs, or unrelated edits were included.
4. Update this `AGENTS.md` in the same task as required by **Section 10**.
5. Summarize the implementation, relevant files, validation performed, and anything not verified.

## 3. Product and architecture overview

StoreLimitless is a self-hosted, metadata-driven personal cloud-storage application. The tracked application combines:

- **Frontend:** React with Vite, located in `frontend/`.
- **Application API:** Python with FastAPI, located in `backend/server/`.
- **Core runtime and transfers:** Python service lifecycle, storage coordination, file transfer, streaming, external tools, and shared utilities in `core/`.
- **Database:** PostgreSQL for users, directory/file metadata, and ordered references to stored file chunks.
- **Coordination/cache:** Redis for cached models and upload-job/session state.
- **Remote file bytes:** Discord attachments. **Discord is the sole remote storage backend.**
- **FTP:** A virtual filesystem in `backend/ftp/` that uses the same application metadata and transfer model.
- **Android:** A native Android shell/WebView plus Chaquopy Python runtime and the React frontend, under `android/`.
- **Stable deployment proxy:** A separate Next.js service under `backend/storelimitlessbackend/`, used by the cloud deployment flow.
- **Release/build orchestration:** Root `build.sh`, with implementation scripts under `scripts/internal/`.

The separate Python SDK repository is not part of this tracked application tree. Do not assume SDK source lives in this repository.

### Architecture boundaries

- The browser talks to the StoreLimitless HTTP API; it does not talk directly to Discord or PostgreSQL.
- `backend/server/` owns HTTP routes, authentication, validation, and API-facing operations.
- `backend/database/` owns database models, PostgreSQL connectivity/schema setup, Redis integration, and database export utilities.
- `core/` owns application lifecycle, shared storage/transfer operations, Discord integration, streaming/byte-range reads, caching, progress, and supporting utilities.
- `backend/ftp/` provides a protocol adapter over the same virtual files/directories and transfer behavior. It is not a separate storage system.
- PostgreSQL stores metadata and ordered chunk references; Discord stores the file bytes.
- Redis supports coordination and cached/job state. It is not the durable file-byte store.
- `backend/storelimitlessbackend/` is a separate Next.js deployment service. Do not confuse it with the FastAPI application or the React/Vite frontend.

### Important product invariants

- Keep Discord as the only remote storage provider. Do not reintroduce Telegram, Telethon, data-center abstractions, provider selectors, or legacy `data_center` fields unless the user explicitly changes this product decision.
- Preserve the relationship between virtual directories, file metadata, and ordered Discord chunk references. A file must be reconstructed in the original byte order.
- Keep user/account scoping and ownership checks intact for database queries, public links, file operations, and upload jobs.
- Preserve the distinction between durable database state and transient Redis/cache/job state.
- Keep FTP operations consistent with the same virtual filesystem and file lifecycle used by the HTTP interface.
- Video/file streaming is based on reading stored source bytes with HTTP range/seek support. Android Media3 requests progressively stream the first required Discord range; complete-part cache and the legacy ordered path remain in place for non-Media3 clients. Do not introduce transcoding, remuxing, or a different media pipeline unless the task explicitly requires it. Inspect the current player and Android media implementation before changing media behavior.
- Browser-file batches and remote-import tasks have different flows. Inspect the current queue/session implementation rather than assuming they share the same lifecycle.

## 4. Repository map

Use this map to find likely entry points. Confirm current paths and responsibilities before editing; files may move over time.

| Path | Responsibility |
|---|---|
| `core/main.py` | Application startup/shutdown and coordination of API, frontend, FTP, Redis, and storage services |
| `core/config.py` | Runtime paths and configuration constants |
| `core/storage.py` | Shared storage/database abstractions and access points |
| `core/utils.py`, `core/utils_/` | Shared utilities and runtime helpers |
| `core/utils/discord_.py` | Discord-backed file-part storage integration |
| `backend/server/app.py` | FastAPI application construction and middleware |
| `backend/server/routers/` | HTTP route modules for accounts, directories, uploads, public routes, and related APIs |
| `backend/server/security.py`, `jwt_handler.py` | Password/public-token security and authentication token handling |
| `backend/database/connection.py` | PostgreSQL pool, schema initialization, and migrations |
| `backend/database/models/` | User, directory, and file persistence operations |
| `backend/database/redis_server.py` | Redis client, cache, and serialized job/session data |
| `backend/ftp/` | FTP server, authentication, handlers, and virtual filesystem |
| `frontend/src/` | React application, routes, views, upload workflows, and player UI |
| `backend/storelimitlessbackend/` | Separate Next.js proxy service |
| `android/app/` | Android app, WebView/native integration, Gradle and Chaquopy configuration |
| `android/app/src/main/java/com/storelimitless/mobile/NativeMedia3Controller.kt` | Embedded Media3 playback engine behind the existing React video UI |
| `android/app/src/main/java/com/storelimitless/mobile/YouTubeMediaMuxer.kt` | Native Android muxer for compatible separate YouTube AVC/AAC streams |
| `android/build_android.py` | Generates Android runtime configuration and invokes the Android release build |
| `scripts/internal/` | Internal desktop, Vercel, and Android build implementations |
| `scripts/tools/` | Developer integration and maintenance utilities |
| `scripts/benchmarks/` | Standalone performance benchmarks |
| `build.sh` | Public unified build/deploy/release entry point |
| `README.md` | User/developer documentation and detailed system behavior |

When investigating a feature, use repository-wide search to find all references rather than assuming the first matching file is the only implementation.

## 5. Data, storage, and transfer rules

### PostgreSQL and data model

- PostgreSQL is the durable source for accounts, virtual directories, file metadata, ownership, trash state, and the ordered references needed to reconstruct files.
- Inspect `backend/database/connection.py` and the relevant model module before changing schema or persistence behavior.
- Check both new-install schema creation and upgrade paths for existing databases.
- Prefer additive, repeatable, backward-compatible migrations. Do not drop or rewrite user data, remove columns, or change persistent formats without explicit user approval and a clear migration/rollback plan.
- Preserve transaction boundaries, uniqueness/ownership constraints, and consistency between file metadata and stored chunks.
- Use the project's existing database access patterns. Do not add ad-hoc connections or synchronous database work to async request paths without examining the established abstraction.

### Discord storage

- Discord is the sole remote byte-storage backend.
- Inspect the Discord integration and the upload/download helpers before changing chunk size, concurrency, attachment creation, link refresh, retries, or cleanup.
- Preserve chunk ordering and the durable message-reference fallback when a direct CDN URL expires.
- Do not log or expose Discord tokens, message secrets, or private attachment links.
- Never assume a Discord API call is instantaneous or infallible. Preserve appropriate rate-limit handling, retry limits, and cancellation behavior.

### Redis and job state

- Inspect the Redis client, serialization/deserialization code, key naming, expiration behavior, and every producer/consumer before changing cached or job data.
- Redis state may be transient. Do not make it the only copy of information required to recover durable files.
- **Directory/file metadata cache policy:** `User.get()` and ordinary authenticated tree/directory reads are cache-only. Do not add a PostgreSQL fallback on a cache miss. Rebuild the signed-in user's User/Directory/File cache only after a successful web/FTP login or the explicit `GET /auth/tree?refresh=true` action. The dashboard's refresh icon lives beside Clipboard and Theme controls; browser reload, Android pull-to-refresh, route reactivation, retry, folder navigation, and upload completion must not trigger a full metadata rebuild. The ordinary `GET /auth/tree` and `GET /auth/directory` paths read Redis, or SQLiteRedisClient on Android. The explicit refresh route authenticates the session separately so it can recover even when the User cache is missing.
- Keep upload job/session state consistent across creation, progress updates, completion, failure, cancellation, and cleanup.
- Android's sidebar cache-clear action may remove only reusable downloaded chunks under `Storage.CACHE_DIR` (`transfer/cached/`). Never clear `redis.sqlite3`, its WAL/SHM files, backups, active per-job transfer staging, or upload/download session state as part of that action.
- The clipboard backend document remains authoritative. Website and Android WebView clients maintain an account-scoped persistent IndexedDB snapshot, sync it after login and after the explicit PostgreSQL force-refresh action, and update it after clipboard mutations.
- When changing a serialized structure, account for old values that may remain in Redis until expiry or are read by another running version.

### Uploads, downloads, and streaming

- Trace the entire flow across browser/API, upload session, worker/queue, Discord chunk transfer, database finalization, Redis progress, and frontend tray.
- Preserve correct ordering, per-file status, progress semantics, and cleanup of temporary/partial data.
- Review concurrency limits and memory/disk usage before increasing parallelism or buffering.
- Cancellation must be safe against in-flight work and database finalization. Do not leave a partial file record or orphaned temporary state.
- For remote imports, inspect the source-specific downloader and its integration with the common upload path.
- For streaming changes, inspect byte-range parsing, seeking, cache behavior, Discord reads, HTTP response headers, browser player behavior, and Android playback separately. Do not infer Android behavior from desktop browser behavior.
- For HTTP directory imports, inspect `core/utils/http_directory.py`, `core/utils/playwright_runtime.py`, the Playwright startup check in `core/main.py`, and `storelimitless-backend.spec`. PyInstaller must collect the Playwright Python package and its bundled Node driver; Chromium itself is downloaded into the target user's persistent cache at executable startup. On Linux, dependency validation must inspect both the full Chromium executable and the separate `chromium_headless_shell` executable that headless launches use. If launch validation fails despite a clean `ldd` check, rerun the idempotent Chromium installer to repair a partial/missing headless-shell download, rerun Playwright's host dependency installer once, and perform a fresh headless launch check. Keep this setup optional to ordinary API startup, but surface detailed failure diagnostics and retry it when an HTTP directory is imported.
- A UI progress change is not complete unless the underlying API/job state supports it reliably.

## 6. Frontend and API contract rules

- The frontend is React/Vite. Check `frontend/package.json`, the lockfile, Vite configuration, and current route/component structure before changing tooling or dependencies.
- Keep API request/response shapes, authentication headers, error semantics, and frontend types/assumptions aligned.
- Inspect all API consumers before changing a route or payload. Search for route strings and field names across the repository.
- Preserve account scoping, loading/empty/error states, keyboard/touch behavior, and responsive layouts when modifying dashboard or upload UI.
- In `DashboardWorkspace.jsx`, the desktop file-table header and file rows must use the same CSS grid column template in the same order. When adding, removing, or resizing a column, update both templates together; otherwise headings drift away from their row values.
- Avoid duplicating backend business rules in the browser. The server remains responsible for authorization, validation, and durable mutations.
- If a change affects the public/stable proxy path, inspect both `backend/storelimitlessbackend/` and the FastAPI/tunnel registration and discovery flow.
- Avoid exposing internal service credentials or private upstream URLs in browser bundles or client-visible logs.

## 7. Android-specific rules

- Android uses the existing React frontend inside the native app and embeds the Python application runtime through Chaquopy. The Gradle configuration is under `android/app/`.
- Inspect the Kotlin/Java activity/WebView bridge, Python runtime entry point, Gradle configuration, Chaquopy source/dependency configuration, and frontend asset preparation before changing Android behavior.
- Keep Android-compatible Python dependencies in `requirements-mobile.txt` and verify that pinned packages and wheels are supported by the configured Chaquopy/Python version.
- The current Android build configuration uses Python 3.12, JDK 17, Gradle 8.13, Android SDK platform 36/build-tools 36.0.0, and Node.js 22.13 or newer. Confirm the scripts before changing these versions.
- The build prepares a generated Python source tree and generated runtime assets. Do not commit generated build output.
- `android/build_android.py` reads literal assignments from the **local-only** `core/utils/env.py` using Python AST parsing; it does not execute that file. Dynamic expressions such as `os.environ.get(...)` are not extracted by that parser.
- The Android build places configuration values into `assets/runtime/mobile-env.json`. In particular, secrets copied from `env.py` are extractable from the APK. Treat such APKs as credential-bearing private artifacts. Do not publish or share them publicly without first redesigning secret handling so server secrets are not embedded in the client.
- Preserve the APK's required runtime assets and certificate checks unless the task deliberately changes the Android configuration flow.
- **Android video playback uses the existing React player UI.** Keep `frontend/src/pages/dashboard/components/ViewFile.jsx` as the source of its visible controls and styling. Do not reintroduce a standalone native player Activity or a separate native controller interface. The embedded Media3 player uses streaming-specific low-buffer settings, records DataSource byte/range counters and first-frame timing, and reports a first-frame snapshot to the signed stream endpoint. Matroska cue-seek suppression remains a disabled diagnostic-only flag to preserve ordinary seeking.
- `android/app/src/main/java/com/storelimitless/mobile/NativeMedia3Controller.kt` is the Media3 playback/demuxing engine only. It renders a native `TextureView` behind the transparent WebView player surface. The existing React controls drive play/pause, seek, volume, speed, fullscreen, and track selection through `MainActivity.NativeTransfersBridge`. React owns the user's persistent playback-speed preference; do not overwrite it from Media3's state ticker while a temporary long-press/spacebar 2× speed is active. The controller must republish state and track lists when the UI reconnects to an already-open stream, and keep the display awake only while playback is active.
- When changing this integration, keep the native surface aligned to the React player bounds, including WebView/system-bar insets, resizing, scrolling, and fullscreen transitions. Android Back should exit native fullscreen before navigating away.
- Track menus must enumerate every track Media3 exposes from the source, not just formats where `Tracks.Group.isTrackSupported(index)` is true. Show unsupported tracks as present but unavailable; never silently omit them from counts. Only allow selection for supported formats. Do not claim a track exists if the extractor did not report it.
- Audio languages are derived from each track's format metadata. Preserve both the language code and descriptive label so alternate tracks such as English and Hindi remain distinguishable. If a user reports a missing track, inspect the Media3 track-discovery logs and, when possible, the source file before assuming the device can select it.
- The React audio and subtitle selectors remain visible on every video and enumerate all tracks exposed by Media3, the browser media-element track API, or the Matroska source scan, including unsupported entries with an explicit availability status and reason. Only supported/selectable tracks may be chosen. The Video selector is only useful when more than one video track is discovered; subtitle selection must include an Off option. After Shaka error 4032, preserve the independent Matroska inventory when the native HTML video fallback emits later metadata/track events. Browser PGS/VobSub bitmap subtitle entries are listed as unavailable; Android Media3 handles bitmap subtitle rendering natively when supported.
- Media3 subtitle text cues are forwarded to the existing React player overlay. Bitmap subtitles and advanced subtitle styling may need separate support; do not claim full support without testing actual files.

## 8. Local configuration and secret handling

**`core/utils/env.py` is intentionally local-only. It is not tracked by Git.**

- `.gitignore` ignores `core/utils/env.py`. Preserve that rule.
- The developer's local checkout is expected to contain a valid `core/utils/env.py` with the required assignments. Its absence from GitHub is intentional, not permission to remove imports.
- Keep existing imports such as `from core.utils.env import DATABASE_URL` intact unless the user explicitly requests a configuration redesign.
- Never create, commit, push, overwrite, or generate a replacement `core/utils/env.py`, even as a template, unless the user explicitly changes this policy.
- Never invent credentials or ask an agent to infer them. Do not copy the file's contents into source code, docs, tests, logs, issue comments, or commits.
- Normal Python imports require the local file to exist. Git ignore does not make a missing Python module magically importable.
- The Android build script parses selected literal values from the local file and bundles some of them into the APK. This makes the APK sensitive even though `env.py` itself is not committed.
- Before running a build that requires local configuration, check only whether the expected file exists and whether the required keys are present; do not print the values.
- Other generated credentials, `.env` files, tokens, session files, and private certificates must also remain out of commits.

## 9. Build, test, and validation guide

Inspect each script before running it. Commands and dependencies can change.

### Frontend

From `frontend/`:

```bash
npm install --prefer-offline --no-audit --no-fund
npm run lint
npm run build
```

### Separate Next.js proxy service

From `backend/storelimitlessbackend/`:

```bash
npm install --prefer-offline --no-audit --no-fund
npm run lint
npm run build
```

### Python and shell checks

Before any release build, run the root non-publishing regression gate `./run_tests.sh --all`. Bare interactive invocation prints an inline arrow-key multi-select menu of seven categories in the current terminal buffer with offline checks initially selected and the Run selected tests row highlighted; targeted passes are not full release certification. Existing flags and non-interactive default behavior remain compatible. It runs Python 3.12+ validation, Python and shell syntax checks, all discovered tests under `tests/`, React lint/build, Next.js proxy lint/build, and all nine live service checks against a dedicated disposable instance. Install dependencies and configure private live fixtures first. Missing dependencies, skipped tests, and failures cause a nonzero exit. Use `./run_tests.sh --offline` for offline development or `./run_tests.sh --python-only` for a quick backend check; neither certifies the live gate. for configured Android toolchains use `./run_tests.sh --android` to add debug Kotlin compilation and Gradle unit tests. No mode of this test runner publishes release assets. Use `./run_tests.sh --all && ./build.sh` to gate a release; the physical-device launch test is explicitly selected with `--device`. See `docs/TESTING.md`.

Run focused checks for the files changed. Common syntax checks include:

```bash
python -m compileall core backend
bash -n build.sh scripts/internal/*.sh
```

Compilation checks syntax only; they do not prove imports, external services, database operations, or runtime behavior work. Local-only configuration and optional native dependencies can affect runtime checks.

### Android

The normal public entry point is:

```bash
./build.sh android
```

This requires the local-only environment file and the Android toolchain/configuration described in Section 7. The internal Android builder can install/download build tools and SDK packages. Do not run it merely as a quick syntax check.

### Unified release builder

The root `build.sh` is not a harmless compile shortcut:

| Command | Current documented effect |
|---|---|
| `./build.sh` | Builds Linux/Windows LOCAL and CLOUD desktop executables, deploys the Vercel frontend, builds Android, and publishes the five release assets |
| `./build.sh frontend` | Deploys the Vercel frontend, builds Android, and replaces only the APK release asset |
| `./build.sh backend` | Builds the four desktop executables, builds Android, and publishes release assets without deploying Vercel |
| `./build.sh android` | Builds Android and replaces only the APK release asset |

Normal invocations preserve reusable build files and caches: do not add `gradle clean`, remove release directories, clear PyInstaller work/dist directories, delete SDK binary versions, or prune unrelated GitHub release attachments. Desktop executables are reused when source, frontend (for LOCAL), toolchain, and installed-package fingerprints match. Tool archives are reused when already cached; dependency managers update existing environments in place. Desktop executables, frontend outputs, and Android APKs use input fingerprints or Gradle's up-to-date checks to skip unchanged work. Android versionCode advances only when APK inputs change. Do not add destructive cleanup of build/cache paths unless the user explicitly requests a clean rebuild.

These modes can access external services, install missing tools, deploy, update named GitHub release assets, or publish credential-bearing APKs. Run only the mode explicitly required by the user. Prefer isolated lint/syntax/unit checks for ordinary code changes.

## 10. Documentation is part of every implementation

**Every task that changes application code must also review and update this `AGENTS.md` in the same task. Do not defer this to a future request.**

This applies to:
- New features and feature removals.
- Bug fixes and behavior changes.
- API, database, Redis, storage, upload, download, streaming, or authentication changes.
- Frontend routes, components, interactions, and user-visible behavior.
- Android/native/runtime/build/deployment/configuration changes.
- Refactors or file moves that change where an agent should look or how a subsystem works.

Required maintenance procedure:

1. Re-check the relevant sections against the actual code after implementation.
2. Update architecture, file maps, invariants, workflows, commands, configuration requirements, and known constraints wherever the change affects them.
3. If the implementation changes code but does not change any standing instruction or architecture description, still add a concise entry to **Recent implementation notes** so this file is updated in the same task.
4. Keep those notes useful and compact. Retain the latest 10 entries; consolidate or remove older entries when their information is already represented in the current guide.
5. Do not document speculative behavior or claim a feature exists until it is implemented and verified.
6. If the task cannot update this file, explain the specific blocker in the final report. Do not claim that documentation was updated when it was not.

### Recent implementation notes

- **2026-11-27:** Compressed the inline test selector from 19 individual check rows to seven categories; separate core live application/Discord/FTP/database from six external provider imports requiring fixtures. Preserve default offline selection, Run focus, coverage dependency, strict full release gate and individual CLI check IDs. Three new regressions passed (150 offline tests, Python-only gate 4/4); no live services or full builds run.
- **2026-11-27:** Expanded existing `discord` live service into 14 real application workflow groups, with generated binary/text/WAV fixtures, upload resume/cancel, metadata and range/ETag/Media3-style API checks, text edits, nested CRUD/search, public file/folder shares, private/public ZIP extraction and range resume, trash/restore, session revocation and clipboard persistence. Menu labels this Discord + application workflows; per-step RUN/PASS/FAIL and durations show actual work. Existing fixture requirements, service IDs and cleanup safeguards preserved. Nine new offline harness tests passed (147 total, Python-only gate 4/4); expanded live checks need disposable backend verification. Do not equate API media range tests with native playback.
- **2026-11-27:** Replaced the full-screen curses test menu with an inline ANSI/POSIX selector; previous shell output stays intact, Run selected tests is highlighted initially, and terminal settings are restored before dispatch/cancel. Existing selections, flags, and live cleanup remain unchanged. 138 offline tests passed (four additional), with real Linux pseudo-terminal Enter/navigation/cancel and terminal restoration verified. No live services or full builds run.
- **2026-11-26:** Added a dependency-free curses multi-select test menu to bare interactive `./run_tests.sh`; Up/Down, Enter/Space, Home/End, cancel, full/all/clear/run actions. Default selection is offline; `--all` bypasses menu for strict releases; `--select=CHECKS` runs targeted checks including multiple live services in one guarded account lifecycle. Existing flags/non-interactive defaults preserved. 134 offline tests passed (13 new); actual terminal keyboard and cancellation verified against a stub runner. No live providers or full web/Android builds exercised.
- **2026-11-26:** Live integration now defaults PostgreSQL assertions and guarded cleanup to the same local DATABASE_URL and Redis to redis://localhost:6379; preserve explicit private cleanup_postgres_dsn/postgres_dsn/redis_url overrides. Resolve only after configuration validation; keep assertions transaction-read-only and never log secrets. Seven configuration regressions passed (121 offline total); real provider/database execution remains unverified.
- **2026-11-26:** Live setup registers missing configured sltest_ accounts through the API, then authenticates; duplicate usernames never trigger password resets. After every selected live service passes, delete only accounts created by that invocation via guarded PostgreSQL/Redis cleanup. Read local DATABASE_URL only during validated live setup (private cleanup_postgres_dsn override); verify revoked API session, user identity, empty workspace, no active sessions/jobs and matching Redis metadata before deletion. Preserve existing/failed-run accounts, fail on cleanup errors and never print/commit secrets. 114 isolated tests passed; real services/database deletion require local verification. See `docs/INTEGRATION_TESTS.md`.
- **2026-11-26:** Made all nine live services mandatory in plain `./run_tests.sh`; default private config is under XDG_CONFIG_HOME or HOME/.config/storelimitless/integration.json, with STORELIMITLESS_TEST_CONFIG override. Missing configuration or live failure blocks release. Use `--offline` for offline development, `--python-only` for quick checks, explicit `--integration=SERVICE` for targeted services and `--device` for physical launch. Eight dispatch tests passed (88 offline total); no actual live services or physical devices were available.
- **2026-11-26:** Added opt-in live integration checks via `./run_tests.sh --integration[=SERVICE]` and physical Android ADB launch smoke via `--device`. Require dedicated disposable server/account/fixtures and private external config; never read or commit env.py. The harness uses the real API, FTP and read-only PostgreSQL/Redis verification and leaves active workspaces for manual cleanup. Six harness regressions passed with the existing 74; actual live services/device are not yet executed. See `docs/INTEGRATION_TESTS.md` for setup and remaining manual playback/UI checks.
- **2026-11-26:** Expanded the offline regression suite to 74 cases, adding real SQLite metadata, production growing-upload, stream/cache, HMAC share-token and FTP adapter tests with isolated service dependencies. `./run_tests.sh --coverage` adds optional Python branch coverage HTML/JSON under `build/test-coverage/`; use `--python-only --coverage` for Python-only coverage. See `docs/TESTING.md` for per-feature gaps; no live service, physical-device or production diskless integration is certified by this suite.
- **2026-11-26:** Disabled Next.js proxy interactive agent-upgrade reminders and agent feedback in `backend/storelimitlessbackend/next.config.ts`. Keep regression and release builds free from coding-agent prompts; review security upgrades separately. Preserve genuine lint/build exit failures.
