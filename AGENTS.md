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
- **File chunk references:** PostgreSQL keeps display metadata in `public.files` and the ordered `[message_reference, cdn_url_or_null]` pairs in the one-to-one `public.file_links` table. Never add chunk JSON back to `files`. Login, explicit refresh and listing queries read only `jsonb_array_length(file_links.links)` as `total_parts`; they must not fetch or deserialize the link arrays. Listing models remain unloaded and carry a part count; never overwrite links from an unloaded model. Individual content operations hydrate the selected file on demand, with owner/version-scoped Redis keys and expiry. File metadata plus chunk-reference inserts/replacements must commit atomically; CDN URL refreshes update only `file_links`. Deleting a file cascades to its `file_links` row. SQLite listing projections accept the count field and legacy cached `links` values. Normal startup skips schema DDL when direct pg_catalog row checks confirm the current schema. Do not use information_schema.columns or deparse defaults for the readiness probe; these may acquire application relation locks. Actual migrations retain bounded lock/statement waits. Desktop shutdown closes the PostgreSQL pool.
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

- **2026-12-05:** Optimize browser/Android PDF previews by virtualizing page DOM to a viewport window with binary-searched page geometry, retaining continuous scroll, direct page jumps and resume positions. Fetch the first 256 KiB PDF range in parallel with the PDF.js main module and worker, and cap touch-display canvas scale at 1.5 to reduce raster work. Keep PDF.js range validation and on-demand current/next-page preparation. Device and large-file rendering benchmarks pending.

- **2026-12-05:** Extend account-synced file activity with validated JSONB resume state for PDF page/zoom, PPTX slide/offset, DOCX scroll/zoom, text line/horizontal scroll, Markdown scroll and image zoom/pan. Continue where you left off now includes these preview types alongside existing video/audio time checkpoints. Restore only after file metadata and viewer layout are ready; debounce progress, flush on page/viewer exit, serialize writes with the existing per-file checkpoint queue, and keep public previews history-free. Existing file_activity tables get an additive column migration. Real database/device validation pending.

- **2026-12-05:** Android/browser PDF previews read cached storage-part byte ranges directly from disk instead of loading an entire 10 MiB part for each small PDF request. PDF.js now prepares only the current page and its immediate successor, avoids fetching the complete PDF solely for background prefetch, and starts page rendering without an artificial 90 ms delay. Preserve range validation, cache LRU recency, page geometry, zoom and navigation. Device performance validation pending.

- **2026-12-05:** Android external file handoff uses StoreLimitless-themed app selection and file-preparation dialogs that follow the saved light/dark appearance. Compatible apps show their installed icons; downloads show progress and retain cancellation cleanup. Android build/device validation pending.

- **2026-12-04:** Shared modal Back controller: browser same-route history guard preserves React Router key/index/state; topmost visible overlay consumes Back, Escape and non-editing Backspace; Android delegates before directory history while native fullscreen remains first. Busy mutation dialogs retain safe-close guards. Tray restore/minimize never cancels jobs. Clipboard composer/preview, dashboard dialogs, nested file selection, library/session subpanels and video menus registered. Closed history guards are drained on Forward or on return from a real route, including opening a file from Library; route navigation uses the original push behavior. Browser/device integration validation pending.

- **2026-12-04:** Packaged LOCAL desktop runtime config explicitly exposes HOST_MODE. Show Clear cache on its matching local/LAN frontend and Android localhost only, confirm desktop requests and report reclaimed bytes, reject redirects and CLOUD backend DELETE /auth/cache. Preserve existing cache scope and native Android handling. Source-mode Vite and ordinary hosted clients do not expose the action. Live builds pending.

- **2026-12-04:** Restrict Android Clear cache to localhost mode via the existing isHostedBackend bridge, hide on hosted/ordinary browser clients, guard the native entry and pin its DELETE request to LOCAL_API. Separate library metadata-save errors from pagination-load errors. Browser/APK runtime testing pending.

- **2026-12-04:** Videos library loads successive batches automatically in one continuous scrollable list; preserve loaded rows on request failure, retry the failed batch, deduplicate IDs, and reset on search/tab changes. Library sidebar action now sits directly below Trash in the main navigation group. Other tabs retain manual pagination. Frontend-only; browser/device validation pending.

- **2026-12-04:** Python 3.10 compatibility audit: the bounded binary-stream producer/consumer uses a structured gather/cancel/drain fallback when asyncio.TaskGroup is unavailable. Modern Python keeps TaskGroup. Source closure and acknowledgement draining remain bounded by existing transfer callbacks. Native integration test pending.

- **2026-12-04:** Regression review: guarded Movi controls against bubbling from UI elements, preserved the latest position when a cached canvas viewer is reactivated, prevented resume checkpoints before canvas seek completion, reset stale lookup on inactive views, caught transport/resize errors, and required explicit libpq restore connection fields. No visual design changes. Live media/restore verification pending.
