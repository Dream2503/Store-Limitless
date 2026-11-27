"""Authenticated cloud watch parties. Redis stores all temporary collaboration state."""
from __future__ import annotations

import asyncio
import json
from asyncio import to_thread
from time import monotonic
from math import isfinite
from typing import Literal

from time import time
from uuid import UUID

from fastapi import APIRouter, Depends, HTTPException, Query, WebSocket, WebSocketDisconnect
from jose import JWTError, jwt
from pydantic import BaseModel, Field, ValidationError
from redis.exceptions import RedisError
from backend.database.redis_server import Redis

from backend.database.connection import POOL
from backend.database import watch_party_store as store
from backend.database.models import File
from backend.server.jwt_handler import OAuth2_scheme, get_current_username, get_session_hash, session_is_active
from core.config import IS_ANDROID
from core.utils import get_file_mime_type
from core.utils.env import SECRET_KEY

router = APIRouter(prefix="/watch-parties")
HOST_LEASE = 12.0
GUEST_LEASE = 90.0


class Invite(BaseModel):
    username: str = Field(min_length=1, max_length=32)


class CreateParty(Invite):
    room_id: UUID
    file_id: int = Field(gt=0)
    position: float = Field(default=0, ge=0, le=10000000)


class Decision(BaseModel):
    approve: bool


class Presence(BaseModel):
    presence_id: UUID


class Chat(BaseModel):
    message_id: UUID
    text: str = Field(min_length=1, max_length=2000)


class PartyTrack(BaseModel):
    id: str = Field(max_length=256)
    engine_id: str | None = Field(default=None, max_length=256)
    language: str = Field(default="", max_length=128)
    codec: str = Field(default="", max_length=256)
    label: str = Field(default="", max_length=512)


class Playback(BaseModel):
    position: float = Field(ge=0, le=10000000)
    playing: bool
    rate: float = Field(ge=0.25, le=2)
    seek_id: UUID | None = None
    buffering: bool = False
    tracks: dict[Literal['audio', 'video', 'text'], PartyTrack | None] | None = None


async def website_user(username: str = Depends(get_current_username)) -> str:
    if IS_ANDROID:
        raise HTTPException(404, "Watch parties are available on the website.")
    return username


def fail(status, detail):
    raise HTTPException(status, detail)


def active_file(connection, room):
    # Stable slugs survive the existing offline numeric-ID compaction routine.
    # This identifier is never returned to invited or approved viewers.
    by_slug = "file_slug" in room
    row = connection.execute(
        """SELECT f.id,f.public_slug,f.name,f.type FROM files f JOIN directories d ON d.id=f.directory_id
           WHERE """ + ("f.public_slug=%s" if by_slug else "f.id=%s") +
        """ AND f.username=%s AND f.deleted_at IS NULL
           AND d.username=f.username AND d.deleted_at IS NULL""",
        (room["file_slug"] if by_slug else room["file_id"], room["owner"]),
    ).fetchone()
    if not row:
        fail(410, "The shared video is no longer available.")
    return row


def authorize(room, username, *, owner_only=False, approved=False, generation=None):
    if room is None or (generation is not None and room["generation"] != generation):
        fail(404, "Watch party not found or expired.")
    status = "owner" if room["owner"] == username else room["members"].get(username)
    if status is None:
        fail(404, "Watch party not found.")
    if owner_only and status != "owner":
        fail(403, "Only the host can do that.")
    if room["ended"] or room["expiry"] <= time():
        fail(410, "This watch party has ended.")
    if approved and status not in ("owner", "approved"):
        fail(403, "Host approval is required.")
    return status


def read_file(room):
    with POOL.connection() as c:
        return active_file(c, room)


def check_invitee(room, username):
    username = username.strip()
    if username == room["owner"]:
        fail(400, "You cannot invite yourself.")
    with POOL.connection() as c:
        if not c.execute("SELECT 1 FROM users WHERE username=%s", (username,)).fetchone():
            fail(404, "Username not found.")
    return username


