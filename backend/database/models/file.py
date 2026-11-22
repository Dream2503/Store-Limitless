"""
File model and persistence operations. File metadata is stored in PostgreSQL and mirrored in Redis for lookup, listing, trash, and restore operations.
"""

from asyncio import Lock, to_thread
from datetime import datetime, timedelta, timezone
from pathlib import Path
from typing import Any, cast

from pydantic import BaseModel, ConfigDict, Field
from backend.database.postgres_types import Jsonb

from backend.database.connection import POOL
from backend.database.redis_server import Redis
from core.data_center import Database
from core.utils import write_log


SYSTEM_CLIPBOARD_FILE_NAME = ".clipboard.json"
_FILE_LINK_UPDATE_LOCKS: dict[tuple[str, int], Lock] = {}


class File(BaseModel):
    """Represent a stored file, including its parent directory, content metadata, data-center links, owner, and trash state."""
    model_config = ConfigDict(from_attributes=True)

    id: int | None = None
    directory_id: int
    name: str
    type: str
    size: int
    modified_at: datetime = Field(default_factory=lambda: datetime.now(timezone.utc))
    deleted_at: datetime | None = None
    data_center: str
    links: list[tuple[str, str | None]]
    username: str
    public_slug: str = ""

    def __repr__(self) -> str:
        """Return a readable representation of the file metadata."""

        return (
            f"File(id={self.id}, "
            f"directory_id={self.directory_id}, "
            f"name={self.name!r}, "
            f"type={self.type}, "
            f"size={self.size}, "
            f"modified_at={self.modified_at}, "
            f"deleted_at={self.deleted_at}, "
            f"data_center={self.data_center!r}, "
            f"link_parts={len(self.links)}, "
            f"username={self.username!r}, "
            f"public_slug={self.public_slug!r})"
        )

    def _save_to_database(self) -> None:
        """Choose an available active filename and insert its metadata in one synchronous PostgreSQL transaction."""

        with POOL.connection() as connection:
            try:
                existing = connection.execute(
                    """
                    SELECT 1
                    FROM files
                    WHERE username = %s
                      AND directory_id = %s
                      AND name = %s
                      AND deleted_at IS NULL
                    LIMIT 1;
                    """,
                    (self.username, self.directory_id, self.name),
                ).fetchone()

                if existing is not None:
                    path: Path = Path(self.name)
                    stem, extension = path.stem, path.suffix
                    suffix = 1
                    candidate = f"{stem}({suffix}){extension}"

                    while connection.execute(
                        """
                        SELECT 1
                        FROM files
                        WHERE username = %s
                          AND directory_id = %s
                          AND name = %s
                          AND deleted_at IS NULL
                        LIMIT 1;
                        """,
                        (self.username, self.directory_id, candidate),
                    ).fetchone() is not None:
                        suffix += 1
                        candidate = f"{stem}({suffix}){extension}"

                    self.name = candidate

                inserted = connection.execute(
                    """
                    INSERT INTO files (directory_id, name, type, size, modified_at, data_center, links, deleted_at, username)
                    VALUES (%s, %s, %s, %s, %s, %s, %s, %s, %s)
                    RETURNING id, public_slug;
                    """,
                    (
                        self.directory_id,
                        self.name,
                        self.type,
                        self.size,
                        self.modified_at,
                        self.data_center,
                        Jsonb(self.links),
                        self.deleted_at,
                        self.username,
                    ),
                ).fetchone()

                if inserted is None:
                    raise RuntimeError("PostgreSQL did not return the inserted file ID and public slug")

                self.id = int(inserted["id"])
                self.public_slug = str(inserted["public_slug"])
                connection.commit()

            except Exception as error:
                connection.rollback()
                write_log("ERROR", Database, "INSERT FILE", self.username, f"Failed to insert file: {error}")
                raise

    async def save(self) -> None:
        """
        Insert file metadata using an indexed, directory-scoped PostgreSQL lookup without blocking the async event loop.
        Cache the saved file in Redis after the database transaction commits.
        """

        await to_thread(self._save_to_database)

        try:
            await Redis.set(f"user:{self.username}:files", self)
        except Exception as error:
            write_log(
                "ERROR",
                Database,
                "INSERT FILE CACHE",
                self.username,
                f"File metadata committed but Redis cache update failed: {error}",
            )
            raise

    @classmethod
    async def get(
            cls,
            username: str,
            *,
            fid: int | None = None,
            did: int | None = None,
            name: str | None = None,
            trash: bool = False
    ) -> "File | None":
        """Retrieve one file by ID or by directory ID and name, respecting the requested trash state. Return None when no matching file exists."""

        if fid is not None:
            try:
                file: File = cast("File", await Redis.get(f"user:{username}:files {fid}", "File"))

            except KeyError:
                return None

            if trash != (file.deleted_at is not None):
                return None

            return file

        elif did is not None and name is not None:
            files: list[File] = cast("list[File]", await Redis.get(f"user:{username}:files", "File"))

            for file in files:
                if file.directory_id != did or file.name != name or trash != (file.deleted_at is not None):
                    continue

                return file

        return None

    @classmethod
    async def get_all(cls, username: str, *, directory_id: int | None = None, file_name: str | None = None, trash: bool = False) -> list["File"]:
        """Return the user’s files, optionally filtered by directory, case-insensitive name substring, and trash state."""

        files: list[File] = cast("list[File]", await Redis.get(f"user:{username}:files", "File"))
        query: str | None = file_name.strip().casefold() if file_name else None
        result: list[File] = []

        for file in files:
            # The account clipboard is an internal file-backed system record, not a
            # user-visible file and should not inflate normal storage summaries.
            if file.name == SYSTEM_CLIPBOARD_FILE_NAME:
                continue

            if trash != (file.deleted_at is not None):
                continue

            if directory_id is not None and file.directory_id != directory_id:
                continue

            if query is not None and query not in file.name.casefold():
                continue

            result.append(file)

        result.sort(key=lambda file: file.name.casefold())
        return result

    async def update(self) -> None:
        """Persist the file’s mutable metadata to PostgreSQL and update its Redis cache entry. Raise ValueError if the file has no ID."""

        if self.id is None:
            raise ValueError("File has no ID")

        with POOL.connection() as connection:
            try:
                updated = connection.execute(
                    """
                    UPDATE files
                    SET directory_id = %s,
                        name         = %s,
                        type         = %s,
                        size          = %s,
                        modified_at  = %s,
                        deleted_at   = %s,
                        data_center  = %s,
                        links        = %s
                    WHERE id = %s
                    RETURNING public_slug;
                    """,
                    (
                        self.directory_id,
                        self.name,
                        self.type,
                        self.size,
                        self.modified_at,
                        self.deleted_at,
                        self.data_center,
                        Jsonb(self.links),
                        self.id,
                    ),
                ).fetchone()

                if updated is not None:
                    self.public_slug = str(updated["public_slug"])

                connection.commit()
                await Redis.set(f"user:{self.username}:files", self)

            except Exception as e:
                connection.rollback()
                write_log("ERROR", Database, "UPDATE FILE", self.username, f"Failed to update file: {e}")
                raise

    async def download_part(
            self,
            part_index: int,
            provider: Any,
            expected_size: int | None = None,
    ) -> bytes:
        """Download a stored part using only the retrieval strategy supported by its provider."""

        if part_index < 0 or part_index >= len(self.links):
            raise IndexError(f"Chunk index {part_index} is outside file {self.id}'s link list")

        message_reference, cdn_url = self.links[part_index]

        if bool(getattr(provider, "USES_CDN", False)):
            # Discord's cached attachment URL is the fast path. Its provider method
            # refreshes the URL from the message API whenever the CDN URL has expired.
            data, refreshed_cdn_url = await provider.download_with_cdn(
                message_reference,
                cdn_url,
                expected_size,
            )
            if refreshed_cdn_url != cdn_url:
                await self.update_cdn_link(part_index, refreshed_cdn_url)
        else:
            # Message-only providers (currently Telegram) must never use CDN URLs.
            # Also clean up legacy non-null CDN fields in one persisted update.
            if any(stored_cdn_url is not None for _, stored_cdn_url in self.links):
                await self.clear_cdn_links()
            data = await provider.download(message_reference)

        if expected_size is not None and len(data) != expected_size:
            raise OSError(f"Downloaded {len(data)} bytes; expected {expected_size}")

        return data

    async def clear_cdn_links(self) -> None:
        """Set every stored CDN field to JSON null for a message-only provider."""

        if self.id is None:
            raise ValueError("File has no ID")

        lock = _FILE_LINK_UPDATE_LOCKS.setdefault((self.username, self.id), Lock())
        async with lock:
            if not any(cdn_url is not None for _, cdn_url in self.links):
                return

            normalized_links = [(message_reference, None) for message_reference, _ in self.links]
            with POOL.connection() as connection:
                try:
                    updated = connection.execute(
                        """
                        UPDATE files
                        SET links = %s
                        WHERE id = %s
                          AND username = %s
                        RETURNING links;
                        """,
                        (Jsonb(normalized_links), self.id, self.username),
                    ).fetchone()

                    if updated is None:
                        raise ValueError(f"File {self.id} no longer exists for user {self.username!r}")

                    connection.commit()
                except Exception:
                    connection.rollback()
                    raise

            raw_links = updated["links"]
            self.links = [
                (str(pair[0]), str(pair[1]) if pair[1] is not None else None)
                for pair in raw_links
            ]
            await Redis.set(f"user:{self.username}:files", self)

    async def update_cdn_link(self, part_index: int, cdn_url: str | None) -> None:
        """Atomically refresh one chunk's cached CDN URL in PostgreSQL and Redis."""

        if self.id is None:
            raise ValueError("File has no ID")
        if part_index < 0 or part_index >= len(self.links):
            raise IndexError(f"Chunk index {part_index} is outside file {self.id}'s link list")

        lock = _FILE_LINK_UPDATE_LOCKS.setdefault((self.username, self.id), Lock())
        async with lock:
            _, current_cdn_url = self.links[part_index]
            if current_cdn_url == cdn_url:
                return

            with POOL.connection() as connection:
                try:
                    updated = connection.execute(
                        """
                        UPDATE files
                        SET links = jsonb_set(
                            links,
                            ARRAY[%s::text, '1'],
                            COALESCE(to_jsonb(%s::text), 'null'::jsonb),
                            true
                        )
                        WHERE id = %s
                          AND username = %s
                        RETURNING links;
                        """,
                        (str(part_index), cdn_url, self.id, self.username),
                    ).fetchone()

                    if updated is None:
                        raise ValueError(f"File {self.id} no longer exists for user {self.username!r}")

                    connection.commit()
                except Exception:
                    connection.rollback()
                    raise

            raw_links = updated["links"]
            self.links = [
                (str(pair[0]), str(pair[1]) if pair[1] is not None else None)
                for pair in raw_links
            ]
            await Redis.set(f"user:{self.username}:files", self)

    async def move_to_trash(self) -> None:
        """Mark the file as deleted by setting deleted_at and modified_at to the current UTC time, then persist the change."""

        if self.id is None:
            raise ValueError("File has no ID")

        self.modified_at = datetime.now(timezone.utc)
        self.deleted_at = self.modified_at
        await self.update()

    async def delete(self) -> None:
        """Permanently delete the file record from PostgreSQL and remove its individual Redis cache entry."""

        if self.id is None:
            raise ValueError("File has no ID")

        with POOL.connection() as connection:
            try:
                connection.execute(
                    """
                    DELETE
                    FROM files
                    WHERE id = %s;
                    """,
                    (self.id,),
                )
                connection.commit()
                await Redis.delete(f"user:{self.username}:files {self.id}", "File")

            except Exception as e:
                connection.rollback()
                write_log("ERROR", Database, "DELETE FILE", str(self.id), f"Failed to delete file: {e}")
                raise

    async def restore(self) -> None:
        """Restore a trashed file by clearing deleted_at, updating modified_at, and persisting the change."""

        if self.id is None:
            raise ValueError("File has no ID")

        self.deleted_at = None
        self.modified_at = datetime.now(timezone.utc)
        await self.update()

    @classmethod
    async def purge_expired(cls, username: str, older_than_days: int = 30) -> None:
        """Permanently delete files that have remained in the user’s trash longer than older_than_days, removing their Redis entries too."""

        files: list[File] = cast("list[File]", await Redis.get(f"user:{username}:files", "File"))
        cutoff: datetime = datetime.now(timezone.utc) - timedelta(days=older_than_days)
        expired: list[File] = [file for file in files if file.deleted_at is not None and file.deleted_at < cutoff]

        if not expired:
            return

        with POOL.connection() as connection:
            try:

                connection.execute(
                    """
                    DELETE
                    FROM files
                    WHERE username = %s
                      AND id = ANY (%s);
                    """,
                    (
                        username,
                        [file.id for file in expired],
                    ),
                )
                connection.commit()

                for file in expired:
                    await Redis.delete(f"user:{username}:files {file.id}", "File")

            except Exception as e:
                connection.rollback()
                write_log("ERROR", Database, "PURGE FILE TRASH", username, f"Failed to purge file trash: {e}")
                raise
