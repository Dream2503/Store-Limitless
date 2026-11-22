"""
Database maintenance and CSV backup utility.

Before exporting, compact gaps in the numeric primary keys of directories and
files while preserving the original row order and every directory/file link.
Users are keyed by username in the current schema and have no numeric ID.

Run from the repository root:
    python backend/database/backup.py

The default output is one CSV per public base table in a timestamped folder
under BACKUP_DIR. The optional "pretty" format is retained for compatibility.
"""

from __future__ import annotations

import csv
import json
from argparse import ArgumentParser
import shutil
import tempfile
from datetime import datetime, timezone
from pathlib import Path
from typing import Any

import psycopg
import redis
from psycopg import sql
from tabulate import tabulate

from core.config import BACKUP_DIR
from core.utils.env import DATABASE_URL

DIRECTORY_TABLE = "directories"
FILE_TABLE = "files"
CACHE_PATTERNS = ("user:*:directories", "user:*:files")
CSV_BATCH_SIZE = 2_000


def _create_id_map(connection: psycopg.Connection[Any], table_name: str) -> tuple[str | None, int]:
    """Build an old-to-new mapping only when IDs are not already 1..N."""

    table = sql.Identifier("public", table_name)
    count, minimum_id, maximum_id = connection.execute(
        sql.SQL("SELECT COUNT(*), MIN(id), MAX(id) FROM {}").format(table)
    ).fetchone()

    if count == 0 or (minimum_id == 1 and maximum_id == count):
        print(f"{table_name}: IDs are already continuous (1..{count}). No IDs changed.")
        return None, 0

    if minimum_id is None or minimum_id <= 0:
        raise RuntimeError(
            f"{table_name}.id contains non-positive values. Refusing to use temporary IDs safely."
        )

    mapping_name = f"_backup_{table_name}_id_map"
    connection.execute(
        sql.SQL(
            """
            CREATE TEMP TABLE {} ON COMMIT DROP AS
            SELECT
                id AS old_id,
                ROW_NUMBER() OVER (ORDER BY id)::BIGINT AS new_id,
                -ROW_NUMBER() OVER (ORDER BY id)::BIGINT AS temporary_id
            FROM {}
            """
        ).format(sql.Identifier(mapping_name), table)
    )

    changed = connection.execute(
        sql.SQL("SELECT COUNT(*) FROM {} WHERE old_id <> new_id").format(sql.Identifier(mapping_name))
    ).fetchone()[0]

    return mapping_name, int(changed)


def _foreign_keys_referencing(
    connection: psycopg.Connection[Any],
    table_name: str,
) -> list[tuple[str, str, str, str]]:
    """Return foreign keys from any schema which reference a table's primary key."""

    rows = connection.execute(
        """
        SELECT
            constraint_row.conname,
            child_namespace.nspname,
            child_table.relname,
            pg_get_constraintdef(constraint_row.oid)
        FROM pg_constraint AS constraint_row
        JOIN pg_class AS child_table
            ON child_table.oid = constraint_row.conrelid
        JOIN pg_namespace AS child_namespace
            ON child_namespace.oid = child_table.relnamespace
        WHERE constraint_row.contype = 'f'
          AND constraint_row.confrelid = %s::regclass
        ORDER BY child_namespace.nspname, child_table.relname, constraint_row.conname
        """,
        (f"public.{table_name}",),
    ).fetchall()

    return [
        (str(name), str(schema), str(child), str(definition))
        for name, schema, child, definition in rows
    ]


