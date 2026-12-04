"""SQLite-backed subset of the redis.asyncio client used by StoreLimitless on Android.

This is a local, single-process compatibility adapter, not a Redis server or a
network protocol implementation. The ingestion queue's known Lua scripts are
implemented as atomic SQLite transactions in eval().
"""

from __future__ import annotations

import asyncio
import sqlite3
import threading
from contextlib import contextmanager
from pathlib import Path
from time import time
from typing import Any, Iterator, Mapping


class LockError(RuntimeError):
    """Local lock acquisition or ownership failure."""


class LockNotOwnedError(LockError):
    """The caller does not own the local lock."""


class _SQLiteLock:
    """Async context-manager lock for request handlers in the embedded API process."""

    def __init__(
        self,
        lock: asyncio.Lock,
        blocking_timeout: float | None = None,
    ) -> None:
        self._lock = lock
        self._blocking_timeout = blocking_timeout
        self._acquired = False

    async def acquire(self, blocking: bool = True) -> bool:
        if not blocking:
            if self._lock.locked():
                return False
            await self._lock.acquire()
            self._acquired = True
            return True

        if self._blocking_timeout is None:
            await self._lock.acquire()
        else:
            try:
                await asyncio.wait_for(self._lock.acquire(), timeout=self._blocking_timeout)
            except asyncio.TimeoutError:
                return False

        self._acquired = True
        return True

    async def release(self) -> None:
        if not self._acquired:
            raise LockNotOwnedError("Cannot release an unowned lock")
        self._acquired = False
        self._lock.release()

    async def __aenter__(self) -> "_SQLiteLock":
        if not await self.acquire():
            raise LockError("Could not acquire lock before blocking timeout")
        return self

    async def __aexit__(self, exc_type: object, exc: object, tb: object) -> None:
        await self.release()


