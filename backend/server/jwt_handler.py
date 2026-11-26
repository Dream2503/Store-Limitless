"""Create and validate transient Redis-backed bearer sessions and resolve authenticated users."""

from hashlib import sha256
from secrets import token_urlsafe

from fastapi import Depends, HTTPException
from fastapi.security import OAuth2PasswordBearer
from jose import jwt, JWTError

from backend.database.redis_server import Redis
from backend.database.models import User
from core.utils.env import SECRET_KEY

OAuth2_scheme: OAuth2PasswordBearer = OAuth2PasswordBearer(tokenUrl="/auth/login")
ALGORITHM: str = "HS256"
SESSION_TTL_SECONDS = 24 * 60 * 60


def create_access_token(data: dict[str, str]) -> str:
    """Create a bearer token with a unique revocable session ID."""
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


def get_session_hash(token: str) -> str:
    """Derive a lookup identifier without storing the raw bearer token."""
    return sha256(token.encode("utf-8")).hexdigest()


def _session_key(session_hash: str) -> str:
    return f"auth:session:v1:{Redis.auth_epoch}:{session_hash}"


async def session_is_active(session_hash: str, username: str) -> bool:
    """Require a live session in the current backend epoch, including for signed links."""
    if not isinstance(session_hash, str) or len(session_hash) != 64 or any(
        char not in "0123456789abcdef" for char in session_hash
    ):
        return False
    try:
        record = await Redis.get_json(_session_key(session_hash))
    except Exception as error:
        raise HTTPException(status_code=503, detail="Authentication state is unavailable. Retry shortly.") from error
    return isinstance(record, dict) and record.get("username") == username


async def register_session(token: str, username: str) -> None:
    if get_session_id(token) is None or verify_token(token) != username:
        raise ValueError("Generated login token has no valid session ID or subject")
    try:
        created = await Redis.set_json(
            _session_key(get_session_hash(token)),
            {"username": username},
            ex=SESSION_TTL_SECONDS,
            nx=True,
        )
    except Exception as error:
        raise HTTPException(status_code=503, detail="Authentication state is unavailable. Retry shortly.") from error
    if not created:
        raise HTTPException(status_code=503, detail="Could not create a login session. Retry shortly.")


async def revoke_session(token: str, username: str) -> None:
    if get_session_id(token) is None or verify_token(token) != username:
        return
    try:
        await Redis.delete_key(_session_key(get_session_hash(token)))
    except Exception as error:
        raise HTTPException(status_code=503, detail="Authentication state is unavailable. Retry shortly.") from error


async def get_current_username(token: str = Depends(OAuth2_scheme)) -> str:
    """Validate the signed bearer token and live session without querying PostgreSQL."""
    username = verify_token(token)
    if username is None or get_session_id(token) is None:
        raise HTTPException(status_code=401, detail="Invalid token")
    if not await session_is_active(get_session_hash(token), username):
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