def _compact_directory_ids(connection: psycopg.Connection[Any]) -> int:
    """Compact directory IDs and update files.directory_id in the same transaction."""

    mapping_name, changed = _create_id_map(connection, DIRECTORY_TABLE)
    if mapping_name is None:
        return 0

    references = _foreign_keys_referencing(connection, DIRECTORY_TABLE)
    if len(references) > 1:
        raise RuntimeError(
            "More than one foreign key references directories.id. "
            "Review the schema before compacting IDs."
        )

    foreign_key = references[0] if references else None
    if foreign_key is not None:
        constraint_name, child_schema, child_table, definition = foreign_key
        normalized_definition = "".join(definition.lower().split())
        if (
            child_schema != "public"
            or child_table != FILE_TABLE
            or not normalized_definition.startswith("foreignkey(directory_id)references")
            or "directories(id)" not in normalized_definition
        ):
            raise RuntimeError(
                "The directories.id reference is not the expected files.directory_id foreign key. "
                "Refusing to renumber IDs."
            )

        connection.execute(
            sql.SQL("ALTER TABLE {} DROP CONSTRAINT {}").format(
                sql.Identifier(child_schema, child_table),
                sql.Identifier(constraint_name),
            )
        )

    mapping = sql.Identifier("pg_temp", mapping_name)
    files = sql.Identifier("public", FILE_TABLE)
    directories = sql.Identifier("public", DIRECTORY_TABLE)

    # Remove the FK temporarily, then move both sides through unique negative IDs.
    # This avoids primary-key collisions when compacting values such as 501 -> 500.
    connection.execute(
        sql.SQL(
            """
            UPDATE {} AS target
            SET directory_id = mapping.temporary_id
            FROM {} AS mapping
            WHERE target.directory_id = mapping.old_id
            """
        ).format(files, mapping)
    )
    connection.execute(
        sql.SQL(
            """
            UPDATE {} AS target
            SET id = mapping.temporary_id
            FROM {} AS mapping
            WHERE target.id = mapping.old_id
            """
        ).format(directories, mapping)
    )
    connection.execute(
        sql.SQL(
            """
            UPDATE {} AS target
            SET id = mapping.new_id
            FROM {} AS mapping
            WHERE target.id = mapping.temporary_id
            """
        ).format(directories, mapping)
    )
    connection.execute(
        sql.SQL(
            """
            UPDATE {} AS target
            SET directory_id = mapping.new_id
            FROM {} AS mapping
            WHERE target.directory_id = mapping.temporary_id
            """
        ).format(files, mapping)
    )

    if foreign_key is not None:
        constraint_name, child_schema, child_table, definition = foreign_key
        connection.execute(
            sql.SQL("ALTER TABLE {} ADD CONSTRAINT {} {}").format(
                sql.Identifier(child_schema, child_table),
                sql.Identifier(constraint_name),
                sql.SQL(definition),
            )
        )

    print(f"{DIRECTORY_TABLE}: compacted {changed} ID(s); file directory references updated.")
    return changed


def _compact_file_ids(connection: psycopg.Connection[Any]) -> int:
    """Compact file IDs after verifying that no database foreign keys reference them."""

    mapping_name, changed = _create_id_map(connection, FILE_TABLE)
    if mapping_name is None:
        return 0

    references = _foreign_keys_referencing(connection, FILE_TABLE)
    if references:
        descriptions = ", ".join(
            f"{schema}.{child} ({name})" for name, schema, child, _ in references
        )
        raise RuntimeError(
            "Cannot safely compact files.id because other tables reference it: "
            f"{descriptions}. Add those references to the maintenance routine first."
        )

    mapping = sql.Identifier("pg_temp", mapping_name)
    files = sql.Identifier("public", FILE_TABLE)

    connection.execute(
        sql.SQL(
            """
            UPDATE {} AS target
            SET id = mapping.temporary_id
            FROM {} AS mapping
            WHERE target.id = mapping.old_id
            """
        ).format(files, mapping)
    )
    connection.execute(
        sql.SQL(
            """
            UPDATE {} AS target
            SET id = mapping.new_id
            FROM {} AS mapping
            WHERE target.id = mapping.temporary_id
            """
        ).format(files, mapping)
    )

    print(f"{FILE_TABLE}: compacted {changed} ID(s).")
    return changed


