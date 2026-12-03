"""Durable per-device bearer sessions sharing one stable account session ID."""

from asyncio import to_thread
from hashlib import sha256
from secrets import token_urlsafe

from fastapi import Depends, HTTPException
from fastapi.security import OAuth2PasswordBearer
from jose import jwt, JWTError

from backend.database.connection import POOL
from backend.database.redis_server import Redis
from backend.database.models import User
from core.transfers.single_flight import SingleFlight
from core.utils.env import SECRET_KEY

OAuth2_scheme: OAuth2PasswordBearer = OAuth2PasswordBearer(tokenUrl="/auth/login")
ALGORITHM: str = "HS256"
_cache_recovery = SingleFlight[User]()


def create_access_token(data: dict[str, str]) -> str:
    """Sign a unique device credential with the account's stable session ID."""
    payload = data.copy()
    payload["jti"] = token_urlsafe(32)
    return jwt.encode(payload, SECRET_KEY, algorithm=ALGORITHM)


def _decode(token: str) -> dict[str, object] | None:
    try:
        payload = jwt.decode(token, SECRET_KEY, algorithms=[ALGORITHM])
        return payload if isinstance(payload, dict) else None
    except JWTError:
        return None


def verify_token(token: str) -> str | None:
    payload = _decode(token)
    subject = payload.get("sub") if payload else None
    return subject if isinstance(subject, str) and subject else None


def get_session_id(token: str) -> str | None:
    payload = _decode(token)
    sid = payload.get("sid") if payload else None
    jti = payload.get("jti") if payload else None
    return sid if isinstance(sid, str) and sid and isinstance(jti, str) and jti else None


def get_session_hash(token: str) -> str:
    return sha256(token.encode("utf-8")).hexdigest()


def _issue_session(username: str, user_agent: str = "") -> tuple[str, str]:
    # Row-level serialization makes simultaneous first logins reuse one UUID.
    with POOL.connection() as connection:
        row = connection.execute(
            """
            UPDATE public.users
            SET session_id = COALESCE(session_id, gen_random_uuid())
            WHERE username = %s
            RETURNING session_id::text AS session_id;
            """, (username,),
        ).fetchone()
        if row is None:
            raise ValueError("Account no longer exists")
        sid = str(row["session_id"])
        token = create_access_token({"sub": username, "sid": sid})
        connection.execute(
            """
            INSERT INTO public.device_sessions (token_hash, username, session_id, user_agent)
            VALUES (%s, %s, CAST(%s AS uuid), %s);
            """, (get_session_hash(token), username, sid, user_agent[:300]),
        )
        connection.commit()
    return token, sid


async def issue_session(username: str, user_agent: str = "") -> tuple[str, str]:
    try:
        return await to_thread(_issue_session, username, user_agent)
    except Exception as error:
        raise HTTPException(status_code=503, detail="Could not create a login session. Retry shortly.") from error


def _session_is_active(session_hash: str, username: str) -> bool:
    # PostgreSQL is authoritative across local/cloud instances and devices.
    with POOL.connection() as connection:
        row = connection.execute(
            """
            SELECT 1 AS active
            FROM public.device_sessions AS d
            JOIN public.users AS u
              ON u.username = d.username AND u.session_id = d.session_id
            WHERE d.token_hash = %s AND d.username = %s;
            """, (session_hash, username),
        ).fetchone()
        return row is not None


async def session_is_active(session_hash: str, username: str) -> bool:
    if not isinstance(session_hash, str) or len(session_hash) != 64 or any(
        char not in "0123456789abcdef" for char in session_hash
    ) or not isinstance(username, str) or not username:
        return False
    try:
        return await to_thread(_session_is_active, session_hash, username)
    except Exception as error:
        raise HTTPException(status_code=503, detail="Authentication state is unavailable. Retry shortly.") from error


def _revoke_session(session_hash: str, username: str) -> None:
    with POOL.connection() as connection:
        connection.execute(
            "DELETE FROM public.device_sessions WHERE token_hash = %s AND username = %s;",
            (session_hash, username),
        )
        connection.commit()


async def revoke_session(token: str, username: str) -> None:
    if verify_token(token) != username or get_session_id(token) is None:
        return
    try:
        await to_thread(_revoke_session, get_session_hash(token), username)
    except Exception as error:
        raise HTTPException(status_code=503, detail="Authentication state is unavailable. Retry shortly.") from error


async def get_current_username(token: str = Depends(OAuth2_scheme)) -> str:
    username = verify_token(token)
    if username is None or get_session_id(token) is None:
        raise HTTPException(status_code=401, detail="Invalid token")
    if not await session_is_active(get_session_hash(token), username):
        raise HTTPException(status_code=401, detail="Session has ended. Please sign in again.")
    return username


async def get_authenticated_cached_user(username: str) -> User:
    """Only call after durable authorization. Recover a missing metadata cache once."""
    user = await User.get(username)
    if user is not None:
        return user

    async def recover() -> User:
        cached = await User.get(username)
        if cached is not None:
            return cached
        durable_user = await User.get_from_database(username)
        if durable_user is None:
            raise HTTPException(status_code=401, detail="Account no longer exists")
        await Redis.set(f"user:{username}", durable_user)
        return durable_user

    try:
        return await _cache_recovery.run(username, recover)
    except HTTPException:
        raise
    except Exception as error:
        raise HTTPException(status_code=503, detail="Account metadata is temporarily unavailable. Retry shortly.") from error


async def get_current_user(token: str = Depends(OAuth2_scheme)) -> User:
    username = await get_current_username(token)
    return await get_authenticated_cached_user(username)