async def checked_room(room_id, username, *, owner_only=False, approved=False):
    room = await store.get_room(room_id)
    status = authorize(room, username, owner_only=owner_only, approved=approved)
    file = await to_thread(read_file, room)
    return room, status, file


def invite_user(change, username):
    room = change.room
    if username in room["members"]:
        return False
    room["members"][username] = "invited"
    change.index_add.add(username)
    change.message(f"Successfully invited {username}.")
    return True


def guest_present(room, username):
    return any(tab["present"] for tab in room["presence"].get(username, {}).values())


def expire_presence(change, now):
    room = change.room
    for username, tabs in room["presence"].items():
        expired = False
        for tab in tabs.values():
            if tab["present"] and tab["last_seen"] <= now - GUEST_LEASE:
                tab["present"] = False
                change.dirty = expired = True
        if expired and not guest_present(room, username):
            change.message(f"{username} left the watch party.")


def touch_presence(change, username, presence_id, now):
    room = change.room
    tabs = room["presence"].setdefault(username, {})
    key = str(presence_id)
    tab = tabs.get(key)
    if tab and tab["closed"]:
        return
    was_present = guest_present(room, username)
    # A 10s write interval is comfortably within the 90s lease. Ordinary
    # one-second snapshots need not contend with each host playback write.
    if not tab or not tab["present"] or now - tab["last_seen"] >= 10:
        tabs[key] = {"last_seen": now, "present": True, "closed": False}
        change.dirty = True
        if not was_present:
            change.message(f"{username} joined the watch party.")


@router.post("")
async def create_party(body: CreateParty, username: str = Depends(website_user)):
    if not isfinite(body.position):
        fail(400, "Invalid playback position.")
    file = await to_thread(read_file, {"file_id": body.file_id, "owner": username})
    if not get_file_mime_type(file["name"], file["type"]).startswith("video/"):
        fail(400, "Only videos can be used in watch parties.")
    target = await to_thread(check_invitee, {"owner": username}, body.username)
    initial = store.new_room(body.room_id, username, file["public_slug"], body.position)

    def create(change):
        authorize(change.room, username, owner_only=True)
        if change.room["file_slug"] != file["public_slug"]:
            fail(409, "Room identifier already in use.")
        if change.created:
            change.index_add.add(username)
        invite_user(change, target)

    await store.mutate(body.room_id, create, initial=initial)
    return {"room_id": str(body.room_id)}


def notification_files(rooms):
    if not rooms:
        return {}
    with POOL.connection() as c:
        rows = c.execute(
            """SELECT f.public_slug,f.username,f.name FROM files f JOIN directories d ON d.id=f.directory_id
               WHERE f.public_slug=ANY(%s) AND f.deleted_at IS NULL
               AND d.username=f.username AND d.deleted_at IS NULL""",
            ([room["file_slug"] for room in rooms],),
        ).fetchall()
    return {(row["username"], row["public_slug"]): row["name"] for row in rows}


@router.get("/notifications")
async def notifications(username: str = Depends(website_user)):
    rooms = await store.notification_rooms(username)
    files = await to_thread(notification_files, rooms)
    items = []
    for room in rooms:
        filename = files.get((room["owner"], room["file_slug"]))
        if filename is not None:
            items.append({"room_id": room["id"], "owner": room["owner"], "filename": filename,
                          "status": "owner" if room["owner"] == username else room["members"][username]})
    return {"items": items}


@router.post("/{room_id}/invite")
async def invite(room_id: UUID, body: Invite, username: str = Depends(website_user)):
    room, _, _ = await checked_room(room_id, username, owner_only=True)
    target = await to_thread(check_invitee, room, body.username)

    def change_room(change):
        authorize(change.room, username, owner_only=True, generation=room["generation"])
        return invite_user(change, target)

    _, created = await store.mutate(room_id, change_room)
    return {"invited": created}


@router.post("/{room_id}/join")
async def request_join(room_id: UUID, username: str = Depends(website_user)):
    room, _, _ = await checked_room(room_id, username)

    def join(change):
        status = authorize(change.room, username, generation=room["generation"])
        if status == "invited":
            change.room["members"][username] = "pending"
            change.message(f"{username} requested to join.", target=change.room["owner"])
            status = "pending"
        return status

    _, status = await store.mutate(room_id, join)
    return {"status": status}


