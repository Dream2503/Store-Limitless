# Website watch parties

## User workflow

On the cloud website, open a private video, open its three-dot menu, and select **Invite**. Enter the exact username of an existing StoreLimitless account. The creator becomes the host and enters a room at the video's current position, initially paused. The room can be reopened from the dashboard notification bell.

The recipient's dashboard shows an invitation containing the host username and filename. Clicking it requests admission and shows a waiting screen. The host sees a join request in the room's chat history with **Approve** and **Decline** actions. Approved participants receive the synchronized player and group chat. Declined participants never receive a stream ticket. The host can invite additional users and end the room for everyone.

Only the host can change play/pause, seek position, or playback rate for the group. Guests retain local volume, track selection, captions, and fullscreen. A browser that blocks autoplay shows an explicit Enable synchronized playback button; it only starts local playback while the host is playing. Guest playback is periodically reconciled to the host position. No explicit participant-count limit is enforced. Actual simultaneous capacity and synchronization delay depend on the Colab host, database, Cloudflare tunnel, Discord bandwidth, and device/browser decoding support. This is synchronized viewing and chat, not screen sharing or frame-perfect conferencing.

The native Android app is outside this rollout. Desktop and mobile web browsers use the same responsive room page; local browser development is also supported. The dashboard website header now has the notification bell, clipboard, and three-dot settings menu containing theme and hard refresh. Android retains its prior header.

## Deployment

Pull the same current main commit into the Colab backend and restart the existing cloud backend launcher. PostgreSQL creates watch_rooms, watch_members and watch_messages on startup. Existing files and auth sessions are preserved. The room uses the existing immutable file public_slug internally, rather than a numeric ID that may be reassigned by the maintenance backup. No new environment keys, provider, Python dependency or npm dependency is required.

Build/lint the frontend before deployment: from the repository root, run (cd frontend && npm run lint && npm run build). When ready to publish only the website, run bash scripts/internal/build-vercel.sh frontend. That is an actual production deployment command; do not run it merely to test syntax. The stable API proxy continues to discover the current Colab tunnel. Ordinary API and media requests use the direct tunnel. No API proxy changes are required for this feature.

## Architecture and authorization

- Authenticated /auth/watch-parties routes create rooms, list notifications, invite, request admission, decide, read snapshots, publish host playback, send messages and end rooms.
- PostgreSQL is authoritative for room status, membership, playback and chat. Mutations serialize on a room row lock. Client-supplied room/message UUIDs make create and chat retries idempotent. Chat reads use an increasing message cursor.
- Pending or declined users receive only room identity/status. Approved viewers receive a signed watch-only stream ticket, scoped to the room and login session. Each new GET/HEAD range request validates the session, approval, room lifetime and active owner file before resolving the existing cache-backed File and range streaming implementation. The ticket is not a permanent public share ID; the normal download/metadata/share endpoints do not accept it. As with other bearer media URLs, anyone obtaining a valid ticket could use it until authorization expires or is revoked; this is not DRM. Already buffered bytes cannot be revoked.
- Browser rooms poll snapshots once per second and dashboard notifications every four seconds. Host updates are sent immediately on playback events and sampled every 1.5 seconds, with at most one in-flight update per host page. A disconnected host's timeline stops advancing after a 12-second lease. Guests pause on stale or failed room synchronization. Rooms expire after 24 hours or when explicitly ended.
- The backup script continues to reject unknown foreign keys that reference numeric file/directory IDs, while allowing the watch room's FK to the stable file slug. The existing metadata-cache rebuild policy is unchanged.

## Validation and two-user smoke check

Development validation: 75 API/authorization assertions passed with the new router on a temporary SQLite-backed compatibility fixture (not real PostgreSQL); PyJWT, test session and file-cache boundaries were substituted for local production dependencies. Sixteen simulated media/event assertions passed against the exact playback hook. The new router compiled, and the new room page, invite dialog, dashboard header and API helper passed syntax parsing. Full Vite lint/build, the actual PostgreSQL schema migration, and real Colab/Discord streaming have not been exercised in the coding environment.

Use two separate browser profiles or a normal and private window; sign into two existing accounts. Open a private MP4 on the host, invite the other account, inspect its bell, request admission, and verify that the host gets the request. First try declining a request, then create a new room and approve. Verify play/pause and both directions of seek, chat from both accounts, guest controls, reconnect, a third guest, and room end. Try the recipient's room URL from an uninvited account and confirm access is denied. Test MKV and mobile web separately; existing browser codec limitations still apply. Do not publish any credential-bearing Android APK to test this feature.
