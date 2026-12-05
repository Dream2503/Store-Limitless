# StoreLimitless

StoreLimitless is a self-hosted personal cloud-storage application. It combines a React/Vite web interface, a Python/FastAPI service layer, PostgreSQL
metadata, Redis-backed coordination, and Discord as the sole remote storage backend. It supports multi-file and nested-folder uploads, one-source-at-a-time remote imports, torrent file selection, resumable downloads, seekable HTTP
streaming, on-the-fly multi-file ZIP downloads, file previews, folder/trash management, keyboard and touch workflows, a Redis-backed **Upload tray**, native browser downloads, and custom video controls. A Cloudflare Worker provides the stable registry and public sharing endpoints in `CLOUD` mode.

The web UI is branded **DriveBot** in places, while the overall application and server are called **StoreLimitless**.

> **Scope:** This document covers the StoreLimitless application, including its internal backend, frontend, storage/transfer code,
> runtime data, and packaging workflow. The separate Python SDK source package is not part of the tracked application tree. The unified root `build.sh`
> is the only public release-build entry point: no arguments build four desktop executables, deploy the Vercel frontend, build Android, and produce all
> five local release artifacts; GitHub publication requires an authenticated writable repository, regardless of visibility; `frontend` updates only the Vercel frontend and APK; `backend` builds all desktop variants without deploying the Vercel frontend, and
> produces all five local artifacts; `android` builds only the APK. The internal service under `backend/server/` is documented because the frontend, uploads, and streaming depend on it.


---

## Contents