@router.post("/{room_id}/members/{member}")
async def decide(room_id: UUID, member: str, body: Decision, username: str = Depends(website_user)):
    room, _, _ = await checked_room(room_id, username, owner_only=True)
    status = "approved" if body.approve else "declined"

    def decision(change):
        authorize(change.room, username, owner_only=True, generation=room["generation"])
        existing = change.room["members"].get(member)
        if existing == "pending":
            change.room["members"][member] = status
            change.message(f"{member} was approved to join." if body.approve else f"Declined {member}.",
                           target=None if body.approve else username)
        elif existing != status:
            fail(409, "This join request is no longer pending.")

    await store.mutate(room_id, decision)
    return {"status": status}


def playback_snapshot(room, now):
    elapsed = max(0, now - float(room["stamp"]))
    playing = bool(room["playing"])
    return {"position": float(room["position"]) + (min(elapsed, HOST_LEASE) * float(room["rate"]) if playing else 0),
            "playing": playing and elapsed < HOST_LEASE, "rate": float(room["rate"]),
            "revision": room["revision"], "host_online": elapsed < HOST_LEASE,
            "seek_id": room["seek_id"], "buffering": bool(room["buffering"]), "tracks": room["tracks"]}


def stream_ticket(room, username, session_id):
    return "watch-" + jwt.encode(
        {"purpose": "watch-stream", "room": room["id"], "generation": room["generation"], "viewer": username,
         "session": session_id, "exp": int(room["expiry"])},
        SECRET_KEY, algorithm="HS256",
    )


@router.get("/{room_id}")
async def snapshot(room_id: UUID, after: int = Query(0, ge=0), username: str = Depends(website_user),
                   token: str = Depends(OAuth2_scheme), presence_id: UUID | None = None):
    return await room_snapshot(room_id, after, username, token, presence_id)


async def room_snapshot(room_id, after, username, token, presence_id, generation=None):
    room, _, file = await checked_room(room_id, username)
    authorize(room, username, generation=generation)

    def presence(change):
        status = authorize(change.room, username, generation=room["generation"])
        if status in ("owner", "approved"):
            now = time()
            expire_presence(change, now)
            if status == "approved" and presence_id is not None:
                touch_presence(change, username, presence_id, now)
        return status

    room, status = await store.mutate(room_id, presence)
    result = {"room_id": room["id"], "owner": room["owner"], "username": username,
              "filename": file["name"], "status": status}
    if status not in ("owner", "approved"):
        return result
    result["members"] = [{"username": member, "status": state, "online": guest_present(room, member)}
                         for member, state in sorted(room["members"].items())
                         if status == "owner" or state == "approved"]
    result["messages"] = await store.messages_after(room, username, after)
    result["state"] = playback_snapshot(room, time())
    result["stream_token"] = stream_ticket(room, username, get_session_hash(token))
    return result


@router.post("/{room_id}/leave")
async def leave_party(room_id: UUID, body: Presence, username: str = Depends(website_user)):
    return await remove_presence(room_id, body, username)


async def remove_presence(room_id, body, username, generation=None):
    def leave(change):
        room = change.room
        status = authorize(room, username, generation=generation)
        if status != "approved":
            return
        now = time()
        expire_presence(change, now)
        was_present = guest_present(room, username)
        tabs = room["presence"].setdefault(username, {})
        key = str(body.presence_id)
        if tabs.get(key, {}).get("closed"):
            return
        tabs[key] = {"last_seen": now, "present": False, "closed": True}
        change.dirty = True
        if was_present and not guest_present(room, username):
            change.message(f"{username} left the watch party.")

    await store.mutate(room_id, leave)
    return {"ok": True}


@router.put("/{room_id}/playback")
async def set_playback(room_id: UUID, body: Playback, username: str = Depends(website_user)):
    room, _, _ = await checked_room(room_id, username, owner_only=True)
    return await write_playback(room_id, body, username, room["generation"])


