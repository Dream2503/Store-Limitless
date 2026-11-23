# StoreLimitless

StoreLimitless is a self-hosted personal cloud-storage application. It combines a React/Vite web interface, a Python/FastAPI service layer, PostgreSQL
metadata, Redis-backed coordination, and Discord as the sole remote storage backend. It supports multi-file and nested-folder uploads, one-source-at-a-time remote imports, torrent file selection, resumable downloads, seekable HTTP
streaming, on-the-fly multi-file ZIP downloads, file previews, folder/trash management, keyboard and touch workflows, a Redis-backed **Upload tray**, native browser downloads, custom video controls, and an FTP-compatible virtual
filesystem. A separate Next.js service under `backend/storelimitlessbackend/` supplies the stable Vercel API proxy used by
`CLOUD` mode.

The web UI is branded **DriveBot** in places, while the overall application and server are called **StoreLimitless**.

> **Scope:** This document covers the StoreLimitless application, including its internal backend, frontend, storage/transfer code, FTP interface,
> runtime data, and packaging workflow. The separate Python SDK source package is not part of the tracked application tree. The unified root `build.sh`
> is the only public release-build entry point: no arguments build four desktop executables, deploy the Vercel frontend, build Android, and publish all
> five release assets; `frontend` updates only the Vercel frontend and APK; `backend` builds all desktop variants without deploying either Vercel project, and
> updates all five release assets; `android` builds and replaces only the APK. The internal service under `backend/server/` is documented because the frontend, uploads, streaming, and FTP integration depend on it.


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
- [FTP interface](#ftp-interface)
- [Database model](#database-model)
- [Frontend guide](#frontend-guide)
- [Internal HTTP interface](#internal-http-interface)
- [Configuration](#configuration)
- [Development setup](#development-setup)
- [Running StoreLimitless](#running-storelimitless)
- [Build and packaged distributions](#build-and-packaged-distributions)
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
- **CLOUD** omits the frontend bundle, uses the hosted [StoreLimitless website](https://storelimitless.vercel.app), and exposes the API through the configured Cloudflare tunnel/Upstash proxy flow. It still requires valid service credentials and configuration.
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
- Refresh the complete file/folder tree explicitly from the dashboard; a full browser reload also clears the JavaScript memory cache and triggers a
  fresh load. A deliberate upward mouse-wheel gesture at the top of the page or a downward touch pull at the top of the scroll chain reloads the page.
- Calculate recursive folder sizes and show total size in the item-details dialog.
- Upload multiple local files from the browser, including folders with nested directories. Dropped/selected folder paths are recreated under the
  chosen destination.
- Submit multiple local files or complete folder trees as one upload task. Remote-link import is deliberately one source per task: use one direct
  HTTP(S) file or directory-index URL, Google Drive, YouTube, or magnet at a time. Browser-file batches appear in the tray as queued immediately
  and run sequentially; chunks within the current browser file may transfer concurrently.
- After the server registers the task, the upload dialog closes automatically. The task and its per-item statuses remain in the dashboard tray after
  completion, failure, or cancellation until the user removes that task.
- Track upload/import jobs in the **Upload tray**. Minimize or maximize it, or open the full-screen `/upload-tray` route and return to the dashboard directory that launched it. Ordinary files and ZIP archives are handed directly to the browser's native download manager.
- Cancel an active batch from the tray to abort active browser chunk requests, stop the current backend worker where possible, skip queued items, and
  clean up the uncommitted browser-upload temporary state. The backend locks database finalization against cancellation so an interrupted browser file
  is not saved as a partial database record.
- Remove completed/failed upload tasks individually and clear upload history. Active uploads/imports can be cancelled from the tray.
- Apply optimistic UI updates for single and bulk deletes and item moves, then reconcile with the backend in the background. If a mutation fails, the
  tree is refreshed and an error is shown.
- Import a single remote source per task, including direct HTTP(S) files or public directory indexes, Google Drive files or public folders, YouTube, magnet torrents, .
- Download direct HTTP(S) file URLs, recursively import supported HTTP directory indexes, import Google Drive files, process YouTube URLs, and select individual files from magnet torrents.
- Show YouTube processing stages in the upload tray: downloading video, downloading audio, merging audio/video, and uploading to the selected storage
  provider.
- Track upload batches and individual torrent-file states in a persistent, Redis-backed dashboard tray, including queued, downloading, uploading,
  completed, failed, skipped, and cancelled states where applicable.
- Download stored files and ZIP archives through signed attachment URLs. The browser handles the destination, progress, history, and any pause/resume controls it supports; StoreLimitless does not keep a separate download queue or tray.
- Download one folder, multiple files, multiple folders, or a mixed file/folder selection as a named ZIP archive. Folder paths are preserved, and the
  server streams the ZIP while reading source files from remote storage instead of staging a complete archive on disk. The browser manages the transfer.
- Use dashboard keyboard shortcuts for selection, opening, renaming, trashing, permanent deletion, details, and parent-folder navigation. Mouse and touch
  users can also use context menus, drag selection, long-press selection, and drag-and-drop moves.
- Stream videos directly from their original storage chunks using HTTP byte ranges, with no server-side transcoding or track extraction. The custom player includes playback-speed controls (0.25x–2x), seeking, volume, and fullscreen; on touch devices, double-tapping the left or right side seeks by 10 seconds. Copy the signed stream URL to open the raw video in VLC. Preview PDFs, audio, Markdown, and common text/source formats.
- Use keyboard shortcuts on the upload page to return to the dashboard or trigger the upload/import action.
- Rename and move files and folders, including bulk move operations. The move dialog supports browsing destinations and toggling an already-selected
  destination off.
- Inspect file/folder details such as location, path, type, size, storage backend, timestamps, status, and record ID when those values are available.
- Move files/folders to trash, restore them, or permanently delete trash items.
- Create signed links for streaming or downloading a file.
- Open video files through the original byte-range stream, with a copy-stream-URL action for VLC. Browser playback is limited by supported codecs. Audio uses the browser's audio player; PDFs use the built-in viewer; Markdown uses a safe rendered subset; and common source/config/text extensions display as plain text.
- Stream media and other files over HTTP, including single byte-range requests for seeking.
- Connect through FTP using the same account and virtual directory tree.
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
│   startup/lifecycle, provider selection, chunk transfer,          │ 
│   byte-range streaming, progress, downloads, external binaries    │
│                                                                   │
│ backend/ftp/                                                      │
│   FTP authentication and a virtual filesystem backed by models    │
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

FTP client ── FTP port ──► FTP virtual filesystem ──► same models/transfer flow
```

The optional deployment proxy is a separate service rather than part of the Python process: `backend/storelimitlessbackend/` is a Next.js app that
stores the active Cloudflare Quick Tunnel URL and its update timestamp in Upstash Redis. In `CLOUD` mode, the Python process registers its temporary
HTTPS API tunnel with this service. The browser discovers the current URL through the uncached `GET /api/current-upstream` endpoint. Browser file-chunk
`PUT` requests then go directly to that random Quick Tunnel; upload-job creation, progress, authentication, and other metadata/control requests continue
through the stable API proxy. The proxy does not provide file storage and does not expose the FTP listener.

### Responsibility boundaries

- **`frontend/`** renders the user interface and makes HTTP requests. The browser does not communicate directly with Discord.
- **`backend/server/`** is the application's internal HTTP service. It handles account authentication, folder/file operations, upload sessions,
  public-link validation, and streaming responses.
- **`backend/database/`** owns the PostgreSQL connection, database models, Redis integration, and database export utility.
- **`core/`** coordinates service startup, storage backend selection, transfer routines, supported link downloads, progress reporting, and byte-range
  reads.
- **`backend/ftp/`** exposes the same metadata and transfer functionality through a virtual FTP filesystem instead of a real host directory.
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
│   ├── ftp/
│   │   ├── auth.py                   # FTP authentication and permissions
│   │   ├── handler.py                # FTP command-handler integration
│   │   ├── server.py                 # FTP server thread and lifecycle
│   │   └── filesystem/
│   │       ├── __init__.py
│   │       ├── download.py           # Seekable reader for remote files
│   │       ├── filesystem.py         # Virtual filesystem operations
│   │       ├── upload.py             # Staged FTP upload adapter
│   │       └── utils.py              # FTP path/model helpers
│   ├── server/
│   │   ├── app.py                    # FastAPI application and CORS
│   │   ├── frontend.py               # Packaged SPA and runtime config
│   │   ├── jwt_handler.py            # Bearer-token creation/validation
│   │   ├── security.py               # Password hashes and signed public tokens
│   │   ├── utils.py                  # Input validation helpers
│   │   ├── zip_stream.py             # Streaming ZIP64 archive writer
│   │   └── routers/
│   │       ├── __init__.py            # Router composition
│   │       ├── accounts.py           # Registration, login, metadata
│   │       ├── directories.py        # Directory/file operations, search, trash
│   │       ├── public_routes.py      # Readiness, upload status, stream/download
│   │       ├── uploads.py            # Browser uploads and URL-import jobs
│   │       └── upload_state.py       # Redis upload-session and chunk coordination
│   └── storelimitlessbackend/         # Next.js stable API proxy for CLOUD deployments
│       ├── app/
│       │   ├── api/register/route.ts  # Authenticated tunnel registration
│       │   ├── health/route.ts       # Proxy registry health
│       │   └── page.tsx              # Proxy project's minimal root page
│       ├── proxy.ts                  # Routes API traffic to registered tunnel
│       ├── package.json
│       └── next.config.ts
├── core/
│   ├── config.py                     # Hosting mode, paths, logging, runtime settings
│   ├── storage.py                    # Discord storage interface and bounded local cache
│   ├── main.py                       # Startup, service coordination, shutdown
│   ├── stream.py                     # Remote-part reconstruction and byte ranges
│   ├── transfer.py                   # File and link upload orchestration
│   ├── utils_.py                     # Cache bookkeeping and shared helpers
│   └── utils/
│       ├── __init__.py
│       ├── binaries.py               # Redis, FFmpeg, and Cloudflare helpers
│       ├── discord_.py               # Discord storage backend
│       ├── download_.py              # Public remote-link download dispatcher
│       ├── download_utils.py         # Google Drive, YouTube, and libtorrent helpers
│       ├── http_directory.py         # Recursive public HTTP directory-index importer
│       ├── env.py                    # Credentials/configuration constants
│       ├── progress.py               # Progress tracking and part uploader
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
├── releases/
│   ├── linux/                        # Generated Linux LOCAL/CLOUD executables
│   ├── windows/                      # Generated Windows LOCAL/CLOUD executables
│   └── android/                      # Generated StoreLimitless.apk
├── scripts/
│   └── internal/                     # Desktop, Vercel, and Android build workers
├── build.sh                          # Unified desktop, Vercel, Android, and GitHub release builder
├── requirements.txt                  # Python runtime dependencies
├── storelimitless-backend.spec       # PyInstaller specification
├── LICENSE
└── README.md
```

`data/` is runtime storage in source/development mode. In frozen mode, runtime data is instead placed in the operating system's StoreLimitless
application-data directory. Treat logs, CSV exports, and configuration files as potentially sensitive. The `releases/linux` and
`releases/windows` directories contain generated release variants after a build. The build can also create the separately maintained SDK's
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
- A file's `links` order is significant. Each JSONB entry is `[message_reference, cdn_url_or_null]`, and its position represents the part order used
  during reconstruction. The message reference is durable; a Discord CDN URL is an optional fast path that is refreshed from the message when expired.
- Losing the metadata database can make remote attachments difficult to associate with users and filenames, even if the remote messages still exist.
- Backing up the database is therefore as important as keeping the storage backend content.

Permanent deletion deserves special attention: the current `File.delete()` model method removes the PostgreSQL row and its Redis cache entry. The
supplied implementation does not show a matching deletion of the underlying Discord attachments, so do not assume that permanently deleting a
database record also deletes the Discord attachments. If provider cleanup is required, add and test it explicitly, including failure handling for
partial deletion.

### 2. A user's home directory

Registration creates a default logical directory at `/home`. The dashboard uses `/home` as its internal root, while the FTP filesystem presents that
directory as `/`.

The home directory is not a physical host directory. It is a row in the `directories` table. The FTP filesystem resolves paths back to the
authenticated user's `Directory` and `File` records.

### 3. Storage providers and part size

``core.utils.discord_.Discord` is the sole storage implementation. Upload and download operations use it directly; file metadata does not contain a
storage-provider selector.

The current source uses a maximum part size of **10 MiB** (`10 * 1024 * 1024`). Discord's `MAX_PARALLEL_UPLOADS` controls simultaneous part uploads.
The `links` JSONB array contains one two-element pair for each stored part: the Discord message reference and a nullable CDN URL. The migration
preserves existing message references and initializes CDN URLs to `null`. The streaming code verifies the part count against the recorded file size.
Change the concurrency setting in `core/utils/discord_.py` if you need a different upload policy.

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

At a high level, startup then does the following:

1. Starts a local Redis process if a Redis server is not already responding on `127.0.0.1:6379`.
2. Initializes the asynchronous Redis client and verifies connectivity.
3. Reinitializes the disposable cached-part directory.
5. Creates the FastAPI server on port `8000`.
6. Starts the website on port `5173`. In source/development mode it launches Vite; in a frozen/packaged build it uses the bundled frontend server.
7. Starts the Discord client in a separate thread.
8. Starts the FTP server on port `2121`.
9. Waits until Discord is ready, then prints the service addresses and opens the interactive command prompt.

The app's current startup sequence relies on Discord becoming ready before it announces that the services are available. A bad Discord token,
inaccessible dump channel, missing permissions, or gateway startup failure can therefore prevent the startup sequence from reaching its ready state.

### Runtime prompt

The current `core/main.py` prompt implements these commands:

| Command  | Behavior                                                                  |
|----------|---------------------------------------------------------------------------|
| `server` | Toggle the interactive prompt display while leaving the services running. |
| `exit`   | Shut down the managed services and exit.                                  |

The current prompt is a service-control prompt, not a general file-management shell. File operations are exposed through the web UI and FTP interface.

### Shutdown

The lifecycle code requests HTTP-server shutdown with a short graceful timeout, closes FTP, shuts down the Discord clients, closes Redis,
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
5. The frontend divides each local file into **8 MiB chunks**, sends up to **8 chunks concurrently**, and allows up to **3 total attempts** for each
   chunk before failing the item. The chunk `PUT /public/upload/{job_id}/chunk` requests go directly to the newly discovered random Quick Tunnel, with
   `offset` and `total` query parameters. The dashboard makes one `GET /auth/upload-batches` request every 500 ms while a queue is active;
   that response includes every queue item, current child status, received bytes, storage bytes, speeds, and ETAs. The browser upload worker consumes
   the same in-page snapshot rather than issuing separate per-file status requests or frequent progress PATCHes. Batch creation, queue transitions,
   pause/cancel controls, and account metadata continue through the stable API proxy. In `CLOUD` mode, `cloudflared` defaults to protocol `http2` because it delivered substantially better throughput in the Colab deployment test. Set
   `STORELIMITLESS_CLOUDFLARE_PROTOCOL=auto` or `quic` to override it for a different network; the startup log reports the selected protocol.
6. The backend writes each chunk at its declared byte offset and records received ranges in Redis. The range helper merges overlapping/adjacent ranges
   and tracks the contiguous byte count from offset zero.
7. A producer task waits for incoming bytes while the upload worker passes the growing temporary file through the core upload pipeline. The transfer
   can therefore begin before the complete browser file has finished arriving.
8. The transfer layer splits the file into 10 MiB parts, uploads them to Discord, and collects their message/CDN references. Browser-file metadata is saved
   only after the complete transfer succeeds and the worker acquires the same finalization lock used by cancellation.
9. The frontend waits for the active item to reach a terminal state through the same batch snapshot; it does not issue a separate
   `GET /auth/upload-jobs/{job_id}/status` poll.
10. The dashboard polls `GET /auth/upload-batches` every 500 ms while a queue is active. The backend includes the current child status and byte
    counters in that response, including bytes arriving inside unfinished chunk requests. This single snapshot drives the upload tray and wakes the
    browser worker when an item completes. The affected directory is refreshed after the whole batch reaches a terminal state.

The pending upload/session data has an approximately one-hour Redis TTL in the current implementation. Job metadata and the per-user job index are
maintained separately so that the dashboard tray can discover jobs from another browser/device. The chunk receiver also detects interrupted/missing
temporary files and reports a restart-required failure rather than silently treating the incomplete file as complete.

Temporary browser upload files are stored beneath `TRANSFER_PATH` in a per-user/job layout. In source mode this is under `data/transfer/`, the runtime
scratch space whose staging folders are isolated and cleaned asynchronously when the application shuts down.

### Discord message and CDN references

Each stored chunk is represented by one ordered `File.links` pair: the Discord message reference plus an optional CDN attachment URL.

- **Discord:** each successful upload returns the Discord message ID and the attachment's current `url` from the same message response. The upload pipeline
  keeps the pair together by chunk index and saves the complete ordered link list with the file metadata. Downloads try the saved CDN URL first; when it has
  expired, StoreLimitless fetches the Discord message by ID, downloads from the newly returned attachment URL, and persists that refreshed URL beside the
  original message reference.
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
- **HTTP directory indexes** are detected on trailing-slash HTTP(S) URLs. Standard HTML indexes are crawled through same-origin file and subdirectory links. Bhadoo GDIndex folders are opened in a headless Chromium browser so the site's own JavaScript can render its real file rows and signed `download.aspx` links; StoreLimitless then extracts filenames and displayed sizes from the rendered DOM. The resulting list is shown in the same file-selection picker as torrent imports. Each selected file uses the growing-file HTTP downloader: storage upload starts as each 10 MiB part (10 MiB by default) is written to staging, while the HTTP response is still downloading. Directory workers remain bounded, and the tray tracks both transfer stages independently. Bhadoo and standard-index imports preserve nested directories and are limited to 200 listing pages and 1,000 files. Linux and Windows server builds include the Playwright Python runtime and automatically download the matching Chromium browser into the current user's StoreLimitless cache on first server startup; no separate Playwright or Chromium installation command is required. Android uses its native System WebView to execute Bhadoo's listing JavaScript and pagination, then passes the rendered DOM into the shared Python parser and folder-import pipeline; the APK does not bundle Playwright or desktop Chromium.
- **YouTube links** (`youtube.com`, its subdomains, and `youtu.be`) use `yt-dlp` and FFmpeg to download/process media. The downloader resolves a
  stable media filename from metadata/output paths and publishes separate progress phases for video download, audio download, audio/video merging, and
  storage upload. Merging does not necessarily have a meaningful percentage.
- **Magnet links** (`magnet:?xt=urn:btih:...` or `magnet:?xt=urn:btmh:...`) use the `libtorrent` engine. A single magnet task can import several
  selected files from the same torrent. Progress reports peer discovery, metadata retrieval, downloading, and file-level upload progress.
