"""Authenticated cloud watch parties. PostgreSQL is the shared source of truth."""
from __future__ import annotations

from asyncio import to_thread
from math import isfinite
from typing import Literal

from psycopg.types.json import Jsonb
from time import time
from uuid import UUID

from fastapi import APIRouter, Depends, HTTPException, Query
from jose import JWTError, jwt
from pydantic import BaseModel, Field

from backend.database.connection import POOL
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


def room_for(connection, room_id, username, *, lock=False, owner_only=False, approved=False):
    room = connection.execute(
        "SELECT *, EXTRACT(EPOCH FROM updated_at) AS stamp, "
        "EXTRACT(EPOCH FROM expires_at) AS expiry FROM watch_rooms WHERE id=%s"
        + (" FOR UPDATE" if lock else ""), (str(room_id),),
    ).fetchone()
    if not room:
        fail(404, "Watch party not found.")
    if room["owner"] == username:
        status = "owner"
    else:
        member = connection.execute(
            "SELECT status FROM watch_members WHERE room_id=%s AND username=%s",
            (str(room_id), username),
        ).fetchone()
        if not member:
            fail(404, "Watch party not found.")
        status = member["status"]
    if owner_only and status != "owner":
        fail(403, "Only the host can do that.")
    if room["ended"] or float(room["expiry"]) <= time():
        fail(410, "This watch party has ended.")
    if approved and status not in ("owner", "approved"):
        fail(403, "Host approval is required.")
    return room, status


def system_message(connection, room_id, body, *, target=None):
    connection.execute(
        "INSERT INTO watch_messages(room_id,kind,body,target) VALUES (%s,'system',%s,%s)",
        (str(room_id), body, target),
    )


def guest_present(connection, room_id, username):
    return bool(connection.execute(
        "SELECT 1 FROM watch_presence WHERE room_id=%s AND username=%s AND present LIMIT 1",
        (room_id, username),
    ).fetchone())


def expire_presence(connection, room_id, now):
    # Every caller holds the room row lock. Expire all stale tabs together so
    # each account emits at most one departure when its last tab disappears.
    rows = connection.execute(
        """UPDATE watch_presence SET present=FALSE WHERE room_id=%s AND present
           AND last_seen<=%s RETURNING username""", (room_id, now - GUEST_LEASE),
    ).fetchall()
    for username in sorted({row["username"] for row in rows}):
        if not guest_present(connection, room_id, username):
            system_message(connection, room_id, f"{username} left the watch party.")


def touch_presence(connection, room_id, username, presence_id, now):
    was_present = guest_present(connection, room_id, username)
    touched = connection.execute(
        """INSERT INTO watch_presence(room_id,username,presence_id,last_seen,present,closed)
           VALUES (%s,%s,%s,%s,TRUE,FALSE)
           ON CONFLICT (room_id,username,presence_id) DO UPDATE
           SET last_seen=EXCLUDED.last_seen,present=TRUE WHERE NOT watch_presence.closed
           RETURNING username""", (room_id, username, str(presence_id), now),
    ).fetchone()
    if touched and not was_present:
        system_message(connection, room_id, f"{username} joined the watch party.")


def invite_user(connection, room, username):
    username = username.strip()
    if username == room["owner"]:
        fail(400, "You cannot invite yourself.")
    if not connection.execute("SELECT 1 FROM users WHERE username=%s", (username,)).fetchone():
        fail(404, "Username not found.")
    row = connection.execute(
        """INSERT INTO watch_members(room_id,username,status) VALUES (%s,%s,'invited')
           ON CONFLICT (room_id,username) DO NOTHING RETURNING username""",
        (room["id"], username),
    ).fetchone()
    if row:
        system_message(connection, room["id"], f"Successfully invited {username}.")
    return bool(row)


@router.post("")
def create_party(body: CreateParty, username: str = Depends(website_user)):
    room_id = str(body.room_id)
    with POOL.connection() as c:
        file = active_file(c, {"file_id": body.file_id, "owner": username})
        if not get_file_mime_type(file["name"], file["type"]).startswith("video/"):
            fail(400, "Only videos can be used in watch parties.")
        if not isfinite(body.position):
            fail(400, "Invalid playback position.")
        c.execute(
            """INSERT INTO watch_rooms(id,owner,file_slug,position) VALUES (%s,%s,%s,%s)
               ON CONFLICT (id) DO NOTHING""", (room_id, username, file["public_slug"], body.position),
        )
        room, _ = room_for(c, room_id, username, lock=True, owner_only=True)
        if room["file_slug"] != file["public_slug"]:
            fail(409, "Room identifier already in use.")
        invite_user(c, room, body.username)
        c.commit()
    return {"room_id": room_id}


