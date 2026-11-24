# StoreLimitless Agent Instructions

> **Purpose:** Give every coding agent a reliable starting point for understanding, changing, testing, and documenting StoreLimitless.
>
> **Last reviewed:** 2026-11-24 against the repository's `main` branch.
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
- Video/file streaming is based on reading stored source bytes with HTTP range/seek support. Do not introduce transcoding, remuxing, or a different media pipeline unless the task explicitly requires it. Inspect the current player and Android media implementation before changing media behavior.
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
| `android/build_android.py` | Generates Android runtime configuration and invokes the Android release build |
| `scripts/internal/` | Internal desktop, Vercel, and Android build implementations |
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
- Keep upload job/session state consistent across creation, progress updates, completion, failure, cancellation, and cleanup.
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
- **Android video playback uses the existing React player UI.** Keep `frontend/src/pages/dashboard/components/ViewFile.jsx` as the source of its visible controls and styling. Do not reintroduce a standalone native player Activity or a separate native controller interface.
- `android/app/src/main/java/com/storelimitless/mobile/NativeMedia3Controller.kt` is the Media3 playback/demuxing engine only. It renders a native `TextureView` behind the transparent WebView player surface. The existing React controls drive play/pause, seek, volume, speed, fullscreen, and track selection through `MainActivity.NativeTransfersBridge`. React owns the user's persistent playback-speed preference; do not overwrite it from Media3's state ticker while a temporary long-press/spacebar 2× speed is active. The controller must republish state and track lists when the UI reconnects to an already-open stream, and keep the display awake only while playback is active.
- When changing this integration, keep the native surface aligned to the React player bounds, including WebView/system-bar insets, resizing, scrolling, and fullscreen transitions. Android Back should exit native fullscreen before navigating away.
- Track menus must enumerate every track Media3 exposes from the source, not just formats where `Tracks.Group.isTrackSupported(index)` is true. Show unsupported tracks as present but unavailable; never silently omit them from counts. Only allow selection for supported formats. Do not claim a track exists if the extractor did not report it.
- Audio languages are derived from each track's format metadata. Preserve both the language code and descriptive label so alternate tracks such as English and Hindi remain distinguishable. If a user reports a missing track, inspect the Media3 track-discovery logs and, when possible, the source file before assuming the device can select it.
- The React audio/video/subtitle menus must match the existing player styling. The Video selector is only useful when more than one video track is discovered; subtitle selection must include an Off option.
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
npm ci
npm run lint
npm run build
```

### Separate Next.js proxy service

From `backend/storelimitlessbackend/`:

```bash
npm ci
npm run lint
npm run build
```

### Python and shell checks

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

These modes can access external services, install tools, deploy, change GitHub release assets, or publish credential-bearing APKs. Run only the mode explicitly required by the user. Prefer isolated lint/syntax/unit checks for ordinary code changes.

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
- **2026-11-24:** Browser subtitle presentation uses a 40px default font size, with default WebVTT cues positioned five lines up from the bottom using WebVTT line -5. Browser `+`/`-` shortcuts remain 6px steps within 30–126px. Android remains at its original settings: 20px React caption text, a 25% bottom offset, 2px shortcut steps within 10–42px, and Media3 embedded/default subtitle sizing with unscaled PGS/VobSub bitmap cues and default bottom padding.
- **2026-11-24:** Stabilized wheel volume control. Each mouse-wheel notch changes volume by exactly 5 percentage points (100%, 105%, 110%, ...); small trackpad deltas accumulate into a notch. The player uses a non-passive native wheel listener, and the percentage overlay is re-keyed on each update so its animation reliably restarts.
- **2026-11-24:** Video player volume control supports 0–200%. Mouse-wheel scrolling over the player adjusts volume in small steps; the slider also spans 0–200%. Browser playback initializes its Web Audio graph on user-started playback. When selected MKV metadata identifies 5.1/7.1 audio, it explicitly mixes center dialogue into both stereo channels at 1.4× and folds surround channels to their matching sides before dynamic-range compression; when channel metadata is unavailable, it uses an explicit two-channel speaker-aware downmix. Android Media3 remains unchanged and uses LoudnessEnhancer for levels above 100% while keeping ExoPlayer's base volume within its supported 0–1 range. Android Media3 remains unchanged and uses LoudnessEnhancer for levels above 100% while keeping ExoPlayer's base volume within its supported 0–1 range.
- **2026-11-24:** Increased the default subtitle font size in the production video player from 16px to 20px. Default-positioned browser text cues are raised from WebVTT line -3 to -5, and the Android Media3 subtitle overlay is moved from 18% to 25% above the bottom edge to keep captions clear of the progress controls. Existing keyboard caption-size adjustment remains available.
- **2026-11-24:** Hardened browser video stalls. Shaka MKV manifest/stream requests use bounded timeouts and retries, a playhead stall detector, up to two automatic streaming retries, and a 90-second load deadline. Source-track inventory reads are abortable after 20 seconds and run asynchronously after player attachment. The React player has a 45-second no-progress watchdog for `waiting`/`stalled` states; it shows a retry action instead of leaving the buffering spinner indefinitely. MKV manual retry reloads the original stream from the current playhead.
- **2026-11-24:** Hardened production browser video buffering. Shaka MKV requests now have bounded connection/stall/overall request timeouts and retries, a three-second playhead stall detector, two streaming-recovery attempts, and a 90-second media-load deadline. Matroska source-track metadata scanning is non-blocking and its range reads abort after 20 seconds. The player has a 45-second no-progress watchdog for HTML video waiting/stalled states; it replaces an endless spinner with a retry message. MKV manual retry reloads the original stream at the current playhead position.
- **2026-11-24:** Restored Left/Right Arrow shortcuts inside active video previews for 5-second backward/forward seeking. The outer viewer lets these keys reach the player but never routes them to previous/next file navigation; non-video previews keep folder navigation. Player shortcut help lists both 5-second seek bindings.
- **2026-11-24:** Video previews now suppress Left/Right Arrow key events at document capture, preventing both player seeking and folder file-switch navigation; non-video previews retain Left/Right folder navigation. Player shortcuts no longer advertise arrow seeking/chapter navigation. Default browser subtitle cues are moved up three WebVTT lines, and the Android Media3 caption overlay is raised from 12% to 18% above the bottom edge.
- **2026-11-24:** Production MKV source audio uses an independent Matroska EBML scan (up to 4 MiB), allowing audio tracks omitted by Shaka to remain visible as unavailable. AUDIO and CC selectors stay visible for MKV files even when discovery returns no tracks, and empty menus explain the missing inventory. Unsupported tracks remain disabled with codec/container reasons. The temporary `/shaka-mkv-lab` route and component remain removed.
- **2026-11-24:** Brought the Android-style track controls into the desktop browser `ViewFile.jsx` player. MKV/MK3D playback uses Shaka's experimental Matroska path on the original stream and populates the in-player AUDIO, VIDEO (when multiple tracks exist), and CC selectors. Track menus share the Android styling and include subtitle Off; source Matroska audio/video/subtitle tracks are inventoried, with browser-unsupported entries shown disabled. Other browser formats retain native HTML media playback, and Android Media3 continues using the same React controls and native bridge. Browser/device codec coverage and playback still require real-file validation.
- **2026-11-24:** Removed live audio demux/transcoding from `/shaka-mkv-lab`. The independent Matroska EBML scan still inventories every source audio TrackEntry, then checks each exact codec/container against MediaSource support and matches it to Shaka's discovered tracks. All source tracks remain visible; unsupported tracks are labelled and disabled, while supported original tracks continue through Shaka. The lab offers a copy action for the original session-bound stream URL for playback in VLC; the URL expires after 24 hours or when the issuing login session ends. Production `ViewFile.jsx`, public source streaming, and Android Media3 playback are unchanged.
- **2026-11-24:** Added `HEAD /public/stream/{token}` using the existing `_owned_public_file()` authorization/session check and `_file_response(..., head_only=True)` path. Media clients now receive the stored file's MIME type (including `video/x-matroska` for MKV), content length, byte-range support and validators without triggering a file-body transfer. This supports Shaka's manifest/container type discovery for extensionless private stream URLs. The existing GET stream path and download behavior are unchanged.
- **2026-11-24:** Expanded the isolated `/shaka-mkv-lab` into a format-aware compatibility player. It reads the private stream's HEAD metadata and byte-range response, routes Matroska video/audio files and DASH/HLS manifests through Shaka 5.3.6, and routes progressive audio/video through native HTML media elements. Codec diagnostics distinguish native `canPlayType()` from MediaSource `isTypeSupported()` and use container-appropriate MIME probes; actual MKV tracks are still parsed and checked individually. Added audio-only playback, generic media error/metadata diagnostics, stale Shaka track-ID recovery, and native fallback for manifests when the browser advertises support. This lab does not transcode or alter source files and remains isolated from production `ViewFile.jsx`, FastAPI streaming, and Android Media3. Real-format playback still depends on browser codec support; relative manifest segments stored as separate StoreLimitless files are not resolved automatically by the single-file private-stream endpoint.
- **2026-11-24:** Fixed bitmap subtitle rendering in the Android Media3 player. `NativeMedia3Controller` now places a transparent Media3 `SubtitleView` over the native TextureView and supplies bitmap cues from `Player.Listener.onCues`, covering PGS/VobSub-style image subtitles. Existing text cues remain routed through the StoreLimitless React caption overlay. Bitmap cues are cleared on subtitle Off, text-track switching, and player release; playback and track-selection logic are otherwise unchanged. Device validation with the user's PGS sample is still required.
- **2026-11-24:** Fixed Android APK discovery after a clean Gradle release build. Generated runtime metadata remains under `.android-build/` so it survives Gradle clean; the APK is correctly located under the separate repository-level Gradle output directory `build/outputs/apk/release/`. The build had already completed successfully before the old path lookup failed, so no compiler or Kotlin fix was needed.
- **2026-11-24:** Standardized Upload tray progress colors by transfer direction. Download phases (single-file, link/import, torrent, and per-file download progress) use the green download gradient; storage-upload phases use the blue upload gradient. Queued/muted meters retain their operation color with reduced opacity instead of switching to neutral gray. Transfer calculations, queue behavior, and progress reporting are unchanged.
- **2026-11-24:** Hardened Android in-app updates. The Android builder now performs `gradle clean assembleRelease`; generated private build metadata and the monotonic version-code state live under ignored `.android-build/` outside Gradle's cleanable root `build/` directory. It embeds SHA-256 fingerprints for frontend sources and backend/native runtime sources in `assets/runtime/build-info.json`, validating that asset before publishing. Runtime startup compares fingerprints: frontend assets are fully replaced whenever their source fingerprint changes, independent of versionName; backend changes clear disposable Python bytecode, app/WebView cache, and transfer/.cache, transfer/.tmp, transfer/.home before backend imports. User files, transfer records, SQLite job/session state, backups, logs, and login storage are preserved. The updater bypasses HTTP caches, only reuses downloaded APKs when GitHub supplies a digest, verifies SHA-256/package/version/signing identity, and clears Chromium's disposable cache before opening Android's package installer. The running backend is left intact if the user cancels installation; Android terminates the old process when replacement succeeds. Android still requires the system package-installer confirmation. Build/device validation remains required.
- **2026-11-24:** Restored the Android Media3 viewer's website-style 16:9 player sizing while keeping the native TextureView transparent beneath the React controls. The file-view header now follows React fullscreen state: hidden while the Android video surface is fullscreen and restored on exit. This is a frontend-only presentation change; Media3 playback, streaming, audio/video track selection and subtitle handling are unchanged.
- **2026-11-24:** Corrected Android Media3 viewer composition: keep the cached dashboard mounted but hide its visual surface on viewer routes, and size the native Media3 player to the available viewer area so controls remain at the bottom without showing dashboard content through the transparent WebView. Added the pinned Media3 1.11.1 FFmpeg audio-decoder AAR (AC-3, E-AC-3, DTS and MP3) with extension renderers enabled and decoder fallback; included the LGPL notice, checksum and build provenance. Android video decoding still uses MediaCodec, and the first-frame log helps distinguish a surface/composition issue from a device codec failure. Build and device validation are still required.
