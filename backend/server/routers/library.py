"""Account-scoped file library; never returns storage links."""
from __future__ import annotations

from asyncio import to_thread
from math import isfinite
import json
from typing import Any, Literal

from fastapi import APIRouter, Depends, HTTPException, Query
from pydantic import BaseModel

from backend.database.connection import POOL
from backend.database.models import User
from backend.server.jwt_handler import get_current_user

router = APIRouter()

_COLUMNS = """
    CAST(f.id AS text) AS id, f.name, f.type, f.size, f.description, d.path AS directory,
    COALESCE(a.favorite, FALSE) AS favorite, COALESCE(a.tags, '') AS tags,
    a.last_opened, COALESCE(a.position_seconds, 0) AS position_seconds,
    COALESCE(a.duration_seconds, 0) AS duration_seconds,
    COALESCE(a.resume_state, '{}'::jsonb) AS resume_state
"""
_FROM = """
    FROM public.files f JOIN public.directories d ON d.id = f.directory_id
    LEFT JOIN public.file_activity a ON a.file_id = f.id AND a.username = f.username
    WHERE f.username = %s AND d.username = f.username
      AND f.deleted_at IS NULL AND d.deleted_at IS NULL
      AND f.name NOT IN ('.clipboard.json', '.__folder__')
"""
_MODES = {
    "all": ("TRUE", "lower(f.name), f.id"),
    "favorites": ("a.favorite IS TRUE", "lower(f.name), f.id"),
    "recent": ("a.last_opened IS NOT NULL", "a.last_opened DESC, f.id DESC"),
    "continue": ("((a.position_seconds > 0 AND a.duration_seconds > 0 AND a.position_seconds < a.duration_seconds) OR a.resume_state <> '{}'::jsonb)", "a.playback_updated DESC NULLS LAST, f.id DESC"),
    "videos": ("(left(lower(f.type), 6) = 'video/' OR lower(f.name) ~ '[.](mkv|mp4|webm|mov|avi|m4v|ts|mpeg|mpg)$')", "lower(f.name), f.id"),
    "music": ("(left(lower(f.type), 6) = 'audio/' OR lower(f.name) ~ '[.](mp3|flac|wav|m4a|ogg|opus|aac)$')", "lower(f.name), f.id"),
    "photos": ("(left(lower(f.type), 6) = 'image/' OR lower(f.name) ~ '[.](jpg|jpeg|png|gif|webp|avif|heic|bmp)$')", "lower(f.name), f.id"),
    "tagged": ("a.tags <> ''", "lower(f.name), f.id"),
}


class ActivityUpdate(BaseModel):
    favorite: bool | None = None
    tags: str | None = None
    opened: bool = False
    clear_recent: bool = False
    clear_playback: bool = False
    position_seconds: float | None = None
    duration_seconds: float | None = None
    resume_state: dict[str, Any] | None = None


def _normalize_tags(raw: str) -> str:
    values, seen = [], set()
    for part in raw.split(","):
        tag = part.strip()
        if tag and tag.casefold() not in seen:
            if len(tag) > 50 or len(values) >= 12:
                raise HTTPException(422, "Use at most 12 tags of up to 50 characters")
            seen.add(tag.casefold())
            values.append(tag)
    result = ", ".join(values)
    if len(result) > 500:
        raise HTTPException(422, "Tags are too long")
    return result


def _resume_number(state: dict[str, Any], key: str, minimum: float, maximum: float, *, integer: bool = False):
    value = state.get(key)
    if isinstance(value, bool) or not isinstance(value, (int, float)) or not isfinite(value):
        raise HTTPException(422, f"Invalid resume state field: {key}")
    if not minimum <= value <= maximum or (integer and int(value) != value):
        raise HTTPException(422, f"Invalid resume state field: {key}")
    return int(value) if integer else float(value)


