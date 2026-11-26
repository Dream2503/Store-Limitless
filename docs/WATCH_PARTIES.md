# Website watch parties

## User workflow

On the cloud website, open a private video, open its three-dot menu, and select **Invite**. Enter the exact username of an existing StoreLimitless account. The creator becomes the host and enters a room at the video's current position, initially paused. The room can be reopened from the dashboard notification bell.

The recipient's dashboard shows an invitation containing the host username and filename. Clicking it requests admission and shows a waiting screen. The host sees a join request in the room's chat history with **Approve** and **Decline** actions. Approved participants receive the synchronized player and group chat. Declined participants never receive a stream ticket. The host can invite additional users and end the room for everyone using the themed confirmation dialog. Clicking Cancel leaves the room running. A confirmed end revokes room access for all participants.

Only the host can change play/pause, seek position, or playback rate for the group. Guests retain only local mute/unmute and fullscreen. The host's audio, video and subtitle track selections are synchronized to every guest; unsupported host tracks are reported on that guest's device. A browser that blocks autoplay shows an explicit Enable synchronized playback button; it only starts local playback while the host is playing. Guest playback targets a small two-second delay behind the host. After initial alignment, explicit host seek IDs trigger immediate realignment. Ordinary drift is corrected with small playback-rate changes and occasional buffered-only seeks; low-buffer guests are not repeatedly moved into unbuffered ranges. Chat records each participant's actual arrival and departure, and the header counts online participants. A viewer can leave without losing their approval and return from the notification bell. No explicit participant-count limit is enforced. Actual simultaneous capacity and synchronization delay depend on the Colab host, database, Cloudflare tunnel, Discord bandwidth, and device/browser decoding support. This is synchronized viewing and chat, not screen sharing or frame-perfect conferencing.

The native Android app is outside this rollout. Desktop and mobile web browsers use the same responsive room page; local browser development is also supported. The dashboard website header now has the notification bell, clipboard, and three-dot settings menu containing theme and hard refresh. Android retains its prior header.

## Deployment

Pull current main into the Colab backend and restart the existing cloud backend launcher. Watch Party now uses the already-initialized asynchronous Redis client at redis://localhost:6379. PostgreSQL schema initialization no longer creates or modifies any watch-party table. No frontend change, new environment key or dependency is required.

### Remove obsolete PostgreSQL tables

End any active watch parties and stop the old backend before upgrading. Start the new backend and verify a new Redis-backed room can be created. Existing SQL-backed rooms, chat history and invitations are not migrated; they cannot be reopened with the new implementation. Then, if you no longer need their history, run the following in your PostgreSQL SQL editor. This operation is manual and destructive to watch-party data only.

```sql
BEGIN;
DROP TABLE IF EXISTS public.watch_presence;
DROP TABLE IF EXISTS public.watch_messages;
DROP TABLE IF EXISTS public.watch_members;
DROP TABLE IF EXISTS public.watch_rooms;
COMMIT;
```

Do not use CASCADE, truncate the existing account/file tables, or flush Redis. If a dependency prevents the drop, inspect it before proceeding. Users, directories, files, authentication sessions, Discord attachments and metadata caches are unchanged. The room still references the existing immutable file public_slug, rather than a numeric ID that may be reassigned during maintenance.

Build/lint the frontend before deployment: from the repository root, run (cd frontend && npm run lint && npm run build). When ready to publish only the website, run bash scripts/internal/build-vercel.sh frontend. That is an actual production deployment command; do not run it merely to test syntax. The stable API proxy continues to discover the current Colab tunnel. Ordinary API and media requests use the direct tunnel. No API proxy changes are required for this feature.

## Architecture and authorization

- Authenticated /auth/watch-parties routes create rooms, list notifications, invite, request admission, decide, read snapshots, publish host playback, send messages, leave a room tab and end rooms.
- Redis is authoritative for all temporary room state, membership, playback, chat and notification indexes. Room mutations use WATCH/MULTI/EXEC with bounded conflict retries; room state, message sequence, chat deduplication and index updates are committed together. Chat history is kept separately in public and host-only sorted sets, with increasing message IDs and paginated reads. The per-room generation UUID prevents a ticket from a lost or ended room from accessing a recreated room.
- Keys live in the separate watchparty:v1: namespace: room JSON, generation-scoped message and chat-ID keys, and per-user inbox sorted sets. Room data expires 24 hours after creation (not extended by activity). Ending a room removes its inbox entries and message/deduplication keys; the ended-room record remains until expiry. Inbox indexes also expire and are pruned during reads. Redis restart/eviction can lose rooms, depending on persistence and memory policy; no durable file metadata depends on these keys. Storage errors return a retryable 503 rather than falling back to obsolete SQL tables.
- PostgreSQL still performs existing read-only account/session and active-file ownership checks. No collaboration data is written there. The browser still uses the authenticated HTTP API; Redis is not exposed directly to guests. REST paths, payloads, media delivery and synchronization intervals are unchanged.
- Pending or declined users receive only room identity/status. Approved viewers receive a signed watch-only stream ticket, scoped to the room and login session. Each new GET/HEAD range request validates the session, approval, room lifetime and active owner file before resolving the existing cache-backed File and range streaming implementation. The ticket is not a permanent public share ID; the normal download/metadata/share endpoints do not accept it. As with other bearer media URLs, anyone obtaining a valid ticket could use it until authorization expires or is revoked; this is not DRM. Already buffered bytes cannot be revoked.
- Browser rooms poll snapshots once per second and dashboard notifications every four seconds. Host updates are sent immediately on playback events and sampled every 1.5 seconds, with at most one in-flight update per host page. A disconnected host's timeline stops advancing after a 12-second lease. Guests tolerate short polling failures and pause on stale synchronization. The guest MKV buffer goal is 30 seconds; startup waits for available media. Rooms expire after 24 hours or when explicitly ended.
- Approved viewers include a per-tab UUID in their existing snapshot polls. Presence changes and system messages use the same Redis transaction guard; heartbeats write at most once every ten seconds per active tab while the browser continues polling every second. Leaving a route or closing a page sends a best-effort authenticated keepalive request. If delivery fails or a browser stops polling, a 90-second lease detects the departure on the next room snapshot. The last active tab of each account triggers one departure message; a returning approved viewer triggers a join message. Closed-tab tombstones prevent late requests from resurrecting a departed tab. Approval and stream permissions remain unchanged by departure. Update both frontend and backend for presence support.
- The backup script and existing metadata-cache rebuild policy are unchanged. There are no watch-party foreign keys in PostgreSQL after manual cleanup.

