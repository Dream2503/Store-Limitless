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
6. Validate changes using disposable checks outside the repository. Do not commit test folders or test files, per the user's request.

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
- **Android:** A native Android shell/WebView plus Chaquopy Python runtime and the React frontend, under `android/`.
- **Stable deployment proxy:** Cloudflare CDN Worker under `backend/cloudflare/`.
- **Release/build orchestration:** Root `build.sh`, with implementation scripts under `scripts/internal/`.

The separate Python SDK repository is not part of this tracked application tree. Do not assume SDK source lives in this repository.

### Architecture boundaries

- The browser talks to the StoreLimitless HTTP API; it does not talk directly to Discord or PostgreSQL.
- `backend/server/` owns HTTP routes, authentication, validation, and API-facing operations.
- `backend/database/` owns database models, PostgreSQL connectivity/schema setup, Redis integration, and database export utilities.
- `core/` owns application lifecycle, shared storage/transfer operations, Discord integration, streaming/byte-range reads, caching, progress, and supporting utilities.
- PostgreSQL stores metadata and ordered chunk references; Discord stores the file bytes.
- Redis supports coordination and cached/job state. It is not the durable file-byte store.
- `backend/cloudflare/worker.mjs` implements discovery, public redirects and DAV forwarding.

### Important product invariants

- Keep Discord as the only remote storage provider. Do not reintroduce Telegram, Telethon, data-center abstractions, provider selectors, or legacy `data_center` fields unless the user explicitly changes this product decision.
- Preserve the relationship between virtual directories, file metadata, and ordered Discord chunk references. A file must be reconstructed in the original byte order.
- Keep user/account scoping and ownership checks intact for database queries, public links, file operations, and upload jobs.
- HTTP login sessions are positive PostgreSQL records in device_sessions, keyed by SHA-256 of the signed device credential and linked to the stable users.session_id UUID. No login TTL or startup epoch. Logout removes only the presented hash. Private stream/download/ZIP links require a live device session; never authorize using only the account UUID or absence of a revocation marker.
- Preserve the distinction between durable database state and transient Redis/cache/job state.
- Video/file streaming is based on reading stored source bytes with HTTP range/seek support. Android Media3 requests progressively stream the first required Discord range; complete-part cache and the legacy ordered path remain in place for non-Media3 clients. Do not introduce transcoding, remuxing, or a different media pipeline unless the task explicitly requires it. Inspect the current player and Android media implementation before changing media behavior.
- Browser-file batches and remote-import tasks have different flows. Inspect the current queue/session implementation rather than assuming they share the same lifecycle.

## 4. Repository map

Use this map to find likely entry points. Confirm current paths and responsibilities before editing; files may move over time.

| Path | Responsibility |
|---|---|
| `core/main.py` | Application startup/shutdown and coordination of API, frontend, Redis, and storage services |
| `core/config.py` | Runtime paths and configuration constants |
| `core/storage.py` | Shared storage/database abstractions and access points |
| `core/utils/`, `core/runtime/`, `core/cache.py` | Shared utilities, process lifecycle and synchronized cache |
| `core/discord_storage.py` | Discord-backed file-part storage integration |
| `backend/server/app.py` | FastAPI application construction and middleware |
| `backend/server/routers/` | HTTP endpoints for accounts, files, uploads, public routes |
| `backend/server/services/` | API service and upload-job state |
| `core/ingestion/`, `core/torrent/`, `core/transfers/` | Remote import, torrent primitives, and transfer coordination |
| `backend/server/security.py`, `jwt_handler.py` | Password/public-token security and authentication token handling |
| `backend/database/connection.py` | PostgreSQL pool, schema initialization, and migrations |
| `backend/database/models/` | User, directory, and file persistence operations |
| `backend/database/redis_server.py` | Redis client, cache, and serialized job/session data |
| `frontend/src/` | React application, routes, views, upload workflows, and player UI |
| `backend/cloudflare/` | CDN registry and DAV Workers |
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
- **File chunk references:** Login and explicit refresh query lightweight metadata and JSONB array counts only. Listing models are unloaded and carry a part count; never overwrite links from an unloaded model. Individual content operations hydrate the selected file, with owner/version-scoped Redis keys and expiry. ZIP folder selections hydrate selected entries; SQLite listing projections accept the new count field and legacy links. Normal startup skips schema DDL when direct pg_catalog row checks confirm the current schema. Do not use information_schema.columns or deparse defaults for the readiness probe; these may acquire application relation locks. Actual migrations retain bounded lock/statement waits. Desktop shutdown closes the PostgreSQL pool.
- **Directory/file metadata cache policy:** User.get() and warm tree/directory reads remain cache-only. Explicit password login or GET /auth/tree?refresh=true rebuilds the account cache; additionally, after successful durable device-session authorization, a missing account cache is rebuilt through single-flight recovery so restarts do not require a login. Never recover metadata for an unauthenticated request. Ordinary navigation, reload, and upload completion must not rebuild a warm cache.
- Keep upload job/session state consistent across creation, progress updates, completion, failure, cancellation, and cleanup.
- LOCAL desktop and Android sidebar cache-clear actions may remove only reusable downloaded chunks under `Storage.CACHE_DIR` (`transfer/cached/`). Never clear `redis.sqlite3`, its WAL/SHM files, backups, active per-job transfer staging, or upload/download session state as part of that action.
- The clipboard backend document remains authoritative. Website and Android WebView clients maintain an account-scoped persistent IndexedDB snapshot, sync it after login and after the explicit PostgreSQL force-refresh action, and update it after clipboard mutations.
- When changing a serialized structure, account for old values that may remain in Redis until expiry or are read by another running version.

### Uploads, downloads, and streaming