def _normalize_resume_state(raw: dict[str, Any] | None) -> dict[str, Any] | None:
    """Validate the small, type-specific position saved by a file preview."""

    if raw is None:
        return None
    if not isinstance(raw, dict) or len(raw) > 10:
        raise HTTPException(422, "Invalid file resume state")
    kind = raw.get("kind")
    allowed = {
        "pdf": {"kind", "page", "page_count", "offset", "zoom", "fit_width"},
        "office": {"kind", "unit", "slide", "slide_count", "offset", "zoom", "scroll_ratio"},
        "text": {"kind", "line", "line_count", "scroll_left_ratio"},
        "markdown": {"kind", "scroll_ratio"},
        "image": {"kind", "zoom", "scroll_x", "scroll_y"},
    }
    if not isinstance(kind, str) or kind not in allowed or set(raw) - allowed[kind]:
        raise HTTPException(422, "Unsupported file resume state")
    state: dict[str, Any] = {"kind": kind}

    if kind == "pdf":
        state["page"] = _resume_number(raw, "page", 1, 100000, integer=True)
        state["offset"] = _resume_number(raw, "offset", 0, 1) if "offset" in raw else 0.0
        state["zoom"] = _resume_number(raw, "zoom", 0.25, 3) if "zoom" in raw else 1.0
        if "fit_width" in raw and not isinstance(raw["fit_width"], bool):
            raise HTTPException(422, "Invalid file resume fit mode")
        state["fit_width"] = raw.get("fit_width", True)
        if "page_count" in raw:
            state["page_count"] = _resume_number(raw, "page_count", state["page"], 100000, integer=True)
    elif kind == "office":
        unit = raw.get("unit")
        if not isinstance(unit, str) or unit not in {"slide", "document"}:
            raise HTTPException(422, "Invalid Office resume unit")
        state["unit"] = unit
        state["zoom"] = _resume_number(raw, "zoom", 0.5, 3) if "zoom" in raw else 1.0
        if unit == "slide":
            state["slide"] = _resume_number(raw, "slide", 1, 100000, integer=True)
            state["offset"] = _resume_number(raw, "offset", 0, 1) if "offset" in raw else 0.0
            if "slide_count" in raw:
                state["slide_count"] = _resume_number(raw, "slide_count", state["slide"], 100000, integer=True)
        else:
            state["scroll_ratio"] = _resume_number(raw, "scroll_ratio", 0, 1)
    elif kind == "text":
        state["line"] = _resume_number(raw, "line", 1, 100000000, integer=True)
        state["scroll_left_ratio"] = _resume_number(raw, "scroll_left_ratio", 0, 1) if "scroll_left_ratio" in raw else 0.0
        if "line_count" in raw:
            state["line_count"] = _resume_number(raw, "line_count", state["line"], 100000000, integer=True)
    elif kind == "markdown":
        state["scroll_ratio"] = _resume_number(raw, "scroll_ratio", 0, 1)
    else:
        state["zoom"] = _resume_number(raw, "zoom", 0.25, 5)
        state["scroll_x"] = _resume_number(raw, "scroll_x", 0, 1) if "scroll_x" in raw else 0.0
        state["scroll_y"] = _resume_number(raw, "scroll_y", 0, 1) if "scroll_y" in raw else 0.0

    # The database field is intentionally a tiny progress marker, not arbitrary
    # client storage. Keep the serialized payload strictly bounded.
    if len(json.dumps(state, separators=(",", ":"), allow_nan=False)) > 1024:
        raise HTTPException(422, "File resume state is too large")
    return state


def _list(username: str, mode: str, query: str, offset: int, limit: int):
    condition, order = _MODES[mode]
    with POOL.connection() as connection:
        return connection.execute(
            "SELECT " + _COLUMNS + _FROM + " AND " + condition +
            " AND (strpos(lower(f.name), lower(%s)) > 0 OR strpos(lower(COALESCE(a.tags, '')), lower(%s)) > 0)"
            " ORDER BY " + order + " LIMIT %s OFFSET %s",
            (username, query, query, limit + 1, offset),
        ).fetchall()