@router.get("/notifications")
def notifications(username: str = Depends(website_user)):
    with POOL.connection() as c:
        rows = c.execute(
            """SELECT r.id AS room_id,r.owner,f.name AS filename,m.status,
                      r.created_at
               FROM watch_members m JOIN watch_rooms r ON r.id=m.room_id
               JOIN files f ON f.public_slug=r.file_slug
               WHERE m.username=%s AND NOT r.ended AND r.expires_at>CURRENT_TIMESTAMP
               AND f.deleted_at IS NULL
               UNION ALL
               SELECT r.id,r.owner,f.name,'owner',r.created_at
               FROM watch_rooms r JOIN files f ON f.public_slug=r.file_slug
               WHERE r.owner=%s AND NOT r.ended AND r.expires_at>CURRENT_TIMESTAMP
               AND f.deleted_at IS NULL
               ORDER BY created_at DESC""", (username, username),
        ).fetchall()
    return {"items": [{k: row[k] for k in ("room_id","owner","filename","status")} for row in rows]}


@router.post("/{room_id}/invite")
def invite(room_id: UUID, body: Invite, username: str = Depends(website_user)):
    with POOL.connection() as c:
        room, _ = room_for(c, room_id, username, lock=True, owner_only=True)
        active_file(c, room)
        created = invite_user(c, room, body.username)
        c.commit()
    return {"invited": created}


@router.post("/{room_id}/join")
def request_join(room_id: UUID, username: str = Depends(website_user)):
    with POOL.connection() as c:
        room, status = room_for(c, room_id, username, lock=True)
        active_file(c, room)
        if status == "invited":
            c.execute("UPDATE watch_members SET status='pending' WHERE room_id=%s AND username=%s",
                      (room["id"], username))
            system_message(c, room_id, f"{username} requested to join.", target=room["owner"])
            status = "pending"
        c.commit()
    return {"status": status}


@router.post("/{room_id}/members/{member}")
def decide(room_id: UUID, member: str, body: Decision, username: str = Depends(website_user)):
    with POOL.connection() as c:
        room, _ = room_for(c, room_id, username, lock=True, owner_only=True)
        status = "approved" if body.approve else "declined"
        changed = c.execute(
            """UPDATE watch_members SET status=%s WHERE room_id=%s AND username=%s
               AND status='pending' RETURNING username""", (status, room["id"], member),
        ).fetchone()
        if changed:
            system_message(c, room_id, f"{member} was approved to join." if body.approve else f"Declined {member}.",
                           target=None if body.approve else username)
        else:
            existing = c.execute("SELECT status FROM watch_members WHERE room_id=%s AND username=%s",
                                 (room["id"], member)).fetchone()
            if not existing or existing["status"] != status:
                fail(409, "This join request is no longer pending.")
        c.commit()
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
        {"purpose": "watch-stream", "room": room["id"], "viewer": username,
         "session": session_id, "exp": int(room["expiry"])},
        SECRET_KEY, algorithm="HS256",
    )


@router.get("/{room_id}")
def snapshot(room_id: UUID, after: int = Query(0, ge=0), username: str = Depends(website_user),
             token: str = Depends(OAuth2_scheme), presence_id: UUID | None = None):
    with POOL.connection() as c:
        room, status = room_for(c, room_id, username, lock=True)
        file = active_file(c, room)
        result = {"room_id": room["id"], "owner": room["owner"], "username": username,
                  "filename": file["name"], "status": status}
        if status not in ("owner", "approved"):
            return result
        now = time()
        expire_presence(c, room["id"], now)
        if status == "approved" and presence_id is not None:
            touch_presence(c, room["id"], username, presence_id, now)
        members = c.execute(
            """SELECT m.username,m.status,EXISTS(
                   SELECT 1 FROM watch_presence p WHERE p.room_id=m.room_id
                   AND p.username=m.username AND p.present) AS online
               FROM watch_members m WHERE m.room_id=%s ORDER BY m.username""",
            (room["id"],),
        ).fetchall()
        result["members"] = [dict(m) for m in members if status == "owner" or m["status"] == "approved"]
        # Serialize mutations through the room lock so incremental IDs cannot
        # skip an earlier message that commits after a later one.
        messages = c.execute(
            """SELECT id,kind,sender,body FROM watch_messages
               WHERE room_id=%s AND id>%s AND (target IS NULL OR target=%s)
               ORDER BY id LIMIT 200""", (room["id"], after, username),
        ).fetchall()
        result["messages"] = [dict(m) for m in messages]
        result["state"] = playback_snapshot(room, time())
        result["stream_token"] = stream_ticket(room, username, get_session_id(token))
        c.commit()
    return result