def _reset_identity_sequence(connection: psycopg.Connection[Any], table_name: str) -> None:
    """Make the next generated identity value equal to MAX(id) + 1."""

    table = sql.Identifier("public", table_name)
    sequence_name = connection.execute(
        "SELECT pg_get_serial_sequence(%s, 'id')",
        (f"public.{table_name}",),
    ).fetchone()[0]

    if not sequence_name:
        raise RuntimeError(f"Could not find the identity sequence for public.{table_name}.id")

    count, maximum_id = connection.execute(
        sql.SQL("SELECT COUNT(*), MAX(id) FROM {}").format(table)
    ).fetchone()

    connection.execute(
        "SELECT setval(%s::regclass, %s, %s)",
        (sequence_name, int(maximum_id) if count else 1, bool(count)),
    )
    print(f"{table_name}: identity sequence reset to continue after ID {maximum_id or 0}.")


def _clear_redis_model_caches() -> int:
    """Clear only account file/directory hashes; preserve sessions and job state."""

    client = redis.Redis.from_url(
        "redis://localhost:6379",
        decode_responses=True,
        socket_connect_timeout=5,
        socket_timeout=5,
    )
    deleted = 0

    try:
        client.ping()
        for pattern in CACHE_PATTERNS:
            batch: list[str] = []
            for key in client.scan_iter(match=pattern, count=500):
                batch.append(str(key))
                if len(batch) >= 500:
                    deleted += int(client.delete(*batch))
                    batch.clear()

            if batch:
                deleted += int(client.delete(*batch))

        print(f"Redis: invalidated {deleted} account file/directory cache hash(es).")
        return deleted
    except redis.RedisError as error:
        raise RuntimeError(
            "Could not invalidate Redis file/directory caches. "
            "Start Redis at localhost:6379 and run backup.py again; the database transaction was rolled back."
        ) from error
    finally:
        client.close()


def _csv_value(value: object) -> object:
    """Serialize JSON-like database fields as JSON instead of Python repr strings."""

    if isinstance(value, (dict, list, tuple)):
        return json.dumps(value, ensure_ascii=False, default=str)
    if isinstance(value, (bytes, bytearray, memoryview)):
        return bytes(value).hex()
    return value


def _primary_key_columns(connection: psycopg.Connection[Any], table_name: str) -> list[str]:
    """Return all primary-key columns in their declared order."""

    rows = connection.execute(
        """
        SELECT key_usage.column_name
        FROM information_schema.table_constraints AS constraints_row
        JOIN information_schema.key_column_usage AS key_usage
            ON constraints_row.constraint_name = key_usage.constraint_name
            AND constraints_row.table_schema = key_usage.table_schema
            AND constraints_row.table_name = key_usage.table_name
        WHERE constraints_row.table_schema = 'public'
          AND constraints_row.table_name = %s
          AND constraints_row.constraint_type = 'PRIMARY KEY'
        ORDER BY key_usage.ordinal_position
        """,
        (table_name,),
    ).fetchall()

    return [str(row[0]) for row in rows]


def _export_table(
    connection: psycopg.Connection[Any],
    table_name: str,
    output_directory: Path,
    output_format: str,
    table_index: int,
) -> int:
    """Export one public table as CSV (default) or legacy pretty text."""

    table = sql.Identifier("public", table_name)
    primary_key = _primary_key_columns(connection, table_name)
    query = sql.SQL("SELECT * FROM {}").format(table)

    if primary_key:
        order_by = sql.SQL(", ").join(sql.Identifier(column) for column in primary_key)
        query += sql.SQL(" ORDER BY {}").format(order_by)

    filename = output_directory / (f"{table_name}.csv" if output_format == "csv" else f"{table_name}.txt")
    row_count = 0
    pretty_rows: list[list[object]] = []

    with connection.cursor(name=f"backup_export_{table_index}") as cursor:
        cursor.execute(query)
        headers = [str(column.name) for column in cursor.description]

        if output_format == "csv":
            with filename.open("w", newline="", encoding="utf-8-sig") as output:
                writer = csv.writer(output)
                writer.writerow(headers)

                while True:
                    rows = cursor.fetchmany(CSV_BATCH_SIZE)
                    if not rows:
                        break
                    writer.writerows(
                        [_csv_value(value) for value in row]
                        for row in rows
                    )
                    row_count += len(rows)
        else:
            for row in cursor:
                pretty_rows.append([_csv_value(value) for value in row])
            row_count = len(pretty_rows)
            filename.write_text(
                tabulate(pretty_rows, headers=headers, tablefmt="pretty", showindex=False),
                encoding="utf-8",
            )

    print(f"Saved {row_count} row(s) to {filename}")
    return row_count