@router.get("/library")
async def list_library(
    mode: Literal["all", "favorites", "recent", "continue", "videos", "music", "photos", "tagged"] = "favorites",
    q: str = Query("", max_length=200),
    offset: int = Query(0, ge=0, le=1000000),
    limit: int = Query(50, ge=1, le=100),
    user: User = Depends(get_current_user),
):
    rows = await to_thread(_list, user.username, mode, q.strip(), offset, limit)
    return {"items": rows[:limit], "has_more": len(rows) > limit}


def _update(username: str, fid: int, payload: ActivityUpdate):
    tags = _normalize_tags(payload.tags) if payload.tags is not None else None
    position, duration = payload.position_seconds, payload.duration_seconds
    resume_state = _normalize_resume_state(payload.resume_state)
    if (payload.opened and payload.clear_recent) or (payload.clear_playback and (position is not None or resume_state is not None)):
        raise HTTPException(422, "Conflicting activity update")
    if (position is None) != (duration is None):
        raise HTTPException(422, "Position and duration must be provided together")
    if position is not None:
        if not isfinite(position) or not isfinite(duration) or not 0 <= position <= duration <= 315360000 or duration <= 0:
            raise HTTPException(422, "Invalid playback position")
        if position >= duration:
            position = 0
    with POOL.connection() as connection:
        owned = connection.execute(
            """SELECT f.id FROM public.files f JOIN public.directories d ON d.id = f.directory_id
               WHERE f.id = %s AND f.username = %s AND d.username = f.username
                 AND f.deleted_at IS NULL AND d.deleted_at IS NULL
                 AND f.name NOT IN ('.clipboard.json', '.__folder__') FOR SHARE OF f""",
            (fid, username),
        ).fetchone()
        if owned is None:
            raise HTTPException(404, "File not found")
        connection.execute(
            "INSERT INTO public.file_activity (username, file_id) VALUES (%s, %s) ON CONFLICT DO NOTHING",
            (username, fid),
        )
        if payload.favorite is not None:
            connection.execute("UPDATE public.file_activity SET favorite = %s WHERE username = %s AND file_id = %s", (payload.favorite, username, fid))
        if tags is not None:
            connection.execute("UPDATE public.file_activity SET tags = %s WHERE username = %s AND file_id = %s", (tags, username, fid))
        if payload.opened:
            connection.execute("UPDATE public.file_activity SET last_opened = NOW() WHERE username = %s AND file_id = %s", (username, fid))
        elif payload.clear_recent:
            connection.execute("UPDATE public.file_activity SET last_opened = NULL WHERE username = %s AND file_id = %s", (username, fid))
        if payload.clear_playback:
            connection.execute("UPDATE public.file_activity SET position_seconds = 0, duration_seconds = 0, resume_state = '{}'::jsonb, playback_updated = NULL WHERE username = %s AND file_id = %s", (username, fid))
        if position is not None:
            connection.execute(
                """UPDATE public.file_activity SET position_seconds = %s, duration_seconds = %s,
                   playback_updated = NOW(), last_opened = NOW() WHERE username = %s AND file_id = %s""",
                (position, duration, username, fid),
            )
        if resume_state is not None:
            connection.execute(
                """UPDATE public.file_activity SET resume_state = %s::jsonb,
                   playback_updated = NOW(), last_opened = NOW()
                   WHERE username = %s AND file_id = %s""",
                (json.dumps(resume_state, separators=(",", ":"), allow_nan=False), username, fid),
            )
        result = connection.execute("SELECT " + _COLUMNS + _FROM + " AND f.id = %s", (username, fid)).fetchone()
        connection.commit()
        return result


@router.patch("/library/file/{fid}")
async def update_activity(fid: int, payload: ActivityUpdate, user: User = Depends(get_current_user)):
    return await to_thread(_update, user.username, fid, payload)