@router.post("/{room_id}/leave")
def leave_party(room_id: UUID, body: Presence, username: str = Depends(website_user)):
    with POOL.connection() as c:
        room, status = room_for(c, room_id, username, lock=True)
        if status == "owner":
            return {"ok": True}
        now = time()
        expire_presence(c, room["id"], now)
        was_present = guest_present(c, room["id"], username)
        # Keep a closed-tab tombstone until room deletion. A snapshot request
        # already in flight cannot resurrect that tab after its leave arrives.
        c.execute(
            """INSERT INTO watch_presence(room_id,username,presence_id,last_seen,present,closed)
               VALUES (%s,%s,%s,%s,FALSE,TRUE)
               ON CONFLICT (room_id,username,presence_id) DO UPDATE
               SET present=FALSE,closed=TRUE""",
            (room["id"], username, str(body.presence_id), now),
        )
        if was_present and not guest_present(c, room["id"], username):
            system_message(c, room["id"], f"{username} left the watch party.")
        c.commit()
    return {"ok": True}


@router.put("/{room_id}/playback")
def set_playback(room_id: UUID, body: Playback, username: str = Depends(website_user)):
    if not isfinite(body.position) or not isfinite(body.rate):
        fail(400, "Invalid playback state.")
    with POOL.connection() as c:
        room, _ = room_for(c, room_id, username, lock=True, owner_only=True)
        active_file(c, room)
        c.execute(
            """UPDATE watch_rooms SET position=%s,playing=%s,rate=%s,
               seek_id=COALESCE(%s,seek_id),buffering=%s,tracks=COALESCE(%s,tracks),
               revision=revision+1,updated_at=CURRENT_TIMESTAMP WHERE id=%s""",
            (body.position, body.playing and not body.buffering, body.rate,
             str(body.seek_id) if body.seek_id else None, body.buffering,
             Jsonb({kind: track.model_dump() if track else None for kind, track in body.tracks.items()})
             if body.tracks is not None else None, room["id"]),
        )
        c.commit()
    return {"ok": True}


@router.post("/{room_id}/chat")
def chat(room_id: UUID, body: Chat, username: str = Depends(website_user)):
    message = body.text.strip()
    if not message:
        fail(400, "Message cannot be empty.")
    with POOL.connection() as c:
        room, _ = room_for(c, room_id, username, lock=True, approved=True)
        active_file(c, room)
        c.execute(
            """INSERT INTO watch_messages(room_id,kind,sender,body,client_id)
               VALUES (%s,'chat',%s,%s,%s) ON CONFLICT (room_id,sender,client_id) DO NOTHING""",
            (room["id"], username, message, str(body.message_id)),
        )
        c.commit()
    return {"ok": True}


@router.post("/{room_id}/end")
def end_party(room_id: UUID, username: str = Depends(website_user)):
    with POOL.connection() as c:
        room, _ = room_for(c, room_id, username, lock=True, owner_only=True)
        c.execute("UPDATE watch_rooms SET ended=TRUE,playing=FALSE WHERE id=%s", (room["id"],))
        c.commit()
    return {"ok": True}


def validate_stream(ticket):
    if IS_ANDROID:
        fail(404, "Watch party not found.")
    try:
        claims = jwt.decode(ticket.removeprefix("watch-"), SECRET_KEY, algorithms=["HS256"])
        if claims.get("purpose") != "watch-stream":
            raise ValueError()
        room_id = UUID(claims["room"])
        viewer, session_id = claims["viewer"], claims["session"]
        if not isinstance(viewer, str) or not isinstance(session_id, str):
            raise ValueError()
    except (JWTError, ValueError, KeyError, TypeError):
        fail(401, "Invalid or expired watch party stream.")
    with POOL.connection() as c:
        if not c.execute(
            "SELECT 1 FROM auth_sessions WHERE session_id=%s AND username=%s AND revoked_at IS NULL",
            (session_id, viewer),
        ).fetchone():
            fail(401, "The login session has ended.")
        room, _ = room_for(c, room_id, viewer, approved=True)
        file = active_file(c, room)
        return room["owner"], int(file["id"]), file["public_slug"]


async def resolve_stream(ticket):
    owner, fid, slug = await to_thread(validate_stream, ticket)
    # Respect the existing cache-only File.get contract. Do not rebuild the
    # owner's full metadata cache from a viewer's stream request.
    file = await File.get(owner, fid=fid)
    if not file or file.username != owner or file.public_slug != slug:
        fail(503, "The host's file cache is unavailable. Ask the host to refresh it.")
    return file