async def write_playback(room_id, body, username, generation):
    if not isfinite(body.position) or not isfinite(body.rate):
        fail(400, "Invalid playback state.")

    def playback(change):
        current = change.room
        authorize(current, username, owner_only=True, generation=generation)
        current.update(position=body.position, playing=body.playing and not body.buffering,
                       rate=body.rate, buffering=body.buffering, stamp=time(), revision=current["revision"] + 1)
        if body.seek_id is not None:
            current["seek_id"] = str(body.seek_id)
        if body.tracks is not None:
            current["tracks"] = {kind: track.model_dump() if track else None for kind, track in body.tracks.items()}
        change.dirty = True

    await store.mutate(room_id, playback, event="playback")
    return {"ok": True}


@router.post("/{room_id}/chat")
async def chat(room_id: UUID, body: Chat, username: str = Depends(website_user)):
    message = body.text.strip()
    if not message:
        fail(400, "Message cannot be empty.")
    room, _, _ = await checked_room(room_id, username, approved=True)

    def send(change):
        authorize(change.room, username, approved=True, generation=room["generation"])
        if not change.duplicate:
            change.message(message, sender=username)
            change.record_chat = True

    await store.mutate(room_id, send, chat_id=store.encode([username, str(body.message_id)]))
    return {"ok": True}


@router.post("/{room_id}/end")
async def end_party(room_id: UUID, username: str = Depends(website_user)):
    def end(change):
        room = change.room
        authorize(room, username, owner_only=True)
        room.update(ended=True, playing=False)
        change.index_remove.update([room["owner"], *room["members"]])
        change.clear_messages = True
        change.dirty = True

    await store.mutate(room_id, end)
    return {"ok": True}



# WebSocket messages are deliberately small. Media remains on HTTP Range.
WS_AUTH_TIMEOUT = 8
WS_SEND_TIMEOUT = 5
WS_HEARTBEAT = 5
WS_RECONCILE = 20
WS_MAX_MESSAGE = 16384


async def socket_send(socket, data):
    await asyncio.wait_for(socket.send_json(data), timeout=WS_SEND_TIMEOUT)


async def socket_receive(socket):
    message = await socket.receive()
    if message["type"] == "websocket.disconnect":
        raise WebSocketDisconnect(message.get("code", 1000))
    text = message.get("text")
    if not isinstance(text, str):
        fail(400, "Only JSON text messages are supported.")
    if len(text.encode("utf-8")) > WS_MAX_MESSAGE:
        fail(413, "Watch party message is too large.")
    try:
        data = json.loads(text)
    except (ValueError, TypeError):
        fail(400, "Invalid watch party message.")
    if not isinstance(data, dict):
        fail(400, "Invalid watch party message.")
    return data


async def socket_auth(socket):
    if IS_ANDROID:
        fail(404, "Watch party requires the hosted backend.")
    data = await asyncio.wait_for(socket_receive(socket), timeout=WS_AUTH_TIMEOUT)
    token = data.get("token")
    if data.get("type") != "auth" or not isinstance(token, str) or len(token) > 8192:
        fail(401, "Authentication is required.")
    username = await get_current_username(token)
    return data, token, username


async def subscribe_ready(pubsub, channel):
    # Wait for the subscription acknowledgement before reading the initial
    # snapshot; otherwise a mutation between read and subscribe can disappear.
    await pubsub.subscribe(channel)
    async def wait_ack():
        while True:
            event = await pubsub.get_message(ignore_subscribe_messages=False, timeout=1)
            if event and event["type"] == "subscribe":
                return
    await asyncio.wait_for(wait_ack(), timeout=WS_AUTH_TIMEOUT)


async def next_invalidation(pubsub):
    # Redis blocks waiting for the next published event; no HTTP snapshot polling.
    while True:
        event = await pubsub.get_message(ignore_subscribe_messages=True, timeout=None)
        if event and event["type"] == "message":
            return event["data"]