- [Prebuilt release binaries](#prebuilt-release-binaries)
- [What it does](#what-it-does)
- [Architecture](#architecture)
- [Repository layout](#repository-layout)
- [Core concepts](#core-concepts)
- [Application lifecycle](#application-lifecycle)
- [Upload and storage flow](#upload-and-storage-flow)
- [Streaming and caching](#streaming-and-caching)
- [Cloudflare gateway migration](#cloudflare-gateway-migration)
- [Database model](#database-model)
- [Frontend guide](#frontend-guide)
- [Internal HTTP interface](#internal-http-interface)
- [Configuration](#configuration)
- [Development setup](#development-setup)
- [Running StoreLimitless](#running-storelimitless)
- [Build and packaged distributions](#build-and-packaged-distributions)
- [Android application](#android-application)
- [Backups and runtime data](#backups-and-runtime-data)
- [Security notes](#security-notes)
- [Troubleshooting](#troubleshooting)
- [Developer guide](#developer-guide)
- [Known boundaries and verification notes](#known-boundaries-and-verification-notes)

---

## Prebuilt release binaries

The current published release is **StoreLimitless Server v0.1.0**. Download the executable that matches both your operating system and deployment mode. These are the exact uploaded asset names; the Windows `LOCAL` filename intentionally uses an underscore before the version.

| Platform | Configuration | Download |
|---|---|---|
| Linux | LOCAL | [`StoreLimitlessServer.LOCAL._0.1.0`](https://github.com/Dream2503/Store-Limitless/releases/download/v0.1.0/StoreLimitlessServer.LOCAL._0.1.0) |
| Linux | CLOUD | [`StoreLimitlessServer.CLOUD._0.1.0`](https://github.com/Dream2503/Store-Limitless/releases/download/v0.1.0/StoreLimitlessServer.CLOUD._0.1.0) |
| Windows | LOCAL | [`StoreLimitlessServer.LOCAL_0.1.0.exe`](https://github.com/Dream2503/Store-Limitless/releases/download/v0.1.0/StoreLimitlessServer.LOCAL_0.1.0.exe) |
| Windows | CLOUD | [`StoreLimitlessServer.CLOUD._0.1.0.exe`](https://github.com/Dream2503/Store-Limitless/releases/download/v0.1.0/StoreLimitlessServer.CLOUD._0.1.0.exe) |

- **LOCAL** bundles the built web frontend with the Python server. Use it when the same executable should serve the dashboard and API.
- **CLOUD** omits the frontend bundle, uses the hosted [StoreLimitless website](https://storelimitless.vercel.app), and exposes the API through the configured Cloudflare Quick Tunnel and Workers KV registry. It still requires valid service credentials and configuration.
- Both modes require the external services and Discord storage setup described below. A packaged executable does not automatically configure PostgreSQL, Redis, Discord credentials, firewall rules, or a secure public deployment.

See the [v0.1.0 release page](https://github.com/Dream2503/Store-Limitless/releases/tag/v0.1.0) for all assets and the release summary.

## What it does

StoreLimitless is a metadata-driven storage system. It does not treat the application machine's filesystem as the permanent home of users' cloud
files. Instead, PostgreSQL records each user's folders and file metadata, while file bytes are divided into parts and stored as Discord attachments.

Discord is the sole storage backend. It stores file parts as attachments in a configured dump channel. PostgreSQL records the byte size, MIME type,
logical directory, modification time, and an ordered JSONB list of two-element chunk-link pairs: `[message reference, nullable direct CDN URL]`.
The message reference is the durable fallback; CDN URLs are refreshed when they expire. The original file is reconstructed by downloading those parts
in order.

The application provides these user-facing capabilities:

- Open a public landing page that explains the product before choosing to sign in or register. Login and signup are available at separate routes.
- Register and log in to a StoreLimitless account.
- Browse a user's virtual home directory and nested folders. The dashboard loads the directory tree into an account-scoped in-memory cache, so
  navigating between folders does not require a fresh request for every directory.
- Refresh the complete file/folder tree from PostgreSQL using the refresh icon beside the clipboard and theme controls. A browser reload or Android
  pull-to-refresh clears only the JavaScript memory cache and reloads the existing backend Redis/SQLite metadata cache.
- Calculate recursive folder sizes and show total size in the item-details dialog.
- Upload multiple local files from the browser, including folders with nested directories. Dropped/selected folder paths are recreated under the
  chosen destination.
- Submit multiple local files or complete folder trees as one upload task. Remote-link import is deliberately one source per task: use one direct
  HTTP(S) file or directory-index URL, Google Drive, YouTube, or magnet at a time. Browser-file batches appear in the tray as queued immediately
  and run sequentially; chunks within the current browser file may transfer concurrently.
- After the server registers the task, the upload dialog closes automatically. The task and its per-item statuses remain in the dashboard tray after
  completion, failure, or cancellation until the user removes that task.
- Track upload/import jobs in the **Upload tray**. Drag its header or minimized rectangle freely around the screen; releasing it smoothly animates the tray to the nearest screen edge. Its docked edge and position are saved in the browser. Minimize or maximize it, or open the full-screen `/upload-tray` route and return to the dashboard directory that launched it. Ordinary files and ZIP archives are handed directly to the browser's native download manager.
- Cancel an active batch from the tray to abort active browser chunk requests, stop the current backend worker where possible, skip queued items, and
  clean up the uncommitted browser-upload temporary state. The backend locks database finalization against cancellation so an interrupted browser file
  is not saved as a partial database record.
- Remove completed/failed upload tasks individually and clear upload history. Active uploads/imports can be cancelled from the tray.
- Apply optimistic UI updates for single and bulk deletes and item moves, then reconcile with the backend in the background. If a mutation fails, the
  tree is refreshed and an error is shown.
- Import a single remote source per task, including direct HTTP(S) files or public directory indexes, Google Drive files or public folders, YouTube, and magnet torrents.
- Download direct HTTP(S) file URLs, recursively import supported HTTP directory indexes, import Google Drive files, process YouTube URLs, and select individual files from magnet torrents.
- Show YouTube processing stages in the upload tray: downloading video, downloading audio, merging audio/video, and uploading to Discord.
- Track upload batches and individual torrent-file states in a persistent, Redis-backed dashboard tray, including queued, downloading, uploading,
  completed, failed, skipped, and cancelled states where applicable.
- Download stored files and ZIP archives through signed attachment URLs. The browser handles the destination, progress, history, and any pause/resume controls it supports; StoreLimitless does not keep a separate download queue or tray.
- Download one folder, multiple files, multiple folders, or a mixed file/folder selection as a named ZIP archive. Folder paths are preserved, and the
  server streams the ZIP while reading source files from remote storage instead of staging a complete archive on disk. The browser manages the transfer.
- Use dashboard keyboard shortcuts for selection, opening, renaming, trashing, permanent deletion, details, and parent-folder navigation. Mouse and touch
  users can also use context menus, drag selection, long-press selection, and drag-and-drop moves.
- Stream videos directly from their original storage chunks using HTTP byte ranges, with no server-side transcoding or track extraction. Android's native Media3 path streams the first requested Discord range progressively and prioritizes it ahead of bounded next-part prefetch; first-frame and remote-byte metrics help diagnose startup behaviour. Browser, SDK and ordinary download clients retain the original complete-part cache and ordered streaming path. The custom player includes playback-speed controls (0.25x–2x), seeking, volume, and fullscreen; on touch devices, double-tapping the left or right side seeks by 10 seconds. Copy the signed stream URL to open the raw video in VLC. Preview PDFs, audio, Markdown, and common text/source formats.
- Use keyboard shortcuts on the upload page to return to the dashboard or trigger the upload/import action.
- Rename and move files and folders, including bulk move operations. The move dialog supports browsing destinations and toggling an already-selected
  destination off.
- Inspect file/folder details such as location, path, type, size, storage backend, timestamps, status, and record ID when those values are available.
- Move files/folders to trash, restore them, or permanently delete trash items.
- Create signed links for streaming or downloading a file.
- Open video files through the original byte-range stream, with a copy-stream-URL action for VLC. Browser playback is limited by supported codecs. Audio uses the browser's audio player; PDFs use the built-in viewer; Markdown uses a safe rendered subset; and common source/config/text extensions display as plain text.
- Stream media and other files over HTTP, including single byte-range requests for seeking.
- Cache recently used remote file parts locally to reduce repeat downloads.
- Export database tables to CSV through the backup utility.

## Architecture

```text
                         ┌──────────────────────────────┐
                         │ React + Vite frontend        │
                         │ landing, authentication,     │
                         │ dashboard, upload, preview   │
                         └──────────────┬───────────────┘
                                        │ HTTP + bearer token
                                        ▼
┌───────────────────────────────────────────────────────────────────┐
│ StoreLimitless application                                        │
│                                                                   │
│ backend/server/                                                   │
│   authentication, directory/file actions, upload jobs,            │
│   public-link verification, stream/download responses             │
│                                                                   │
│ core/                                                             │
│   startup/lifecycle, storage selection, chunk transfer,          │ 
│   byte-range streaming, progress, downloads, external binaries    │
└──────────────┬──────────────────────────────┬─────────────────────┘
               │                              │
               ▼                              ▼
      ┌────────────────┐            ┌──────────────────────────┐
      │ PostgreSQL     │            │ Redis                    │
      │ users, folders,│            │ model cache, upload job  │
      │ file metadata  │            │ status/session metadata  │
      └────────────────┘            └──────────────────────────┘
               │
               ▼
      ┌──────────────────────────────────────┐
      │ Discord storage backend              │
      │ ordered file parts + remote links    │
      └──────────────────────────────────────┘

```

The Cloudflare CDN Worker stores the active Quick Tunnel and registration timestamp in Workers KV.
At startup, the Python process registers its current tunnel. Browser sessions resolve it via
GET /api/current-upstream and send API, upload, download, and streaming requests directly to
the tunnel. The permanent CDN redirects anonymous public media reads to the current tunnel
and /s and /f share pages to the Vercel frontend. Vercel only hosts the static React application.
No private API response is cached.

The frontend keeps a five-minute discovery check as a safety net and forces discovery again
when a hidden tab becomes visible or a page is restored. If a request to the active tunnel
fails at the network layer or returns a recognized Cloudflare tunnel-gateway error, the browser
immediately refreshes the registry and retries the original request at most once. Concurrent
failures share the same in-flight discovery request. Non-idempotent requests are replayed only
when discovery confirms that the tunnel origin changed, avoiding duplicate side effects when
the original backend may have received the request. Browser chunk uploads use the same forced
discovery path after an XHR network/gateway failure, then retry the same byte range using the
existing bounded upload retry policy.

### Responsibility boundaries

- **`frontend/`** renders the user interface and makes HTTP requests. The browser does not communicate directly with Discord.
- **`backend/server/`** is the application's internal HTTP service. It handles account authentication, folder/file operations, upload sessions,
  public-link validation, and streaming responses.
- **`backend/database/`** owns the PostgreSQL connection, database models, Redis integration, and database export utility.
- **`core/`** coordinates service startup, storage backend selection, transfer routines, supported link downloads, progress reporting, and byte-range
  reads.
- **Discord** hold file bytes. PostgreSQL stores the metadata needed to find, order, and reconstruct those bytes.
- **Redis** is used for cached models, upload progress/session state, and the account-scoped upload-job registry. The registry indexes jobs by the
  authenticated username so the tray can be reconstructed on another device connected to the same backend and Redis instance.

---

## Repository layout

This is the current application tree. Runtime files and packaged executables may appear after the application has run or the build script has been
used;
generated caches, virtual environments, and dependency folders are deliberately omitted here.

```text
.
├── backend/
│   ├── cloudflare/                 # CDN Worker source
│   ├── database/
│   │   ├── backup/
│   │   │   ├── directories.csv      # Directory export
│   │   │   ├── files.csv            # File metadata export
│   │   │   └── users.csv            # User/account export
│   │   ├── backup.py                # Export database tables
│   │   ├── connection.py             # PostgreSQL pool and schema bootstrap
│   │   ├── redis_server.py           # Async Redis client and serialization
│   │   └── models/
│   │       ├── __init__.py
│   │       ├── directory.py          # Directory persistence, moves, and trash
│   │       ├── file.py               # File metadata and lifecycle operations
│   │       └── user.py               # User/account persistence
│   ├── server/
│   │   ├── app.py                    # FastAPI application and CORS
│   │   ├── frontend.py               # Packaged SPA and runtime config
│   │   ├── jwt_handler.py            # Bearer-token creation/validation
│   │   ├── security.py               # Password hashes and signed public tokens
│   │   ├── utils.py                  # Input validation helpers
│   │   ├── zip_stream.py             # Streaming ZIP64 archive writer
│   │   ├── routers/                 # HTTP endpoint definitions
│   │   │   ├── accounts.py
│   │   │   ├── directories.py
│   │   │   ├── public_routes.py
│   │   │   └── uploads.py
│   │   └── services/
│   │       └── upload_state.py      # Shared upload job/session state
├── core/
│   ├── main.py                     # Application lifecycle
│   ├── config.py                   # Hosting mode and runtime configuration
│   ├── cache.py                    # Stored-chunk LRU cache
│   ├── storage.py                  # Storage/database abstractions
│   ├── discord_storage.py          # Discord file-part transport
│   ├── stream.py                   # Byte-range streaming
│   ├── transfer.py                 # Transfer orchestration
│   ├── registration_auth.py        # Tunnel registration key derivation
│   ├── runtime/                    # Process, networking and binary helpers
│   ├── ingestion/                  # Remote sources, queues and HTTP directory imports
│   ├── torrent/                    # Metadata, performance, piece windows and buffers
│   ├── transfers/                  # Download coordination, progress and single flight
│   └── utils/                      # Shared logging/MIME helpers and local-only env.py
├── data/
│   ├── logs.lock                     # Runtime log-file lock
│   ├── logs.log                      # Runtime application log
│   └── transfer/                     # Temporary downloads, upload staging, and cache
├── frontend/
│   ├── public/
│   │   └── vite.svg
│   ├── src/
│   │   ├── App.jsx                       # Public landing page and application routes
│   │   ├── main.jsx                      # React entry point
│   │   ├── index.css                     # Global styles and scrollbar theme
│   │   ├── assets/
│   │   │   └── react.svg
│   │   └── pages/
│   │       ├── Landing.jsx               # Public product landing page
│   │       ├── Auth.jsx                  # Sign-in and registration forms
│   │       ├── Dashboard.jsx             # Dashboard state, actions, selection, and drag/drop
│   │       ├── UploadTrayPage.jsx         # Dedicated full-screen upload task tray
│   │       └── dashboard/
│   │           ├── constants.js          # API URL, navigation, and shared style/storage constants
│   │           ├── utils.js              # Path, selection, token, file-kind, and display helpers
│   │           ├── components/
│   │           │   ├── Sidebar.jsx
│   │           │   ├── DashboardWorkspace.jsx
│   │           │   ├── DashboardContextMenu.jsx
│   │           │   ├── CreateFolderModal.jsx
│   │           │   ├── RenameItemModal.jsx
│   │           │   ├── ItemDetailsModal.jsx
│   │           │   ├── BulkActionConfirmModal.jsx
│   │           │   ├── UploadJobsTray.jsx
│   │           │   ├── BackgroundOperationsTray.jsx # Component exists; not currently wired into Dashboard.jsx
│   │           │   ├── MoveModal.jsx
│   │           │   ├── UploadModal.jsx
│   │           │   ├── UploadTrayPage.jsx   # Full-screen tray wrapper
│   │           │   ├── FileContentPreview.jsx
│   │           │   └── ViewFile.jsx
│   │           ├── uploadFiles.js            # Directory/drop path extraction
│   │           ├── utils/
│   │           └── hooks/
│   │               ├── useDashboardData.js
│   │               ├── useGlobalFileSearch.js
│   │               └── useUploadJobs.js
│   ├── eslint.config.js
│   ├── index.html
│   ├── package.json
│   ├── package-lock.json
│   ├── postcss.config.js
│   ├── tailwind.config.js
│   └── vite.config.js
├── build/                           # Generated, ignored build output
│   ├── android/                     # Gradle, generated assets and frontend workspace
│   ├── logs/                        # Build transcripts
│   ├── vercel/                      # Temporary Vercel context backups
│   └── releases/                    # Linux, Windows and Android artifacts
├── scripts/
│   └── internal/                     # Desktop, Vercel, and Android build workers
├── build.sh                          # Unified desktop, Vercel, Android, and GitHub release builder
├── requirements.txt                  # Python runtime dependencies
├── storelimitless-backend.spec       # PyInstaller specification
├── LICENSE
└── README.md
```

`data/` is runtime storage in source/development mode. In frozen mode, runtime data is instead placed in the operating system's StoreLimitless
application-data directory. Treat logs, CSV exports, and configuration files as potentially sensitive. The `build/releases/linux` and
`build/releases/windows` directories contain generated release variants after a build. The build can also create the separately maintained SDK's
`Store-Limitless-api` binary directory, with the standard-named `LOCAL` executable copied
for each selected platform. Temporary paths such as
`build/`, `frontend/node_modules/`, `frontend/dist/`, `__pycache__/`, and `.pyc`/`.pyo` files can be recreated by the build or runtime workflow and
are
cleaned after a successful build.


---

## Core concepts

### 1. Metadata versus file bytes

PostgreSQL tracks the logical file tree and records the remote part links for each file. Discord stores the actual bytes. A file is usable
only when its database metadata and all expected remote parts agree.

This separation means:

- Renaming or moving a file normally changes metadata; it does not need to re-upload its bytes.
- A file's `links` order is significant. Each JSONB entry is `[channel_id/message_id, cdn_url_or_null]`, and its position represents the part order used
  during reconstruction. The message reference is durable; a Discord CDN URL is an optional fast path that is refreshed from the message when expired.
- Losing the metadata database can make remote attachments difficult to associate with users and filenames, even if the remote messages still exist.
- Backing up the database is therefore as important as keeping the storage backend content.

Permanent deletion deserves special attention: the current `File.delete()` model method removes the PostgreSQL row and its Redis cache entry. The
supplied implementation does not show a matching deletion of the underlying Discord attachments, so do not assume that permanently deleting a
database record also deletes the Discord-side bytes. If Discord attachment cleanup is required, add and test it explicitly, including failure handling for partial deletion.

### 2. A user's home directory

Registration creates a default logical directory at `/home`. The dashboard uses it as its internal root. It is a row in the `directories` table, not a physical host directory.

### 3. Discord storage and part size

The application uses one storage implementation: `core.discord_storage.Discord`. Files are uploaded to Discord in **10 MiB** (`10 * 1024 * 1024`)
parts. `Discord.MAX_PARALLEL_UPLOADS` controls simultaneous part uploads (currently forty-eight per active file, subject to the process-wide forty-eight-slot storage cap), and `Discord.MAX_PARALLEL_DOWNLOADS` controls parallel reads. The
`links` JSONB array stores one two-element pair for every part: the Discord message reference and a nullable CDN URL. Existing Discord message
references are retained by the database migration, and CDN URLs can be refreshed from the message when they expire.

### 4. Cache and transfer files are disposable

The local part cache lives under `TRANSFER_PATH/cached`. Its current configured limit is **256 MiB**, and it uses least-recently-used eviction
bookkeeping. Cache files are not the canonical copy of user data.

In source mode, `TRANSFER_PATH` is normally `data/transfer/`; in frozen mode it is placed under the OS-specific StoreLimitless data directory. On
shutdown, all contents beneath this path, including temporary staging and the disposable part cache, are moved to an isolated location for asynchronous
cleanup. Transfer contents are intentionally not preserved across restarts. Do not place durable user files, credentials, or other application data there.

---

## Application lifecycle

Run `python -m core.main` from the repository root. The `main()` function is the process coordinator.

Before starting service processes in source mode, the application checks whether `frontend/node_modules/vite/package.json` exists. If frontend
dependencies are missing, it runs `npm ci` when `package-lock.json` is present, otherwise it runs `npm install`. It verifies that Vite is present
after
installation. Frozen/packaged execution skips this Node.js setup because the frontend is bundled.

For both LOCAL and CLOUD desktop servers, Playwright Chromium verification,
download and Linux dependency repair run in a dedicated background worker while
the normal services start. Chromium readiness is not a prerequisite for the
API, frontend, Redis, Discord or tunnel. JavaScript-rendered HTTP directory
imports share the same installation lock and wait for the existing setup;
a failed setup is retried on demand. Existing browser installations are reused.
Linux package installation uses root, graphical authorization, or non-interactive
sudo; the installer never takes over the server command prompt. Shutdown
signals cancellation of installer subprocesses, with a bounded worker join.
Android continues to use its native directory renderer.

At a high level, startup then does the following:

1. Starts a local Redis process if a Redis server is not already responding on `127.0.0.1:6379`.
2. Initializes the asynchronous Redis client and verifies connectivity.
3. Reinitializes the disposable cached-part directory.
4. Creates the FastAPI server on port `8000`.
5. Starts the website on port `5173`. In source/development mode it launches Vite; in a frozen/packaged build it uses the bundled frontend server.
6. Starts the Discord client in a separate thread.
7. Waits until Discord is ready, then prints the service addresses and opens the interactive command prompt.

The app's current startup sequence relies on Discord becoming ready before it announces that the services are available. A bad Discord token,
inaccessible dump channel, missing permissions, or gateway startup failure can therefore prevent the startup sequence from reaching its ready state.

### Runtime prompt

The current `core/main.py` prompt implements these commands:

| Command  | Behavior                                                                  |
|----------|---------------------------------------------------------------------------|
| `server` | Toggle the interactive prompt display while leaving the services running. |
| `exit`   | Shut down the managed services and exit.                                  |

The current prompt is a service-control prompt, not a general file-management shell. File operations are exposed through the web UI.

### Shutdown

The lifecycle code requests HTTP-server shutdown with a short graceful timeout, shuts down the Discord clients, closes Redis,
and stops processes launched for Redis/Vite/Cloudflare. All contents under the transfer directory, including staging folders and cached chunks, are moved
out of the active directory and deleted by a detached cleanup process so large temporary downloads do not hold up restart. The transfer directory itself is
recreated as needed; do not rely on files or cached chunks under `TRANSFER_PATH` (normally `data/transfer/` in source mode) surviving a shutdown.

---

## Upload and storage flow

### Browser file upload

The browser upload implementation is split between `frontend/src/pages/dashboard/components/UploadModal.jsx`, the upload routes, Redis upload-state
helpers, and the core
transfer layer.

1. The frontend first registers the complete selection as a single batch through `POST /auth/upload-batches`. The batch stores every selected relative
   path/link and its initial `queued` status in Redis before any transfer starts.
2. The frontend processes the batch sequentially. For each local file it requests a child job using `POST /auth/upload`, passing the batch ID in
   `X-Upload-Batch-Id` along with the destination directory, file name, and size.
3. The backend validates the file name, target directory, batch ownership, and batch status. A child job ID is created. The backend stores the child's
   owner, display name, destination directory, type, batch ID, and progress metadata in Redis, adds the job to the per-user index, and associates it
   with the parent batch. Pending file/session data also uses a time-to-live.
4. Before each file transfer, the browser discovers the latest registered Cloudflare Quick Tunnel URL through the uncached
   `GET /api/current-upstream` endpoint on the stable API proxy. Local and custom API configurations keep using their configured API URL.
5. The frontend divides each local file into **1 MiB browser-to-Colab chunks**, sends up to **8 chunks concurrently** (up to about 8 MiB in flight), and allows up to **3 total attempts** for each chunk before failing the item. Smaller browser chunks make the incoming transfer progress more granular; they do not change the separate **10 MiB Discord storage parts** used by the backend. The chunk `PUT /public/upload/{job_id}/chunk` requests go directly to the newly discovered random Quick Tunnel, with `offset` and `total` query parameters. The dashboard makes one `GET /auth/upload-batches` request every **100 ms while active** and every **5 seconds while idle**; that response includes every queue item, current child status, received bytes, storage bytes, speeds, and ETAs. The browser upload worker consumes
   the same in-page snapshot rather than issuing separate per-file status requests or frequent progress PATCHes. Batch creation, queue transitions,
   pause/cancel controls, and account metadata also use the discovered direct Quick Tunnel; the stable Cloudflare CDN is reserved for tunnel discovery/registration. In `CLOUD` mode, `cloudflared` defaults to protocol `http2` because it delivered substantially better throughput in the Colab deployment test. Set
   `STORELIMITLESS_CLOUDFLARE_PROTOCOL=auto` or `quic` to override it for a different network; the startup log reports the selected protocol.
6. The backend writes each chunk at its declared byte offset and records received ranges in Redis. The range helper merges overlapping/adjacent ranges
   and tracks the contiguous byte count from offset zero.
7. A producer task waits for incoming bytes while the upload worker passes the growing temporary file through the core upload pipeline. The transfer
   can therefore begin before the complete browser file has finished arriving.
8. The transfer layer splits the file into 10 MiB parts, uploads them to Discord, and collects their message/CDN references. Browser-file metadata is saved
   only after the complete transfer succeeds and the worker acquires the same finalization lock used by cancellation.
9. The frontend waits for the active item to reach a terminal state through the same batch snapshot; it does not issue a separate
   `GET /auth/upload-jobs/{job_id}/status` poll.
10. The dashboard polls `GET /auth/upload-batches` every 100 ms while a queue is active and every 5 seconds while idle. The backend includes the current child status and byte
    counters in that response, including bytes arriving inside unfinished chunk requests. This single snapshot drives the upload tray and wakes the
    browser worker when an item completes. The affected directory is refreshed after the whole batch reaches a terminal state.

The pending upload/session data has an approximately one-hour Redis TTL in the current implementation. Job metadata and the per-user job index are
maintained separately so that the dashboard tray can discover jobs from another browser/device. The chunk receiver also detects interrupted/missing
temporary files and reports a restart-required failure rather than silently treating the incomplete file as complete.

Temporary browser upload files are stored beneath `TRANSFER_PATH` in a per-user/job layout. In source mode this is under `data/transfer/`, the runtime
scratch space whose staging folders are isolated and cleaned asynchronously when the application shuts down.

### Discord message and CDN references

Each stored chunk is represented in the application model by an ordered `File.links` pair: the Discord message reference plus an optional CDN attachment URL.
PostgreSQL stores those pairs separately in `public.file_links`, keyed one-to-one by `file_id`. The `public.files` table contains display and ownership
metadata only; it has no `links` column. Normal file listings and account-cache rebuilds fetch only the small part count from `file_links`, not the
large JSONB arrays. The backend hydrates the pairs only when a file is opened for content access.

- **Discord:** each successful upload returns the Discord message ID and the attachment's current `url` from the same message response. The upload pipeline
  keeps the pair together by chunk index and writes the complete ordered list to `file_links` in the same database transaction as the file metadata.
  Downloads try the saved CDN URL first; when it has expired, StoreLimitless fetches the Discord message by ID, downloads from the newly returned
  attachment URL, and updates only that part's URL in `file_links`, preserving the original message reference.
This means a newly uploaded Discord file already has both references before its first download. Refreshing an expired CDN URL remains a later recovery path,
not the way the first CDN URL is populated.

### Remote-link imports

`POST /auth/upload-link` starts a background import job for **one remote source URL**. It also accepts StoreLimitless `/s/{id}` share links and legacy signed `/view/{token}` links from the same database: these create a new `files` row for the importing account with the same name, type, size, and complete `links` array, reusing the original stored parts without downloading or uploading bytes. A share link from another StoreLimitless database cannot use this metadata-copy path. Link mode intentionally accepts one HTTP(S) URL or one valid
torrent magnet URI per task. It no longer treats newline-separated URLs as a multi-link batch; start another import for each additional source. Local
multi-file and nested-folder uploads remain batch operations. Public HTTP directory-index URLs are treated as one folder import, not as a single HTML file.

Torrent metadata inspection is tracked in the upload tray. Before payload downloading starts, `GET /auth/torrent-preview` resolves one magnet and
returns its file list. When metadata is ready, the tray exposes **Select files and start**. Every file is selected by default; deselect unwanted files.
The picker shows names relative to the torrent root, without repeating the root directory name. Selected torrent files are written into temporary staging.
As each contiguous 10 MiB range (10 MiB by default) becomes fully piece-verified, the shared growing-file uploader sends that range to the
Discord while libtorrent continues downloading the rest of the file. The upload tray reports download and upload bytes independently.

The server chooses the downloader from the URL host or URI scheme:

- **Direct HTTP(S) file URLs** use a streamed download. The response should contain file bytes, not an ordinary web page. The downloader uses filename
  metadata where available, rejects likely HTML pages that do not look like file downloads, and attempts to resume an interrupted transfer with HTTP
  `Range` requests. Resume is safe only when the origin confirms the exact requested byte offset and supports byte-range responses.
- **Google Drive file links** (`drive.google.com`) use the Google Drive downloader. Single-file imports write into a growing, unbuffered destination so the upload worker can consume chunks while the file is still downloading. The current single-file metadata path requests information through the Google Drive API, so the configured Google API key and access to the file are required.
- **Google Drive folder links** preserve relative folder paths. File downloads run through a bounded worker pool and each completed file is queued for upload as soon as it is ready, rather than waiting for the entire folder to finish downloading. Per-file source-download and storage-upload progress is published to the Upload tray; public-link access and Google Drive compatibility still apply.
- **HTTP directory indexes** are detected on trailing-slash HTTP(S) URLs. Standard HTML indexes are crawled through same-origin file and subdirectory links. Bhadoo GDIndex folders are opened in a headless Chromium browser so the site's own JavaScript can render its real file rows and signed `download.aspx` links; StoreLimitless then extracts filenames and displayed sizes from the rendered DOM. The resulting list is shown in the same file-selection picker as torrent imports. Each selected file uses the growing-file HTTP downloader: storage upload starts as each 10 MiB part (10 MiB by default) is written to staging, while the HTTP response is still downloading. Directory workers remain bounded, and the tray tracks both transfer stages independently. Bhadoo and standard-index imports preserve nested directories and are limited to 200 listing pages and 1,000 files. Linux and Windows server executables include the Playwright Python runtime and its bundled Node driver. On first executable startup, StoreLimitless downloads the matching Chromium browser into the current user's persistent StoreLimitless cache, checks that both Chromium and Playwright's separate headless-shell binary have their required Linux shared libraries, and verifies that headless Chromium can launch. If the initial Linux launch fails, StoreLimitless reruns the idempotent Chromium installer to repair a partial headless-shell download, runs Playwright's host dependency installer, and retries the browser launch once; this also handles environments such as Google Colab where the runtime host does not share the build machine's system packages. The setup is retried when an HTTP directory import is requested if initial startup could not finish it. No separate Playwright or Chromium installation command is required. Android uses its native System WebView to execute Bhadoo's listing JavaScript and pagination, then passes the rendered DOM into the shared Python parser and folder-import pipeline; the APK does not bundle Playwright or desktop Chromium.
- **YouTube links** (`youtube.com`, its subdomains, and `youtu.be`) use `yt-dlp` to download/process media. Desktop Linux/Windows builds select
  separate AVC/AAC video and audio streams and use FFmpeg/FFprobe to merge them, publishing video, audio, merge, and storage-upload progress. Android's
  Chaquopy runtime does not include the desktop FFmpeg/FFprobe CLI tools: it first selects an already-muxed format, preferring AVC/AAC MP4. When a source
  provides only separate streams, Android downloads an AVC/MP4 video stream and an AAC/M4A audio stream independently, then uses the native
  `YouTubeMediaMuxer.kt` helper with Android `MediaExtractor` and `MediaMuxer` to copy the encoded samples into one MP4 without decoding or
  re-encoding. This fallback requires compatible AVC/AAC streams and Android 8.0 (API 26) or newer for platform MP4 B-frame muxing; sources without
  those compatible formats must be imported using the desktop version.
- **Magnet links** (`magnet:?xt=urn:btih:...` or `magnet:?xt=urn:btmh:...`) use the `libtorrent` engine. A single magnet task can import several
  selected files from the same torrent. Progress reports peer discovery, metadata retrieval, downloading, and file-level upload progress.
For a direct-download example, submit a single source URL such as:

```text
https://downloads.example.org/archive.zip
```

Blank lines or additional URLs do not form a multi-source import task. Direct links to ordinary HTML pages, authenticated downloads the server cannot
access, expired links, or unsupported or authenticated source pages may fail even when the URL is syntactically valid.

### Torrent download and upload flow

Torrent imports are implemented in `core/ingestion/sources.py`; `core/ingestion/download.py` retains the public downloader interface used by
`link_upload()`. The shared download utility contains the torrent engine integration, progress/name updates, safe path handling, temporary file
staging,
and the helpers used for direct HTTP (S), Google Drive, and YouTube downloads.

1. Before importing a magnet, the frontend calls `GET /auth/torrent-preview`. The backend resolves metadata and returns the file paths and sizes
   without intentionally downloading payload data.
2. The frontend opens a selection modal for the imported magnet. Every file is selected by default; users can deselect unwanted files. Each remote-link
   task contains one magnet, but that torrent can contribute multiple selected files.
3. A single shared Redis FIFO ticket is acquired for the entire torrent, before downloading payload. Other queued ingestion jobs (including other torrents) wait until all child transfers, saves and cleanup finish.
4. A single continuous libtorrent session downloads all selected files concurrently into sparse local temporary files. The metadata-only preview cache supplies the verified metadata and peer hints. No application disk quota or upfront free-space check is imposed; actual filesystem capacity and I/O errors still apply.
5. A shared scheduler sends any complete verified 10 MiB part to Discord, even if an earlier part is missing. Fully downloaded files receive priority for the next available upload workers, interleaved by part number across those files. Flush native disk writes before external reads. At most Discord.MAX_PARALLEL_UPLOADS (currently forty-eight) parts are in flight across the entire torrent, not per file.
6. Download bytes and acknowledged storage bytes are measured separately. Sort part references by their original index before saving each completed file.
7. Recreate selected paths below the destination, reject unsafe paths/symlinks, retain disk files until the native handle is removed, then delete the temporary torrent directory. No per-window reconnects or per-file FIFO tickets.

The torrent module excludes libtorrent padding files, rejects unsafe paths, and checks that resolved files stay inside the temporary download
directory. A magnet may remain in peer search when no peers are reachable, and a torrent cannot complete when its required pieces are unavailable. The
server needs outbound network access for trackers/DHT and peer connections; router/NAT restrictions can limit peer discovery.

Downloaded HTTP (S)/YouTube content is written to a temporary file and sent through the Discord upload pipeline. Direct links to ordinary
HTML pages, authenticated downloads the server cannot access, expired links, and unsupported or authenticated source pages may fail even when the URL is
syntactically valid. YouTube processing requires `yt-dlp`; FFmpeg is discovered or installed by the binary helper on supported platforms. Magnet
imports require the Python `libtorrent` module to be installed in the runtime environment.

#### Torrent selection dialog keyboard behavior

The persistent upload tray opens the torrent picker after a metadata-preview task is ready. Every file in the current torrent is checked by default;
checked files are the ones that will be imported. The keyboard focus highlight is deliberately separate from the checkbox selection so navigating does not change the upload
set by itself.

| Key       | Action                                                                                        |
|-----------|-----------------------------------------------------------------------------------------------|
| `↑` / `↓` | Move focus between file rows; the handler stops the event from reaching dashboard navigation. |
| `Space`   | Toggle the checkbox for the focused file.                                                     |
| `Enter`   | Start processing the checked files.                                                           |
| `Esc`     | Cancel/close the selection dialog before processing begins.                                   |

After the selected set is persisted to the upload batch, the dialog closes and downloading/uploading proceeds in the background. Selected file names
are displayed as basenames rather than full torrent root paths; progress is tracked separately per selected file. Libtorrent can download selected
files as part of a torrent session, while the StoreLimitless file records are uploaded sequentially to avoid overlapping upload jobs.

### How `file_upload()` works

`core.transfer.file_upload()` uploads every file through the Discord client, delegating chunk processing to `upload_growing_file()` in `core.transfers.progress`. That
helper coordinates reading the local file, uploads individual parts, updates progress, and records the resulting remote links. Every new Discord attachment uses an independent cryptographically random 48-character hexadecimal name with a `.bin` suffix, kept stable across retries of that part. The original filename and ordered message-ID/CDN-URL pairs remain in StoreLimitless metadata; reconstruction, streaming and URL refresh never depend on attachment names. Existing attachments are unchanged. This obscures names only, not file bytes, sizes or upload timing. Unless invoked in
intermediate mode, the function saves the completed file record and yields a final progress message containing its file ID.

The separate `link_upload()` function selects the supported downloader, streams its progress, saves the final file record, and reports completion.

### Upload progress

`core.transfers.progress.Progress` is a small shared object containing a name, status message, transferred byte count, and total byte count. Redis
serializes progress so the HTTP status route can return updates to the frontend independently of the background transfer task.

The tray measures source-download/receive and storage-upload throughput from separate cumulative byte counters. The shared growing-file uploader
samples with a two-second rolling window and stops showing stale rates after three seconds without byte movement; torrent, HTTP-directory, and
Google Drive-folder items use at least half-second samples before revising their smoothed rate. YouTube video/audio download callbacks use the same
rolling rate tracker, while merge stages do not invent byte-based ETAs. ETAs are calculated only when the relevant remaining byte count is known and a
positive measured rate exists. During the initial sampling window, when a transfer is paused, or when the source has no reliable total size, the tray
shows that speed/ETA is still being calculated rather than inventing a rate. For browser uploads from the user's device, incoming bytes include
confirmed ranges and bytes currently arriving in active chunk requests, so the **Downloaded** bar displays the client-to-server receive speed even
while the server is waiting for a Discord upload slot. The **Uploaded to storage** bar measures the separate Discord transfer.

`backend/server/services/upload_state.py` contains the concurrency and session-state logic for browser chunk uploads. It tracks background tasks
strongly, coordinates range updates with a Redis lock, waits for contiguous input bytes, and cleans up session keys and temporary files when the job
ends.

### Optimistic mutations and background work

The dashboard applies local state changes before waiting for the database response for common delete and move actions:

- Single-file delete immediately removes the file from the visible list (permanent delete) or marks it as trashed.
- Folder delete immediately hides/removes the folder and its descendants from the current in-memory tree.
- Bulk delete applies the same optimistic changes and sends independent item operations concurrently. A two-step Shift+Delete sequence remains ordered
  for each individual item.
- File/folder moves update cached paths immediately and submit the move request in the background.
- If a background mutation fails, the dashboard fetches the authoritative tree and displays an error rather than leaving optimistic state permanently
  in place.
- The complete selection is registered as one Redis-backed batch before the modal closes automatically. All of its files/links are visible in the tray
  as queued items before transfers start.
- Batch tasks remain visible after they complete, fail, or are cancelled. Use the row's **X** to remove one terminal task, or **Clear uploads** to remove
  only completed, failed, and cancelled tasks. Queued, uploading, and paused tasks remain untouched.
- Cancelling a batch aborts local chunk `XMLHttpRequest`s, prevents subsequent queue items from starting, asks the backend to cancel its active child
  worker, and cleans temporary chunk/session state. The browser-file worker and cancellation route share a Redis finalization lock: if cancellation
  wins, the file metadata is not committed; if the worker already entered the protected final database-save section, the endpoint reports that the
  file is already finishing rather than pretending a completed database write can be undone.

The browser upload queue remains sequential across files and links to avoid overlapping upload jobs. Within one file, chunk uploads can
still run concurrently (up to the configured chunk-lane limit). Saving an edited text or source-code file deliberately bypasses the shared ingestion
FIFO, so its replacement chunks can upload in parallel with an active browser upload or link import. Nested folder uploads create missing directories
before the file queue starts, then send each file to its relative destination. If a multi-file batch is cancelled after earlier files have completed,
those already completed files remain saved; cancellation prevents the active incomplete browser file from being registered and skips the remaining
queued items.

Optimistic UI means the interface reacts immediately; it does not make PostgreSQL operations themselves faster. A failed request is reconciled against
backend state, and the error remains visible after the refresh.

---

## Streaming and caching

`core.stream.Stream` reconstructs a file from its Discord-stored parts. It validates that the stored metadata is internally consistent, then maps an
optional HTTP `Range` header to the part (s) containing the requested bytes.

Supported range forms include a normal byte range and a suffix range. Invalid or out-of-bounds ranges are rejected. The public stream route responds
with:

- `200 OK` for a full-file request.
- `206 Partial Content` when a range is requested.
- `416 Range Not Satisfiable` for an invalid/out-of-range request, with the total size in `Content-Range`.

The stream generator:

1. Finds the part containing the requested start offset.
2. Checks the local part cache.
3. Downloads the missing part from the file's Discord storage.
4. Validates the downloaded part length.
5. Yields only the requested region, in output blocks of at most 1 MiB.

This arrangement lets the browser video player or an external player seek without downloading the entire file from the start, provided the client
sends byte-range requests and the remote part metadata is valid. The stream generator prefetches the next Discord part in the background while it
serves the current one, yields output buffers of at most 1 MiB, and cancels any outstanding prefetch task when the response closes. Discord part
reads
use bounded retries; the Discord adapter reads CDN attachments without a fixed total-response timeout and retries incomplete/failed responses.

### Public stream versus public download

The code has separate endpoints for inline streaming and download-as-attachment. The frontend obtains a signed public token from an authenticated file
action, then uses it to request the corresponding public stream or download endpoint. The public token is signed using HMAC and binds the token to a
file ID and username.

The inline stream endpoint supports `HEAD` as well as `GET`. A `HEAD` response validates the same token/session and returns the file MIME type,
content length, `Accept-Ranges`, and validators without sending file bytes. This lets media players identify extensionless token URLs before selecting
a container parser. The download endpoint also supports `HEAD`, byte ranges, `ETag`, and `If-Range` validators, which are used by the
resumable-download manager to verify the source and resume safely. In the current implementation, the public token payload does not include an expiration timestamp. Treat links as
bearer capabilities: anyone who obtains a valid link may be able to use it until the signing secret changes or the referenced file ceases to resolve.
Add expiry/revocation behavior before relying on links for sensitive files.

### Native browser downloads

Stored files and ZIP archives use signed attachment URLs with streamed HTTP responses. After the frontend requests a session-bound token, it opens the attachment URL directly. The browser handles the destination, progress, history, and any pause/resume support it offers. StoreLimitless does not stage downloaded bytes in OPFS or IndexedDB and does not keep a separate download queue or tray.

The public download endpoints retain HTTP byte-range and validator support so browser download managers can request ranges where supported. The backend continues to stream remote storage chunks without assembling an entire file or archive in application memory or on local disk.

The File System Access APIs are browser- and security-context-dependent. They are generally available on HTTPS origins and localhost, but not on an
ordinary HTTP LAN URL such as `http://192.168.x.x:5173`. In that case, folder selection can fall back to the legacy directory-input path, and Chromium
may show its native “Upload N files to this site?” confirmation. A web page cannot reliably suppress browser-owned security confirmations from
JavaScript. To use the modern folder picker on a LAN, serve the web app in a secure context (for example, HTTPS).

---

### Centralized upload and download managers

All ingestion jobs share the backend's Redis-backed disk reservation scheduler. Known-size jobs may run concurrently when their expected staging requirements fit; older jobs that do not fit wait while smaller jobs can proceed. The scheduler uses free space on the actual transfer filesystem, outstanding reservations and a safety reserve. Browser files use independent tasks; confirmed torrent, HTTP directory, Drive folder and YouTube playlist selections each use one reservation. Unknown-size sources run exclusively, and source writes/media hooks enforce capacity checks. Discord's 48 global chunk upload slots remain independent of disk admission. Stop old backend workers before upgrading; queue keys are transient and no SQL migration is needed.

Downloads from remote storage use a separate bounded download manager. It fetches up to **eight storage-part links concurrently** and yields the parts in their original order. Ordinary file streams and ZIP downloads do not stage complete files on disk. ZIP downloads use a virtual ZIP64 layout: archive offsets are mapped to the relevant source-file byte ranges, while the existing storage-part cache remains bounded independently. The eight-way limit is shared across active download streams; it does not increase Discord upload concurrency.

### Streaming multi-file ZIP downloads

Select one folder or multiple active files/folders in the dashboard, then choose **Download as ZIP**. The filename dialog defaults to the selected folder's name for a single folder, or the common parent folder name for multiple selections. The filename remains editable. The frontend requests a short-lived ZIP token from `POST /auth/files/zip-link`, then starts a browser download from
`GET /public/download-zip/{token}?filename=...`.

The ZIP is represented as a virtual byte sequence, not a temporary archive file. ZIP local headers, 64-bit data descriptors, central-directory
records, and end records are generated from a precomputed offset layout. When a browser requests an archive byte range, the backend identifies which
static ZIP records and original file byte ranges overlap that interval, then reads only those source ranges through `core.stream.Stream`. For example,
a request that lands 200 bytes into the third file is translated into a range request for that file; the earlier files are not downloaded again.

A normal full download is generated sequentially. CRC32 checksums are calculated as each file is streamed and cached as small metadata values. When a
resumed range needs a descriptor or central-directory record whose checksum is not cached, the backend calculates that file's checksum by reading its
original content, then stores only the checksum in Redis/process memory. The archive payload is never written to disk. The existing bounded source-part
cache may still hold Discord chunks, but no ZIP-sized free-space reserve or `zip_downloads` staging directory is required.

The endpoint supports `GET`, `HEAD`, `Range`, `Content-Range`, `If-Range`, and ETag validators. Its attachment response uses the
`text/event-stream` transport media type so Cloudflare Tunnel streams the response without buffering; browsers save it with the requested `.zip`
filename. Public folder links also expose `GET/HEAD /public/download-zip/folder/{share_id}`, so unregistered visitors can download a shared folder
without an account.

---

## Cloudflare gateway migration

FTP, FTPS, WebDAV and Rclone mounts have been retired. Use the website or Android application for file access. To retire the old WebDAV hostname in an existing deployment, disable the `webdav` Worker's workers.dev endpoint in the Cloudflare dashboard; retain the `cdn` Worker and shared registry KV namespace. `./build.sh proxy` now deploys only the CDN Worker.

- Main frontend: https://storelimitless.vercel.app (Vercel static frontend).
- Browser file and folder share links use https://storelimitless.vercel.app/s/{share_id} and https://storelimitless.vercel.app/f/{share_id}.
- Registry and raw public stream/download links use https://cdn.storelimitless.workers.dev.
  Existing CDN /s/ and /f/ links continue redirecting to the frontend for compatibility.
- Actual API calls, uploads, media and downloads use the random Quick Tunnel.
- Registry: authenticated POST /api/register stores one validated HTTPS origin
  in Workers KV; GET /api/current-upstream returns api_url and updated_at.
  KV is eventually consistent; allow propagation after a restart. No
  permanent public origin is guaranteed when the backend is offline.
- Anonymous /public/ GET/HEAD requests redirect to the tunnel. Authenticated
  API clients must discover the origin before submitting credentials or writes.
- The CDN Worker has a free daily request allowance. Quick Tunnels have concurrency and acceptable-use limits.

Cloudflare workers.dev requires a descriptive application User-Agent for programmatic requests; the backend sends one rather than the urllib default. HTTP 403 / error 1010 indicates a Cloudflare edge rejection, not a Worker authentication response.

The CDN Worker secret TUNNEL_REGISTRATION_KEY is derived from the local SECRET_KEY using HMAC-SHA256. Never upload the raw SECRET_KEY. The local environment requires DATABASE_URL, SECRET_KEY, GOOGLE_API_KEY, DISCORD_TOKEN and DISCORD_FILE_DUMP_IDS. For future Worker deployments, run ./build.sh proxy with CLOUDFLARE_API_TOKEN in the shell; the script derives and deploys the registration key automatically. The Vercel frontend is the only retained Vercel build target. The legacy backend deployment can be retired after a live registration and transfer check.

## Database model

The database schema is initialized by `backend/database/connection.py` when the module connects to PostgreSQL. The connection pool uses dictionary
rows, and schema creation is performed with `CREATE TABLE IF NOT EXISTS`.

### `users`

| Column                    | Purpose                                                                     |
|---------------------------|-----------------------------------------------------------------------------|
| `username`                | Primary key and account identifier.                                         |
| `password`                | Stored password hash, not intended to contain plaintext after registration. |
| `first_name`, `last_name` | Profile fields.                                                             |
| `created_at`              | Account creation timestamp.                                                 |
| `session_id`              | Stable account UUID, initialized on first successful login.                  |

Registration validates the profile fields, hashes the password, and creates the user and `/home` directory in one transaction.

### `directories`

| Column        | Purpose                                                   |
|---------------|-----------------------------------------------------------|
| `id`          | Generated directory identifier.                           |
| `path`        | Logical absolute path, such as `/home` or `/home/photos`. |
| `modified_at` | Last metadata modification time.                          |
| `deleted_at`  | Nullable trash marker.                                    |
| `username`    | Owning account; foreign key to `users`.                   |

Directory paths are unique per username. Directory moves/renames must update descendant paths as well as the selected directory row.

### `files`

| Column         | Purpose                                                |
|----------------|--------------------------------------------------------|
| `id`           | Generated file identifier.                             |
| `directory_id` | Parent directory identifier.                           |
| `name`         | Logical file name.                                     |
| `type`         | MIME type.                                             |
| `size`         | Total file size in bytes.                              |
| `modified_at`  | Last metadata modification time.                       |
| `links`        | Ordered PostgreSQL `JSONB` array of `[message_reference, cdn_url_or_null]` chunk pairs. |
| `deleted_at`   | Nullable trash marker.                                 |
| `username`     | Owning account.                                        |

The file record points to remote bytes; it is not the full file content itself. Keep the link-pair array ordered and consistent with the part size and
recorded file size.


### PostgreSQL and Redis roles

PostgreSQL is the durable source of account, directory, and file metadata. Redis stores frequently accessed model data and operational upload state,
including progress, chunk sessions, per-job ownership metadata, and the username-indexed upload-job registry used by the cross-device tray. Do not
treat Redis cache/state as a substitute for database backups; if the Redis deployment is ephemeral, tray metadata can be lost on reset.

---

## Frontend guide

File routing and the video player are separated into `ViewFile.jsx` and `VideoPlayer.jsx`; text/PDF/media previews and upload-tray cards/helpers are independent modules with the original public exports preserved. Backend upload batch/link routes and HTTP listing/transport code likewise have dedicated modules. This organization-only pass preserves existing route paths and component implementations.

The PDF.js viewer loads pages on demand and prepares the current page and its immediate successor without forcing a complete-document fetch. The page list is virtualized: only pages around the viewport are mounted, and a binary-searched geometry index preserves continuous scrolling and direct page jumps even for very large PDFs. PDF.js and its worker load in parallel with the initial 256 KiB byte-range request, so a cold open does not wait for the scripts before starting file I/O. Touch displays use a lower canvas backing scale to reduce rasterization time and memory. For cached Discord chunks, the backend seeks to the requested byte range on disk instead of reading the entire storage part for every small PDF request. These changes reduce page-tree overhead and cold-start latency without changing the stored PDF bytes or range validation.

The **Clear cache** sidebar action is available in packaged LOCAL Linux/Windows executables (including LAN clients using their bundled frontend) and Android's on-device localhost mode. Desktop LOCAL uses the authenticated cache endpoint after confirmation and reports the cleared chunk count and size. CLOUD executables, the hosted website and hosted Android hide the action; CLOUD backends reject cache-clear requests. Android native cache requests remain restricted to the local API. Only reusable downloaded chunks are cleared.

The authenticated **Library** sidebar action, grouped with All Files and Trash above the storage card, opens all files, favorites, recent files, tagged files, videos, music, photos, and **Continue where you left off**. Videos use a continuous scrollable list with automatic 50-row requests near the bottom; other tabs retain manual pagination. Opening a private preview records recent activity; the star toggles favorites. Library rows support tag editing and name/tag search; Recent and Continue entries can be removed independently without deleting the file. Resume checkpoints are account-synchronized per file: videos and audio store playback time; PDFs store page and zoom; PowerPoint stores slide and in-slide offset; Word documents and Markdown store scroll position; plain text stores line and horizontal scroll; images store zoom and pan position. These checkpoints are restored automatically whether the private file is opened from a folder or the Library, and are written after scrolling/navigation/zoom changes with a short debounce and when the viewer is closed or backgrounded where possible. Video checkpoints retain their existing periodic, pause, background and viewer-exit saves; finished media resets to zero. Public links do not use private checkpoints. A failed checkpoint lookup still permits previewing but disables history writes for that viewing session, avoiding overwriting an unknown saved position. Shared/public previews do not record private activity. The file_activity table stores small resume metadata only; file bytes remain in the existing storage system. Existing databases receive an additive resume_state JSONB migration. Live device and database migration testing remain pending.

The frontend is a React application built with React Router, Vite, and Tailwind-style utility classes. It uses a dark interface with a green accent, a
public landing page, separate authentication routes, a file-management dashboard, upload/import workflows, and a dedicated file viewer. Reusable
dashboard UI and data lifecycle logic are organized under `frontend/src/pages/dashboard/`.

### Browser routes

| Route          | Page / behavior                                                                                                   |
|----------------|--------------------------------------------------------------------------------------------------------------------|
| `/`            | Public product landing page (`Landing.jsx`) with product information and sign-in / registration links.              |
| `/login`       | Sign-in form (`Auth.jsx` with `initialMode="login"`).                                                              |
| `/signup`      | Registration form (`Auth.jsx` with `initialMode="signup"`).                                                       |
| `/home`        | Dashboard root.                                                                                                   |
| `/home/*`      | Dashboard at a nested folder route.                                                                               |
| `/dashboard`   | Legacy route that redirects to the matching `/home` route.                                                        |
| `/upload`      | Standalone upload/import route (`dashboard/components/UploadModal.jsx`).                                          |
| `/upload-tray` | Dedicated full-screen upload task tray (`UploadTrayPage.jsx`); minimize returns to the originating folder.       |
| `/view/:fileId` | File preview and media player (`dashboard/components/ViewFile.jsx`).                                               |

### Frontend module map

#### Entry and page modules

- `src/App.jsx` declares the landing, authentication, dashboard, upload, and file-view routes. The root route is the public landing page, not the
  login form.
- `src/main.jsx` mounts React into the HTML root element.
- `src/index.css` contains global styling, the slim green-accent scrollbar theme for page and nested scroll regions, reduced-motion
  accommodations, and touch-selection rules. `src/App.jsx` installs the app-managed top-edge refresh gesture: a deliberate upward mouse-wheel gesture
  while at the top, or a downward touch pull at the top of the scroll chain, reloads the current page.
- `src/pages/Landing.jsx` renders the public-facing product page, including the responsive navigation, product-preview illustration, feature section,
  “how it works” steps, and sign-up/login calls to action. The product preview is illustrative rather than live account data.
- `src/pages/Auth.jsx` handles both login and signup modes and stores the bearer token in `localStorage` under `token`.
- `src/pages/Dashboard.jsx` coordinates dashboard state and interactions: folder navigation, selection, search, context menus, mouse-based
  drag/marquee selection, touch long-press gestures, drag-and-drop moves, bulk actions, trash/restore, dialogs, and file actions.

#### Dashboard components and helpers

All dashboard-specific modules are under `src/pages/dashboard/`:

- `components/Sidebar.jsx` renders the application navigation, storage-used summary, and sign-out control.
- `components/DashboardWorkspace.jsx` renders the current folder breadcrumb, search field, refresh control, folder/file rows, empty/loading/error
  states, and the file-management workspace.
- `components/DashboardContextMenu.jsx` renders background and item context menus.
- `components/CreateFolderModal.jsx` and `components/RenameItemModal.jsx` provide directory creation and rename dialogs.
- `components/ItemDetailsModal.jsx` shows available metadata for a selected file or folder. Folder details include a recursively calculated total
  size.
- `components/BulkActionConfirmModal.jsx` handles confirmation for destructive or bulk actions.
- `components/MoveModal.jsx` browses destination folders, lets the user choose or deselect a destination, and validates moves before submission.
  Selecting a different directory changes the destination; selecting the current choice again toggles it off and returns the destination to the folder
  currently being browsed.
- `components/UploadModal.jsx` handles multi-file and nested-folder uploads, plus one-source-at-a-time HTTP(S), Google Drive, YouTube, and magnet imports. Local file/folder selections are registered as one batch; a remote URL is one import task. The dialog closes once the
  server has accepted the task, then work continues in the tray.
- `components/UploadJobsTray.jsx` renders the **Upload tray** for Redis-backed upload/import jobs. It supports aggregate and per-file progress, upload cancellation, task dismissal, clearing upload history, minimize/maximize, and the full-screen route. The tray keeps terminal upload history visible until dismissed. A single-file upload uses the compact row layout; folders and multi-file batches retain nested per-item status. Torrent items show queued/downloading/downloaded/uploading/completed/failed/cancelled states and per-file progress. YouTube headings use the resolved media filename when available, with separate video-download, audio-download, merge, and storage-upload stages. Torrent selection checkboxes determine the import set; keyboard focus alone does not select a file.
- `src/pages/UploadTrayPage.jsx` hosts the Upload tray at `/upload-tray` and returns to the dashboard directory from which it was opened.
- `uploadFiles.js` extracts files and relative paths from file drops, including supported dropped directory trees.
- `components/ViewFile.jsx` routes by file extension and streams the original video URL directly in the native browser player. Its **Copy stream URL** action gives VLC the original signed byte-range URL.
- `components/FileContentPreview.jsx` fetches text content through an authenticated signed stream and renders source/config files as plain text or Markdown. Private text and source-code files can be edited and saved by uploading fresh storage chunks and updating the existing file's `public.file_links` record. Plain-text/source previews (including public read-only files) and the source editor share a scroll-synchronized numbered gutter and a live one-based line/column cursor indicator. Preview text is read-only and selectable; line numbers are outside the copyable text. Logical lines do not wrap; long lines scroll horizontally without moving the gutter. Only visible gutter rows are rendered. Source text and each gutter row explicitly share the same 14px monospace font, regular weight and 24px line height to override the app-wide Inter rule. Markdown source editing uses the same editor; rendered Markdown remains unchanged. Prism 1.30.0 adds filename-based, theme-aware syntax colors to source previews and live editing using bundled language grammars; no external service receives source text. The native textarea retains editing, caret, selection and scrolling while an inert React token layer provides colors. Plain text, unknown languages, IME composition, documents over 100,000 characters or excessive token counts fall back to the native plain-text control. The 5 MB text editing/preview limit is unchanged. PDFs use the browser's PDF viewer and audio uses the native audio player. Common extensions include
  `.txt`, `.log`, `.json`, `.yaml`, `.html`, `.css`, `.js`, `.jsx`, `.ts`, `.tsx`, `.py`, `.c`, `.h`, `.cpp`, `.hpp`, `.rs`, `.go`, `.java`, `.sql`,
  `.sh`, and `.md`.

Text/source previews intentionally use escaped plain text rather than a syntax-highlighting library, so uploaded content is not interpreted as
executable HTML. The viewer's dark background/pane owns vertical and horizontal scrolling, including long lines, rather than trapping scrolling in the
text element. Text preview is limited to 5 MB to avoid freezing the browser tab. Markdown supports common headings, paragraphs, inline emphasis/code,
fenced code blocks, lists, blockquotes, horizontal rules, and HTTP (S) links; it is not a full CommonMark implementation.

#### Video streaming and VLC

Video playback uses the original file's raw HTTP byte-range stream. StoreLimitless does not dynamically transcode media or extract separate audio and
subtitle tracks on the server. The custom player provides playback speeds from 0.25x through 2x, progress seeking, volume/mute, fullscreen, and keyboard
shortcuts; Left/Right Arrow keys seek backward/forward by 5 seconds while viewing video and do not switch files, while those keys continue to navigate
between files in non-video previews. Browser video streaming uses bounded network retries and stall detection; if the playhead makes no progress for 45 seconds, the player shows a recovery action instead of leaving the buffering spinner running indefinitely. MKV retries resume from the current playhead, and MKV source-track scanning no longer blocks player attachment. Browser video streaming uses bounded network retries and stall detection; if playback makes no progress for 45 seconds, the player shows a recovery action instead of leaving the buffering spinner running indefinitely. MKV retries resume from the current playhead position. The Android Media3 TextureView is explicitly sized and centered inside the player bounds using the decoded video aspect ratio, leaving symmetric black side bars for portrait and square content. A double-click toggles fullscreen, and on touch devices a double-tap in the left/right zones seeks backward/forward by 10 seconds while a
tap in the center toggles playback. Default subtitles use the same lower-screen safe area in the browser and Android player; authored subtitle positions remain intact. Use the **Copy stream URL** action to copy the signed `/public/stream/{token}` URL, then open it in VLC. Browser
preview depends on the browser's supported codecs; VLC can handle formats the browser cannot.

Treat the copied stream URL as a bearer link: anyone who has it can access the shared file, and the current signed-token format has no expiry timestamp.

Desktop browser subtitles use a 40px default font, with browser-default WebVTT cues anchored at 90% of the video frame height (a consistent 10% safe area from the bottom). Authored WebVTT cue positions are preserved. Browser `+` and `-` caption-size shortcuts use 6px steps within a 30–126px range. Android React captions and Media3 default-line subtitle cues use the same 10% bottom safe area; cue-authored positions and PGS/VobSub bitmap positioning remain intact, and bitmap cues are not scaled. Android `+` and `-` shortcuts retain 2px steps within a 10–42px range. Video volume can be adjusted with the mouse wheel over the player or the volume slider, with a 0–200% range. Each standard wheel notch changes volume by exactly 5 percentage points (for example, 100%, 105%, 110%); small trackpad deltas accumulate. The browser video path creates/resumes Web Audio only from a playback or volume-control user gesture; metadata loading never creates an AudioContext, avoiding Chromium autoplay-policy warnings. If Shaka reports Matroska error 4032 (no browser-supported MediaSource codec), StoreLimitless immediately falls back to the browser's native video element and records a best-effort source-codec compatibility report. If native playback also fails, the player shows the unsupported track codecs when they can be identified. MKV audio is routed through an explicit eight-output ChannelSplitterNode and stereo ChannelMergerNode, independent of whether the asynchronous Matroska metadata scan succeeds. For standard 5.1/7.1 order, the center dialogue channel is lifted into both stereo outputs and surround channels are folded to their matching sides before dynamic-range compression. Splitter outputs beyond the source track's real channel count are silent, so the route also handles ordinary stereo without requiring a guessed channel count. This avoids a hosted/tunnel timing dependency on the MKV header scan. Android Media3 remains unchanged and uses LoudnessEnhancer for levels above 100%.

#### MKV track compatibility

Desktop browsers prefer the pinned Movi-Player 0.4.1 programmatic canvas engine (WebCodecs and WASM software decoding), loaded lazily like Shaka. Existing StoreLimitless controls, byte-range streaming, playback checkpoints and Android Media3 remain. Initialization failure, fatal errors, stalls or multiple embedded video tracks fall back to Shaka for MKV and then native playback. Live codec and visual parity validation remain pending. No server transcoding or stored file conversion.

Desktop browser playback of `.mkv` and `.mk3d` files uses the production `ViewFile.jsx` player and Shaka's experimental Matroska path on the original byte-range stream. Because private stream URLs contain opaque tokens rather than `.mkv` filename extensions, the player passes `video/x-matroska` directly to Shaka's `load()` call; this avoids Shaka's automatic `HEAD` MIME-probe request, which can fail with HTTP 405 on older Colab/Quick Tunnel backend processes. The independent Matroska EBML scan (up to 4 MiB) inventories source audio, video, and subtitle tracks even when Shaka does not expose them. The AUDIO and CC selectors are always visible for video files and list every track exposed by the active browser/native track API or the Matroska source scan, including unsupported tracks. Each entry identifies whether the current player can select/play it and gives the codec or playback-path reason when it cannot; unsupported entries remain visible but cannot be selected. The VIDEO selector remains limited to multiple video tracks. If a track API or source parser exposes no tracks, the menu says that no tracks were exposed rather than claiming that the file contains none. When Shaka fails with error 4032, the independently scanned Matroska inventory is retained after switching to native HTML video, rather than being replaced by an empty Shaka track list. Embedded PGS and VobSub bitmap subtitles are listed but marked unavailable in the desktop browser player; Android Media3 can expose and render supported bitmap subtitles natively. Supported browser tracks continue playing directly from the original file; StoreLimitless does not demux or transcode alternate tracks. For a track the browser cannot play/select, use **Copy stream URL** and open the original stream in VLC. Actual playback still depends on browser codec and container support.

#### Cross-device clipboard

The clipboard page is account-synchronized through the authenticated `/auth/clipboard` endpoints. The backend stores a single per-account JSON document in the existing hidden home-directory clipboard file; each entry keeps its own ID, type, name, MIME type, timestamp, and content. Existing text and image entries remain readable.

- Paste text with Ctrl+V, paste a file when the browser/WebView exposes it in the paste event, or use **Add file** to open the platform file picker. **Write text** opens the editable text composer.
- File entries must be non-empty and strictly smaller than 10 MB (10,000,000 bytes). The client checks the size before reading the file and the backend independently validates the decoded base64 size and common image/PDF signatures.
- Image, audio, and PDF entries can be previewed inside the clipboard page. Other file types can be downloaded. Text and supported image types can be copied back through the Clipboard API; generic files are downloaded because browsers do not expose a universal API for writing arbitrary files to the operating-system clipboard.
- In the stable Colab deployment, clipboard reads and file writes use the discovered current Quick Tunnel directly, avoiding large base64 JSON responses and request bodies through the Cloudflare API gateway. Text writes continue using the configured API URL. Android uses the same React clipboard UI and embedded FastAPI endpoint; its Add file action opens the Android document picker through WebView's file chooser.

#### Dashboard hooks

- `hooks/useDashboardData.js` loads the account's file/folder tree, storage metadata, and trash; refreshes a targeted directory after mutations; and
  calculates recursive folder sizes.
- `hooks/useGlobalFileSearch.js` manages search results across the loaded file tree.
- `hooks/useUploadJobs.js` polls the account-shared batch endpoint, maps child progress into a batch row, sends cancellation and dismissal actions,
  and refreshes affected directories when a batch finishes.

The separation keeps `Dashboard.jsx` focused on coordinating interactions. When adding dashboard behavior, put reusable UI in `components/`, data
lifecycle logic in the appropriate hook, and shared helpers/constants in `constants.js` or `utils.js`.

### Directory-tree cache and refresh behavior

`useDashboardData.js` loads the full account tree through one authenticated `GET /auth/tree` request instead of repeatedly walking the tree with one
`GET /auth/directory` call per folder and separate requests for Trash and storage metadata. The endpoint returns active and trashed directories,
active
and trashed file metadata, and the total storage usage in one response. To keep the payload smaller, the full-tree response omits Discord
`links` for each file; those links are not needed to display or select files in the dashboard. The tree is held in a module-level in-memory cache
scoped
to the current account token.

- **Initial dashboard load and ordinary reads:** the hook requests `GET /auth/tree`. The backend reads directory/file metadata from the account's
  existing Redis cache, or SQLite-backed Redis facade on Android. A browser reload, Android pull-to-refresh, dashboard reactivation, and ordinary retry
  do not rebuild a warm cache from PostgreSQL.
- **Successful login:** `POST /auth/login` reads the account row to verify the password. Only after the password is accepted does
  `Redis.set(User)` query PostgreSQL for that account's lightweight directory/file metadata and part counts, then atomically replace its cache hashes. 
- **Explicit refresh:** the refresh icon beside the clipboard and theme controls requests `GET /auth/tree?refresh=true`. This route validates the
  active session, reloads the account row from PostgreSQL, and rebuilds that account's directory/file metadata hashes before returning the tree.
- **Website, cloud, and Android:** desktop/cloud use the Redis server; Android uses the same Redis facade backed by `SQLiteRedisClient`. Full-cache
  rebuild paths are shared across platforms. The website reload and Android pull-to-refresh read the existing cache when available.
- **Cache safety:** a rebuild is scoped to the authenticated username. It replaces that account's User/Directory/File metadata cache while preserving
  upload batches, job progress, transfer sessions, and unrelated Redis/SQLite keys. If the account cache is missing, a valid PostgreSQL-backed device
  session authorizes a single-flight metadata recovery without asking for credentials again.
- **Folder navigation:** changing the `/home/...` route switches the visible directory slice from the in-memory tree instead of issuing another full-tree
  request.
- **Local changes and uploads:** operations that affect a single folder can still use `GET /auth/directory?directory=...` to refresh just that
  directory from Redis/SQLite after the durable mutation. Completed uploads are synchronized to their target directories by the upload-job hook.
- **Recursive folder size:** the hook sums file sizes in a folder and all descendants, using the refreshed file/folder records. Missing or invalid size
  values contribute zero. The value is exposed as `total_size_bytes` for the details dialog.

The device-session lookup is an indexed PostgreSQL query per authenticated request; warm metadata reads still use Redis/SQLite.

The single-tree endpoint reduces request count during initial/full loading, but does not eliminate other application requests such as upload-job
polling. PostgreSQL remains the source of truth for account and filesystem metadata; Redis/SQLite store rebuildable metadata caches and transient
coordination/job state.

File listings store `total_parts` without transferring the `links` JSONB arrays.
Content operations resolve owned files and load their ordered chunk references on
demand, caching them separately by file identity and modification timestamp for up to
one hour. Legacy cache entries remain readable; refresh or login replaces them with
lightweight records. Metadata-only writes never overwrite durable chunk references.
Concurrent account cache rebuilds coalesce within the backend process.
Normal startup reads PostgreSQL catalog rows directly, without opening application
tables or deparsing defaults, and skips legacy DDL when the schema is already current.
Actual migrations retain transaction-local lock and statement timeouts. Startup and
metadata reads also bound idle-in-transaction time; desktop shutdown closes the
PostgreSQL pool. A genuine conflicting database lock still requires investigation.

### Android hosted-first connection

At app startup Android discovers the current direct HTTPS Cloudflare tunnel through
`https://cdn.storelimitless.workers.dev/api/current-upstream` and probes the actual
backend (GET /health, or the OpenAPI routes on older servers). If available, the APK
serves its own React assets inside WebView without launching embedded Python and
routes API requests, native downloads/ZIPs and Media3 to the selected tunnel. The
bundled UI uses the production frontend origin for existing CORS compatibility;
private runtime assets are never exposed. If the probe fails, the existing embedded
FastAPI/frontend runtime starts on loopback. Hosted and local tokens are separate;
backend selection stays fixed for the app startup session. An existing local
transfer keeps its backend. The ordinary video player retains its control layout and folder return navigation.

### Authentication session storage

The **Signed-in devices** sidebar dialog lists separate login sessions, identifies the current session, and allows revoking another session or all other sessions after confirmation. New logins record a bounded browser User-Agent; older sessions display an unknown device. Device labels are estimates. Tokens and stored authentication hashes are not returned by the management API.

PostgreSQL stores one nullable UUID in `users.session_id`, allocated atomically on
the first successful password login and reused on subsequent logins. Each login
receives a separately signed HS256 bearer token containing that UUID and a random
device credential ID. Only its SHA-256 digest is stored in `device_sessions`.
Every authenticated request and session-bound private download/stream/ZIP link
requires a matching durable device session. Login sessions have no fixed TTL;
the server's signing key must remain unchanged. The private download/stream/ZIP
links retain their independent expiration times. Intentional public shares are
unaffected.

Logout deletes only the presented device's token hash and never changes the
account UUID or other devices' credentials. Explicit frontend logout confirms
server-side revocation before clearing browser/native storage. PostgreSQL
unavailability returns 503 rather than invalidating a login. Redis/SQLite is
a metadata cache, not authentication authority: an authorized missing-cache
request rebuilds the account cache once, while ordinary warm-cache reads
remain unchanged. The schema migration is additive and runs at startup; old
Redis-only tokens cannot be reconstructed, so existing clients must sign in
once after upgrading. No device count is maintained.

To upgrade all devices, build/restart all backends and update the web frontend
and Android APK. Use the same database and signing key across hosts. Protect
local bearer credentials and the database. A copied device credential remains
usable until revoked; do not share bearer tokens between devices.

### Upload progress and job behavior

The upload tray is account-synchronized rather than being backed by a browser-local job list. `useUploadJobs.js` polls `GET /auth/upload-batches`
every 100 ms while active and every 5 seconds while idle, with a single-flight guard and a minimum polling interval. The torrent import worker checks its child status every 100 ms. Redis stores each batch, every queued item, per-item state, and its child-job IDs under the authenticated username, so the same
account sees the same task tray across browsers/devices using the same backend and Redis instance. The browser's `localStorage` holds the
authentication
token, but it is not the source of truth for upload tasks.

The batch API supports these shared actions:

- **Create/list/update:** `POST /auth/upload-batches`, `GET /auth/upload-batches`, and `PATCH /auth/upload-batches/{batch_id}` register the whole
  selection, list batch history, and publish current item/progress updates.
- **Cancel:** `POST /auth/upload-batches/{batch_id}/cancel` marks the batch cancelled, attempts to stop the active child worker, and marks queued
  items as cancelled. The initiating browser also aborts active chunk `XMLHttpRequest`s immediately. A Redis finalization lock prevents an incomplete
  browser file from being saved in the database after cancellation wins the race.
- **Dismiss one task:** `DELETE /auth/upload-batches/{batch_id}` removes a batch's history and child-job records. Active batches must be cancelled
  first.
- **Clear terminal history:** `DELETE /auth/upload-batches` removes completed, failed, and cancelled batches only. Queued, uploading, and paused batches are preserved.
- **Report browser transfer failure:** `POST /auth/upload-jobs/{job_id}/fail` publishes local chunk-transfer failures to the child job's shared
  status.

Terminal batches are intentionally **not** automatically pruned. Successful, failed, and cancelled tasks remain in the tray until the user removes one
with its row-level **X** or selects **Clear uploads**, which removes only terminal batches. The tray refreshes the destination directory after a batch becomes terminal. All routes verify
ownership against the authenticated username.

**Deployment requirement:** every device must use the same API backend and the same Redis data store. A per-process `localhost` Redis instance does
not synchronize separate deployments. Redis is operational state rather than the durable file metadata database; if Redis is ephemeral or reset, the
shared job tray can be lost. In addition, background task handles are process-local, so a Redis job record alone cannot resume an interrupted transfer
after the backend process/runtime has stopped.

### Upload page keyboard shortcuts and link behavior

On the standalone upload page:

- **Escape** returns to the dashboard route for the current directory.
- **Backspace** returns to the dashboard when focus is not in an editable field; normal text editing is preserved.
- **Enter** triggers the upload/import action when it is enabled, including when focus is in the link field. The link field never inserts a newline
  on Enter; pasted multiple links remain invalid. Key repeat and IME composition are ignored to avoid accidental submissions.
- **Folder picker:** the Choose folder control uses `window.showDirectoryPicker()` when supported, recursively gathers files and records relative paths,
  then recreates those nested paths at upload time. Browsers/security contexts without that API use a hidden `webkitdirectory` input as a fallback;
  browser-owned multi-file confirmation prompts may therefore still appear on ordinary HTTP LAN origins.
- In **Link** mode, submit one publicly accessible HTTP(S) file URL or directory-index URL, one valid magnet URI, per task. Multi-link input
  is disabled. Begin another import to process another remote source.
- In **File** mode, users can select multiple local files or folders, or drop files/folders into the upload area. Transfers use the chunked upload
  workflow documented in [Upload and storage flow](#upload-and-storage-flow).

### Selection and move behavior

Dashboard selection is tracked separately for each view (folder route, active/trash tab, and search query) so selections can be restored when
navigating back through the app. On desktop, the workspace supports modifier-key multi-selection, a mouse-drag selection rectangle, context-menu
actions, and drag-and-drop move gestures.

On touch screens, the workspace uses explicit gestures because desktop drag and modifier-key behavior does not translate reliably to a phone:

- **Tap an item:** opens the file or folder in the normal browsing flow.
- **Long-press an item:** after approximately 430 ms, selects the item and enters touch multi-selection mode. While this mode is active, tapping other
  items adds them to the selection; tapping an already-selected item removes it. Clearing the selection exits the mode.
- **Long-press and drag an item:** after the long press selects the item, moving the finger starts a move preview. Drop the selected items on a valid
  folder or breadcrumb target to move them. Invalid destinations, including moving a folder into itself or a descendant, are rejected.
- **Long-press empty workspace and drag:** starts a selection rectangle for selecting multiple visible items.
- **Top-edge refresh:** when the scroll chain is already at the top, a deliberate downward touch pull reloads the current page. A deliberate upward
  mouse-wheel gesture at the top also reloads it. This is implemented by `src/App.jsx` rather than delegated to browser-native pull-to-refresh behavior.
- **Scroll normally:** finger movement greater than about 9 px before the long-press activates cancels the pending item/background gesture, leaving
  the
  browser's native scrolling behavior in control. When the dashboard is not at the top, pulling up continues normal content scrolling. A touch gesture
  is
  cancelled if it leaves the dashboard workspace or the browser emits `touchcancel`.

The touch behavior uses the workspace's touch events and global document listeners rather than relying on native HTML5 drag-and-drop. Top-edge refresh
uses a separate global listener and reloads the page only after the intentional gesture threshold is reached. The visible **Refresh** button is different:
it reloads dashboard file/folder data without requiring a full browser page reload.

The move dialog fetches immediate children as the user browses and caches each visited directory for the lifetime of that dialog. A destination must
pass the dashboard's move validation: moving a directory into itself or one of its descendants is rejected, as is a move with no effective destination
change. A selected directory's action toggles between **Choose** and **Deselect**; **Use this folder** selects the folder currently open in the
dialog. Partial failures are reported instead of being treated as a complete success.

#### Dashboard keyboard shortcuts

These shortcuts are handled by the dashboard when a text-editing control or an owning modal does not have keyboard input:

| Key / combination     | Action                                                                                                                    |
|-----------------------|---------------------------------------------------------------------------------------------------------------------------|
| `↑` / `↓` / `←` / `→` | Move the active dashboard selection spatially through visible items; in the dashboard this also selects the focused item. |
| `Enter`               | Open the single selected file or folder.                                                                                  |
| `Ctrl+A` / `Cmd+A`    | Select all selectable items in the current view.                                                                          |
| `Delete`              | Open the Move to Trash confirmation for selected items.                                                                   |
| `Shift+Delete`        | Open the permanent-delete confirmation for selected items outside Trash.                                                  |
| `F2`                  | Rename the single selected item when not in Trash.                                                                        |
| `Alt+Enter`           | Open details for the single selected item.                                                                                |
| `Backspace`           | Navigate to the parent folder (or dashboard root) when not editing text.                                                  |
| `Esc`                 | Close/cancel the active confirmation where applicable; otherwise clear dashboard selection.                               |

The torrent picker is intentionally an exception: its `↑` / `↓` keys move only the dialog's focus highlight, `Space` toggles the checked state,
`Enter` begins the selected import, and `Esc` closes the picker. The dialog stops those key events from also moving dashboard selection. Destructive
confirmation dialogs initially focus the destructive action; arrow keys can switch focus to Cancel before the user activates it.

### Global visual behavior

`src/index.css` applies a narrow scrollbar style to the page and nested scrollable elements. The thumb is dark green at rest and brightens on
hover/active state, with transparent tracks and scrollbar corners. It limits scroll chaining for common overflow utility classes and keeps horizontal
overscroll contained. Global styles also respect reduced-motion preferences. `src/App.jsx` listens for a deliberate upward mouse-wheel gesture at the top
or a downward touch pull at the top of the scroll chain and reloads the page once the relevant threshold is reached. Component-specific styling remains
in Tailwind utility classes.

### API URL resolution

The frontend resolves the service URL from `window.STORELIMITLESS_CONFIG?.API_URL` first, then falls back to Vite's `import.meta.env.VITE_API_URL`.
The packaged frontend service in `backend/server/frontend.py` exposes `/config.js` and reads `STORELIMITLESS_API_URL` at runtime. During development,
`core/main.py` passes `VITE_API_URL` to Vite and also sets the runtime URL variables.

When changing the API URL mechanism, keep the following aligned:

1. `core/main.py` service startup and environment variables.
2. `backend/server/frontend.py` runtime configuration.
3. `frontend/index.html` script-loading order, if it loads `/config.js`.
4. API URL resolution in the frontend modules, including the shared `pages/dashboard/constants.js` value used by dashboard hooks.
5. CORS origins in `backend/server/app.py` and the Cloud-mode middleware.

The browser-facing URL must be reachable from the browser itself. `127.0.0.1` always means the computer running the browser, not a remote host.

---

## Internal HTTP interface

This section documents the HTTP service that is part of the StoreLimitless application. It does **not** describe the separately packaged SDK under
`Store-Limitless-api`.

Most `/auth/...` routes require an `Authorization: Bearer <access_token>` header. Public upload-status and file-stream routes use the `/public/...`
namespace, although the chunk receiver itself also validates the user's bearer token in the current code.

The router-composition module determines how the individual router modules are mounted. The endpoint paths below reflect the route paths used by the
supplied frontend and server modules.

### Accounts

| Method and path                              | Purpose                                                                                                                                                                                    |
|----------------------------------------------|--------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------|
| `POST /auth/register`                        | Validate details, hash the password, create the account, and create `/home`.                                                                                                               |
| `POST /auth/login` with JSON `{username, password}` | Verify credentials, rebuild the account's metadata cache after successful authentication, and return the bearer token, profile, and home directory. Credentials are sent in the request body. |
| `GET /auth/metadata`                         | Return account metadata including the calculated storage usage.                                                                                                                            |
| `GET /auth/tree`                             | Read the authenticated user's cached active/trashed directories and file metadata, plus storage usage, in one response. Remote `links` are omitted. |
| `GET /auth/tree?refresh=true`                 | Explicitly reload the account and rebuild its directory/file metadata cache from PostgreSQL before returning the same tree payload. |

Access tokens use HS256 and durable PostgreSQL device-session authorization, with no fixed login lifetime. Login credentials are submitted in the JSON request body;
see [Security notes](#security-notes).

### Directory and file management

| Method and path                                   | Purpose                                                                                                            |
|---------------------------------------------------|--------------------------------------------------------------------------------------------------------------------|
| `POST /auth/create-folder?directory=...&name=...` | Create a directory under the requested parent.                                                                     |
| `GET /auth/directory?directory=...`               | Return the immediate folder and file entries for a directory; retained for targeted refreshes after local changes. |
| `GET /auth/search`                                | Search the user's file/directory metadata.                                                                         |
| `GET /auth/trash`                                 | Return trashed files and directories.                                                                              |
| `PATCH /auth/file/{fid}/rename?name=...`          | Rename a file.                                                                                                     |
| `PATCH /auth/directory/{did}/rename?name=...`     | Rename a directory and rewrite descendant paths.                                                                   |
| `PATCH /auth/file/{fid}/move?directory=...`       | Move a file to another directory.                                                                                  |
| `PATCH /auth/directory/{did}/move?directory=...`  | Move a directory and its descendants.                                                                              |
| `PATCH /auth/move`                                | Bulk move the specified file/folder IDs.                                                                           |
| `DELETE /auth/file/{fid}`                         | Move a file to trash.                                                                                              |
| `DELETE /auth/directory/{did}`                    | Move a directory to trash.                                                                                         |
| `POST /auth/trash/file/{fid}/restore`             | Restore a trashed file.                                                                                            |
| `POST /auth/trash/directory/{did}/restore`        | Restore a trashed directory.                                                                                       |
| `DELETE /auth/trash/file/{fid}`                   | Permanently delete a file record from trash.                                                                       |
| `DELETE /auth/trash/directory/{did}`              | Permanently delete a directory from trash.                                                                         |
| `POST /auth/file/{fid}/public-link`               | Create or reuse a permanent short public share ID for a file; legacy clients also receive a signed token.           |
| `POST /auth/directory/{did}/public-link`           | Create or reuse a permanent short public share ID for a folder.                                                    |
| `POST /auth/files/zip-link`                        | Validate at least two active files and create a short-lived token for a streamed ZIP download.                     |
| `GET /public/download-zip/{token}`                 | Stream a ZIP64 archive directly from remote source files without creating a complete temporary archive.            |

Public files and directories each have a canonical 32-character lowercase UUID-hex ID stored in their respective `public_slug` column in PostgreSQL. New rows receive this ID automatically when inserted. File share URLs are opened at `/s/{share_id}`; the same ID also works with
`/public/stream/{share_id}` and `/public/download/{share_id}`. Folder share URLs are opened at `/f/{share_id}`; the public browser obtains a read-only recursive listing from `GET /public/folder/{share_id}`. The listing includes active files and nested folders, excludes trashed content and internal system files, and does not require a login. Existing signed `/view/{token}` links continue to work.

The `/home` root is protected from being moved/renamed/deleted by the directory-management code. File and directory names are validated before path
changes.

### Upload and public-file routes

| Method and path                                                                                 | Purpose                                                                                                                                            |
|-------------------------------------------------------------------------------------------------|----------------------------------------------------------------------------------------------------------------------------------------------------|
| `POST /auth/upload-batches`                                                                     | Register one account-shared task with the full list of queued files/links.                                                                         |
| `GET /auth/upload-batches`                                                                      | List batch tasks and every per-item status for the authenticated account.                                                                          |
| `PATCH /auth/upload-batches/{batch_id}`                                                         | Update a batch's state, current child job, progress counters, or item status.                                                                      |
| `POST /auth/upload-batches/{batch_id}/cancel`                                                   | Cancel the active child and stop subsequent queued items.                                                                                          |
| `DELETE /auth/upload-batches/{batch_id}`                                                        | Remove one terminal batch and its child job records.                                                                                               |
| `DELETE /auth/upload-batches`                                                                   | Remove completed, failed, and cancelled batches; preserve queued, uploading, and paused batches.                                                   |
| `POST /auth/upload`                                                                             | Create a browser-upload child job. Headers include `X-Directory`, `X-File-Name`, optional `X-File-Size`, and `X-Upload-Batch-Id`. |
| `PUT /public/upload/{job_id}/chunk?offset=...&total=...`                                        | Send bytes for a declared file range. Requires the owning user's bearer token.                                                                     |
| `GET /auth/torrent-preview?link=...`                                                            | Resolve a magnet link and return torrent file indexes, paths, and sizes before payload download. Requires authentication.                          |
| `POST /auth/upload-link?link=...&directory=...&batch_id=...&selected_files=...` | Create a child job to import a remote link; `selected_files` carries the selected torrent indexes when applicable.                                 |
| `GET /auth/upload-jobs`                                                                         | List child jobs for authenticated-account diagnostics/legacy consumers.                                                                            |
| `POST /auth/upload-jobs/{job_id}/cancel`                                                        | Cancel an owned child job and publish shared cancelled status.                                                                                     |
| `POST /auth/upload-jobs/{job_id}/fail`                                                          | Record a browser-side file-transfer failure on an owned child job.                                                                                 |
| `DELETE /auth/upload-jobs/{job_id}`                                                             | Dismiss a legacy standalone terminal child job.                                                                                                    |
| `GET /auth/upload-jobs/{job_id}/status`                                                         | Read status for a child job; requires the user's bearer token.                                                                                     |
| `GET /public/ready`                                                                             | Report whether the Discord storage client is ready.                                                                                                |
| `GET /public/folder/{share_id}`                                                                 | Return a read-only listing of active files and nested folders for a public folder link; no login required.                                          |
| `GET /public/download-zip/folder/{share_id}`                                                    | Stream a shared folder as a virtual ZIP64 archive with byte-range resume; no login required.                                                          |
| `HEAD /public/download-zip/folder/{share_id}`                                                   | Return virtual ZIP length and ETag metadata for a public folder download.                                                                            |
| `GET /public/upload/{job_id}/status`                                                            | Read an owned upload child's status/progress through the public-router namespace; a bearer token is still required.                                |
| `GET /public/stream/{token}`                                                                    | Stream a file and honor the HTTP `Range` header.                                                                                                   |
| `GET /public/download/{token}`                                                                  | Download a file as an attachment with byte ranges and validators.                                                                                  |
| `HEAD /public/download/{token}`                                                                 | Return download metadata such as content length and ETag without the response body.                                                                |

These tables describe the routes relevant to the supplied source; they are not intended to replace generated OpenAPI documentation from a running
instance.

---

## Vercel frontend and Cloudflare Workers

See the Cloudflare gateway migration section above for domains, authenticated registration,
the shared KV registry, direct tunnel discovery, and Worker deployment. The legacy
Legacy Next.js proxy source has been removed;
it is no longer selected by the build or CLOUD startup. The frontend remains on Vercel.
Use GET /api/current-upstream to check the registry and GET /public/ready on its returned
origin to verify actual backend readiness.

## Configuration

### Main configuration locations

| File or setting                    | Responsibility                                                                    |
|------------------------------------|-----------------------------------------------------------------------------------|
| `core/config.py`                   | `HOST`, path locations, logging, frontend distribution paths. |
| `core/utils/env.py`                | Current database/JWT/Discord/API credential constants.                        |
| `backend/database/connection.py`   | Builds the PostgreSQL connection pool and creates tables.                         |
| `backend/database/redis_server.py` | Connects to Redis at `redis://localhost:6379`.                                    |
| `backend/server/frontend.py`       | Exposes runtime frontend configuration from `STORELIMITLESS_API_URL`.             |
| `core/main.py`                     | Determines local/cloud URLs, starts services, and passes `VITE_API_URL`.          |
| `backend/server/app.py`            | FastAPI CORS configuration.                                                       |

### Hosting mode

`HOST` is declared in `core/config.py` as either `LOCAL` or `CLOUD`.

- **`LOCAL`**: use the detected LAN address for the API and website URLs. The API listens on `0.0.0.0:8000`, Vite or the packaged frontend on
  `0.0.0.0:5173`. Source-mode startup installs frontend dependencies if Vite is missing, then launches the Vite dev server.
- **`CLOUD`**: start a Cloudflare Quick Tunnel for the local API on port `8000`. The public frontend is hosted separately at
  `https://storelimitless.vercel.app`; Cloud mode does not start Vite or bundle frontend assets into its executable. The current tunnel URL is
  registered with the CDN Worker at `https://cdn.storelimitless.workers.dev`, which stores the active upstream URL in Workers KV.
  API clients discover and connect directly to the registered tunnel.

Redis is intended to remain private.
The CDN Worker requires TUNNEL_REGISTRATION_KEY derived from SECRET_KEY.

### Runtime paths

`core/config.py` creates or selects these paths:

- `TRANSFER_PATH`: temporary downloads, staging files, and the disposable part cache.
- `BACKUP_DIR`: CSV backup output directory under `backend/database/backup`.
- `LOG_PATH` / `LOG_LOCK_PATH`: application log and file lock (`data/logs.log` and `data/logs.lock` in source mode). Application logs, discord.py
  client/gateway messages, and stdout/stderr from the Redis process launched by StoreLimitless are written to `LOG_PATH` rather than the interactive
  console. A Redis instance started independently by a system service keeps its own service-managed log destination.
- `FRONTEND_DIST`: built frontend assets used by packaged execution.

When frozen, the base data directory is under `%LOCALAPPDATA%/StoreLimitless` on Windows, or `$XDG_DATA_HOME/storeLimitless` /
`~/.local/share/storeLimitless` on Linux. In source mode, the base directory is `<repository>/data`. The source-mode `data/transfer/` subdirectory
holds transient downloads, staging files, and cached Discord parts; it is not durable storage.

### Credentials and secrets

The uploaded source defines sensitive configuration values directly in `core/utils/env.py`, including the database connection string, JWT signing
secret, Google API key, and Discord credentials. Do not copy those values into documentation, commit them to a public repository, or ship
them to other users.

**Treat credentials included in a shared archive as exposed. Rotate the affected database password, API key, bot token, and signing secret before
deployment or publication.** Then move configuration to environment variables or a secret manager and read those variables at startup. Keep secrets
out of logs and build artifacts.

A proper deployment should validate required configuration at startup and fail with a clear message when a required setting is missing, rather than
silently running with an invalid value.

---

## Development setup

### Prerequisites

- Python 3.12 is the best match for the uploaded working tree; the source uses modern typing and Python features.
- Node.js and npm for the Vite/React frontend.
- A PostgreSQL database reachable by the application.
- Redis on `127.0.0.1:6379`. The launcher attempts to use an existing server or launch one when needed.
- Discord bot credentials and access to the configured storage/dump channel.
- FFmpeg for YouTube media downloads. The binary helper attempts installation on supported systems if it is missing.
- The Python `libtorrent` module for magnet-link imports. Install a `python-libtorrent` build compatible with the operating system and Python version
  used to run StoreLimitless.
- Network access to the configured database, Discord, Google Drive, YouTube, torrent trackers/DHT/peers, and any configured tunnel service.

### Create a Python environment

From the repository root:

```bash
python3.12 -m venv .venv
source .venv/bin/activate
python -m pip install --upgrade pip
python -m pip install -r requirements.txt
```

`requirements.txt` includes `libtorrent`, which is used for magnet-link imports. Choose a compatible wheel/build for
the Python version and operating system used by StoreLimitless; the available builds differ across platforms.

On Windows PowerShell:

```powershell
py -3.12 -m venv .venv
.venv\Scripts\Activate.ps1
python -m pip install --upgrade pip
python -m pip install -r requirements.txt
```

### Install frontend dependencies

```bash
cd frontend
npm ci
cd ..
```

`npm ci` uses the committed lockfile and is preferable for reproducible local setup. If you intentionally change dependencies, use npm's normal
install workflow and commit both the manifest and lockfile.

### Configure services before launching

1. Set or replace the database connection details with a PostgreSQL database that the application is allowed to use.
2. Configure a strong, private JWT/public-token signing secret.
3. Configure valid Discord bot credentials and the correct dump channel.
4. Confirm that the Discord bot can read and send messages in the configured dump channel.
5. Ensure Redis is available on the configured local address.
6. Rotate any credentials that were present in a shared version of the source.

The current source keeps several values directly in `core/utils/env.py`, so changing only a `.env` file will not automatically change those constants
unless the code is updated to read that file/environment. Verify the configuration loader after moving secrets.

---

## Running StoreLimitless

### Development mode

From the repository root with the Python environment activated:

```bash
python -m core.main
```

`core.main` launches the local service stack. In source mode it automatically checks whether frontend dependencies are installed and runs `npm ci`
(when
`package-lock.json` exists) or `npm install` (when it does not) if Vite is missing. Node.js and npm must be installed on the machine for this recovery
to
work. The build script also removes `frontend/node_modules/` after a successful package build, so the next source-mode startup reinstalls it as
needed.

The launcher starts Vite itself, so do **not** start a second Vite instance on port `5173` at the same time. Frozen/packaged execution serves the
bundled
frontend and does not run npm at startup.

The startup summary prints the API, website, and Redis addresses. For another device on the same LAN, use the machine's reachable LAN address
rather than `127.0.0.1`. Cloud mode sets the runtime API URL from the public API tunnel.

### Individual frontend commands

From `frontend/`, the typical Vite scripts are defined by `package.json`. The application launcher specifically invokes:

```bash
npm run dev -- --host 0.0.0.0 --port 5173
```

For a standalone production frontend build, use the scripts declared in the actual `package.json`, normally:

```bash
npm run build
```

Return to the repository root before launching `python -m core.main`, because module imports and paths assume the project root is the current working
directory.

### Default listener summary

| Service                  | Default address                 | Notes                                                                 |
|--------------------------|---------------------------------|-----------------------------------------------------------------------|
| Internal FastAPI service | `0.0.0.0:8000`                  | Browser HTTP requests, account actions, upload routes, stream routes. |
| Website                  | `0.0.0.0:5173`                  | Vite in source mode; bundled frontend server in frozen mode.          |
| Redis                    | `127.0.0.1:6379`                | Internal cache/session/progress service; do not expose publicly.      |
| PostgreSQL               | From database connection config | The app connects using `DATABASE_URL` from its configuration module.  |

A service listening on `0.0.0.0` accepts connections through available local interfaces; firewall, router, tunnel, and host rules still determine
whether those connections are reachable from other machines.

---

## Build and packaged distributions

Run **only `./build.sh`** for release builds. It coordinates the desktop PyInstaller workers, the Vercel frontend, Android/Chaquopy, and GitHub release publishing. Implementation scripts live under `scripts/internal/`; they are not separate public entry points.

### Build modes

Use `./build.sh web` to retry or deploy only the Vercel website without rebuilding or uploading any of the five binary artifacts. If Vercel reports `TEAM_ACCESS_REQUIRED`, verify the actual Git commit author's GitHub login is connected to the authorized Vercel account and that the account has access to the project. See https://vercel.com/docs/deployments/troubleshoot-project-collaboration. This is a deployment authorization error, not a compiler error.

**Progressive release uploads:** When release publication is enabled, the release is prepared once before builds begin. Each desktop variant signals completion after its validated final executable is copied to the release directory. Android signals completion after the APK archive, runtime assets, frontend assets, certificate and license checks pass. The unified builder runs a separate uploader with up to two concurrent asset uploads, independently of the remaining builds. Each asset replaces only its corresponding release filename using `gh release upload --clobber`, with up to three attempts. Readiness markers are unique to the current build invocation, so leftover binaries cannot trigger uploads. The builder waits for all build and upload jobs and verifies the selected release assets before reporting success. A failed build or upload can leave a partially updated release; already published assets are not rolled back. GitHub's clobber operation may remove an old asset before a replacement succeeds. A failed or incomplete artifact is not queued. Both public and private repositories are eligible when the authenticated account has write access. 

**Credential safety:** The current packaged desktop and Android runtimes contain private server credentials. All five outputs are built under `build/releases/`. `BUILD_PUBLISH=auto` (default) publishes if GitHub CLI confirms write access to the target repository, regardless of visibility; otherwise the artifacts remain local. Set `BUILD_PUBLISH=0` for local builds without GitHub release authentication, or `BUILD_PUBLISH=1` to require an authenticated writable release target. Existing GitHub release assets are not deleted by this guard. Do not distribute secret-bearing builds publicly. `./build.sh organize` performs local cleanup only; normal builds also relocate known legacy generated paths automatically.

| Command | Desktop builds | Vercel deployment | Android APK | GitHub release update |
|---|---|---|---|---|
| `./build.sh` | Linux LOCAL/CLOUD + Windows LOCAL/CLOUD | Frontend project | Always | Replaces all five assets |
| `./build.sh frontend` | None | Frontend project | Always | Replaces only `StoreLimitless.apk`; keeps the four desktop assets untouched |
| `./build.sh backend` | Linux LOCAL/CLOUD + Windows LOCAL/CLOUD | None (Vercel projects unchanged) | Always | Replaces all five assets |
| `./build.sh android` | None | None | Android only | Replaces only `StoreLimitless.apk`; preserves every other release asset |
| `./build.sh proxy` | None | API proxy only | None | No release publishing |

The no-argument mode starts all four desktop PyInstaller variants, the Vercel frontend deployment, and the Android APK build concurrently, then validates the outputs and uploads the four desktop executables plus `StoreLimitless.apk`.

The `frontend` mode is intentionally narrow. It deploys the frontend and builds Android concurrently, then uses GitHub CLI's clobber behavior for the exact `StoreLimitless.apk` filename. It does not run the desktop builder, remove desktop output files, or upload the four desktop assets. It first verifies that the existing GitHub release already has all four Linux/Windows assets, so a partial release cannot be mistaken for a complete one.

The `backend` mode builds all four desktop executables concurrently with the Android APK, leaves the Vercel frontend unchanged, and replaces the five named release assets.

The `android` mode runs only the Android builder. It skips desktop builds and the Vercel frontend deployment, then replaces only `StoreLimitless.apk` on the GitHub release. It does not prune, delete, or re-upload any other release asset.

### Configuration and requirements

The release version defaults to `0.1.0`; the GitHub tag defaults to `v$VERSION`. Override them with environment variables when needed:

```bash
VERSION=0.2.0 GITHUB_RELEASE_TAG=v0.2.0 BUILD_JOBS=4 ./build.sh
```

The desktop worker limit defaults to `BUILD_JOBS=4`, launching all four Linux/Windows LOCAL/CLOUD PyInstaller variants simultaneously. Set `BUILD_JOBS=1`, `2`, or `3` only when you deliberately want fewer desktop workers. The script requires GitHub CLI authentication with permission to update `Dream2503/Store-Limitless` releases (`gh auth login`). Modes that deploy the Vercel frontend also require Vercel CLI authentication; the worker starts the login flow when needed. Only store-limitless-frontend is deployed; backend mode does not deploy Vercel.

The Android APK and PyInstaller desktop executables are published as GitHub release assets by the unified build script.

Desktop builds automatically install/check the required Linux build packages and use Wine plus Windows Python to generate Windows executables. Android builds install/check JDK 17, Node.js, Gradle 8.13, Android SDK packages, and Chaquopy's Python 3.12 build interpreter. System package installation may require sudo privileges. Root frontend dependencies are prepared before parallel workers start, so desktop and Vercel share a read-only installed dependency tree instead of racing npm installs; Android builds from its own copied frontend workspace.

### Release asset names

With the default version, a full release contains these five named assets:

```text
StoreLimitlessServer.LOCAL._0.1.0
StoreLimitlessServer.CLOUD._0.1.0
StoreLimitlessServer.LOCAL_0.1.0.exe
StoreLimitlessServer.CLOUD._0.1.0.exe
StoreLimitless.apk
```

The Windows LOCAL filename intentionally uses an underscore before the version. Release upload uses `--clobber` only for the asset names selected by the mode. Frontend-only builds replace the APK and leave the other four GitHub release assets unchanged.

The desktop builder writes its executables under `build/releases/linux/` and `build/releases/windows/`; Android writes `build/releases/android/StoreLimitless.apk`. Reusable toolchains, virtual environments, Wine state, Gradle/Android SDK state, and PyInstaller caches remain under their configured cache/build locations. The unified transcript is retained in `build/logs/build.log`.

### Android automatic updates

The Android app checks the existing GitHub release `v0.1.0` when it starts and looks for the exact `StoreLimitless.apk` asset. It compares the installed APK's SHA-256 with the digest returned by GitHub. When the APK differs, the app downloads it in the background, verifies the checksum, package ID, increasing Android versionCode, and signing certificate, then offers the update for installation.

Android still requires user approval in its package installer; the app cannot silently replace itself on an ordinary device. On Android 8.0 and newer, the user must also allow StoreLimitless to install apps from this source the first time.

Android `versionCode` advances when the APK's source/configuration inputs change, and stays the same for a no-op build so Gradle can reuse the previously built APK. You can explicitly set `ANDROID_VERSION_CODE` to override it, or set `ANDROID_VERSION_NAME` to change the displayed version name. Keep the Android signing key stable between builds. The current release configuration uses the build machine's standard debug keystore, so future APKs must be built with that same keystore; do not delete `~/.android/debug.keystore` or move release builds to another machine without first configuring a permanent signing key.

### HOST configuration and concurrent desktop builds

The source `core/config.py` keeps its normal default:

```python
HOST: Literal["LOCAL", "CLOUD"] = "LOCAL"
```

The desktop builder never edits this tracked source file. Before packaging, it creates a separate copy of the `core/` package for each OS/HOST combination under `build/host-configs/`, with the required HOST literal written into that copy. The PyInstaller spec places the selected overlay first in its import search path. This keeps Linux LOCAL, Linux CLOUD, Windows LOCAL, and Windows CLOUD isolated, so they can be packaged concurrently without racing over `core/config.py`.

The frontend is built once before packaging, but **it is bundled only into `LOCAL` executables**. The PyInstaller spec reads the `INCLUDE_FRONTEND` environment variable:

```bash
# LOCAL executable: include frontend assets
INCLUDE_FRONTEND=1 python -m PyInstaller storelimitless-backend.spec

# CLOUD executable: exclude frontend assets
INCLUDE_FRONTEND=0 python -m PyInstaller storelimitless-backend.spec
```

`build.sh` sets this variable automatically for every Linux and Windows build. `storelimitless-backend.spec` defaults to including the frontend when `INCLUDE_FRONTEND` is unset, preserving the expected behavior for direct/manual builds. This is separate from `HOST`: `HOST` determines startup behavior, while `INCLUDE_FRONTEND` determines which static frontend files PyInstaller packages.

All four desktop variants are built concurrently by default (`BUILD_JOBS=4`). Set `BUILD_JOBS=1`, `2`, or `3` only to reduce the worker count. The Linux and Windows toolchains and dependencies are prepared once before the worker pool starts; each variant has its own PyInstaller work and distribution directories. In full mode, the four workers run alongside the Vercel deployment and Android APK build.

`LOCAL` serves the bundled frontend in a frozen executable. `CLOUD` uses the Vercel-hosted website and only tunnels the API. 

### SDK binary copies

For each selected operating system, the script copies the `LOCAL` executable into the SDK's generated binary directory under
`Store-Limitless-api/src/storelimitless/bin/`. The standard SDK filename omits the `LOCAL`/`CLOUD` suffix:

```text
Store-Limitless-api/src/storelimitless/bin/
├── linux/
│   └── StoreLimitlessServer_0.1.0
└── windows/
    └── StoreLimitlessServer_0.1.0.exe
```

These SDK copies are generated artifacts, not the versioned root-level release files. The script never copies the `CLOUD` executable into the SDK
`bin` directory. Each build updates only the matching versioned `LOCAL` filename; older SDK binaries are retained. An OS that was not selected is
not rebuilt.

### Build caches and release outputs

For older checkouts, stop running builds and run `./build.sh organize` once to relocate legacy generated directories, release assets and build logs. The organizer never overwrites artifacts; it archives nonempty stale Vercel backups and conflicting outputs. Actual Vercel project links, local credentials, runtime data, the SDK checkout and source directories are retained. Android's generated web assets live in `build/android/generated/frontend-assets/`, separate from tracked licensing assets.

The unified builder preserves reusable toolchains and build outputs between runs. The desktop worker retains its Linux virtual environment and pip
cache, Wine prefix, Windows Python installation and pip cache, per-OS/per-HOST PyInstaller work/dist directories, fingerprinted HOST overlays,
and generated release/SDK binaries. A desktop executable is reused when its source, frontend (for LOCAL), toolchain, and installed Python package fingerprints match. The desktop frontend dependencies and `frontend/dist/` are reused when source fingerprints match. Vercel
retains its Node.js runtime and local Vite output under `build/vercel-frontend-dist/`, keyed by frontend sources and the pulled production
environment. Android uses a separate source/dependency workspace under `build/android/frontend/`; its `node_modules` and `dist` are retained,
and Gradle outputs/cache remain under `build/android/gradle/`. The Android worker also reuses Gradle, Android SDK, Chaquopy's build interpreter,
and package/download caches. Vercel's pulled environment files stay under `build/vercel-env/`; Android source and the local-only
`core/utils/env.py` are excluded from Vercel source archives.

Normal builds do not run `gradle clean`, remove release directories, clear PyInstaller work/dist directories, delete SDK binary versions, or prune
unrelated GitHub release assets. Tool archives are downloaded only when the cached archive is absent, and extracted toolchains are layered over
existing directories. Python/npm dependencies are updated in place when their requirements or lockfile fingerprints change. Frontend and Android
outputs are rebuilt only when their tracked inputs change. The desktop builder replaces only the selected versioned executable after it has been
generated and validated; the Android builder replaces the APK only after Gradle output validation. The unified builder retains `build/logs/build.log` and
`build/logs/build-desktop.log` for diagnostics.

### Frontend runtime by build mode

- **LOCAL frozen executable:** PyInstaller includes `frontend/dist`; index.html loads `/config.js` before the app module, and
  `backend/server/frontend.py` injects the API address at runtime. The API host follows the hostname used to open the app, so opening
  `http://192.168.10.6:5173` routes requests to `http://192.168.10.6:8000` rather than the Cloudflare/Vercel gateway. For machines with
  multiple network interfaces, set `STORELIMITLESS_LOCAL_IP=192.168.10.6` before launching to override the advertised LAN address.
- **LOCAL source mode:** FastAPI runs alongside the Vite development server on port `5173`. Missing frontend dependencies are installed on startup.
- **CLOUD executable:** frontend assets are excluded by setting `INCLUDE_FRONTEND=0`. The application points users to the Vercel-hosted website and
  starts a Cloudflare tunnel only for the API. It must not attempt to serve a missing local `frontend/dist`. The CDN Worker uses Workers KV for discovery; clients connect directly to the tunnel.

Do not hand-edit generated JavaScript/CSS in `frontend/dist`; make changes under `frontend/src/` and rebuild. Packaging is platform-specific, so build
and smoke-test each target on its intended operating system where possible. A successful PyInstaller build alone does not prove that credentials,
writable directories, Redis, media tools, tunnel registration, or Discord authentication work at runtime.
---

## Android application

This is a **standalone Android build** of StoreLimitless. The APK contains the
React frontend, a Chaquopy Python 3.12 runtime, the FastAPI backend, its
Android-compatible dependencies, and the Android native shell.

At startup it first attempts to discover and verify the hosted API through the CDN registry. When the hosted API is reachable it uses the bundled React assets and communicates directly with the current Quick Tunnel. If the hosted backend is unavailable, it can launch its embedded local runtime.

### Local-server architecture

When the APK selects LOCAL fallback, it starts both StoreLimitless servers inside the Android
application process:

| Component | Local address |
|---|---|
| React frontend (served from bundled Vite build) | `http://127.0.0.1:5173` |
| FastAPI backend | `http://127.0.0.1:8000` |
| Redis-compatible cache and job state | App-private SQLite database |

The WebView opens the local frontend at port 5173. The frontend's runtime
`/config.js` endpoint points its API calls to port 8000, matching the desktop
`HOST = "LOCAL"` behaviour.

Android does not run the desktop process manager in `core/main.py`. That
process manager starts desktop Vite, a Redis server, Cloudflare Tunnel,
and other operating-system processes which are not part of the Android app.
Instead, `mobile_runtime.py` starts the API and bundled static frontend
directly on loopback, initializes the SQLite state adapter, and keeps their
lifecycle in the Android app process.

### Android startup configuration

The Android app does not show an environment setup screen. On launch it reads
the configuration asset bundled into the APK. The embedded FastAPI server and React frontend start when LOCAL fallback is selected.

The local build script reads these values from `core/utils/env.py`:

- `DATABASE_URL`
- `SECRET_KEY`
- `GOOGLE_API_KEY`
- `DISCORD_TOKEN` and `DISCORD_FILE_DUMP_IDS`

Values must be literal Python assignments, for example
`DATABASE_URL: str = "postgresql://..."` or
`DISCORD_FILE_DUMP_IDS: list[int] = [123456789, 987654321]`. The build script parses the Python
syntax without executing the file. Dynamic expressions such as
`os.environ.get(...)` are not extracted.

At least `DATABASE_URL`, a `SECRET_KEY` of 32 or more characters, `DISCORD_TOKEN`, and a nonempty list of unique positive `DISCORD_FILE_DUMP_IDS` are required. The Google API key is optional. No separate proxy token is required.

**Security warning:** the generated `mobile-env.json` is packaged inside the
APK. APK contents can be extracted, so all credentials in `core/utils/env.py`
become recoverable by anyone who obtains the APK. This is intended only for
your private testing builds. Do not publish or share these APKs. Keep the
credential-bearing local `env.py` out of commits and back it up before pulling
changes that touch that file.

### Android-specific backend adaptations

- The existing PostgreSQL model layer uses the pure-Python `pg8000` adapter
  on Android. The same PostgreSQL schema initialization and migration script
  runs on first boot and subsequent app starts. Windows/Linux continue using
  the existing `psycopg_pool` path.
- The existing Redis facade uses `SQLiteRedisClient` on Android. The desktop
  Redis server and redis-py client remain unchanged.
- A dashboard reload or Android pull-to-refresh calls the authenticated
  `GET /auth/tree` endpoint and reads the existing SQLite-backed metadata cache.
  The refresh icon beside the clipboard/theme controls explicitly calls
  `GET /auth/tree?refresh=true` to rebuild the signed-in account's directory
  and file hashes from PostgreSQL. A successful login performs the same rebuild.
  Upload jobs, progress, sessions, and unrelated SQLite state are preserved.
- The embedded backend uses the bundled frontend files in app-private storage
  and runs both HTTP listeners on loopback only.
- The native Media3 video surface is fitted to the React player bounds with
  explicit centered child dimensions. Portrait and square videos therefore
  retain their source aspect ratio and show equal black side bars when the
  player rectangle is wider than the video.
- Pydantic 1.10 is used in the Android package to avoid a compiled
  `pydantic-core` dependency. A compatibility base model preserves the small
  Pydantic v2 API surface used by the existing database models.
- Android document and folder pickers use the Storage Access Framework.
  Nested folder paths are preserved during upload. Folder enumeration is
  limited to 5,000 files.
- Android 14+ uses a User-Initiated Data Transfer Job while earlier versions
  use a foreground `dataSync` service for transfers.

### YouTube importing

Android YouTube imports use the bundled `yt-dlp` runtime without installing the
desktop FFmpeg/FFprobe command-line tools. The downloader first prefers a
progressive file which already contains both audio and video. When the source
exposes only adaptive streams, it downloads an AVC video-only MP4 and an AAC
audio-only M4A independently, then calls
`com.storelimitless.mobile.YouTubeMediaMuxer` through Chaquopy.

The Kotlin helper uses Android `MediaExtractor` to read encoded samples and
`MediaMuxer` to interleave them into a single MP4. It does not decode or
re-encode the tracks, and it does not use the Media3 FFmpeg audio-decoder
extension as a command-line tool. This fallback requires both compatible AVC
and AAC source formats. MP4 B-frame muxing is supported by the Android platform
from API 26, so separate-stream merging is limited to Android 8.0 and newer;
the existing single-file path remains available on older devices when the
source provides a suitable progressive format.

### Native Android video playback

Android keeps the **same React video player interface** used by the website.
The existing controls, styling, seek bar, gestures, keyboard shortcuts,
playback speed, volume, fullscreen, and feedback remain in
`frontend/src/pages/dashboard/components/ViewFile.jsx`. AndroidX Media3
(ExoPlayer) is embedded as the playback/demuxing engine behind that interface;
it does not open a separate player screen and does not provide a second set of
visible playback controls.

`NativeMedia3Controller.kt` owns the progressive Media3 player and a native
TextureView positioned behind the transparent WebView. The React player
synchronizes play/pause, seeking, volume, speed, fullscreen, and track choices
through the `AndroidTransfers` JavaScript bridge. The compact **AUDIO**,
**VIDEO** (when multiple video tracks are discovered), and **CC** controls open
track menus styled with the existing player. In both browser and Android playback, the controls overlay the bottom edge of the fitted video picture with a translucent dark-green gradient and green progress accent. Control width, spacing and icon size follow the actual picture width, not the viewport; portrait, landscape, fullscreen and rotated layouts do not reserve a separate toolbar strip. Captions move above the visible overlay and return to the normal safe area when it hides. While video fullscreen is active, the floating Upload tray (including its backdrop and picker) is hidden without stopping transfers; it returns on exit with its tray state preserved. Android fullscreen supports upright portrait and both landscape directions, ignores reverse portrait, and restores the previous orientation policy on exit.

Media3 1.11.1's progressive extractor demuxes the original signed StoreLimitless
stream while bytes are received. It does not download the complete file first
or create separate audio, video, or subtitle files. The native player fills the
available viewer area so the video and its controls use one clean surface; the
dashboard remains mounted for cached state and transfers but is hidden while a
viewer route is active.

Media3 uses Android platform decoders first and enables decoder fallback. The
pinned FFmpeg audio extension
(`io.github.linusbjorklund.glimt:media3-ffmpeg-decoder:1.11.1-1`) adds AC-3,
E-AC-3, DTS and MP3 audio decoding when no platform decoder is available. It is
built from Media3 1.11.1 and FFmpeg 6.0.2 in an LGPL 2.1-or-later configuration.
Its release checksum, build record and license are documented under
`android/app/src/main/assets/licenses/`. This extension is for audio only:
video decoding still uses Android MediaCodec, so HEVC Main10 playback remains
dependent on the decoders supplied by the device. Decoder fallback allows
Media3 to try alternate platform codecs but cannot add a video codec the device
does not provide.

The engine handles audio focus and headset removal. Text subtitle cues continue
through the StoreLimitless React caption overlay, preserving the existing visual
style. Bitmap subtitle cues (including PGS and VobSub) are rendered by a native
Media3 `SubtitleView` layered above the TextureView and kept inside the measured
video frame. The native bitmap overlay is cleared when subtitles are turned off,
another text track is selected, or the player is released. The initial buffer
threshold is 2.5 seconds, the rebuffer threshold is 6 seconds, and the configured
buffer window is 15–90 seconds.

Track counts and menus include every track Media3 extracts from the container,
not only tracks marked supported by the current device. An unsupported track
remains visible with an unavailable note and cannot be selected on that
device. This distinction matters for alternate audio tracks: for example, a
Hindi track must not disappear merely because its codec is not supported by
the current Android decoder. Track availability still depends on what the
extractor discovers from the actual file. If Media3 discovers only one audio
track, inspect its extractor diagnostics and the file itself rather than
assuming the other language is selectable. Container/extractor support and
hardware decoder availability still apply; this is not a promise of VLC's full
codec coverage. Complex ASS styling still depends on the cue properties
supported by Media3's subtitle renderer. Desktop playback continues to use the
existing browser HTML media player and is not routed through Media3.

### Features not yet native on Android

The standalone app runs its own local API, but not every desktop-only optional
service has an Android implementation yet:

- Python `libtorrent` is a native desktop extension and is not included in this
  Chaquopy build. The API can start normally, but torrent preview/download
  endpoints report that the Android torrent engine is unavailable. An
  Android-ABI libtorrent build and bridge are still required.
- Playwright/browser automation, Cloudflare Tunnel
  manager, and desktop Redis server are not bundled. They are not required for
  local WebView access to the API and ordinary file uploads/downloads. Playwright's
  managed Chromium binaries target desktop operating systems; this APK uses
  Android's native System WebView instead. JavaScript-rendered Bhadoo GDIndex
  folders are rendered by a hidden native WebView, including the site's
  JavaScript-driven pagination. The rendered DOM is then passed to the same
  Python row parser and folder-import pipeline used by desktop builds.
  Standard HTTP directory indexes continue to use the Android-compatible parser.
- Android background scheduling keeps the app process eligible while
  transfers are active. A WebView upload still owns browser File handles, so a
  force-stop or process death can interrupt an in-flight upload. This build
  does not yet provide native, process-death-resumable transfer workers.

### Build prerequisites

The one-command builder automatically checks and installs missing tools on
Ubuntu/Debian Linux. It requires internet access and sudo access when system
packages such as JDK 17 must be installed.

It prepares:

- JDK 17 (via the system package manager)
- Gradle 8.13 (downloaded into `~/.local/opt/storelimitless-android`)
- Node.js 22.13+ and npm (downloaded locally when needed)
- Android SDK command-line tools, Platform 36, Build Tools 36.0.0, and
  platform-tools (under `$ANDROID_HOME`, defaulting to `~/Android/Sdk`)
- Python 3.10+ (uses the system interpreter; installs the Ubuntu/Debian
  Python packages if missing)

The SDK installer accepts the Android SDK licences non-interactively.

### Build the Android release APK locally

From the repository root, update `main` and run the unified build in Android-only mode. This builds the APK locally without deploying Vercel; an authenticated writable public or private repository may receive the APK if publication is enabled:

```bash
git switch main
git pull --ff-only origin main
./build.sh android
```

The builder reads literal values from your local `core/utils/env.py`,
validates the database and Discord storage configuration, generates the
private build-only `mobile-env.json` asset, invokes Gradle's
`assembleRelease` task, verifies the resulting APK, and writes:

```text
build/releases/android/StoreLimitless.apk
```

The toolchains and downloads are cached between runs, so subsequent builds
reuse them and proceed directly to the build if everything is already
installed.

Install the APK on a connected Android device with:

```bash
adb devices
adb install -r build/releases/android/StoreLimitless.apk
```

After changing any literal values in `core/utils/env.py`, run
`./build.sh android` again. The release variant is signed with the standard
local debug key for personal testing. Use your own private keystore before
distributing it to anyone else.

For advanced use, `python3 android/build_android.py` still runs the APK
builder directly, but it expects Gradle, Node.js/npm, JDK 17, and the Android
SDK to already be configured.

### Android update and runtime refresh

Every Android APK now contains `assets/runtime/build-info.json`, generated
from deterministic fingerprints of the bundled backend/Python sources,
Android runtime sources, dependencies, and frontend sources. On startup the
app compares those fingerprints with the last successfully installed build.

- A changed frontend fingerprint forces a complete replacement of the
  extracted `files/frontend-dist` directory. It does not depend on the
  human-readable `versionName`, which may remain unchanged between builds.
- A changed backend/runtime fingerprint clears disposable Python bytecode,
  WebView/application cache, and the temporary Python `.cache`, `.tmp`, and
  `.home` directories before the backend is imported and started.
- The update checker bypasses HTTP caches, validates the APK SHA-256 when
  GitHub supplies it, checks the package name/version/signing certificate,
  and refuses to install a lower or equal Android `versionCode`.
- The embedded API is asked to shut down before Android's package installer
  replaces the APK. On the next launch, the new build fingerprints are checked
  again before the local servers start.

This is intentionally a **clean runtime refresh, not an uninstall/data wipe**.
The app preserves the shared StoreLimitless files, transfer records, SQLite
job/session state, backups, logs, and WebView login storage. Those are user
state, not caches. Android's package installer still requires the normal
system confirmation for an APK update; an ordinary app cannot silently
uninstall/reinstall itself.

### Startup diagnostics

The app writes the Python bootstrap traceback to
`files/mobile-startup.log` in its application-private storage. Runtime logs
are written to `files/logs.log`. Use Android Studio's Logcat and Device File
Explorer to inspect them when the local servers fail to start.

### In-app update checks

The app checks its configured GitHub release when opened and approximately every 90 seconds while visible, with shorter bounded retries for temporary errors and longer waits when GitHub rate-limits requests. Asset metadata is revalidated using ETag when available. A new APK downloads automatically with progress and checksum verification, followed by a themed Install update / Later dialog. Android's system installer still requires confirmation. Existing app data is not cleared. The updater cannot detect an APK until GitHub has finished publishing the replacement asset.


### Android App Links

The release app registers verified HTTP/HTTPS App Links for the canonical
`storelimitless.vercel.app` frontend. Shared files (`/s/`), shared folders
(`/f/`), legacy file viewers (`/view/`) and normal frontend routes open in
the installed app. A cold start keeps the requested route through hosted
backend discovery/local fallback; an existing app uses React Router without
reloading the WebView or resetting the upload tray. External origins and raw
API/download URLs are not loaded into the privileged WebView. Old CDN share
URLs are recognized if delivered inside the app, but the CDN host is not a
verified Android App Link.

Run `./build.sh frontend` on the existing Android signing machine to deploy
the website association and build the APK. The Vercel builder reads the public
SHA-256 digest of the same default debug signing certificate used by Gradle,
or accepts `STORELIMITLESS_APP_LINK_SHA256` set to the actual APK signing
certificate digest (colon-separated hex) for a web-only deployment. It never
creates, changes or uploads a keystore. If the keystore is absent, build
Android first and retry `./build.sh web`; keep the original signing key for
existing installations. Vite emits `/.well-known/assetlinks.json` and the
deployment script checks the live production response and fingerprint.
The SPA rewrite excludes this path.

Install the updated APK after the website deploys. On Android, enable
Settings > Apps > StoreLimitless > Open by default > Open supported links.
With ADB on Android 12+:

```bash
adb shell pm verify-app-links --re-verify com.storelimitless.mobile
adb shell pm get-app-links com.storelimitless.mobile
adb shell am start -a android.intent.action.VIEW -d 'https://storelimitless.vercel.app/s/EXAMPLE'
```

Replace EXAMPLE with an actual public share ID for a content test. The
domain must report verified; Android verification can take time. Some
messengers' internal webviews may require opening links externally. Guests
still use the existing public-share authorization rules and the selected
backend must be able to resolve the share.

### Android Back navigation

Browser Back, Android Back, Escape, and Backspace outside editable fields
dismiss the topmost open application overlay first. This includes upload
dialogs and nested source selection, expanded/maximized upload tray, clipboard
composer/preview, Library, Signed-in devices, storage analysis and file
operation confirmations. Back restores a maximized tray, then minimizes it;
neither action cancels transfers. Busy mutation dialogs consume Back until
their existing safe close condition is met. Browser overlays share one
temporary same-URL history entry, removed on normal dismissal; real folder
history and route-scoped selection snapshots are preserved.

The native Android Back button/gesture first exits native video fullscreen,
then dismisses the topmost React overlay before asking the bundled React
Router to move back one entry in the current session.
This is independent of whether the user signed in manually or restored a
saved token. Login/logout establish a new navigation boundary. If there is
no previous entry, nested folder and private viewer routes fall back to
their parent folder or dashboard; shared folder subpaths also move up.
Only when in-app navigation is exhausted does the activity exit or minimize
while native transfers continue. Ordinary browser directory navigation resumes when no overlay is open.

### Automatic hosted/local startup

The APK first checks the hosted registry and backend health. If the hosted backend is healthy, the app uses its bundled React assets and connects directly to that backend. If discovery or health verification fails, the app immediately starts the embedded local backend and frontend on loopback, with the existing 120-second readiness check. An active local transfer retains its local backend. No browser redirect, Google Colab prompt, or additional hosted polling is performed.

Validate Android startup manually or with disposable local checks; test files are not tracked.

Generated Android assets, Gradle output and project cache are under `build/android/`. The tracked `android/app/src/main/assets/licenses/` directory must not be used as a Sync destination.

---

## Backups and runtime data

### PostgreSQL disaster recovery (recommended)

Use the non-destructive recovery utility instead of the legacy CSV ID-compaction tool. Stop uploads/deletions and other metadata-changing work while creating a recovery point, and retain independent copies of essential file payloads. Install compatible PostgreSQL client tools and use a direct/session PostgreSQL connection with schema-owner privileges. In a private shell, set `DATABASE_URL` and (only for restore) `RESTORE_DATABASE_URL` to the source and fresh destination URIs. Do not paste credentials into command arguments or commit them.

```bash
python -m backend.database.recovery backup ~/private-storelimitless-backups/2026-12-04
python -m backend.database.recovery verify ~/private-storelimitless-backups/2026-12-04
python -m backend.database.recovery restore ~/private-storelimitless-backups/2026-12-04 --confirm-empty-target
````

The archive retains IDs, schema, sequences, file chunk references and library history; session rows are excluded. The restore refuses a populated destination and never drops data. Checksum verification detects accidental archive corruption, not malicious replacement. Keep backups confidential (password hashes and storage metadata are sensitive). Restore only trusted archives. Use a dedicated offline database, then review owner grants/RLS, start a separate backend with a fresh Redis/SQLite cache, sign in again, and download representative files to compare their hashes with originals. Do not switch the production database until those checks pass. A metadata archive is not a backup of Discord payload bytes. Live restore testing has not yet been completed.

### Legacy database CSV utility

`backend/database/backup.py` exports base tables in the PostgreSQL `public` schema to `BACKUP_DIR`. Its command-line format argument supports CSV (the
default) and pretty-formatted terminal output.

From the repository root, with the application's Python dependencies and database configuration available:

```bash
python -m backend.database.backup
python -m backend.database.backup pretty
```

CSV output is useful for inspection and external archiving. This utility is an export script; do not assume it implements a full restore or migration
workflow. Test any restore procedure against a separate database before relying on it.

### What needs backing up

- PostgreSQL data, especially `users`, `directories`, and `files`.
- Configuration secrets, stored securely outside source control.\n- Build/release artifacts if you need to preserve a particular published release.

The part cache and transfer staging directory are disposable and should not be used as a backup source. Remote Discord destination content is
the backing store for file bytes; keep access to those destinations and the metadata database aligned.

The repository tree includes CSV exports and runtime log/session files. Check these before publishing a repository: they may contain usernames,
filenames, metadata, tokens, logs, or session material. Do not assume a file is safe to commit just because it is not Python source.

---

## Security notes

This project should be treated as a self-hosted application that requires security hardening before public deployment.

1. **Rotate committed secrets.** The shared source contains hardcoded credentials/configuration values. Treat them as exposed, rotate them, and
   replace hardcoded constants with environment-based configuration or a secret manager.
2. **Keep login credentials out of URLs.** Login credentials are sent in a JSON request body, not query parameters, to avoid exposing them
   through browser history, proxy/server logs, and monitoring systems.
3. **Keep Redis private.** Redis listens on the local host and is an internal coordination service. Do not expose it directly to the internet.
5. **Treat public links as secrets.** Public share IDs are durable and do not currently expire; anyone with the link can view the file until
   the file is deleted. Add an explicit revocation/expiry control if time-limited sharing is required.
6. **Use HTTPS in public deployments.** The frontend, bearer tokens, account data, and file links should not cross untrusted networks over plain HTTP.
7. **Review CORS and hosting mode.** `backend/server/app.py` has development-oriented local origins, and Cloud mode adds the selected website origin.
   Use an explicit allowlist appropriate for the deployment.
8. **Apply authorization checks to every item operation.** IDs from a client request are not proof of ownership. Keep ownership checks in the backend
   models and routes.
9. **Protect backups and logs.** Database exports, logs, session files, and local transfer data may contain sensitive information.
10. **Validate the transfer lifecycle.** Monitor temporary disk usage and ensure failed/cancelled transfer jobs clean up their session keys and
    staging files.

---

## Troubleshooting

### The app never prints “Servers started”

- Check that PostgreSQL is reachable using the configured connection information.
- Check Redis on `127.0.0.1:6379`.
- Verify that Discord credentials are valid and the bot can access the configured dump channel.
- Check the log file configured by `core/config.py`.
- Remember that current startup waits for `Discord.ready`; a Discord startup failure can prevent the ready message even if another service has already
  started.

### The browser opens the landing page instead of login

- This is the current route design: `/` is the public product landing page.
- Open `/login` for sign-in or `/signup` for registration.

### Dashboard folder contents appear stale

- Use the refresh icon beside the clipboard and theme controls to rebuild the account's directory/file metadata cache from PostgreSQL through
  `GET /auth/tree?refresh=true`.
- A hard browser reload (F5) or Android pull-to-refresh only clears the module-level in-memory tree and reloads from Redis/SQLite; it does not query
  PostgreSQL for a new directory snapshot.
- If the local metadata cache is unavailable, use the explicit refresh icon or sign out and sign in again.
- If a completed upload is missing, check its tray/status and server logs; successful jobs normally refresh their destination directory automatically.

### The page loads but requests fail

- Confirm the API is listening on port `8000`.
- Check `VITE_API_URL` in development or `STORELIMITLESS_API_URL`/`/config.js` in packaged mode.
- If browsing from another device, do not use `127.0.0.1` as the server address.
- Confirm the website origin is permitted by CORS.
- Check that the bearer token in browser storage is valid and has not expired.

### Uploads stall or fail

- Check free disk space under `TRANSFER_PATH`.
- Confirm that `DISCORD_TOKEN` and `DISCORD_FILE_DUMP_IDS` point to the intended storage bot and dump channels.
- Verify access to the configured remote dump destination.
- Check whether the temporary file still exists and whether the Redis upload session expired.
- For remote imports, submit one source per task. Direct links must return downloadable file content; Google Drive imports require an accessible file
  and configured Google API access; YouTube imports require `yt-dlp` and FFmpeg; magnet imports require `libtorrent` and reachable peers.
- Inspect the returned upload status and server logs for the background transfer error.
- If Chrome displays **“Upload N files to this site?”** after choosing a folder, check the address first. The modern `showDirectoryPicker()` API is
  restricted to secure contexts; an HTTP LAN URL such as `http://192.168.x.x:5173` typically falls back to the legacy `webkitdirectory` input, whose
  confirmation is browser-controlled. Use HTTPS for the LAN website (or use a browser-supported secure context); JavaScript cannot reliably dismiss
  the browser's security prompt.

### Streaming or seeking fails

- Check that the database `size` and `links` list match the expected number of 10 MiB parts.
- Check that every remote part link is still accessible to the configured Discord bot.
- Check the response status and `Content-Range` for range requests.
- A cache miss is normal; persistent download errors usually point to invalid metadata or Discord access.
- Remember that the cache is cleared at startup, so the first read after a restart may need to fetch each required part again.

### The packaged application cannot find the frontend

- Confirm the frontend build has been generated in `frontend/dist`.
- Confirm PyInstaller bundles the expected `frontend/dist` content.
- Check the runtime `BASE_DIR`/resource path logic in `core/config.py` and `backend/server/frontend.py`.
- Verify that `/config.js` is loaded before the compiled frontend bundle and that the API URL is correct for the target machine.

---

## Developer guide

### Where to make changes

- **Public landing/authentication or route behavior:** `frontend/src/pages/Landing.jsx`, `frontend/src/pages/Auth.jsx`, and `frontend/src/App.jsx`.
  The root route `/` is the landing page; `/login` and `/signup` open authentication directly.
- **New folder/file operation:** the corresponding router in `backend/server/routers/directories.py`, plus model methods as required.
- **New account behavior:** `backend/server/routers/accounts.py`, `backend/server/jwt_handler.py`, `backend/server/security.py`, and
  `backend/database/models/user.py`.
- **Browser upload behavior and cross-device tray synchronization:** `frontend/src/pages/dashboard/components/UploadModal.jsx`,
  `frontend/src/pages/dashboard/hooks/useUploadJobs.js`, `backend/server/routers/uploads.py`, `backend/server/services/upload_state.py`,
  `backend/server/routers/public_routes.py`, and `core/transfers/progress.py`. Keep the username-to-job Redis index and ownership checks aligned with the
  API contract.
- **Discord storage behavior:** implement and test the direct storage implementation in `core/discord_storage.py` and its shared cache interface in `core/storage.py`.
- **Dashboard directory data, refresh, and recursive sizes:** `frontend/src/pages/dashboard/hooks/useDashboardData.js` and the authenticated
  `GET /auth/tree` endpoint in `backend/server/routers/directories.py`. Keep the full-tree response fields (`directories`, `files`, and
  `storage_used_bytes`) aligned with the hook. Preserve `GET /auth/directory` for targeted updates after local mutations.
- **Chunk layout or streaming behavior:** `core/storage.py`, `core/transfer.py`, `core/transfers/progress.py`, and `core/stream.py`. Keep upload chunk
  sizing and stream part calculations consistent.
- **Runtime URLs or packaging:** `core/main.py`, `core/config.py`, `backend/server/frontend.py`, `frontend/src/App.jsx` and its API URL resolution,
  and `storelimitless-backend.spec`.
- **Global scrollbar or motion styling:** `frontend/src/index.css`. Keep global CSS aligned with any new scrollable components and reduced-motion
  requirements.

### Invariants worth preserving

- A `File` belongs to a user and a parent `Directory`.
- Directory and file lookups must always be scoped to the authenticated username.
- The `/home` directory is the logical root and must not become an ordinary movable/deletable folder.
- `File.links` is the lazily hydrated in-memory representation of ordered `[message_reference, cdn_url_or_null]` pairs stored durably in `public.file_links`; `public.files` must remain free of chunk arrays.
- `file.size`, `Discord.MAX_SIZE`, and the number of remote links must stay consistent.
- Upload job metadata, the username-indexed job set, progress state, and active chunk-session state use different Redis keys; keep them consistent and
  ownership-scoped. Do not assume Redis job records alone can resume process-local background tasks after a runtime restart.
- Folder move/rename operations must update descendant paths.
- Public stream tokens and bearer tokens have distinct purposes: bearer tokens authorize account actions; public tokens authorize access to a specific
  file stream/download.
- `data/transfer/` in source mode (or the equivalent frozen data-directory path) is temporary. Canonical file bytes live in the Discord, and canonical metadata lives in PostgreSQL.

### Python typing and linting

The project targets Python 3.13. Ruff is configured with the `ANN`, `UP`, and `TCH` rule families, and mypy is configured in strict mode for `backend/` and `core/`. Install the development tools with `python -m pip install -r requirements-dev.txt`, then run:

```bash
python -m compileall -q backend core
ruff check --select ANN .
ruff check .
mypy --strict backend core
```

`typing-checklist.md` inventories the tracked Python files. The strict mypy baseline still has unresolved diagnostics; do not treat the typing work as complete until those have been reviewed and the checks pass. Keep annotation changes behavior-preserving, particularly around FastAPI/Pydantic runtime annotations, async generators, upload/download coordination, and filesystem operations.

### Recommended verification after a change

At minimum, test the affected workflow through the same path a user uses:

1. Start the services with `python -m core.main`.
2. Register a test account and log in.
3. Create a nested directory and upload a small file.
4. Check the file metadata and download the file back.
5. Upload a larger file and seek within streamed media to exercise multiple stored parts and range handling.
6. Submit a test magnet link with reachable peers. Verify peer-search progress, download progress, sequential uploads, and the final file records.
7. Test a multi-file torrent and confirm its root folder and nested paths are recreated under the selected destination.
8. Try rename/move/trash/restore using the web UI and verify the resulting file tree.
10. Restart the server and repeat a read to confirm that storage reconstruction does not depend on the disposable cache.
11. Verify `/` opens the public landing page, `/login` and `/signup` open the corresponding auth modes, and nested `/home/...` routes still work.
12. Navigate across several nested folders and confirm navigation uses the in-memory tree. Verify that successful login rebuilds the directory/file
    cache, an ordinary uncached tree read uses Redis/SQLite without querying the directory/file tables, and the explicit toolbar refresh invokes
    `GET /auth/tree?refresh=true` to rebuild the cache. Confirm that hard reload and Android pull-to-refresh use `GET /auth/tree` without the refresh
    parameter. Verify the response includes active/trashed directories and files plus `storage_used_bytes`, is account-scoped, and omits `links`.
    Also verify that local mutations refresh only the affected directory through `GET /auth/directory`.
13. Test move destination selection and deselection, including attempts to move a folder into itself or a descendant.
14. On a touch device, verify that a quick tap opens an item, a long-press enters selection mode, subsequent taps add/remove selected items,
    long-pressing
    empty workspace starts marquee selection, and long-press-and-drag moves items to valid folders/breadcrumbs. Confirm that ordinary finger movement
    still
    scrolls the workspace and that cancelled/out-of-bounds gestures do not trigger a move.
15. At the top of the scroll chain, test the app-managed refresh gesture with a deliberate upward mouse-wheel gesture and a downward touch pull; verify
    ordinary scrolling does not trigger it and that the dashboard's explicit Refresh button still reloads file/folder data.
16. With at least two active files selected, create a named ZIP download and verify the browser receives a valid archive while the backend streams source
    files without staging a complete ZIP on disk. Check that an expired ZIP token is rejected and that the browser-facing response includes the required
    CORS headers in CLOUD mode.
17. Exercise upload progress, cancellation, failure reporting, dismissal, and automatic directory synchronization after completion. Open the same
    account on a second browser/device and verify that jobs and terminal actions are synchronized through the shared API and Redis instance. Expand the
    upload tray, then minimize it and confirm it returns to the originating directory.
18. 
19. Run the frontend lint/build scripts that are actually declared in `frontend/package.json`.
20. Test the packaged executable separately from development mode.

Automated tests should be added for range parsing, chunk-count validation, upload-range merging, folder path rewriting, ownership/authorization,
public-token expiry.

---

## Known boundaries and verification notes

- The separate SDK source package is not part of the tracked application tree documented here. `build.sh` generates versioned `LOCAL` and `CLOUD`
  executables under the repository-root `build/releases/linux` and `build/releases/windows` directories, and copies only the selected platform's `LOCAL`
  executable to the SDK's
  generated `Store-Limitless-api` directory using the standard `StoreLimitlessServer_<VERSION>` name.
- URL imports support YouTube processing, Google Drive links, and direct HTTP (S) download URLs. A syntactically valid HTTP (S) URL is not guaranteed
  to
  be a downloadable file; ordinary HTML pages and sources requiring unavailable authentication can fail.
- The Discord is the sole storage backend. Users do not select or configure a storage destination inside the application.
- Cloud mode tunnels the API and uses the separately hosted Vercel frontend. Cross-device upload-tray synchronization requires all clients to share the same API backend and Redis data store.
- The database backup helper exports data; a matching tested restore/migration process is not established by the supplied code.
- The README describes the supplied source and repository tree, including the single-request full-tree endpoint (`GET /auth/tree`), targeted directory
  refreshes, current landing/authentication routes, dashboard cache/refresh behavior, move dialog, and mobile touch gestures. Gesture descriptions
  document
  the current implementation; they do not imply physical-device testing or guarantee identical behavior across all mobile browsers. Not every
  deployment
  mode or workflow has been integration-tested.

For licensing terms, see the repository's `LICENSE` file.

### Recent reliability updates

- Torrent selection tasks now expose per-file download progress and per-file sequential upload progress in the upload tray. The selection dialog
  closes as soon as the first selected torrent job is accepted, while the task continues in the background.
- Upload concurrency is configured through `Discord.MAX_PARALLEL_UPLOADS` in `core/discord_storage.py` (default 48). Channels are loaded from `DISCORD_FILE_DUMP_IDS` in local `core/utils/env.py`; selection is least-in-flight with round-robin ties. The Discord SDK continues to enforce rate limits and retry delays. The same channel is retained across retries. Removing a channel from the upload list does not move its existing data; the bot must retain read access. Legacy numeric message IDs refer to channel `1399311590616203284`; migrate them to `channel_id/message_id` before rolling out the new backend.
- Torrent file-level progress is persisted with the child upload status so the tray can show individual status, byte counts, and progress bars rather
  than only a batch-level percentage.
- Streaming storage-chunk reads use a bounded long timeout and retry policy, Discord CDN reads retry incomplete responses without a fixed total-read
  timeout, and the stream iterator prefetches the next storage part in the background. The stream endpoint continues to support HTTP byte ranges,
  seeking, HEAD/ETag-assisted downloads, and resumable range transfer.
- YouTube imports publish separate video download, audio download, merge, and storage-upload stages; the UI normalizes transient URL/ID placeholders
  so a resolved title can replace the source URL as the display name.
- Torrent selection uses checkboxes as the source of truth for which files to import. All files start checked by default; keyboard focus highlighting
  is separate, and the picker isolates arrow-key navigation from the dashboard.
- Direct HTTP(S) imports can resume interrupted server-side downloads with validated HTTP byte-range requests. Data is appended only when the upstream
  confirms the requested offset, so unsupported range servers fail instead of silently producing a corrupted file.
- Multiple selected active files can be downloaded as a named ZIP. The ZIP64 writer streams from remote file readers without first staging source files or
  a complete archive on the server; its signed download token is short-lived.
- Uploads/imports appear in the **Upload tray**, which can be minimized or maximized. The full-screen `/upload-tray` route returns to its originating dashboard folder. Upload and torrent items retain per-file progress; ordinary file and ZIP downloads are handed directly to the browser. Sidebar Upload controls open the upload dialog. An app-managed top-edge gesture reloads the page after an intentional upward mouse-wheel gesture or downward touch pull at the top of the scroll chain.
- The custom raw-stream video player exposes playback speed from 0.25x to 2x, progress/volume/fullscreen controls, keyboard shortcuts, and mobile double-tap seeking by 10 seconds in the left or right screen zones. Media stays in the original byte-range stream rather than being transcoded on the server.
- Google Drive file imports use a growing unbuffered destination for concurrent download/upload. Google Drive folder imports use bounded parallel file downloads and submit each ready file for upload as it completes, with per-file progress instead of waiting for the whole folder to finish.
- Public file, stream, and ZIP responses include production-origin CORS headers so browser downloads can follow the stable Cloudflare gateway to the current
  Cloudflare tunnel. The allowlist is in `backend/server/routers/public_routes.py` and must be kept in sync with the deployed frontend origin.
- The Redis process started by StoreLimitless writes stdout/stderr to `logs.log`; discord.py's default console logging handler is disabled so client and
  gateway messages can flow through the application's file logger. Expected Cloudflare disconnect noise is filtered from application logs.
- Running `./build.sh` without arguments builds all four desktop variants, deploys the Vercel frontend, builds Android and produces all five local artifacts. The internal desktop builder retains its platform flags.

### Fullscreen and dashboard navigation

- A short top-edge swipe reveals Android's transient system bars without resizing the fullscreen video. A deliberate longer downward drag exits fullscreen; an upward swipe still enters fullscreen.
- The desktop ID column and mobile Sort files picker support numeric ID sorting in both directions. Default sorting remains name ascending.
- Press Escape while the dashboard or public-folder search input is focused to release focus without clearing the query or selection; normal navigation shortcuts then resume.

### Linux frozen executable library compatibility

The launcher clears interactive ANSI terminals without invoking the host `clear` command. External startup tools, Redis, cloudflared, package installation and Chromium subprocesses use a child-only environment that restores `LD_LIBRARY_PATH_ORIG` (or removes the injected `LD_LIBRARY_PATH`) on frozen Linux builds. The parent keeps its PyInstaller library path. If the executable itself or a bundled dependency still needs a newer GLIBC than the target provides, rebuild on an older compatible Linux distribution; do not replace the host's libc manually.

YouTube playlist URLs with a `list` parameter use the same selectable import dialog as torrents and HTTP directories. The backend inspects metadata first, validates selected video IDs against the playlist, and saves each selected video under the playlist title. File sizes become known during download. Individual videos retain the existing YouTube download and storage pipeline.

### Optional YouTube authentication (server-local only)

For downloads you are authorized to make, the server operator can provision a Netscape-format file containing only YouTube cookies for a specific StoreLimitless account. On Linux the path is `~/.config/storelimitless/youtube-cookies/<username>.txt` under the operating-system account running the backend, not the browser's account. Create the directory with mode 0700 and the file with mode 0600. On Windows the equivalent path is under the service user's home directory; restrict its ACL to that account. Do not share or commit the file, place it in application data, embed it in an APK, or upload it through the web UI. Android local backends do not load this configuration. The server reads the file into memory for each operation and does not rewrite it. If the file is absent, downloads remain unauthenticated. A sign-in challenge stops the playlist, retains completed videos, and marks unattempted videos skipped. If authentication is still rejected, stop and use YouTube's permitted download options. See the yt-dlp Extractors and FAQ documentation for authentication format and account-risk information.

### Disk-space admission notes

The scheduler maintains a safety reserve of 512 MiB to 2 GiB (2% of filesystem capacity, clamped to that range) and a per-job allocation margin of 1% or at least 16 MiB. It subtracts remaining reserved growth from measured free space rather than counting staged bytes twice. Queue positions are global across accounts on the same backend; only the owner's own ranks are returned. Waiting jobs may be bypassed by smaller fitting jobs, so a large job can wait longer under continuous small-job arrivals. YouTube reservations account for muxing and estimates; sources without reliable size estimates are admitted exclusively. Browser files must retain their originating browser tab until transfer finishes. Files larger than the total usable capacity are rejected. Native tools, external processes, filesystem behaviour and inaccurate metadata mean this is application-level protection, not an operating-system hard quota. Keep adequate free space and avoid unrelated heavy writes on the same volume. A paused active browser upload retains its reservation until completion or cancellation.

### Reservation lifecycle and network security

The disk scheduler is centralized within the backend process and holds active reservations until producers, chunk ingress and cleanup have drained. A filesystem ownership lock prevents two desktop backends from scheduling against the same staging directory. Run one backend per staging filesystem/Redis registry. Old jobs are reconciled when the account next requests its upload tray. The optional `MAX_BYPASS_WAIT_SECONDS` setting in `core/ingestion/queue.py` is disabled by default to preserve smaller-job bypass; setting a positive duration allows an older waiting job to block newer admissions while active transfers drain. Unknown-size imports still use exclusive admission when metadata is insufficient.

Direct HTTP imports use a public-address-only connection adapter, including redirects and DNS resolution. Private-network URLs are intentionally unsupported. Browser-rendered directory inspection filters outgoing HTTP requests on desktop, and Google Drive/YouTube imports validate provider identifiers. Native torrent networking, Android WebView, external provider libraries and tools are not fully isolated by the HTTP adapter. On multi-user deployments, enforce network egress restrictions at the host/container level as well. The application-level scheduler is not an OS hard disk quota.

### Concurrent members in grouped imports

HTTP/S3 directory imports, public Google Drive folder imports and YouTube playlists retain one parent in the upload tray, but each member acquires its own global disk-space reservation. A parent does not reserve the sum of its files. Files with known sizes can start independently, and smaller files can bypass larger waiting files across all accounts. Queue ranks are displayed on each waiting member. Individual cancellation drains its worker and releases its reservation without cancelling siblings. Unknown-size members still use conservative exclusive admission. Only metadata probes are throttled separately; no fixed four-file transfer window is used for these sources. A native torrent retains one shared handle and a reservation for the selected files including boundary-piece overhead; the handle downloads selected pieces concurrently. Discord's existing 48 shared chunk-upload slots are unchanged.