- Trace the entire flow across browser/API, upload session, worker/queue, Discord chunk transfer, database finalization, Redis progress, and frontend tray.
- Preserve correct ordering, per-file status, progress semantics, and cleanup of temporary/partial data.
- Review concurrency limits and memory/disk usage before increasing parallelism or buffering.
- Cancellation must be safe against in-flight work and database finalization. Do not leave a partial file record or orphaned temporary state.
- For remote imports, inspect the source-specific downloader and its integration with the common upload path.
- For streaming changes, inspect byte-range parsing, seeking, cache behavior, Discord reads, HTTP response headers, browser player behavior, and Android playback separately. Do not infer Android behavior from desktop browser behavior.
- For HTTP directory imports, inspect `core/ingestion/http_directory.py`, `core/ingestion/browser.py`, the Playwright startup check in `core/main.py`, and `storelimitless-backend.spec`. PyInstaller must collect the Playwright Python package and its bundled Node driver; Chromium itself is verified/downloaded into the target user's persistent cache by a dedicated startup background worker, not on the server readiness path. On Linux, dependency validation must inspect both the full Chromium executable and the separate `chromium_headless_shell` executable that headless launches use. If launch validation fails despite a clean `ldd` check, rerun the idempotent Chromium installer to repair a partial/missing headless-shell download, rerun Playwright's host dependency installer once, and perform a fresh headless launch check. Keep this setup optional to ordinary API startup, but surface detailed failure diagnostics and retry it when an HTTP directory is imported.
- A UI progress change is not complete unless the underlying API/job state supports it reliably.

## 6. Frontend and API contract rules

- The frontend is React/Vite. Check `frontend/package.json`, the lockfile, Vite configuration, and current route/component structure before changing tooling or dependencies.
- Keep API request/response shapes, authentication headers, error semantics, and frontend types/assumptions aligned.
- Inspect all API consumers before changing a route or payload. Search for route strings and field names across the repository.
- Preserve account scoping, loading/empty/error states, keyboard/touch behavior, and responsive layouts when modifying dashboard or upload UI.
- In `DashboardWorkspace.jsx`, the desktop file-table header and file rows must use the same CSS grid column template in the same order. When adding, removing, or resizing a column, update both templates together; otherwise headings drift away from their row values.
- Avoid duplicating backend business rules in the browser. The server remains responsible for authorization, validation, and durable mutations.
- If a change affects the public/stable proxy path, inspect `backend/cloudflare/worker.mjs` and the FastAPI/tunnel registration and discovery flow.
- Avoid exposing internal service credentials or private upstream URLs in browser bundles or client-visible logs.

## 7. Android-specific rules

- Android uses the existing bundled React frontend. At startup `BackendSelection.kt` discovers and probes the registered hosted HTTPS tunnel first, using the embedded Chaquopy backend directly on failure (or to preserve active local transfers), without opening a Colab notebook or waiting for it to start. Remote WebView serves only APK-owned frontend assets under the established hosted frontend origin; do not expose runtime credentials or load remote HTML with native bridges. Native downloads, Media3 and cache operations use the selected backend; keep mode-specific session tokens and do not switch an active transfer between backends. The Gradle configuration is under `android/app/`.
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

### Cloudflare Worker

Run `node --check backend/cloudflare/worker.mjs` and disposable routing checks before deployment. Do not commit test files.

### Python and shell checks

The standalone Python test suite, live integration harness and interactive runner were removed at the user's request. Validate changes directly with the relevant non-publishing syntax, lint, compile and manual smoke checks before release. Use a disposable environment for manual checks involving uploads, account mutations or external providers. No automated release gate is provided.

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
| `./build.sh` | Builds Linux/Windows LOCAL and CLOUD desktop executables, deploys the Vercel frontend, builds Android, and builds all five local release artifacts |
| `./build.sh frontend` | Deploys the Vercel frontend, builds Android, and replaces only the APK release asset |
| `./build.sh backend` | Builds the four desktop executables, builds Android, and produces release artifacts without deploying Vercel |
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

- **2026-12-05:** Android external file handoff uses StoreLimitless-themed app selection and file-preparation dialogs that follow the saved light/dark appearance. Compatible apps show their installed icons; downloads show progress and retain cancellation cleanup. Android build/device validation pending.

- **2026-12-04:** Shared modal Back controller: browser same-route history guard preserves React Router key/index/state; topmost visible overlay consumes Back, Escape and non-editing Backspace; Android delegates before directory history while native fullscreen remains first. Busy mutation dialogs retain safe-close guards. Tray restore/minimize never cancels jobs. Clipboard composer/preview, dashboard dialogs, nested file selection, library/session subpanels and video menus registered. Closed history guards are drained on Forward or on return from a real route, including opening a file from Library; route navigation uses the original push behavior. Browser/device integration validation pending.

- **2026-12-04:** Packaged LOCAL desktop runtime config explicitly exposes HOST_MODE. Show Clear cache on its matching local/LAN frontend and Android localhost only, confirm desktop requests and report reclaimed bytes, reject redirects and CLOUD backend DELETE /auth/cache. Preserve existing cache scope and native Android handling. Source-mode Vite and ordinary hosted clients do not expose the action. Live builds pending.

- **2026-12-04:** Restrict Android Clear cache to localhost mode via the existing isHostedBackend bridge, hide on hosted/ordinary browser clients, guard the native entry and pin its DELETE request to LOCAL_API. Separate library metadata-save errors from pagination-load errors. Browser/APK runtime testing pending.

- **2026-12-04:** Videos library loads successive batches automatically in one continuous scrollable list; preserve loaded rows on request failure, retry the failed batch, deduplicate IDs, and reset on search/tab changes. Library sidebar action now sits directly below Trash in the main navigation group. Other tabs retain manual pagination. Frontend-only; browser/device validation pending.