async def socket_loop(socket, pubsub, on_message, on_event, on_check):
    """One writer per connection, bounded sends, no unbounded application queue."""
    read_task = asyncio.create_task(socket_receive(socket))
    event_task = asyncio.create_task(next_invalidation(pubsub))
    deadline = monotonic() + WS_HEARTBEAT
    try:
        while True:
            done, _ = await asyncio.wait((read_task, event_task), timeout=max(0, deadline - monotonic()),
                                         return_when=asyncio.FIRST_COMPLETED)
            if read_task in done:
                data = read_task.result()
                await on_message(data)
                read_task = asyncio.create_task(socket_receive(socket))
            if event_task in done:
                event = event_task.result()
                # Drain a bounded burst, collapsing superseded timeline updates.
                # A structural change takes priority over playback-only updates.
                for _ in range(31):
                    extra = await pubsub.get_message(ignore_subscribe_messages=True, timeout=0)
                    if not extra:
                        break
                    if extra["type"] == "message" and extra["data"] != "playback":
                        event = extra["data"]
                await on_event(event)
                event_task = asyncio.create_task(next_invalidation(pubsub))
            if monotonic() >= deadline:
                await on_check()
                deadline = monotonic() + WS_HEARTBEAT
    finally:
        for task in (read_task, event_task):
            task.cancel()
        await asyncio.gather(read_task, event_task, return_exceptions=True)


async def socket_failure(socket, error):
    if isinstance(error, HTTPException):
        code, detail = error.status_code, str(error.detail)
    elif isinstance(error, ValidationError):
        code, detail = 422, "Invalid watch party message."
    else:
        code, detail = 503, "Watch party connection interrupted. Reconnecting."
    try:
        await socket_send(socket, {"type": "error", "status": code, "detail": detail})
        await asyncio.wait_for(socket.close(code=4000 + code if code in (400, 401, 403, 404, 410, 413, 422) else 1013),
                               timeout=WS_SEND_TIMEOUT)
    except (WebSocketDisconnect, RuntimeError, OSError, asyncio.TimeoutError):
        pass


@router.websocket("/ws/notifications")
async def notifications_socket(socket: WebSocket):
    await socket.accept()
    try:
        _, token, username = await socket_auth(socket)
        async with Redis.redis.pubsub() as pubsub:
            await subscribe_ready(pubsub, store.inbox_channel(username))
            async def send_notifications():
                await socket_send(socket, {"type": "notifications", **await notifications(username)})
            await send_notifications()
            last_full = monotonic()

            async def on_message(data):
                if data.get("type") != "ping":
                    fail(422, "Unsupported notification message.")
                await socket_send(socket, {"type": "pong", "id": data.get("id")})

            async def on_event(_):
                nonlocal last_full
                await get_current_username(token)
                await send_notifications()
                last_full = monotonic()

            async def on_check():
                nonlocal last_full
                await get_current_username(token)
                # Pub/Sub is not durable. Reconcile infrequently on the server
                # to recover missed events, file deletion and room expiry.
                if monotonic() - last_full >= WS_RECONCILE:
                    await send_notifications()
                    last_full = monotonic()

            await socket_loop(socket, pubsub, on_message, on_event, on_check)
    except WebSocketDisconnect:
        pass
    except (HTTPException, ValidationError, RedisError, asyncio.TimeoutError, OSError, RuntimeError) as error:
        await socket_failure(socket, error)