## Validation and two-user smoke check

Development validation: 75 API/authorization assertions passed with the new router on a temporary SQLite-backed compatibility fixture (not real PostgreSQL); PyJWT, test session and file-cache boundaries were substituted for local production dependencies. Sixteen simulated media/event assertions passed against the exact playback hook. The new router compiled, and the new room page, invite dialog, dashboard header and API helper passed syntax parsing. Full Vite lint/build, the actual PostgreSQL schema migration, and real Colab/Discord streaming have not been exercised in the coding environment.

Use two separate browser profiles or a normal and private window; sign into two existing accounts. Open a private MP4 on the host, invite the other account, inspect its bell, request admission, and verify that the host gets the request. First try declining a request, then create a new room and approve. Verify play/pause and both directions of seek, chat from both accounts, guest controls, reconnect, a third guest, and room end. Try the recipient's room URL from an uninvited account and confirm access is denied. Test MKV and mobile web separately; existing browser codec limitations still apply. Do not publish any credential-bearing Android APK to test this feature.

Presence update validation: 130 total assertions passed against the actual router with the existing isolated SQLite compatibility adapter and test dependencies, including departure deduplication, multi-tab behavior, heartbeat expiry, rejoin, and cross-account isolation. Both changed JavaScript/JSX sources passed TypeScript parser syntax checks. Live PostgreSQL migration and browser dialog interactions remain to be verified. For a manual check, leave via Back to files, reopen from the bell, close a second viewer tab while the first remains open, then disconnect the final tab and wait for the lease to expire. On the host, verify Cancel and End room in the themed modal.

## Guest playback stability and restricted controls

The host alone sets timeline, playback rate, audio/video tracks and subtitles (including off). Guests have mute/unmute and fullscreen only, with a browser autoplay permission action and reconnect action if needed. Track matching prefers stable Matroska source IDs, then matching engine IDs or unambiguous descriptors; repeat selection attempts are throttled. A guest cannot modify shared playback through the authenticated API. Codec/track availability still depends on each browser. No transcoding is introduced.

Playback updates distinguish explicit seeks from periodic samples and host stalls. Guest drift correction uses a 2-second intentional delay during playback, up to 5% speed correction, at least 3 seconds of available buffer for ordinary startup (or remaining media), and a 15-second cooldown on large buffered-only corrections. Initial alignment and explicit host seeks can request unbuffered ranges. A slow connection may fall further behind rather than continually flush its buffer. This does not guarantee smooth playback if available throughput is below the source bitrate. The room fields are now stored in Redis; update and restart the backend to activate the Redis migration.

The shared video player also sizes captions according to the contained video dimensions, positions default cues near the bottom with clearance for the visible controls, and preserves explicit authored cue positions. Native caption overlay uses the same adaptive layout when the APK is rebuilt. Mobile web opens the dashboard sidebar with a rightward swipe; the existing native Android leftward gesture remains unchanged.

Validation: 143 isolated API assertions with SQLite compatibility and test dependencies, 26 simulated media/track checks, 16 subtitle/layout/control assertions, and 16 simulated dashboard gesture checks passed. Actual PostgreSQL migration, complete frontend lint/build, real browser rendering and two-user Colab streaming under constrained bandwidth remain unverified.

## Redis migration validation

175 isolated API and storage assertions passed against the exact new router and store using a transactional in-memory Redis protocol adapter and a temporary SQLite fixture containing only users, auth_sessions, directories and files. Checks covered concurrent writes, WATCH conflict retries, chat deduplication and pagination, host-only history isolation, fixed TTLs, participant presence, notification cleanup, Redis outage/recovery, stable file identity and ticket rejection after room recreation. Both Python files compiled. A real Redis server, actual PostgreSQL and the live two-user Colab environment were unavailable; those integration checks remain pending. No database tables were dropped and no deployment was performed during development.