- **2026-12-04:** Python 3.10 compatibility audit: the bounded binary-stream producer/consumer uses a structured gather/cancel/drain fallback when asyncio.TaskGroup is unavailable. Modern Python keeps TaskGroup. Source closure and acknowledgement draining remain bounded by existing transfer callbacks. Native integration test pending.

- **2026-12-04:** Regression review: guarded Movi controls against bubbling from UI elements, preserved the latest position when a cached canvas viewer is reactivated, prevented resume checkpoints before canvas seek completion, reset stale lookup on inactive views, caught transport/resize errors, and required explicit libpq restore connection fields. No visual design changes. Live media/restore verification pending.

- **2026-12-04:** Organization-only pass: extracted video player from ViewFile, separated PDF/media preview and shared preview helpers, split upload tray cards/pure helpers, separated HTTP directory listing from importing, consolidated resumable HTTP transport into http_stream, split upload batch and remote-link routers. Keep public exports and route registration order. Moved function bodies unchanged; full build/runtime validation pending.

- **2026-12-04:** Added opt-in non-mutating PostgreSQL custom archives and verified checksum/TOC with fresh-database-only transactional restore. Preserve numeric IDs and file_activity references; exclude login sessions, keep backups outside the checkout, use libpq environment credentials. Legacy CSV compaction remains separate and is not recommended for disaster recovery. Live PostgreSQL and Discord file round-trip tests pending.

- **2026-12-04:** Added Movi-Player 0.4.1 as preferred desktop-browser decoding engine using a pinned lazy CDN import, with original Shaka/native fallback. Preserve existing control UI and native Android Media3; map transport, volume, speed, tracks, timeline and playback checkpoints to the canvas engine. Fallback on load/decoder errors, stalls and multi-video tracks. Live codec/visual validation pending.

- **2026-12-04:** All private video opens now read the saved PostgreSQL playback position before starting the player; Library and normal folder navigation behave identically. Media3 receives its initial seek position through a backwards-compatible bridge, browser seeks after metadata; checkpoints serialize per login/file and save on pause, page hide, viewer exit and periodically. Finished video resets to zero. Lookup failures allow playback without overwriting saved history. No schema change. Live browser/APK validation pending.

- **2026-12-04:** Library includes All files, individual removal of Recent and Continue watching records, and timeout-bounded activity updates. Playback writes require actual playback. Serialize session revocations through the account row lock and suppress drawer gestures while library/session dialogs are open.

- **2026-12-04:** Added authenticated session listing and revocation of individual/all other logins. Store bounded login User-Agent metadata in an automatically migrated device_sessions column, derive separate public identifiers from token hashes, scope all queries to authenticated account, never revoke current login through management routes. Library excludes reserved system files. No two-factor authentication added. Runtime validation pending.

- **2026-12-04:** Added private account-synchronized file library (favorites, recent previews, tags, media lists and video continue-watching). PostgreSQL `file_activity` stores metadata with owner-checked endpoints and cascade deletion; library queries exclude trash. Shared views do not record activity. No chunk storage changes. Playback checkpoints are best-effort; live migration/device validation pending.

- **2026-12-03:** Enter in the single-link import field now activates the existing Import button instead of inserting a newline, for both standalone and modal upload views. Retain multiline paste validation for rejecting multiple links, long magnet readability, disabled-state and key-repeat guards, and IME composition. Android keyboard action hints Go. Browser/device validation pending.

- **2026-12-03:** Guarded HTTP imports (direct URLs and HTTP directory children) with genuinely unknown lengths can reserve currently unallocated disk capacity alongside known-size transfers. Admit at most one unknown-size lease at once; native/unguarded and Drive unknown jobs still require exclusive admission. Retain the byte-write guard and fixed capacity budget; shrink an unknown reservation immediately if the actual GET reveals a valid size, and release it on normal cleanup. Known jobs can use capacity subsequently freed by other transfers. Live transfer verification pending.

- **2026-12-03:** Hosted frontend tunnel recovery shares a health-checked recovery attempt and backs off failed rediscovery up to 30 seconds. Do not replay POST/PATCH after an ambiguous network failure. Upload status polling backs off from 2 to 30 seconds on failed requests while retaining the last server snapshot, and resumes normal polling after success. Data remains direct to Quick Tunnel; no CORS policy expansion or Worker data proxy. Live outage validation pending.

- **2026-12-03:** Direct HTTP size probes accept full-file 200 responses to Range requests and fall back to an ordinary streamed GET header check without reading payload. Direct HTTP/Drive imports now verify their actual response size before staging, release and requeue incorrect leases, and report unknown-size waiting explicitly. Scheduler logs distinguish remaining reservation capacity from unknown-size blocking. Truly unknown sources retain exclusive admission; known files still bypass jobs that do not fit. Live remote-source tests pending.

- **2026-12-03:** HTTP directory children now probe exact source sizes instead of reserving rounded listing badges (IEC units use base 1024). Verify actual GET/Drive size before staging; release and requeue mismatched reservations through normal global capacity admission, use exclusive admission for unknown lengths, retain disk guards and independent file concurrency. Live source validation pending.

- **2026-12-03:** Android upload-state lock exceptions now come from the SQLite adapter instead of importing desktop-only redis-py. Local lock timeout and context-manager ownership errors follow the Redis client contract. Upload-worker and group cancellation checks support Python 3.10; scheduler timeout compatibility was fixed in the preceding commit. Android still uses SQLite and desktop still uses Redis. Runtime APK verification pending.

- **2026-11-28:** Migrate CLOUD registration/discovery to `cdn.storelimitless.workers.dev`, retain direct Quick Tunnel API traffic and Vercel frontend, and generate stable cloud share URLs on the CDN. `webdav.storelimitless.workers.dev` maps root to /webdav/ with streaming and root-relative hrefs; direct DAV fallback remains. Workers KV stores a single tunnel record. `./build.sh proxy` deploys the Workers with the existing registration secret; the Vercel API deployment is retained only until live cutover validation. Preserve LOCAL mode, credentials, and direct uploads.