class SQLiteRedisClient:
    """Implement the Redis commands currently used by StoreLimitless over SQLite."""

    def __init__(self, database_path: str | Path) -> None:
        self.path = Path(database_path)
        self.path.parent.mkdir(parents=True, exist_ok=True)
        self._guard = threading.RLock()
        self._connection = sqlite3.connect(
            self.path,
            timeout=30,
            isolation_level=None,
            check_same_thread=False,
        )
        self._connection.row_factory = sqlite3.Row
        self._connection.execute("PRAGMA foreign_keys = ON")
        self._connection.execute("PRAGMA journal_mode = WAL")
        self._connection.execute("PRAGMA synchronous = NORMAL")
        self._connection.execute("PRAGMA busy_timeout = 30000")
        self._locks: dict[str, asyncio.Lock] = {}
        self._closed = False
        self._create_schema()

    def _create_schema(self) -> None:
        with self._guard:
            self._connection.executescript(
                """
                CREATE TABLE IF NOT EXISTS redis_keys (
                    key TEXT PRIMARY KEY,
                    key_type TEXT NOT NULL,
                    expires_at REAL
                );

                CREATE TABLE IF NOT EXISTS redis_values (
                    key TEXT PRIMARY KEY REFERENCES redis_keys(key) ON DELETE CASCADE,
                    value TEXT NOT NULL
                );

                CREATE TABLE IF NOT EXISTS redis_hashes (
                    key TEXT NOT NULL REFERENCES redis_keys(key) ON DELETE CASCADE,
                    field TEXT NOT NULL,
                    value TEXT NOT NULL,
                    PRIMARY KEY (key, field)
                );

                CREATE TABLE IF NOT EXISTS redis_sets (
                    key TEXT NOT NULL REFERENCES redis_keys(key) ON DELETE CASCADE,
                    member TEXT NOT NULL,
                    PRIMARY KEY (key, member)
                );

                CREATE TABLE IF NOT EXISTS redis_zsets (
                    key TEXT NOT NULL REFERENCES redis_keys(key) ON DELETE CASCADE,
                    member TEXT NOT NULL,
                    score REAL NOT NULL,
                    PRIMARY KEY (key, member)
                );

                CREATE INDEX IF NOT EXISTS ix_redis_zsets_score
                    ON redis_zsets(key, score, member);
                """
            )

    @contextmanager
    def _transaction(self) -> Iterator[sqlite3.Connection]:
        with self._guard:
            if self._closed:
                raise RuntimeError("SQLite Redis adapter is closed")
            self._connection.execute("BEGIN IMMEDIATE")
            try:
                yield self._connection
            except Exception:
                self._connection.rollback()
                raise
            else:
                self._connection.commit()

    def _purge_expired(self, connection: sqlite3.Connection, key: str) -> None:
        connection.execute(
            "DELETE FROM redis_keys WHERE key = ? AND expires_at IS NOT NULL AND expires_at <= ?",
            (str(key), time()),
        )

    def _key_type(self, connection: sqlite3.Connection, key: str) -> str | None:
        self._purge_expired(connection, key)
        row = connection.execute(
            "SELECT key_type FROM redis_keys WHERE key = ?",
            (str(key),),
        ).fetchone()
        return str(row["key_type"]) if row else None

    def _ensure_type(self, connection: sqlite3.Connection, key: str, key_type: str) -> None:
        current_type = self._key_type(connection, key)
        if current_type is not None and current_type != key_type:
            raise TypeError("WRONGTYPE Operation against a key holding the wrong kind of value")
        if current_type is None:
            connection.execute(
                "INSERT INTO redis_keys(key, key_type, expires_at) VALUES (?, ?, NULL)",
                (str(key), key_type),
            )

    @staticmethod
    def _expiry(ex: int | float | None) -> float | None:
        return time() + float(ex) if ex is not None else None

    async def initialize(self) -> None:
        """Verify that the local database can be read and written."""
        await asyncio.to_thread(self._health_check)

    def _health_check(self) -> None:
        with self._guard:
            if self._closed:
                raise RuntimeError("SQLite Redis adapter is closed")
            self._connection.execute("SELECT 1").fetchone()

    async def aclose(self) -> None:
        """Close the local SQLite connection."""
        await asyncio.to_thread(self._close)

    def _close(self) -> None:
        with self._guard:
            if not self._closed:
                self._connection.close()
                self._closed = True

    async def get(self, name: str) -> str | None:
        return await asyncio.to_thread(self._get, name)

    def _get(self, name: str) -> str | None:
        with self._guard:
            key_type = self._key_type(self._connection, name)
            if key_type is None:
                return None
            if key_type != "string":
                raise TypeError("WRONGTYPE Operation against a key holding the wrong kind of value")
            row = self._connection.execute(
                "SELECT value FROM redis_values WHERE key = ?",
                (str(name),),
            ).fetchone()
            return str(row["value"]) if row else None

    async def set(
        self,
        name: str,
        value: object,
        ex: int | float | None = None,
        nx: bool = False,
        xx: bool = False,
        **kwargs: object,
    ) -> str | None:
        return await asyncio.to_thread(self._set, name, value, ex, nx, xx)

    def _set(
        self,
        name: str,
        value: object,
        ex: int | float | None,
        nx: bool,
        xx: bool,
    ) -> str | None:
        with self._transaction() as connection:
            current_type = self._key_type(connection, name)
            exists = current_type is not None
            if (nx and exists) or (xx and not exists):
                return None
            connection.execute("DELETE FROM redis_keys WHERE key = ?", (str(name),))
            connection.execute(
                "INSERT INTO redis_keys(key, key_type, expires_at) VALUES (?, 'string', ?)",
                (str(name), self._expiry(ex)),
            )
            connection.execute(
                "INSERT INTO redis_values(key, value) VALUES (?, ?)",
                (str(name), str(value)),
            )
            return "OK"

    async def delete(self, *names: str) -> int:
        return await asyncio.to_thread(self._delete, names)

    def _delete(self, names: tuple[str, ...]) -> int:
        with self._transaction() as connection:
            deleted = 0
            for name in names:
                self._purge_expired(connection, name)
                cursor = connection.execute("DELETE FROM redis_keys WHERE key = ?", (str(name),))
                deleted += max(0, cursor.rowcount)
            return deleted

    async def exists(self, *names: str) -> int:
        return await asyncio.to_thread(self._exists, names)

    def _exists(self, names: tuple[str, ...]) -> int:
        with self._guard:
            count = 0
            for name in names:
                if self._key_type(self._connection, name) is not None:
                    count += 1
            return count

    async def expire(self, name: str, time_seconds: int | float) -> bool:
        return await asyncio.to_thread(self._expire, name, time_seconds)

    def _expire(self, name: str, time_seconds: int | float) -> bool:
        with self._transaction() as connection:
            if self._key_type(connection, name) is None:
                return False
            connection.execute(
                "UPDATE redis_keys SET expires_at = ? WHERE key = ?",
                (self._expiry(time_seconds), str(name)),
            )
            return True

    async def incr(self, name: str, amount: int = 1) -> int:
        return await asyncio.to_thread(self._incr, name, amount)

    def _incr(self, name: str, amount: int) -> int:
        with self._transaction() as connection:
            current_type = self._key_type(connection, name)
            if current_type not in (None, "string"):
                raise TypeError("WRONGTYPE Operation against a key holding the wrong kind of value")
            existing = connection.execute(
                "SELECT expires_at FROM redis_keys WHERE key = ?",
                (str(name),),
            ).fetchone()
            expires_at = existing["expires_at"] if existing else None
            row = connection.execute(
                "SELECT value FROM redis_values WHERE key = ?",
                (str(name),),
            ).fetchone()
            current = int(row["value"]) if row else 0
            updated = current + int(amount)
            connection.execute("DELETE FROM redis_keys WHERE key = ?", (str(name),))
            connection.execute(
                "INSERT INTO redis_keys(key, key_type, expires_at) VALUES (?, 'string', ?)",
                (str(name), expires_at),
            )
            connection.execute(
                "INSERT INTO redis_values(key, value) VALUES (?, ?)",
                (str(name), str(updated)),
            )
            return updated

    async def hgetall(self, name: str) -> dict[str, str]:
        return await asyncio.to_thread(self._hgetall, name)

    def _hgetall(self, name: str) -> dict[str, str]:
        with self._guard:
            if self._key_type(self._connection, name) is None:
                return {}
            if self._key_type(self._connection, name) != "hash":
                raise TypeError("WRONGTYPE Operation against a key holding the wrong kind of value")
            rows = self._connection.execute(
                "SELECT field, value FROM redis_hashes WHERE key = ?",
                (str(name),),
            ).fetchall()
            return {str(row["field"]): str(row["value"]) for row in rows}

    async def get_cached_tree_records(
        self,
        username: str,
    ) -> tuple[list[dict[str, object]], list[dict[str, object]]] | None:
        """Use SQLite JSON1 to return file-tree fields without decoding stored chunk-link arrays."""

        try:
            return await asyncio.to_thread(self._get_cached_tree_records, username)
        except sqlite3.OperationalError as error:
            if "no such function" in str(error).casefold():
                # Older Android SQLite builds may not include JSON1. The Redis
                # facade falls back to the generic hash reader in that case.
                return None
            raise

    def _get_cached_tree_records(
        self,
        username: str,
    ) -> tuple[list[dict[str, object]], list[dict[str, object]]]:
        directory_key = f"user:{username}:directories"
        file_key = f"user:{username}:files"

        with self._guard:
            if self._closed:
                raise RuntimeError("SQLite Redis adapter is closed")

            for key in (directory_key, file_key):
                key_type = self._key_type(self._connection, key)
                if key_type is not None and key_type != "hash":
                    raise TypeError("WRONGTYPE Operation against a key holding the wrong kind of value")

            rows = self._connection.execute(
                """
                SELECT key,
                       json_extract(value, '$.id') AS id,
                       json_extract(value, '$.path') AS path,
                       json_extract(value, '$.directory_id') AS directory_id,
                       json_extract(value, '$.name') AS name,
                       json_extract(value, '$.type') AS type,
                       json_extract(value, '$.size') AS size,
                       json_extract(value, '$.description') AS description,
                       json_extract(value, '$.modified_at') AS modified_at,
                       json_extract(value, '$.deleted_at') AS deleted_at,
                       json_extract(value, '$.username') AS username,
                       json_extract(value, '$.public_slug') AS public_slug,
                       COALESCE(json_extract(value, '$.total_parts'), json_array_length(value, '$.links'), 0) AS total_parts
                FROM redis_hashes
                WHERE key IN (?, ?)
                """,
                (directory_key, file_key),
            ).fetchall()

        directories: list[dict[str, object]] = []
        files: list[dict[str, object]] = []
        for row in rows:
            deleted_at = row["deleted_at"]
            if str(row["key"]) == directory_key:
                directories.append({
                    "id": row["id"],
                    "path": str(row["path"] or ""),
                    "modified_at": row["modified_at"],
                    "deleted_at": deleted_at,
                    "public_slug": str(row["public_slug"] or ""),
                    "username": str(row["username"] or username),
                    "is_deleted": bool(deleted_at),
                })
                continue

            name = str(row["name"] or "")
            if name == ".clipboard.json":
                continue
            files.append({
                "id": row["id"],
                "directory_id": row["directory_id"],
                "name": name,
                "type": str(row["type"] or ""),
                "size": int(row["size"] or 0),
                "modified_at": row["modified_at"],
                "deleted_at": deleted_at,
                "username": str(row["username"] or username),
                "public_slug": str(row["public_slug"] or ""),
                "description": row["description"],
                "total_parts": int(row["total_parts"] or 0),
                "is_deleted": bool(deleted_at),
            })

        directories.sort(key=lambda item: (bool(item["is_deleted"]), str(item["path"]).casefold()))
        files.sort(key=lambda item: (bool(item["is_deleted"]), str(item["name"]).casefold()))
        return directories, files

    async def hgetall_many(self, names: tuple[str, ...] | list[str]) -> dict[str, dict[str, str]]:
        """Read several hashes in one SQLite worker dispatch and one indexed query."""

        normalized_names = tuple(dict.fromkeys(str(name) for name in names))
        return await asyncio.to_thread(self._hgetall_many, normalized_names)

    def _hgetall_many(self, names: tuple[str, ...]) -> dict[str, dict[str, str]]:
        result = {name: {} for name in names}
        if not names:
            return result

        placeholders = ",".join("?" for _ in names)
        with self._guard:
            if self._closed:
                raise RuntimeError("SQLite Redis adapter is closed")

            for name in names:
                key_type = self._key_type(self._connection, name)
                if key_type is not None and key_type != "hash":
                    raise TypeError("WRONGTYPE Operation against a key holding the wrong kind of value")

            rows = self._connection.execute(
                f"SELECT key, field, value FROM redis_hashes WHERE key IN ({placeholders})",
                names,
            ).fetchall()

            for row in rows:
                result[str(row["key"])][str(row["field"])] = str(row["value"])

        return result

    async def hget(self, name: str, key: str) -> str | None:
        return await asyncio.to_thread(self._hget, name, key)

    def _hget(self, name: str, field: str) -> str | None:
        with self._guard:
            if self._key_type(self._connection, name) is None:
                return None
            if self._key_type(self._connection, name) != "hash":
                raise TypeError("WRONGTYPE Operation against a key holding the wrong kind of value")
            row = self._connection.execute(
                "SELECT value FROM redis_hashes WHERE key = ? AND field = ?",
                (str(name), str(field)),
            ).fetchone()
            return str(row["value"]) if row else None

    async def hset(
        self,
        name: str,
        key: str | None = None,
        value: object | None = None,
        mapping: Mapping[str, object] | None = None,
        items: list[object] | None = None,
    ) -> int:
        return await asyncio.to_thread(self._hset, name, key, value, mapping, items)

    def _hset(
        self,
        name: str,
        key: str | None,
        value: object | None,
        mapping: Mapping[str, object] | None,
        items: list[object] | None,
    ) -> int:
        entries: dict[str, object] = dict(mapping or {})
        if key is not None:
            if value is None:
                raise TypeError("hset() requires a value when a field is supplied")
            entries[str(key)] = value
        if items:
            if len(items) % 2:
                raise ValueError("hset items must contain field/value pairs")
            entries.update({str(items[i]): items[i + 1] for i in range(0, len(items), 2)})

        if not entries:
            return 0

        with self._transaction() as connection:
            self._ensure_type(connection, name, "hash")
            fields = [str(field) for field in entries]
            existing: set[str] = set()
            for offset in range(0, len(fields), 500):
                batch = fields[offset:offset + 500]
                placeholders = ",".join("?" for _ in batch)
                rows = connection.execute(
                    f"SELECT field FROM redis_hashes WHERE key = ? AND field IN ({placeholders})",
                    (str(name), *batch),
                ).fetchall()
                existing.update(str(row["field"]) for row in rows)
            added = sum(1 for field in fields if field not in existing)
            connection.executemany(
                """
                INSERT INTO redis_hashes(key, field, value) VALUES (?, ?, ?)
                ON CONFLICT(key, field) DO UPDATE SET value = excluded.value
                """,
                [(str(name), str(field), str(item_value)) for field, item_value in entries.items()],
            )
            return added

    async def replace_hashes(self, hashes: Mapping[str, Mapping[str, object]]) -> None:
        """Atomically replace multiple metadata hashes using bulk inserts."""

        normalized = {
            str(name): {str(field): str(value) for field, value in mapping.items()}
            for name, mapping in hashes.items()
        }
        await asyncio.to_thread(self._replace_hashes, normalized)

    def _replace_hashes(self, hashes: dict[str, dict[str, str]]) -> None:
        with self._transaction() as connection:
            for name, mapping in hashes.items():
                connection.execute("DELETE FROM redis_keys WHERE key = ?", (name,))
                if not mapping:
                    continue
                connection.execute(
                    "INSERT INTO redis_keys(key, key_type, expires_at) VALUES (?, 'hash', NULL)",
                    (name,),
                )
                connection.executemany(
                    "INSERT INTO redis_hashes(key, field, value) VALUES (?, ?, ?)",
                    [(name, field, value) for field, value in mapping.items()],
                )

    async def hdel(self, name: str, *keys: str) -> int:
        return await asyncio.to_thread(self._hdel, name, keys)

    def _hdel(self, name: str, fields: tuple[str, ...]) -> int:
        with self._transaction() as connection:
            if self._key_type(connection, name) != "hash":
                return 0
            deleted = 0
            for field in fields:
                cursor = connection.execute(
                    "DELETE FROM redis_hashes WHERE key = ? AND field = ?",
                    (str(name), str(field)),
                )
                deleted += max(0, cursor.rowcount)
            remaining = connection.execute(
                "SELECT 1 FROM redis_hashes WHERE key = ? LIMIT 1",
                (str(name),),
            ).fetchone()
            if remaining is None:
                connection.execute("DELETE FROM redis_keys WHERE key = ?", (str(name),))
            return deleted

    async def hexists(self, name: str, key: str) -> bool:
        return await asyncio.to_thread(self._hexists, name, key)

    def _hexists(self, name: str, field: str) -> bool:
        with self._guard:
            if self._key_type(self._connection, name) != "hash":
                return False
            return self._connection.execute(
                "SELECT 1 FROM redis_hashes WHERE key = ? AND field = ?",
                (str(name), str(field)),
            ).fetchone() is not None

    async def sadd(self, name: str, *values: str) -> int:
        return await asyncio.to_thread(self._sadd, name, values)

    def _sadd(self, name: str, values: tuple[str, ...]) -> int:
        with self._transaction() as connection:
            self._ensure_type(connection, name, "set")
            added = 0
            for value in values:
                cursor = connection.execute(
                    "INSERT OR IGNORE INTO redis_sets(key, member) VALUES (?, ?)",
                    (str(name), str(value)),
                )
                added += max(0, cursor.rowcount)
            return added

    async def srem(self, name: str, *values: str) -> int:
        return await asyncio.to_thread(self._srem, name, values)

    def _srem(self, name: str, values: tuple[str, ...]) -> int:
        with self._transaction() as connection:
            if self._key_type(connection, name) != "set":
                return 0
            removed = 0
            for value in values:
                cursor = connection.execute(
                    "DELETE FROM redis_sets WHERE key = ? AND member = ?",
                    (str(name), str(value)),
                )
                removed += max(0, cursor.rowcount)
            if connection.execute(
                "SELECT 1 FROM redis_sets WHERE key = ? LIMIT 1", (str(name),)
            ).fetchone() is None:
                connection.execute("DELETE FROM redis_keys WHERE key = ?", (str(name),))
            return removed

    async def smembers(self, name: str) -> set[str]:
        return await asyncio.to_thread(self._smembers, name)

    def _smembers(self, name: str) -> set[str]:
        with self._guard:
            if self._key_type(self._connection, name) != "set":
                return set()
            rows = self._connection.execute(
                "SELECT member FROM redis_sets WHERE key = ?",
                (str(name),),
            ).fetchall()
            return {str(row["member"]) for row in rows}

    async def zadd(self, name: str, mapping: Mapping[str, float]) -> int:
        return await asyncio.to_thread(self._zadd, name, mapping)

    def _zadd(self, name: str, mapping: Mapping[str, float]) -> int:
        with self._transaction() as connection:
            self._ensure_type(connection, name, "zset")
            added = 0
            for member, score in mapping.items():
                exists = connection.execute(
                    "SELECT 1 FROM redis_zsets WHERE key = ? AND member = ?",
                    (str(name), str(member)),
                ).fetchone()
                if exists is None:
                    added += 1
                connection.execute(
                    """
                    INSERT INTO redis_zsets(key, member, score) VALUES (?, ?, ?)
                    ON CONFLICT(key, member) DO UPDATE SET score = excluded.score
                    """,
                    (str(name), str(member), float(score)),
                )
            return added

    async def zrange(
        self,
        name: str,
        start: int,
        end: int,
        withscores: bool = False,
    ) -> list[Any]:
        return await asyncio.to_thread(self._zrange, name, start, end, withscores)

    def _zrange(self, name: str, start: int, end: int, withscores: bool) -> list[Any]:
        with self._guard:
            if self._key_type(self._connection, name) != "zset":
                return []
            rows = self._connection.execute(
                "SELECT member, score FROM redis_zsets WHERE key = ? ORDER BY score, member",
                (str(name),),
            ).fetchall()
            values = [(str(row["member"]), float(row["score"])) for row in rows]
            length = len(values)
            first = max(0, start if start >= 0 else length + start)
            last = min(length - 1, end if end >= 0 else length + end)
            if last < first:
                return []
            selected = values[first:last + 1]
            return selected if withscores else [member for member, _ in selected]

    async def zrem(self, name: str, *values: str) -> int:
        return await asyncio.to_thread(self._zrem, name, values)

    def _zrem(self, name: str, values: tuple[str, ...]) -> int:
        with self._transaction() as connection:
            if self._key_type(connection, name) != "zset":
                return 0
            removed = 0
            for value in values:
                cursor = connection.execute(
                    "DELETE FROM redis_zsets WHERE key = ? AND member = ?",
                    (str(name), str(value)),
                )
                removed += max(0, cursor.rowcount)
            if connection.execute(
                "SELECT 1 FROM redis_zsets WHERE key = ? LIMIT 1", (str(name),)
            ).fetchone() is None:
                connection.execute("DELETE FROM redis_keys WHERE key = ?", (str(name),))
            return removed

    async def zcard(self, name: str) -> int:
        return await asyncio.to_thread(self._zcard, name)

    def _zcard(self, name: str) -> int:
        with self._guard:
            if self._key_type(self._connection, name) != "zset":
                return 0
            row = self._connection.execute(
                "SELECT COUNT(*) AS n FROM redis_zsets WHERE key = ?",
                (str(name),),
            ).fetchone()
            return int(row["n"])

    async def zscore(self, name: str, value: str) -> float | None:
        return await asyncio.to_thread(self._zscore, name, value)

    def _zscore(self, name: str, value: str) -> float | None:
        with self._guard:
            if self._key_type(self._connection, name) != "zset":
                return None
            row = self._connection.execute(
                "SELECT score FROM redis_zsets WHERE key = ? AND member = ?",
                (str(name), str(value)),
            ).fetchone()
            return float(row["score"]) if row else None

    @staticmethod
    def _score_bound(value: object) -> float:
        normalized = str(value).lower()
        if normalized in {"-inf", "-infinity"}:
            return float("-inf")
        if normalized in {"+inf", "inf", "+infinity", "infinity"}:
            return float("inf")
        return float(value)

    async def zremrangebyscore(self, name: str, minimum: object, maximum: object) -> int:
        return await asyncio.to_thread(self._zremrangebyscore, name, minimum, maximum)

    def _zremrangebyscore(self, name: str, minimum: object, maximum: object) -> int:
        low = self._score_bound(minimum)
        high = self._score_bound(maximum)
        with self._transaction() as connection:
            if self._key_type(connection, name) != "zset":
                return 0
            cursor = connection.execute(
                "DELETE FROM redis_zsets WHERE key = ? AND score >= ? AND score <= ?",
                (str(name), low, high),
            )
            removed = max(0, cursor.rowcount)
            if connection.execute(
                "SELECT 1 FROM redis_zsets WHERE key = ? LIMIT 1", (str(name),)
            ).fetchone() is None:
                connection.execute("DELETE FROM redis_keys WHERE key = ?", (str(name),))
            return removed

    def lock(
        self,
        name: str,
        timeout: float | None = None,
        blocking_timeout: float | None = None,
        **kwargs: object,
    ) -> _SQLiteLock:
        """Return a process-local async lock for the single embedded API process."""
        del timeout, kwargs
        with self._guard:
            lock = self._locks.setdefault(str(name), asyncio.Lock())
        return _SQLiteLock(lock, blocking_timeout)

    async def eval(self, script: str, numkeys: int, *keys_and_args: object) -> int:
        """Handle the known ingestion-queue Lua scripts using atomic SQLite transactions."""
        return await asyncio.to_thread(self._eval, script, int(numkeys), keys_and_args)

    def _eval(self, script: str, numkeys: int, values: tuple[object, ...]) -> int:
        marker = next(
            (
                item for item in (
                    "storelimitless-ingestion-enqueue",
                    "storelimitless-ingestion-renew-ticket",
                    "storelimitless-ingestion-claim",
                    "storelimitless-ingestion-renew-lease",
                    "storelimitless-ingestion-release-lease",
                    "storelimitless-ingestion-cancel-ticket",
                    "storelimitless-ingestion-reap-expired-leases",
                )
                if item in script
            ),
            None,
        )
        if marker is None:
            raise NotImplementedError("SQLite Redis adapter only supports the StoreLimitless ingestion scripts")

        keys = [str(item) for item in values[:numkeys]]
        args = values[numkeys:]

        with self._transaction() as connection:
            if marker == "storelimitless-ingestion-enqueue":
                queue_key, sequence_key, ticket_key = keys
                ticket_id, ttl = str(args[0]), float(args[1])
                self._ensure_type(connection, sequence_key, "string")
                row = connection.execute(
                    "SELECT value FROM redis_values WHERE key = ?",
                    (sequence_key,),
                ).fetchone()
                sequence = (int(row["value"]) if row else 0) + 1
                connection.execute(
                    "INSERT INTO redis_values(key, value) VALUES (?, ?) "
                    "ON CONFLICT(key) DO UPDATE SET value = excluded.value",
                    (sequence_key, str(sequence)),
                )
                self._ensure_type(connection, ticket_key, "string")
                connection.execute(
                    "INSERT INTO redis_values(key, value) VALUES (?, ?) "
                    "ON CONFLICT(key) DO UPDATE SET value = excluded.value",
                    (ticket_key, ticket_id),
                )
                connection.execute(
                    "UPDATE redis_keys SET expires_at = ? WHERE key = ?",
                    (time() + ttl, ticket_key),
                )
                self._ensure_type(connection, queue_key, "zset")
                connection.execute(
                    "INSERT INTO redis_zsets(key, member, score) VALUES (?, ?, ?) "
                    "ON CONFLICT(key, member) DO UPDATE SET score = excluded.score",
                    (queue_key, ticket_id, float(sequence)),
                )
                return sequence

            if marker == "storelimitless-ingestion-renew-ticket":
                ticket_key = keys[0]
                ttl = float(args[0])
                if self._key_type(connection, ticket_key) is None:
                    return 0
                connection.execute(
                    "UPDATE redis_keys SET expires_at = ? WHERE key = ?",
                    (time() + ttl, ticket_key),
                )
                return 1

            if marker == "storelimitless-ingestion-claim":
                queue_key, active_key, ticket_key = keys
                ticket_id = str(args[0])
                now_ms = float(args[1])
                concurrency = int(args[2])
                prefix = str(args[3])
                lease_ttl_ms = float(args[4])

                queued = connection.execute(
                    "SELECT member FROM redis_zsets WHERE key = ? ORDER BY score, member",
                    (queue_key,),
                ).fetchall()
                for row in queued:
                    queued_id = str(row["member"])
                    queued_ticket_key = prefix + queued_id
                    if self._key_type(connection, queued_ticket_key) is None:
                        connection.execute(
                            "DELETE FROM redis_zsets WHERE key = ? AND member = ?",
                            (queue_key, queued_id),
                        )

                if self._key_type(connection, ticket_key) is None:
                    connection.execute(
                        "DELETE FROM redis_zsets WHERE key = ? AND member = ?",
                        (queue_key, ticket_id),
                    )
                    return -2

                head = connection.execute(
                    "SELECT member FROM redis_zsets WHERE key = ? ORDER BY score, member LIMIT 1",
                    (queue_key,),
                ).fetchone()
                if head is None:
                    return -1
                if str(head["member"]) != ticket_id:
                    return 0

                connection.execute(
                    "DELETE FROM redis_zsets WHERE key = ? AND score <= ?",
                    (active_key, now_ms - lease_ttl_ms),
                )
                active = connection.execute(
                    "SELECT COUNT(*) AS n FROM redis_zsets WHERE key = ?",
                    (active_key,),
                ).fetchone()
                if int(active["n"]) >= concurrency:
                    return 0

                self._ensure_type(connection, active_key, "zset")
                connection.execute(
                    "INSERT INTO redis_zsets(key, member, score) VALUES (?, ?, ?) "
                    "ON CONFLICT(key, member) DO UPDATE SET score = excluded.score",
                    (active_key, ticket_id, now_ms),
                )
                connection.execute(
                    "DELETE FROM redis_zsets WHERE key = ? AND member = ?",
                    (queue_key, ticket_id),
                )
                connection.execute("DELETE FROM redis_keys WHERE key = ?", (ticket_key,))
                return 1

            if marker == "storelimitless-ingestion-renew-lease":
                active_key = keys[0]
                ticket_id, now_ms = str(args[0]), float(args[1])
                row = connection.execute(
                    "SELECT score FROM redis_zsets WHERE key = ? AND member = ?",
                    (active_key, ticket_id),
                ).fetchone()
                if row is None:
                    return 0
                connection.execute(
                    "UPDATE redis_zsets SET score = ? WHERE key = ? AND member = ?",
                    (now_ms, active_key, ticket_id),
                )
                return 1

            if marker == "storelimitless-ingestion-release-lease":
                active_key = keys[0]
                cursor = connection.execute(
                    "DELETE FROM redis_zsets WHERE key = ? AND member = ?",
                    (active_key, str(args[0])),
                )
                self._drop_empty_zset_key(connection, active_key)
                return max(0, cursor.rowcount)

            if marker == "storelimitless-ingestion-cancel-ticket":
                queue_key, ticket_key = keys
                ticket_id = str(args[0])
                cursor = connection.execute(
                    "DELETE FROM redis_zsets WHERE key = ? AND member = ?",
                    (queue_key, ticket_id),
                )
                removed = max(0, cursor.rowcount)
                removed += max(
                    0,
                    connection.execute(
                        "DELETE FROM redis_keys WHERE key = ?",
                        (ticket_key,),
                    ).rowcount,
                )
                self._drop_empty_zset_key(connection, queue_key)
                return removed

            if marker == "storelimitless-ingestion-reap-expired-leases":
                active_key = keys[0]
                cursor = connection.execute(
                    "DELETE FROM redis_zsets WHERE key = ? AND score <= ?",
                    (active_key, float(args[0])),
                )
                self._drop_empty_zset_key(connection, active_key)
                return max(0, cursor.rowcount)

        return 0

    @staticmethod
    def _drop_empty_zset_key(connection: sqlite3.Connection, key: str) -> None:
        if connection.execute(
            "SELECT 1 FROM redis_zsets WHERE key = ? LIMIT 1",
            (str(key),),
        ).fetchone() is None:
            connection.execute("DELETE FROM redis_keys WHERE key = ?", (str(key),))
