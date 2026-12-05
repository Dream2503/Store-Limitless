"""
File model and persistence operations. File metadata is stored in PostgreSQL and mirrored in Redis for lookup, listing, trash, and restore operations.
"""

from asyncio import Lock, to_thread
from collections.abc import AsyncGenerator, Callable
from datetime import datetime, timedelta, timezone
from pathlib import Path
from typing import Any, cast

from pydantic import Field
from .base import StoreLimitlessModel
from backend.database.postgres_types import Jsonb

from backend.database.connection import POOL
from backend.database.redis_server import Redis
from core.storage import Database
from core.utils import write_log


SYSTEM_CLIPBOARD_FILE_NAME = ".clipboard.json"
_FILE_LINK_UPDATE_LOCKS: dict[tuple[str, int], Lock] = {}


class File(StoreLimitlessModel):
    """Represent a stored file, including its parent directory, content metadata, storage links, owner, and trash state."""

    id: int | None = None
    directory_id: int
    name: str
    type: str
    size: int
    description: str | None = None
    metadata_checked: bool = Field(default=False, exclude=True)
    modified_at: datetime = Field(default_factory=lambda: datetime.now(timezone.utc))
    deleted_at: datetime | None = None
    links: list[tuple[str, str | None]]
    links_loaded: bool = Field(default=True, exclude=True)
    cached_part_count: int = Field(default=0, exclude=True)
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
            f"link_parts={self.part_count}, "
            f"username={self.username!r}, "
            f"public_slug={self.public_slug!r})"
        )

    @property
    def part_count(self) -> int:
        return len(self.links) if self.links_loaded else self.cached_part_count

    async def ensure_links(self) -> None:
        """Hydrate a lightweight cached file before reading its content."""
        if not self.links_loaded:
            self.links = await Redis.load_file_links(self)
            self.links_loaded = True

    def _save_to_database(self) -> None:
        """Choose an available active filename and insert its metadata in one synchronous PostgreSQL transaction."""

        if not self.links_loaded:
            raise ValueError("Cannot save a file without its complete chunk references")
        with POOL.connection() as connection:
            try:
                # Serialize allocation within the destination directory across
                # concurrent uploads (including separate PostgreSQL clients).
                owner = connection.execute(
                    "SELECT id FROM directories WHERE id = %s AND username = %s AND deleted_at IS NULL FOR UPDATE",
                    (self.directory_id, self.username),
                ).fetchone()
                if owner is None:
                    raise ValueError("Upload destination no longer exists")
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
                    INSERT INTO public.files (
                        directory_id, username, name, type, size, description,
                        modified_at, deleted_at
                    )
                    VALUES (%s, %s, %s, %s, %s, %s, %s, %s)
                    RETURNING id, public_slug;
                    """,
                    (
                        self.directory_id,
                        self.username,
                        self.name,
                        self.type,
                        self.size,
                        self.description,
                        self.modified_at,
                        self.deleted_at,
                    ),
                ).fetchone()

                if inserted is None:
                    raise RuntimeError("PostgreSQL did not return the inserted file ID and public slug")

                self.id = int(inserted["id"])
                self.public_slug = str(inserted["public_slug"])
                connection.execute(
                    """
                    INSERT INTO public.file_links (file_id, links)
                    VALUES (%s, %s)
                    ON CONFLICT (file_id) DO UPDATE SET links = EXCLUDED.links;
                    """,
                    (self.id, Jsonb(self.links)),
                )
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

        if self.description is None and not self.metadata_checked:
            from core.file_metadata import describe_remote
            self.description = await describe_remote(self)
            self.metadata_checked = True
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
            # PostgreSQL already committed. Retry cache hydration on the next
            # metadata read instead of telling the caller to upload twice.
            Redis.mark_metadata_dirty(self.username)

    @classmethod
    async def get(
            cls,
            username: str,
            *,
            fid: int | None = None,
            did: int | None = None,
            name: str | None = None,
            trash: bool = False,
            load_links: bool = True,
    ) -> "File | None":
        """Retrieve one file by ID or by directory ID and name, respecting the requested trash state. Return None when no matching file exists."""

        if fid is not None:
            try:
                file: File = cast("File", await Redis.get(f"user:{username}:files {fid}", "File"))

            except KeyError:
                return None

            if trash != (file.deleted_at is not None):
                return None

            if load_links:
                await file.ensure_links()
            return file

        elif did is not None and name is not None:
            files: list[File] = cast("list[File]", await Redis.get(f"user:{username}:files", "File"))

            for file in files:
                if file.directory_id != did or file.name != name or trash != (file.deleted_at is not None):
                    continue

                if load_links:
                    await file.ensure_links()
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

    async def update(self, *, include_links: bool = True) -> None:
        """Persist file metadata and, when loaded, chunk references in their separate table."""
        if self.id is None:
            raise ValueError("File has no ID")
        if include_links and not self.links_loaded:
            raise ValueError("Cannot update content without loading chunk references")

        description_assignment = ", description = %s" if include_links else ""
        params = (
            self.directory_id, self.name, self.type, self.size,
            self.modified_at, self.deleted_at,
        )
        if include_links:
            params += (self.description,)
        params += (self.id, self.username)

        with POOL.connection() as connection:
            try:
                # The same directory lock guards rename, move and restore
                # against simultaneous uploads. Existing duplicate rows are
                # not destructively migrated.
                connection.execute(
                    "SELECT id FROM directories WHERE id = %s AND username = %s FOR UPDATE",
                    (self.directory_id, self.username),
                )
                if self.deleted_at is None:
                    conflict = connection.execute(
                        "SELECT 1 FROM files WHERE username = %s AND directory_id = %s AND name = %s AND deleted_at IS NULL AND id <> %s LIMIT 1",
                        (self.username, self.directory_id, self.name, self.id),
                    ).fetchone()
                    if conflict is not None:
                        original = Path(self.name)
                        suffix = 1
                        while True:
                            candidate = f"{original.stem}({suffix}){original.suffix}"
                            if connection.execute(
                                "SELECT 1 FROM files WHERE username = %s AND directory_id = %s AND name = %s AND deleted_at IS NULL AND id <> %s LIMIT 1",
                                (self.username, self.directory_id, candidate, self.id),
                            ).fetchone() is None:
                                self.name = candidate
                                break
                            suffix += 1
                        params = (
                            self.directory_id, self.name, self.type, self.size,
                            self.modified_at, self.deleted_at,
                        )
                        if include_links:
                            params += (self.description,)
                        params += (self.id, self.username)

                updated = connection.execute(
                    f"""
                    UPDATE public.files
                    SET directory_id = %s,
                        name = %s,
                        type = %s,
                        size = %s,
                        modified_at = %s,
                        deleted_at = %s
                        {description_assignment}
                    WHERE id = %s AND username = %s
                    RETURNING public_slug, description;
                    """,
                    params,
                ).fetchone()
                if updated is None:
                    raise ValueError("File no longer exists for this user")

                if include_links:
                    connection.execute(
                        """
                        INSERT INTO public.file_links (file_id, links)
                        VALUES (%s, %s)
                        ON CONFLICT (file_id) DO UPDATE SET links = EXCLUDED.links;
                        """,
                        (self.id, Jsonb(self.links)),
                    )
                    total_parts = len(self.links)
                else:
                    part_row = connection.execute(
                        """
                        SELECT jsonb_array_length(links) AS total_parts
                        FROM public.file_links
                        WHERE file_id = %s;
                        """,
                        (self.id,),
                    ).fetchone()
                    if part_row is None:
                        raise RuntimeError("File chunk-reference record is missing")
                    total_parts = int(part_row["total_parts"])

                self.public_slug = str(updated["public_slug"])
                self.description = updated["description"]
                connection.commit()
            except Exception as e:
                connection.rollback()
                write_log("ERROR", Database, "UPDATE FILE", self.username, f"Failed to update file: {e}")
                raise

        if not include_links:
            self.cached_part_count = total_parts
            self.links_loaded = False
            self.links = []
        try:
            await Redis.set(f"user:{self.username}:files", self)
        except Exception as error:
            Redis.mark_metadata_dirty(self.username)
            write_log("WARNING", Database, "UPDATE FILE CACHE", self.username,
                      f"Metadata committed; cache repair deferred ({type(error).__name__})")

    async def replace_uploaded_content(self, staged: "File") -> None:
        """Atomically publish acknowledged replacement bytes, preserving file identity."""
        if self.id is None or not staged.links_loaded:
            raise ValueError("Replacement content is not ready")
        if (self.username, self.directory_id, self.name) != (
            staged.username, staged.directory_id, staged.name
        ):
            raise ValueError("Replacement destination mismatch")
        from core.discord_storage import Discord
        expected_parts = (staged.size + Discord.MAX_SIZE - 1) // Discord.MAX_SIZE
        if staged.size < 0 or len(staged.links) != expected_parts:
            raise OSError("Replacement upload has incomplete storage parts")
        if staged.description is None and not staged.metadata_checked:
            from core.file_metadata import describe_remote
            staged.description = await describe_remote(staged)
            staged.metadata_checked = True
        previous_modified = self.modified_at
        modified = datetime.now(timezone.utc)
        lock = _FILE_LINK_UPDATE_LOCKS.setdefault((self.username, self.id), Lock())
        async with lock:
            def commit():
                with POOL.connection() as connection:
                    try:
                        row = connection.execute(
                            """
                            UPDATE public.files
                            SET size = %s, type = %s, modified_at = %s, description = %s
                            WHERE id = %s AND username = %s AND directory_id = %s
                              AND name = %s AND modified_at = %s AND deleted_at IS NULL
                            RETURNING public_slug;
                            """,
                            (staged.size, staged.type, modified, staged.description,
                             self.id, self.username, self.directory_id, self.name, previous_modified),
                        ).fetchone()
                        if row is None:
                            raise OSError("File changed before save; reopen and retry")
                        connection.execute(
                            """
                            INSERT INTO public.file_links (file_id, links)
                            VALUES (%s, %s)
                            ON CONFLICT (file_id) DO UPDATE SET links = EXCLUDED.links;
                            """,
                            (self.id, Jsonb(staged.links)),
                        )
                        connection.commit()
                        return str(row["public_slug"])
                    except Exception:
                        connection.rollback()
                        raise

            self.public_slug = await to_thread(commit)
            self.size = staged.size
            self.type = staged.type
            self.description = staged.description
            self.links = list(staged.links)
            self.links_loaded = True
            self.modified_at = modified
            await Redis.set(f"user:{self.username}:files", self)

    async def download_part(
            self,
            part_index: int,
            expected_size: int | None = None,
            *,
            on_request_started: Callable[[], None] | None = None,
            on_bytes_received: Callable[[int, int], None] | None = None,
    ) -> bytes:
        """Download and validate one Discord-backed chunk, refreshing an expired CDN URL."""

        await self.ensure_links()
        if part_index < 0 or part_index >= len(self.links):
            raise IndexError(f"Chunk index {part_index} is outside file {self.id}'s link list")

        from core.discord_storage import Discord

        message_reference, cdn_url = self.links[part_index]
        data, refreshed_cdn_url = await Discord.download_with_cdn(
            message_reference,
            cdn_url,
            expected_size,
            on_request_started=on_request_started,
            on_bytes_received=on_bytes_received,
        )
        if refreshed_cdn_url != cdn_url:
            await self.update_cdn_link(part_index, refreshed_cdn_url)

        if expected_size is not None and len(data) != expected_size:
            raise OSError(f"Downloaded {len(data)} bytes; expected {expected_size}")

        return data

    async def stream_part(
            self,
            part_index: int,
            expected_size: int,
            range_start: int = 0,
            range_end: int | None = None,
            *,
            on_request_started: Callable[[], None] | None = None,
            on_bytes_received: Callable[[int, int], None] | None = None,
    ) -> AsyncGenerator[bytes]:
        """Yield a selected storage-part byte range directly from the Discord CDN."""

        await self.ensure_links()
        if part_index < 0 or part_index >= len(self.links):
            raise IndexError(f"Chunk index {part_index} is outside file {self.id}'s link list")
        if expected_size <= 0:
            raise ValueError("Expected storage-part size must be positive")

        from core.discord_storage import Discord

        message_reference, cdn_url = self.links[part_index]
        refreshed_urls: list[str] = []
        iterator = Discord.stream_download_with_cdn(
            message_reference,
            cdn_url,
            expected_size,
            range_start,
            range_end,
            refreshed_url=refreshed_urls,
            on_request_started=on_request_started,
            on_bytes_received=on_bytes_received,
        )
        try:
            async for data in iterator:
                yield data
        finally:
            await iterator.aclose()
            if refreshed_urls and refreshed_urls[0] != cdn_url:
                try:
                    await self.update_cdn_link(part_index, refreshed_urls[0])
                except Exception as error:
                    write_log(
                        "WARNING",
                        Database,
                        "STREAM CDN LINK",
                        self.username,
                        f"Could not persist refreshed CDN link for file_id={self.id} "
                        f"part={part_index}: {error.__class__.__name__}",
                    )

    async def update_cdn_link(self, part_index: int, cdn_url: str | None) -> None:
        """Atomically refresh one chunk's cached CDN URL in PostgreSQL and Redis."""

        await self.ensure_links()
        if self.id is None:
            raise ValueError("File has no ID")
        if part_index < 0 or part_index >= len(self.links):
            raise IndexError(f"Chunk index {part_index} is outside file {self.id}'s link list")

        lock = _FILE_LINK_UPDATE_LOCKS.setdefault((self.username, self.id), Lock())
        async with lock:
            message_reference, current_cdn_url = self.links[part_index]
            if current_cdn_url == cdn_url:
                return

            with POOL.connection() as connection:
                try:
                    updated = connection.execute(
                        """
                        UPDATE public.file_links AS fl
                        SET links = jsonb_set(
                            fl.links,
                            ARRAY[%s::text, '1'],
                            COALESCE(to_jsonb(%s::text), 'null'::jsonb),
                            true
                        )
                        FROM public.files AS f
                        WHERE fl.file_id = f.id
                          AND f.id = %s
                          AND f.username = %s
                          AND f.modified_at = %s
                          AND fl.links -> %s::int ->> 0 = %s
                        RETURNING fl.links;
                        """,
                        (str(part_index), cdn_url, self.id, self.username,
                         self.modified_at, part_index, message_reference),
                    ).fetchone()

                    if updated is None:
                        # An older open stream may refresh a CDN URL after a
                        # replacement. Never write its attachment into new content.
                        connection.rollback()
                        return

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
        await self.update(include_links=False)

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
        await self.update(include_links=False)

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
