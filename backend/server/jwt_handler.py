"""Create and validate persistent bearer sessions and resolve authenticated users."""

from asyncio import to_thread
from secrets import token_urlsafe

from fastapi import Depends, HTTPException
from fastapi.security import OAuth2PasswordBearer
from jose import jwt, JWTError

from backend.database.connection import POOL
from backend.database.models import User
from core.utils.env import SECRET_KEY

OAuth2_scheme: OAuth2PasswordBearer = OAuth2PasswordBearer(tokenUrl="/auth/login")
ALGORITHM: str = "HS256"


def create_access_token(data: dict[str, str]) -> str:
    """Create a persistent bearer token with a unique revocable session ID."""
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
    """Return the subject from a valid signed token, or None when invalid."""
    payload = _decode(token)
    subject = payload.get("sub") if payload else None
    return subject if isinstance(subject, str) and subject else None


def get_session_id(token: str) -> str | None:
    """Return the unique session ID from a valid signed token."""
    payload = _decode(token)
    session_id = payload.get("jti") if payload else None
    return session_id if isinstance(session_id, str) and session_id else None


def _session_is_active_sync(session_id: str, username: str) -> bool:
    with POOL.connection() as connection:
        row = connection.execute(
            "SELECT 1 FROM auth_sessions WHERE session_id = %s AND username = %s AND revoked_at IS NULL LIMIT 1;",
            (session_id, username),
        ).fetchone()
    return row is not None


def _create_session_sync(session_id: str, username: str) -> None:
    with POOL.connection() as connection:
        connection.execute("INSERT INTO auth_sessions (session_id, username) VALUES (%s, %s);", (session_id, username))
        connection.commit()


def _revoke_session_sync(session_id: str, username: str) -> None:
    with POOL.connection() as connection:
        connection.execute(
            "UPDATE auth_sessions SET revoked_at = CURRENT_TIMESTAMP WHERE session_id = %s AND username = %s AND revoked_at IS NULL;",
            (session_id, username),
        )
        connection.commit()


async def register_session(token: str, username: str) -> None:
    session_id = get_session_id(token)
    if session_id is None:
        raise ValueError("Generated login token has no valid session ID")
    await to_thread(_create_session_sync, session_id, username)


async def revoke_session(token: str, username: str) -> None:
    session_id = get_session_id(token)
    if session_id is not None:
        await to_thread(_revoke_session_sync, session_id, username)


async def get_current_username(token: str = Depends(OAuth2_scheme)) -> str:
    """Validate the bearer token and durable session without loading account metadata."""
    username = verify_token(token)
    session_id = get_session_id(token)
    if username is None or session_id is None:
        raise HTTPException(status_code=401, detail="Invalid token")
    if not await to_thread(_session_is_active_sync, session_id, username):
        raise HTTPException(status_code=401, detail="Session has ended. Please sign in again.")
    return username


async def get_current_user(token: str = Depends(OAuth2_scheme)) -> User:
    """Resolve an authenticated account from the local Redis/SQLite cache only."""
    username = await get_current_username(token)
    user: User | None = await User.get(username)
    if user is None:
        raise HTTPException(
            status_code=503,
            detail="Account cache is unavailable. Refresh the directory cache or sign in again.",
        )
    return user