def create_backup(output_format: str = "csv") -> Path:
    """Compact IDs, export all public tables in one transaction, then reset identity sequences."""

    BACKUP_DIR.mkdir(parents=True, exist_ok=True)
    print(
        "IMPORTANT: Stop the StoreLimitless API and background workers before running this maintenance backup. "
        "Numeric IDs may be reassigned when gaps are found."
    )
    backup_name = "backup_" + datetime.now(timezone.utc).strftime("%Y%m%d_%H%M%S_%f")
    final_directory = BACKUP_DIR / backup_name
    staging_directory = Path(tempfile.mkdtemp(prefix=f".{backup_name}.", dir=BACKUP_DIR))
    database_committed = False

    try:
        with psycopg.connect(DATABASE_URL) as connection:
            with connection.transaction():
                connection.execute("SET TRANSACTION ISOLATION LEVEL REPEATABLE READ")
                connection.execute(
                    """
                    LOCK TABLE
                        public.users,
                        public.directories,
                        public.files
                    IN ACCESS EXCLUSIVE MODE
                    """
                )

                print("Checking and compacting database IDs before backup...")
                directory_changes = _compact_directory_ids(connection)
                file_changes = _compact_file_ids(connection)

                if directory_changes or file_changes:
                    _clear_redis_model_caches()
                else:
                    print("No ID gaps found. Existing IDs were left unchanged.")

                tables = connection.execute(
                    """
                    SELECT table_name
                    FROM information_schema.tables
                    WHERE table_schema = 'public'
                      AND table_type = 'BASE TABLE'
                    ORDER BY table_name
                    """
                ).fetchall()
                print(f"Found {len(tables)} public table(s) to export.")

                for index, row in enumerate(tables):
                    table_name = str(row[0])
                    _export_table(
                        connection,
                        table_name,
                        staging_directory,
                        output_format,
                        index,
                    )

        # The ID changes and CSV snapshot are now committed. setval() is deliberately
        # called only after that commit because PostgreSQL sequence changes are not
        # rolled back with table updates.
        database_committed = True
        with psycopg.connect(DATABASE_URL) as sequence_connection:
            with sequence_connection.transaction():
                _reset_identity_sequence(sequence_connection, DIRECTORY_TABLE)
                _reset_identity_sequence(sequence_connection, FILE_TABLE)

        staging_directory.rename(final_directory)
        print(f"Backup completed: {final_directory}")
        return final_directory

    except Exception as error:
        if database_committed:
            # The database and CSV snapshot are already committed. Preserve the
            # backup folder even if a later sequence reset/final rename fails.
            if staging_directory.exists() and not final_directory.exists():
                try:
                    staging_directory.rename(final_directory)
                except OSError:
                    pass
            preserved_path = final_directory if final_directory.exists() else staging_directory
            raise RuntimeError(
                "Database ID compaction and CSV export were committed, but a post-backup step failed. "
                f"Preserve/check the generated backup at {preserved_path}. Original error: {error}"
            ) from error

        shutil.rmtree(staging_directory, ignore_errors=True)
        raise


def main() -> int:
    parser = ArgumentParser(
        description="Compact directory/file IDs and export all public PostgreSQL tables."
    )
    parser.add_argument(
        "format",
        nargs="?",
        choices=("csv", "pretty"),
        default="csv",
        help="Backup output format (default: csv).",
    )
    args = parser.parse_args()

    try:
        create_backup(args.format)
    except Exception as error:
        print(f"Backup failed: {type(error).__name__}: {error}")
        return 1

    print("All backup operations completed successfully.")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
