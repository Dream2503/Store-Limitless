"""Expiring watch-party state in the existing local Redis instance.

Only the watchparty:v1 namespace is written. Optimistic transactions serialize
room changes, message IDs, deduplication and notification indexes across workers.
"""
from __future__ import annotations

from asyncio import sleep
from json import dumps, loads
from time import time
from uuid import uuid4

from fastapi import HTTPException

from backend.database.redis_server import Redis

ROOM_TTL = 86400
PREFIX = "watchparty:v1:"


def room_key(room_id):
    return PREFIX + "room:" + str(room_id)


def index_key(username):
    return PREFIX + "inbox:" + username


def room_channel(room_id):
    return PREFIX + "events:room:" + str(room_id)


def inbox_channel(username):
    return PREFIX + "events:inbox:" + username


def room_keys(room):
    prefix = room_key(room["id"]) + ":" + room["generation"] + ":"
    return prefix + "messages", prefix + "host-messages", prefix + "chat-ids"


def new_room(room_id, owner, slug, position):
    now = time()
    return {"id": str(room_id), "generation": str(uuid4()), "owner": owner,
            "file_slug": slug, "created": now, "expiry": int(now) + ROOM_TTL,
            "ended": False, "position": position, "playing": False, "rate": 1.0,
            "revision": 0, "stamp": now, "seek_id": None, "buffering": False,
            "tracks": {}, "members": {}, "presence": {}, "seq": 0}


def encode(value):
    return dumps(value, ensure_ascii=False, separators=(",", ":"), allow_nan=False)


def unavailable():
    return HTTPException(503, "Watch party storage is temporarily unavailable.")


async def get_room(room_id):
    from redis.exceptions import RedisError
    try:
        raw = await Redis.redis.get(room_key(room_id))
        return loads(raw) if raw is not None else None
    except (RedisError, ValueError) as exc:
        raise unavailable() from exc


class Change:
    def __init__(self, room, *, created=False, duplicate=False):
        self.room = room
        self.created = created
        self.dirty = created
        self.duplicate = duplicate
        self.messages = []
        self.index_add = set()
        self.index_remove = set()
        self.clear_messages = False
        self.record_chat = False

    def message(self, body, *, sender=None, target=None):
        self.room["seq"] += 1
        self.messages.append((target, {"id": self.room["seq"],
            "kind": "chat" if sender is not None else "system",
            "sender": sender, "body": body}))
        self.dirty = True


async def mutate(room_id, operation, *, initial=None, chat_id=None, event=None):
    """Retry conflicts; callbacks must only change their in-memory Change object.

    The room key is the version guard for every associated key. Even presence
    and messages commit together, so concurrent requests cannot lose updates.
    """
    from redis.exceptions import RedisError, WatchError
    key = room_key(room_id)
    try:
        for attempt in range(16):
            try:
                async with Redis.redis.pipeline(transaction=True) as pipe:
                    await pipe.watch(key)
                    raw = await pipe.get(key)
                    if raw is None and initial is None:
                        raise HTTPException(404, "Watch party not found or expired.")
                    # Decode a fresh copy each retry; never mutate the initial input.
                    room = loads(raw) if raw is not None else loads(encode(initial))
                    public, private, dedup = room_keys(room)
                    duplicate = bool(chat_id is not None and await pipe.sismember(dedup, chat_id))
                    previous_members = dict(room['members'])
                    change = Change(room, created=raw is None, duplicate=duplicate)
                    result = operation(change)
                    if not change.dirty:
                        return room, result
                    if room["expiry"] <= time():
                        raise HTTPException(410, "This watch party has ended.")
                    pipe.multi()
                    pipe.set(key, encode(room))
                    pipe.expireat(key, room["expiry"])
                    for target, message in change.messages:
                        destination = private if target is not None else public
                        pipe.zadd(destination, {encode(message): message["id"]})
                        pipe.expireat(destination, room["expiry"])
                    if change.record_chat and chat_id is not None:
                        pipe.sadd(dedup, chat_id)
                        pipe.expireat(dedup, room["expiry"])
                    for username in change.index_add:
                        index = index_key(username)
                        pipe.zadd(index, {room["id"]: room["expiry"]})
                        # Index outlives any room added to it, but not indefinitely.
                        pipe.expire(index, ROOM_TTL + 60)
                    for username in change.index_remove:
                        pipe.zrem(index_key(username), room["id"])
                    if change.clear_messages:
                        pipe.delete(public, private, dedup)
                    # Publish invalidations only after the authoritative writes
                    # in the same Redis transaction. Never publish private data.
                    membership_changed = previous_members != room["members"]
                    if event == "playback":
                        pipe.publish(room_channel(room_id), "playback")
                    elif change.created or change.messages or membership_changed or change.index_add or change.index_remove or change.clear_messages:
                        pipe.publish(room_channel(room_id), "room")
                    affected = set(change.index_add) | set(change.index_remove)
                    if membership_changed:
                        affected.update(name for name in set(previous_members) | set(room["members"])
                                        if previous_members.get(name) != room["members"].get(name))
                        affected.add(room["owner"])
                    for username in affected:
                        pipe.publish(inbox_channel(username), "notifications")
                    await pipe.execute()
                    return room, result
            except WatchError:
                await sleep(min(0.002 * (attempt + 1), 0.03))
        raise HTTPException(503, "Watch party is busy. Retry shortly.")
    except (RedisError, ValueError) as exc:
        raise unavailable() from exc


async def messages_after(room, username, after):
    """Merge public and host-only messages without exposing private messages."""
    from redis.exceptions import RedisError
    public, private, _ = room_keys(room)
    try:
        async with Redis.redis.pipeline(transaction=True) as pipe:
            pipe.zrangebyscore(public, f"({after}", "+inf", start=0, num=200)
            if username == room["owner"]:
                pipe.zrangebyscore(private, f"({after}", "+inf", start=0, num=200)
            groups = await pipe.execute()
        return sorted((loads(item) for group in groups for item in group), key=lambda m: m["id"])[:200]
    except (RedisError, ValueError) as exc:
        raise unavailable() from exc


async def notification_rooms(username):
    from redis.exceptions import RedisError
    index = index_key(username)
    try:
        now = time()
        await Redis.redis.zremrangebyscore(index, "-inf", now)
        ids = await Redis.redis.zrangebyscore(index, f"({now}", "+inf")
        rooms = []
        for offset in range(0, len(ids), 100):
            values = await Redis.redis.mget([room_key(rid) for rid in ids[offset:offset + 100]])
            for value in values:
                if value is None:
                    continue
                room = loads(value)
                if (not room["ended"] and room["expiry"] > time()
                        and (room["owner"] == username or username in room["members"])):
                    rooms.append(room)
        return sorted(rooms, key=lambda r: r["created"], reverse=True)
    except (RedisError, ValueError) as exc:
        raise unavailable() from exc
