"""Authenticated cloud watch parties. Redis stores all temporary collaboration state."""
from __future__ import annotations

from asyncio import to_thread
from math import isfinite
from typing import Literal

from time import time
from uuid import UUID

from fastapi import APIRouter, Depends, HTTPException, Query
from jose import JWTError, jwt
from pydantic import BaseModel, Field

from backend.database.connection import POOL
from backend.database import watch_party_store as store
from backend.database.models import File
from backend.server.jwt_handler import OAuth2_scheme, get_current_username, get_session_id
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
    room, _, file = await checked_room(room_id, username)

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
    result["stream_token"] = stream_ticket(room, username, get_session_id(token))
    return result


@router.post("/{room_id}/leave")
async def leave_party(room_id: UUID, body: Presence, username: str = Depends(website_user)):
    def leave(change):
        room = change.room
        status = authorize(room, username)
        if status == "owner":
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
    if not isfinite(body.position) or not isfinite(body.rate):
        fail(400, "Invalid playback state.")
    room, _, _ = await checked_room(room_id, username, owner_only=True)

    def playback(change):
        current = change.room
        authorize(current, username, owner_only=True, generation=room["generation"])
        current.update(position=body.position, playing=body.playing and not body.buffering,
                       rate=body.rate, buffering=body.buffering, stamp=time(), revision=current["revision"] + 1)
        if body.seek_id is not None:
            current["seek_id"] = str(body.seek_id)
        if body.tracks is not None:
            current["tracks"] = {kind: track.model_dump() if track else None for kind, track in body.tracks.items()}
        change.dirty = True

    await store.mutate(room_id, playback)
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


def validate_stream_file(room, viewer, session_id):
    with POOL.connection() as c:
        if not c.execute(
            "SELECT 1 FROM auth_sessions WHERE session_id=%s AND username=%s AND revoked_at IS NULL",
            (session_id, viewer),
        ).fetchone():
            fail(401, "The login session has ended.")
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
    file = await to_thread(validate_stream_file, room, viewer, session_id)
    return room["owner"], int(file["id"]), file["public_slug"]


async def resolve_stream(ticket):
    owner, fid, slug = await validate_stream(ticket)
    # Preserve the existing cache-only file retrieval and identity checks.
    file = await File.get(owner, fid=fid)
    if not file or file.username != owner or file.public_slug != slug:
        fail(503, "The host's file cache is unavailable. Ask the host to refresh it.")
    return file