- **2026-11-28:** Replace the CDN DAV external rewrite with an uncached HTTP 307 redirect to the validated registered Quick Tunnel, canonicalizing only the DAV root and preserving subpaths and query. This is an entry point, not a transparent mount proxy; native DAV clients may reject cross-origin redirects, and platform challenges can still occur before routing. Keep direct mount helper and startup direct URL as supported fallback; other API routing remains unchanged. Deploy proxy separately.

- **2026-11-28:** Extend the stable Vercel `/api/current-upstream` discovery JSON with direct `webdav_url` and `gnome_dav_url` fields derived from the existing validated Redis tunnel origin. Preserve `api_url` and `updated_at` for existing clients. Startup identifies the shared discovery endpoint; native DAV authentication and transfer remain direct to Cloudflare. GNOME does not mount a JSON discovery URL. Add standard-library client resolver (`python -m core.webdav_endpoint --mount`) that validates the existing api_url and hands the direct URI to gio without passing credentials through the CDN. Works with older discovery responses. Deploy proxy once only for explicit new JSON fields; no extra tunnel or registration.

- **2026-11-28:** User chose direct random Cloudflare Quick Tunnel WebDAV only. CLOUD startup always advertises the current direct tunnel (HTTPS and GNOME davs://), checking its anonymous DAV handshake and reporting failure without switching to Vercel. Vercel's authenticated browser challenge persists despite a custom bypass and system bypass is plan-restricted. API discovery, existing proxy deployment tooling, LOCAL FTP and storage remain unchanged. No Vercel deployment needed for direct mounts.

- **2026-11-28:** Fixed misleading CDN WebDAV deployment instructions: public `./build.sh backend` deliberately leaves Vercel unchanged; new `./build.sh proxy` dispatches only the internal Vercel API deployment and verifies the production health routing marker. CLOUD startup probes OPTIONS (DAV class and current upstream identity) plus anonymous PROPFIND (401 Basic) without redirects/credentials, and falls back to the direct tunnel if the stable endpoint fails. No change to storage or FTP. Live deployment and authenticated client validation remain pending.

- **2026-11-28:** CLOUD WebDAV uses the stable CDN hostname, with the Vercel proxy externally rewriting DAV methods (including OPTIONS) to the validated registered HTTPS tunnel. Preserve the trailing slash, Basic authentication and byte ranges; disable CDN caching. The backend accepts stable and direct HTTPS Destination/Origin hosts only. Startup replaces the unconfigured cloud FTP notice with WebDAV/GNOME URLs, leaving LOCAL FTP and optional public FTPS intact. Deploy API proxy separately; live Vercel WebDAV method forwarding and playback remain unverified.

- **2026-11-28:** Added an authenticated WebDAV class-1 subset to the existing FastAPI app at /webdav/ (router in backend/server/routers/webdav.py). CLOUD and LOCAL startup print the current endpoint; CLOUD uses HTTPS and GNOME davs://. Reuse account metadata, FTP's safe PUT publication and progressive HTTP range reads. Support Depth 0/1, file MOVE/COPY, collection MOVE and trash; no locks/dead properties/collection COPY or overwrite. PUT stages isolated payloads (95 MiB CLOUD, 1 GiB LOCAL). No new storage provider or database tables. Live tunnel/client and full suite validation pending.


- **2026-11-27:** Android probes the hosted registry/tunnel at startup, uses the bundled UI and selected remote API when healthy, otherwise starts loopback Python. Native download/ZIP, Media3, cache and transfer job routing follow selection; hosted/local tokens are separated. Full APK, hosted service and browser playback tests remain pending.

- **2026-11-27:** Replace startup readiness probe with direct catalog joins to avoid relation locks from default deparsing; preserve real migrations and lock timeouts. Bound idle-in-transaction time for schema and metadata operations and explicitly close the desktop PostgreSQL pool on shutdown. Live database lock reproduction and runtime validation pending.

- **2026-11-27:** Reduce login metadata transfer by selecting part counts instead of Discord links. Hydrate owned file links on demand; guard metadata-only writes; coalesce cache rebuilds and replace metadata hashes atomically. SQLite projection supports lightweight records. Skip redundant startup DDL and bound migration lock/statement waits. Live PostgreSQL/Redis/browser and Android tests remain pending.

- **2026-11-27:** Move HTTP authentication sessions out of PostgreSQL into the existing Redis/Android SQLite facade, with a startup epoch, 24-hour TTL and positive checks for bearer requests, session-bound private links. Remove schema creation of auth_sessions; operators can drop the old table after updating all backends. No existing sessions migrated; no deployment or live service validation performed.

- **2026-11-27:** Fixed mobile file-sort select retaining its green focus outline after a pointer/touch selection. Blur only after pointer-originated changes; retain visible keyboard focus and existing sorting behavior. Five isolated handler/accessibility assertions passed. Real mobile rendering and full frontend build not run; no deployment or release.
- **2026-11-27:** Added compact mobile Sort files dropdown beside the Files heading, below folders and above file rows, at the breakpoint where desktop column headers are hidden. Name, size, date modified and total parts support ascending/descending; default remains name ascending. Reuse the same fileSort state and comparator, keep desktop header cycling unchanged, and exclude the dropdown from selection/swipe gestures. 24 targeted sort/option/placement assertions passed; full frontend build and physical mobile rendering remain unverified. No deployment or release.
- **2026-11-27:** Responsive subtitle sizing/placement replaces fixed 40px browser captions, preserves authored positions and applies to native caption overlay. Mobile web right-swipe opens sidebar; Android retains left-swipe. Full frontend build and device checks remain unverified.
- **2026-11-27:** After a reported local MKV failure with the same filename playing on the older hosted website, compared the previous player and storage sources. Shaka MKV engine, Discord range path and regular byte response were unchanged. Guard stream state by file route and remount the regular video player by stream URL to avoid stale source transitions. On browser MKV failure, verify only bytes 0-3, HTTP 206, Content-Range and EBML signature; cancel the body and never print the signed URL. Sixteen mock-response/source-guard assertions passed. Actual local failure cause and live playback remain unverified; no decoder/transcoding change or deployment.
- **2026-11-27:** Corrected shared HTML video error messages to distinguish an actual Android bridge from ordinary desktop/mobile browsers. Preserve Shaka failure codes and late MKV track diagnostics across native fallback, invalidate diagnostics on retry/source change/unmount, and retry the MKV engine instead of indefinitely reloading its failed HTML fallback. 23 targeted assertions passed against the exact error helper and retry/error handlers with mocked browser media/React dependencies, plus static diagnostic guards. No full frontend build or real HEVC decoding test was available. No transcoding or media format changes; existing codec support still governs playback.
- **2026-11-27:** Added quick leftward single-finger swipe to open the existing mobile dashboard sidebar (under 768px; 72px minimum, within 650ms); ignore interactive controls, dialogs, active selection/drag, vertical/multi-touch and available horizontal table scroll. In shared ViewFile video player, paused surface tap/click toggles manually hidden bottom controls and center/feedback overlays without changing playback; another tap or keyboard interaction restores controls. Preserve Media3/HTML video paths, explicit play/pause, double-tap seek and long-press speed. Hidden controls are inert and native timeline updates do not reveal them. 29 isolated event/guard assertions passed against the changed handlers; no full frontend build or physical-device checks run.
- **2026-11-27:** Fixed Android release Kotlin compilation in NativeMedia3Controller: import DataSpec from androidx.media3.datasource, and compare its Long length with C.LENGTH_UNSET.toLong(). Preserve all transfer metrics and playback behavior. Verified documented Media3 signatures and an isolated Kotlin/Java stub compile/run for all four listener overrides and open/bounded/>32-bit lengths. Full Android Gradle build remains unverified in the coding environment; no deployment or release was performed.

- **2026-11-27:** Mobile video-surface upward swipes enter fullscreen and downward swipes leave it; distinguish swipes from taps/long press/seek controls, exclude player from global pull-to-refresh, use sensor rotation while native fullscreen and restore previous orientation on exit. Mobile dashboard opens its sidebar on either horizontal swipe and closes it on a left swipe; preserve hamburger, scroll and selection guards. Browser rotation remains subject to browser/OS support. Full builds and device checks pending.

- **2026-11-27:** Android embedded startup explicitly selects SQLiteRedisClient, with platform/runtime checks as additional safeguards; redis-py and a Redis server are not required. Include the actual android/requirements-mobile.txt in APK fingerprints; STORELIMITLESS_ANDROID_REBUILD=1 forces Gradle tasks without deleting user data. Source-level checks only; device traceback and rebuilt APK validation pending.

- **2026-11-27:** Android updater checks the fixed release on foreground entry and every 90 seconds while visible, uses conditional metadata requests and rate-limit-aware retries, caches verified results per asset ID/digest, streams SHA-256 during APK download, and shows themed preparing/downloading/verifying/install UI. Preserve package name, versionCode, signature and Android installer approval checks. Native appearance follows React's persisted theme bridge. Full APK/device/release checks pending.

- **2026-11-27:** Shared mobile pull-to-refresh now displays a themed, reversible progress indicator and loading state before normal page reload; tab-scoped reload marker keeps feedback visible during React bootstrap. Exclude floating upload tray (including minimized and maximized), video player, form controls, dialogs and claimed drag/selection gestures; retain normal scroll, sidebar swipes and cache-only reload semantics. No native Android-specific refresh implementation required. Full browser/device validation pending.

- **2026-11-27:** Fixed AppUpdateDialog Kotlin compile error: rename the theme foreground color to dialogTextColor to avoid shadowing by Android View.foreground inside Button.apply. Reproduced receiver shadowing and compiled the corrected expression with an isolated Kotlin/Java stub; full APK build pending.

- **2026-11-27:** Torrent payload sessions use a bounded fast profile (320 peer connections, 50 connection attempts/sec, 1024 outstanding requests/peer, 5-second request queue, unlimited download rate). Raise older disk queues to at least 32 MiB without reducing existing larger queues. Metadata previews keep baseline settings. `STORELIMITLESS_TORRENT_PROFILE=balanced` restores baseline; log separate native, selected-file, Discord and peer-upload throughput every 15 seconds. Preserve hash verification, existing staging and upload concurrency; this is not a diskless torrent implementation. Live throughput validation pending.

- **2026-11-27:** Mobile drawer remains mounted and follows horizontal swipe progress; release animates to open/closed with scrim. Video swipes interpolate live surface bounds, then animate fullscreen transitions or snap back; existing Media3 TextureView receives updated bounds without reopening media. Reduced-motion preferences skip video interpolation and drawer transitions. Browser/Android device checks pending.

- **2026-11-27:** A new outside pointer-down clears stale drawer swipe click suppression; one tap closes with the existing transition. Player uses real intrinsic browser dimensions or Media3 display aspect ratio; fit picture within available space and reserve a separate control strip immediately below it, widening only to keep narrow-video buttons usable. Native captions, touch seek regions and texture bounds follow the picture. Full builds and devices pending.

- Backdrop closes on a fresh pointer release rather than relying solely on a synthetic click, while swipes retain their click suppression. Control height uses natural scrollHeight to avoid clipping wrapped controls.

- **2026-11-28:** Storage upload counters now advance only on a validated successful chunk response collected by the owning transfer loop. HTTP body reads/retries do not increment counters. Preserve exact acknowledged bytes and show finalizing until the file record is saved; frontend bars remain below 100% for unfinished uploads. Redis batch merges carry explicit download completion and phase totals/ETAs. Regression tests added; live Discord verification pending.

- Added async regressions for retry/out-of-order chunk acknowledgements, short final part and incomplete storage responses; preserve acknowledged bytes when another task fails. The UI also retains explicit zero storage counters and avoids rounding 99.x% to 100%.

- **2026-11-28:** Active torrent imports now use a one-part verified native window plus one in-flight Discord part, no whole-file staging, metadata-only magnet initialization, RAM-backed /dev/shm where available and sparse disk otherwise. Native handle retirement/deletion is required before each next window; peer hints and metadata are reused. Physical RAM and throughput are not guaranteed: native caches, adjacent piece bytes and SDK copies are extra; per-window reconnects may be slower. Sequential selected-file scheduling preserves the shared FIFO. No change to fixed 10 MiB storage layout. Native binding/live swarm testing pending.

- Rolling-window mock tests passed against extracted pipeline functions (3 cases); a native loopback test is included for environments with libtorrent installed. Monitor actual sparse allocation on POSIX, keep bounded peer hints across windows, and lower native disk cache/queue settings where supported. Native integration not yet verified; re-adding each window can cost significant peer reconnection time.

- **2026-11-28:** Torrent inspection retains a warm metadata-only libtorrent session, bounded to four pending requests and one native inspection at a time. Discover through provided tracker tiers concurrently, retain DHT state, poll metadata every 150 ms, and cache up to eight verified metadata entries for 15 minutes (exact magnet digest, no raw link stored as cache key). Selected-file imports reuse cached metadata and peer hints. No payload requests in preview, rolling storage unchanged. Cold discovery still depends on peer/tracker/network availability.

- API lifespan prewarms the native metadata session where libtorrent is available, drops it on shutdown, and leaves Android without the native binding unaffected. Cold import metadata waits are bounded to 120 seconds. No new third-party trackers are injected; provided tracker tiers are announced using the native scheduler.

- **2026-11-28:** User approved disk staging for torrent performance. Replaced active rolling-window imports with one continuous sparse disk-backed libtorrent handle and one Redis FIFO lease per entire torrent. All selected files can download simultaneously and share a fair four-part Discord upload pool; send any verified part regardless of earlier holes, flush native cache before reads, count acknowledged bytes once, sort links, save per file, remove native torrent and clean staging before releasing lease. Retain warm metadata cache and existing frontend progress contract. Full native/live integration pending.

- Disk-backed torrent scheduler tests passed (3 cases, exact source/test blob hashes verified). Native piece snapshot reduces scheduling overhead; successful sibling acknowledgements are collected even when another upload fails. Native libtorrent and real Discord/Redis integration remain untested here.

- Torrent disk staging has no application quota or upfront free-space requirement; native filesystem errors remain fatal. Fully downloaded files receive priority at the next free shared upload worker; unfinished files still upload verified parts concurrently. One torrent-wide FIFO lease, ordered references and native cleanup retained. Disk files remain until the native handle is removed to avoid corrupting active torrent storage.

- **2026-11-28 FTP audit:** Fix FTP metadata rename/move to use update (never insert), reject self-descendant moves, isolate physical staging, publish only completed receives before FTP 226, retain original on filename collision by rejecting overwrite, reject append/resumed STOR/STOU/host chmod/utime/readlink, direct range streaming with exact lengths, independent threaded clients, cancellation-aware loop bridge and stop FTP before CDN/Redis shutdown. FTP stays desktop/server-only, plain FTP on 2121, full-file staging and shared FIFO. No new protocol or frontend transfer workflow; guide clarifies limitations. Live integration pending.

- FTP finalization rechecks the target after FIFO admission, rejects active folder conflicts, and reports concurrent suffix allocation as a failure rather than claiming the requested filename was saved. Range cache replaces its offset only after a complete successful read. FTP protocol clean EOF still signals receive completion (no client-supplied expected size/hash); a TCP FIN cannot always be distinguished from an interrupted client. FTP does not expose a live browser upload job.

- 2026-11-29: Complete the five-variable migration using HMAC-derived TUNNEL_REGISTRATION_KEY, remove tracked test suites and legacy Next.js proxy source, retain Vercel frontend and direct Quick Tunnels. Never upload raw SECRET_KEY. Keep legacy hosted proxy only until live cutover is verified.

- **2026-11-29:** Browser share links (file and folder) use the Vercel frontend origin in CLOUD mode. Raw public stream/download links remain on the CDN; existing CDN viewer redirects are retained. LOCAL links preserve their respective local frontend/API origins.

- **2026-11-29:** Align startup endpoint colons and keep the CLOUD banner limited to stable addresses and the current Quick Tunnel. Preserve the WebDAV probe; report verification status and direct fallback in application logs rather than the startup banner. Retain configured public FTPS and LOCAL endpoint rows.

- **2026-11-29:** Consolidate Android state, release artifacts, build logs and Vercel temporary context backups under build/. Move Worker source to backend/cloudflare/. Keep runtime data, credentials, SDK checkout and tracked Android license assets intact. Use the local organizer for legacy generated paths; do not blindly delete backups or overwrite artifacts.

- **2026-11-29:** All tracked application README documentation lives in the repository-root README.md, including Android architecture, native playback, prerequisites, APK build and diagnostics. Do not add component README files; use sections in the root README. The independent SDK repository retains its own README.

- **2026-11-29:** Organize runtime, ingestion, torrents, transfers, Discord storage and upload state by domain; update internal imports. Keep `core/utils/env.py` unchanged. Root build.sh bootstraps Node once, owns the local layout organizer (`./build.sh organize`), invokes the Cloudflare deploy Python directly, validates all selected executable/APK outputs, and permits release publication to authenticated writable public or private targets at the operator's explicit request. Default BUILD_PUBLISH=auto; use 0 for local output or 1 to require a verified writable target. Do not create extra wrappers or test files.

- **2026-11-29:** Progressive release publication: root build.sh owns release creation, a run-specific readiness directory, two concurrent upload slots, per-asset retries, and final verification. Each desktop producer signals only after copying a validated executable; Android signals after all root APK checks. Never use pre-existing artifact presence to infer completion. Preserve the repository write-permission guard and report partial-release risk if any build or upload fails. The unified build lock prevents overlapping builds from rewriting artifacts while uploads read them.

- Website-only recovery: `./build.sh web` retries only the Vercel frontend, leaving binaries and GitHub releases untouched. Report TEAM_ACCESS_REQUIRED as an account/commit-author authorization issue; do not rewrite author identity or bypass team access checks. Vite may empty only its dedicated Vercel build output directory.

- **2026-11-29:** Removed Android Colab-assisted startup and its polling helper. A healthy hosted API is selected immediately; failed discovery starts the existing local runtime directly. Preserve active local transfer routing and the existing local readiness timeout. Source validation only; device and full APK build verification remain pending.

- **2026-11-29:** Replace the separate video toolbar strip with a themed gradient overlay contained by the actual fitted video picture. Inline and fullscreen layout no longer reserve toolbar height; picture-relative container sizing controls icon/row dimensions, swipe geometry matches the fitted player, and default subtitles account for the visible controls. Keep existing Media3/browser playback, native texture geometry, track menus and gestures. Full browser and Android device verification remains pending.

- **2026-11-29:** Fix Android native video/React control vertical alignment by converting the WebView's viewport origin into contentRoot's padded child-margin coordinates. FrameLayout already applies its padding; do not add status/navigation insets a second time. Use the WebView's actual position minus root padding, preserving native fullscreen, rotation and texture aspect fitting. Device verification pending.

- **2026-11-29:** Video fullscreen propagates to the persistent dashboard; hide only the floating UploadJobsTray portal while keeping upload polling, jobs and tray state mounted. Clear fullscreen state on player/view unmount. Native Media3 and WebView custom fullscreen share MainActivity's three-orientation sensor policy (upright portrait and either landscape; ignore inverted portrait), disable sensing in the background, and restore the previous requested orientation on exit. Physical-device and APK verification remain pending.

- **2026-11-29:** CLOUD WebDAV now advertises and probes the random Quick Tunnel directly. Client-side `python -m core.webdav_endpoint --mount` starts a loopback-only WebDAV adapter that forwards ordinary DAV requests and splits PUT into sequential 8 MiB direct HTTPS requests; `--tunnel` skips registry discovery. The authenticated server extension binds sessions to account/path, checks offsets and declared length, stages data on the server, publishes via the existing FTP/DAV storage transaction, and reports success only after publication. Idle sessions expire; terminal sessions are released. Chunk retries reconcile acknowledged offsets. No new database tables, no Worker data path for new mounts, no client-side staging. Direct standard cloud PUT remains capped; LOCAL direct PUT is limited by available disk rather than a fixed application size. Legacy Worker remains for existing mounts. Runtime, large-file GNOME mount and full build validation pending.

- **2026-11-29:** Android verified App Links for the canonical Vercel frontend, including file/folder shares. MainActivity validates incoming URI origin/path, preserves the pending route through backend selection, and dispatches warm links to React Router without reloading the WebView; singleTask reuses the main activity. Never load external HTML in the native-bridge WebView. Vite emits the Digital Asset Links JSON from the actual public signing-certificate digest; the Vercel worker supplies it from the existing debug keystore or explicit fingerprint and checks the production response. No signing-key changes. Legacy CDN links recognized inside app only; no CDN association deployed. Isolated Kotlin parser checks (39), disposable key fingerprint formatting and Vite plugin generation checks passed; full builds and device/domain verification pending.

- **2026-11-29:** Discord.upload assigns independent 192-bit random hexadecimal `.bin` attachment names per part, stable across retries. Original names, progress, bytes, chunk ordering, message IDs and CDN refresh remain unchanged. Existing attachments require no migration. Disposable mocked upload-method checks passed for 100 unique names, byte reconstruction, reference mapping and retry behavior. Live Discord and full builds remain unverified. Filename obfuscation is not encryption.

- **2026-11-29:** Restore the permanent WebDAV Worker address in the CLOUD startup banner for standard mounts, while retaining direct tunnel health probes. Large-file bridge discovery is automatic by default: refresh on demand every 60 seconds or after an upstream failure, lock concurrent refreshes, fail closed during discovery errors, and pin each HTTP operation (including all upload chunks/finalization) to one validated origin. The loopback mount address never changes. Explicit `--tunnel` remains fixed-origin mode. Ordinary GNOME mounts directly at the Worker still have the single-PUT limit; no claim that Cloudflare's incoming body limit can be removed. No Worker deployment needed; server staging and active-session restart limitations remain.

- **2026-11-29:** Add Rclone-compatible Nextcloud range-named DAV upload protocol at /remote.php/dav/files/{username} and /remote.php/dav/uploads/{username}/{id}. Authenticate and verify account paths, accept sequential 8 MiB client chunks (16 MiB cap), deduplicate byte-identical retries, verify optional length/SHA-1, stage on server, and finalize via existing FTP/DAV storage publication with 423 while pending and real 201/204 only after success. Retain bounded terminal receipts independently of the active session limit. Cache recent SHA-1 by file identity/version; expose checksums in properties and fail uncached recalculation explicitly. Extend loopback relay for Nextcloud routes and pin upload directories to one direct Quick Tunnel. Rclone mount forces local URL, vendor and chunk size; automatic discovery uses the existing CDN registry only, no DAV Worker traffic. Optional systemd user service documented. Not full Nextcloud; timestamps and numeric v2 parts unsupported; both Rclone write cache and server staging require disk. Disposable tests ran exact source excerpts verified by FNV fingerprints: 86 mocked ASGI HTTP status assertions, 104 MiB staged and SHA-1 checked, plus 100 pinned relay selections, 7 rejected origins and refresh/backoff checks. Full repository build, real Rclone/FUSE mount, Quick Tunnel and Discord upload remain unverified.


- **2026-11-30:** User retired FTP, FTPS, WebDAV and Rclone/Nextcloud integration. Removed protocol files, FastAPI routes, launcher lifecycle hooks, startup endpoints, frontend feature/guide entries and FTP-only dependencies. Historical protocol notes above are superseded; do not recreate these services unless explicitly requested. Keep existing file metadata, Discord attachments, HTTP transfer/streaming, public links, Redis and CDN tunnel registration/discovery. Proxy build deploys CDN only; existing WebDAV Worker endpoint must be disabled separately. Full build and live deployment not performed.

- **2026-12-01:** Android Back navigation now delegates to the bundled React Router before native WebView fallback or active-transfer minimization. Track a per-document/auth-session history boundary; restored sessions and cold nested links fall back to the parent folder, with private viewer and shared-folder fallbacks. Native video fullscreen remains first priority. Existing login, backend selection and background transfer ownership are unchanged. Disposable Node checks against the exact committed navigation helper passed 69 assertions, plus nine static frontend/native integration checks. No full APK build or physical device test performed.

- **2026-12-01:** User requested permanent cross-device account session IDs and per-device logout without a device counter. Add users.session_id UUID and device_sessions token-hash records; allocate the UUID transactionally once, use independently signed device tokens, validate via indexed PostgreSQL lookup, revoke only the current token, and recover missing Redis/SQLite metadata after successful authorization. Preserve the existing native/browser token storage and public-share behavior. The old Redis-only 24-hour session policy is superseded. Upgrade all hosts using the same signing key; existing tokens require one fresh login. Explicit logout waits for revocation, with a retry error if unavailable. No live database migration or release build performed.

- **2026-12-01:** Start optional Playwright Chromium provisioning concurrently with LOCAL/CLOUD startup. Preserve the persistent browser cache and existing installation lock so early browser-dependent imports wait for the same installation and can retry a failed setup. The daemon worker does not hold up the API/frontend/Discord/tunnel readiness or default-executor shutdown. Installer commands use noninteractive stdin, bounded cancellation and process-tree termination attempts on shutdown; Linux graphical authorization remains supported. Android native WebView rendering is unchanged. Twelve disposable Linux subprocess checks passed against the committed helper excerpt (output, failure, timeout, cancellation, process exit and refusal to start after shutdown). Full packaged startup, Windows and actual Chromium installation remain unverified.

- **2026-12-02:** Refined Android fullscreen gestures: short status-bar peeks neither preview shrink nor exit; deliberate downward swipes use a consistent viewport-relative threshold, stricter at the top edge. Keep native fullscreen root padding zero while transient bars appear, then reapply normal insets on exit. ZIP defaults use a single folder's own name or the selected items' common parent, including virtual home. Expose numeric BIGINT-aware ID sort in desktop header and mobile picker. Escape blurs private/public folder search without clearing query or selection. Verified 207 disposable JS logic assertions and 13 source integration checks; full frontend/APK builds and physical-device tests not performed.

- **2026-12-02:** Fix Linux frozen startup `clear` loading bundled libtinfo with an incompatible GLIBC requirement. Use ANSI terminal clearing only on interactive terminals; restore host LD_LIBRARY_PATH in external startup/installer/Chromium child environments without changing the parent or self-executable launches. Exact helper blob validated with 57 environment assertions including a real host subprocess and 12 static integration checks. Full binaries/Colab startup not tested. This does not change the minimum GLIBC version of bundled native modules.

- **2026-12-02:** Add numbered source-editor gutter and live `Ln`, `Col`, and total line count in `FileContentPreview.jsx` for all supported text/source formats and Markdown editing. Use fixed-height unwrapped logical lines, horizontal text scrolling, viewport virtualization and textarea selection/resize/scroll synchronization. Preserve the draft save request and public read-only previews; cursor columns follow textarea UTF-16 offsets. Disposable JS checks of the exact committed helpers passed 135 assertions plus eight static integration checks. Frontend build and physical browser/Android rendering not performed.

- **2026-12-02:** User screenshot showed missing line numbers in plain-text preview because the numbered gutter was edit-only. Reuse SourceEditor in read-only mode for private/public text previews, with no mutation handler, separate nonselectable gutter and native source-only select-all. Keep Markdown rendered view and edit permissions unchanged. Verified 44 helper assertions and 11 static integration checks; browser rendering and builds not performed.

- **2026-12-02:** Match source editor and preview gutter typography explicitly on the textarea, gutter and each number row. Global universal Inter rule previously overrode inherited row fonts. Share regular 14px monospace/24px line metrics, improve gutter contrast and spacing, and highlight active line by color without changing weight. Nine static integration checks passed; headless Chromium fixture timed out, so visual/device verification and full builds remain pending.

- **2026-12-02:** Add Prism 1.30.0 dependency with pinned lockfile and bundled language grammars in `frontend/src/pages/dashboard/sourceSyntax.js`. Detect syntax from the actual file name; highlight private/public source preview and edits with inert React token spans and a synchronized native textarea overlay. Preserve font metrics, line numbers, cursor status, selection, save permissions and rendered Markdown. Light/dark and forced-color fallbacks supported; disable overlay during IME composition and for unsupported/oversized/excessively complex token streams. Tested exact committed grammar module (matching Git blob) with installed Prism 1.30.0: 42 language fixtures and 180 assertions passed, plus 15 static integration checks. Registry DNS was unavailable in the test container; npm clean install, full Vite build and Android/browser rendering not performed. Existing preview/edit extension allowlist is unchanged.