@router.websocket("/ws/{room_id}")
async def room_socket(socket: WebSocket, room_id: UUID):
    await socket.accept()
    username = None
    presence_id = None
    generation = None
    try:
        auth, token, username = await socket_auth(socket)
        try:
            presence_id = UUID(str(auth.get("presence_id")))
            cursor = auth.get("after", 0)
            if type(cursor) is not int or not 0 <= cursor <= 2**53 - 1:
                raise ValueError()
        except (ValueError, TypeError):
            fail(422, "Invalid room connection parameters.")
        room, _, _ = await checked_room(room_id, username)
        generation = room["generation"]
        async with Redis.redis.pubsub() as pubsub:
            await subscribe_ready(pubsub, store.room_channel(room_id))
            await request_join(room_id, username)
            last_full = 0.0

            async def full_snapshot():
                nonlocal cursor, last_full
                current = await store.get_room(room_id)
                authorize(current, username, generation=generation)
                while True:
                    data = await room_snapshot(room_id, cursor, username, token, presence_id, generation)
                    await socket_send(socket, {"type": "snapshot", "data": data})
                    messages = data.get("messages", [])
                    if messages:
                        cursor = messages[-1]["id"]
                    if len(messages) < 200:
                        break
                last_full = monotonic()

            async def push_playback():
                current = await store.get_room(room_id)
                status = authorize(current, username, generation=generation)
                if status in ("owner", "approved"):
                    await socket_send(socket, {"type": "playback", "state": playback_snapshot(current, time())})

            await full_snapshot()

            async def on_message(data):
                kind = data.get("type")
                if kind == "ping":
                    await socket_send(socket, {"type": "pong", "id": data.get("id")})
                    return
                if kind != "playback":
                    fail(422, "Unsupported watch party message.")
                # Never trust a client-provided role, room ID or sender.
                await get_current_username(token)
                body = Playback.model_validate(data.get("state"))
                # The initial snapshot and periodic reconciliation validate the
                # file against PostgreSQL; the transaction checks the exact
                # room generation and owner on every update. Stream requests
                # continue to validate file access independently.
                await write_playback(room_id, body, username, generation)
                await socket_send(socket, {"type": "ack", "id": data.get("id")})

            async def on_event(event):
                if event == "playback":
                    await push_playback()
                else:
                    await get_current_username(token)
                    await full_snapshot()

            async def on_check():
                await get_current_username(token)
                if monotonic() - last_full >= WS_RECONCILE:
                    await full_snapshot()
                else:
                    # Presence lease refresh and host timeout without asking the
                    # browser to fetch a snapshot. No chat/file SQL on each tick.
                    def heartbeat(change):
                        status = authorize(change.room, username, generation=generation)
                        if status in ("owner", "approved"):
                            now = time()
                            expire_presence(change, now)
                            if status == "approved":
                                touch_presence(change, username, presence_id, now)
                    await store.mutate(room_id, heartbeat)
                    await push_playback()

            await socket_loop(socket, pubsub, on_message, on_event, on_check)
    except WebSocketDisconnect:
        pass
    except (HTTPException, ValidationError, RedisError, asyncio.TimeoutError, OSError, RuntimeError) as error:
        await socket_failure(socket, error)
    finally:
        if username is not None and presence_id is not None and generation is not None:
            try:
                # Account-level presence is deduplicated across tabs. Remove
                # the disconnected tab; reconnect uses a fresh presence UUID.
                await asyncio.wait_for(remove_presence(room_id, Presence(presence_id=presence_id), username, generation), timeout=3)
            except (HTTPException, RedisError, asyncio.TimeoutError, OSError, RuntimeError):
                pass


def validate_stream_file(room):
    with POOL.connection() as c:
        return active_file(c, room)


async def validate_stream(ticket):
    if IS_ANDROID:
        fail(404, "Watch party not found.")
    try:
        claims = jwt.decode(ticket.removeprefix("watch-"), SECRET_KEY, algorithms=["HS256"])
        if claims.get("purpose") != "watch-stream":
            raise ValueError()
        room_id = UUID(claims["room"])
        generation = str(UUID(claims["generation"]))
        viewer, session_id = claims["viewer"], claims["session"]
        if not isinstance(viewer, str) or not isinstance(session_id, str):
            raise ValueError()
    except (JWTError, ValueError, KeyError, TypeError, AttributeError):
        fail(401, "Invalid or expired watch party stream.")
    room = await store.get_room(room_id)
    authorize(room, viewer, approved=True, generation=generation)
    if not await session_is_active(session_id, viewer):
        fail(401, "The login session has ended.")
    file = await to_thread(validate_stream_file, room)
    return room["owner"], int(file["id"]), file["public_slug"]


async def resolve_stream(ticket):
    owner, fid, slug = await validate_stream(ticket)
    # Preserve the existing cache-only file retrieval and identity checks.
    file = await File.get(owner, fid=fid)
    if not file or file.username != owner or file.public_slug != slug:
        fail(503, "The host's file cache is unavailable. Ask the host to refresh it.")
    return file
