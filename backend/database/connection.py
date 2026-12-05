"""Database connection setup shared by desktop psycopg and Android pg8000."""

from __future__ import annotations

from datetime import datetime
from typing import TypeAlias

from core.config import IS_ANDROID
from core.utils.env import DATABASE_URL

UserDict: TypeAlias = dict[str, str | datetime]
DirectoryDict: TypeAlias = dict[str, int | str | datetime | None]
FileDict: TypeAlias = dict[str, int | str | datetime | None]

if IS_ANDROID:
    from backend.database.pg8000_adapter import AndroidPostgresPool

    POOL = AndroidPostgresPool(DATABASE_URL)
else:
    from psycopg import Connection
    from psycopg.rows import dict_row
    from psycopg_pool import ConnectionPool

    POOL: ConnectionPool[Connection[dict[str, int | str | datetime | None]]] = ConnectionPool(
        DATABASE_URL,
        kwargs={"row_factory": dict_row, "connect_timeout": 10},
    )

def _schema_ready(connection) -> bool:
    """Check the split metadata/chunk-reference schema through lightweight catalogs.

    Avoid information_schema.columns and default-expression deparsing here:
    readiness checks run during startup and must not queue behind application
    relation locks.
    """
    row = connection.execute(
        """
        WITH relations AS (
            SELECT c.oid, c.relname, c.relrowsecurity
            FROM pg_catalog.pg_class AS c
            JOIN pg_catalog.pg_namespace AS n ON n.oid = c.relnamespace
            WHERE n.nspname = 'public' AND c.relkind IN ('r', 'p')
              AND c.relname IN ('users', 'directories', 'files', 'file_links', 'public_links')
        ), attributes AS (
            SELECT r.relname, a.attname, t.typname, a.attnotnull, a.atthasdef
            FROM relations AS r
            JOIN pg_catalog.pg_attribute AS a ON a.attrelid = r.oid
            JOIN pg_catalog.pg_type AS t ON t.oid = a.atttypid
            JOIN pg_catalog.pg_namespace AS tn ON tn.oid = t.typnamespace
            WHERE a.attnum > 0 AND NOT a.attisdropped AND tn.nspname = 'pg_catalog'
        )
        SELECT
            4 = (SELECT count(*) FROM relations
                 WHERE relname IN ('users', 'directories', 'files', 'file_links'))
            AND NOT EXISTS (SELECT 1 FROM relations WHERE relname = 'public_links')
            AND NOT EXISTS (
                SELECT 1 FROM attributes
                WHERE relname = 'files' AND attname = 'links'
            )
            AND EXISTS (
                SELECT 1 FROM attributes
                WHERE relname = 'file_links' AND attname = 'file_id'
                  AND typname = 'int8' AND attnotnull
            )
            AND EXISTS (
                SELECT 1 FROM attributes
                WHERE relname = 'file_links' AND attname = 'links'
                  AND typname = 'jsonb' AND attnotnull AND atthasdef
            )
            AND EXISTS (
                SELECT 1 FROM relations
                WHERE relname = 'file_links' AND relrowsecurity
            )
            AND EXISTS (
                SELECT 1 FROM pg_catalog.pg_constraint AS c
                JOIN relations AS r ON r.oid = c.conrelid
                WHERE r.relname = 'file_links' AND c.contype = 'p'
                  AND c.conname = 'file_links_pkey'
            )
            AND EXISTS (
                SELECT 1 FROM pg_catalog.pg_constraint AS c
                JOIN relations AS r ON r.oid = c.conrelid
                WHERE r.relname = 'file_links' AND c.contype = 'f'
                  AND c.conname = 'file_links_file_id_fkey'
                  AND c.convalidated AND c.confupdtype = 'c' AND c.confdeltype = 'c'
            )
            AND 2 = (
                SELECT count(*) FROM relations AS r
                JOIN pg_catalog.pg_constraint AS c ON c.conrelid = r.oid
                WHERE c.contype = 'c' AND c.convalidated AND (
                    (r.relname = 'files' AND c.conname = 'ck_files_public_slug_format')
                    OR (r.relname = 'directories' AND c.conname = 'ck_directories_public_slug_format')
                )
            )
            AND 3 = (
                SELECT count(*) FROM relations AS r
                JOIN pg_catalog.pg_index AS i ON i.indrelid = r.oid
                JOIN pg_catalog.pg_class AS ic ON ic.oid = i.indexrelid
                WHERE i.indisvalid AND i.indisready AND (
                    (r.relname = 'files' AND ic.relname = 'uq_files_public_slug' AND i.indisunique)
                    OR (r.relname = 'directories' AND ic.relname = 'uq_directories_public_slug' AND i.indisunique)
                    OR (r.relname = 'files' AND ic.relname = 'idx_files_active_name_lookup')
                )
            ) AS ready;
        """
    ).fetchone()
    return bool(row and row["ready"])


# Additive durable authentication migration, independent of file-schema DDL.
def _session_schema_ready(connection) -> bool:
    row = connection.execute(
        """
        SELECT EXISTS (
            SELECT 1 FROM pg_catalog.pg_class c
            JOIN pg_catalog.pg_namespace n ON n.oid = c.relnamespace
            JOIN pg_catalog.pg_attribute a ON a.attrelid = c.oid
            JOIN pg_catalog.pg_type t ON t.oid = a.atttypid
            WHERE n.nspname = 'public' AND c.relname = 'users'
              AND a.attname = 'session_id' AND NOT a.attisdropped
              AND t.typname = 'uuid'
        ) AND EXISTS (
            SELECT 1 FROM pg_catalog.pg_class c
            JOIN pg_catalog.pg_namespace n ON n.oid = c.relnamespace
            WHERE n.nspname = 'public' AND c.relname = 'device_sessions'
              AND c.relkind = 'r' AND c.relrowsecurity
        ) AND 2 = (
            SELECT count(*) FROM pg_catalog.pg_class c
            JOIN pg_catalog.pg_namespace n ON n.oid = c.relnamespace
            JOIN pg_catalog.pg_index i ON i.indexrelid = c.oid
            WHERE n.nspname = 'public' AND i.indisvalid AND i.indisready
              AND (c.relname = 'idx_device_sessions_username'
                   OR (c.relname = 'uq_users_session_id' AND i.indisunique))
        ) AS ready;
        """
    ).fetchone()
    return bool(row and row["ready"])


def _ensure_session_schema(connection) -> None:
    if _session_schema_ready(connection):
        return
    connection.execute("SELECT pg_advisory_xact_lock(1968347103);")
    if _session_schema_ready(connection):
        return
    connection.execute(
        """
        ALTER TABLE public.users
            ADD COLUMN IF NOT EXISTS session_id UUID;

        CREATE UNIQUE INDEX IF NOT EXISTS uq_users_session_id
            ON public.users (session_id);

        CREATE TABLE IF NOT EXISTS public.device_sessions (
            token_hash TEXT PRIMARY KEY,
            username TEXT NOT NULL
                REFERENCES public.users(username) ON DELETE CASCADE,
            session_id UUID NOT NULL,
            created_at TIMESTAMPTZ NOT NULL DEFAULT NOW(),
            CHECK (length(token_hash) = 64 AND token_hash ~ '^[0-9a-f]+$')
        );

        CREATE INDEX IF NOT EXISTS idx_device_sessions_username
            ON public.device_sessions (username);

        ALTER TABLE public.device_sessions ENABLE ROW LEVEL SECURITY;
        REVOKE ALL ON public.device_sessions FROM PUBLIC;
        """
    )


try:
    with POOL.connection() as connection:
        connection.execute("SET LOCAL lock_timeout = '5s';")
        connection.execute("SET LOCAL statement_timeout = '30s';")
        connection.execute("SET LOCAL idle_in_transaction_session_timeout = '60s';")
        if not _schema_ready(connection):
            connection.execute("SELECT pg_advisory_xact_lock(1968347102);")
            if not _schema_ready(connection):
                connection.execute(
            """
            CREATE TABLE IF NOT EXISTS users (
                username   TEXT PRIMARY KEY,
                password   TEXT        NOT NULL,
                first_name TEXT        NOT NULL,
                last_name  TEXT        NOT NULL,
                created_at TIMESTAMPTZ NOT NULL
            );

            CREATE TABLE IF NOT EXISTS directories (
                id          BIGINT GENERATED BY DEFAULT AS IDENTITY PRIMARY KEY,
                path        TEXT        NOT NULL,
                modified_at TIMESTAMPTZ NOT NULL,
                deleted_at  TIMESTAMPTZ,
                public_slug TEXT        NOT NULL DEFAULT replace(gen_random_uuid()::text, '-', ''),
                username    TEXT        NOT NULL,

                CONSTRAINT ck_directories_public_slug_format
                    CHECK (length(public_slug) = 32 AND public_slug ~ '^[0-9a-f]+$'),

                CONSTRAINT fk_directories_user
                    FOREIGN KEY (username)
                        REFERENCES users (username),

                CONSTRAINT unique_directory_path
                    UNIQUE (path, username)
            );

            CREATE TABLE IF NOT EXISTS files (
                id           BIGINT GENERATED BY DEFAULT AS IDENTITY PRIMARY KEY,
                directory_id BIGINT      NOT NULL,
                username     TEXT        NOT NULL,
                name         TEXT        NOT NULL,
                type         TEXT        NOT NULL,
                size         BIGINT      NOT NULL,
                description  TEXT,
                modified_at  TIMESTAMPTZ NOT NULL,
                deleted_at   TIMESTAMPTZ,
                public_slug  TEXT        NOT NULL DEFAULT replace(gen_random_uuid()::text, '-', ''),

                CONSTRAINT ck_files_public_slug_format
                    CHECK (length(public_slug) = 32 AND public_slug ~ '^[0-9a-f]+$'),

                CONSTRAINT fk_files_directory
                    FOREIGN KEY (directory_id) REFERENCES directories (id),

                CONSTRAINT fk_files_user
                    FOREIGN KEY (username) REFERENCES users (username)
            );

            CREATE TABLE IF NOT EXISTS public.file_links (
                file_id BIGINT PRIMARY KEY,
                links JSONB NOT NULL DEFAULT '[]'::jsonb,
                CONSTRAINT file_links_file_id_fkey
                    FOREIGN KEY (file_id) REFERENCES public.files(id)
                    ON UPDATE CASCADE ON DELETE CASCADE,
                CONSTRAINT file_links_links_array_check
                    CHECK (jsonb_typeof(links) = 'array')
            );

            -- Move legacy inline chunk references into the one-to-one file_links table.
            -- Existing JSONB pairs are retained verbatim; legacy text[] references
            -- become ordered [message_reference, null] pairs.
            DO $file_links_split_migration$
            DECLARE
                links_type TEXT;
            BEGIN
                SELECT t.typname
                INTO links_type
                FROM pg_catalog.pg_attribute AS a
                JOIN pg_catalog.pg_type AS t ON t.oid = a.atttypid
                WHERE a.attrelid = 'public.files'::regclass
                  AND a.attname = 'links'
                  AND a.attnum > 0
                  AND NOT a.attisdropped;

                -- The column may already have been removed by the live database
                -- migration. Treat that as the completed state, not as an unsupported
                -- type; then the idempotent insert below backfills any missing rows.
                IF links_type IS NULL THEN
                    NULL;
                ELSIF links_type = 'jsonb' THEN
                    INSERT INTO public.file_links (file_id, links)
                    SELECT id, COALESCE(links, '[]'::jsonb)
                    FROM public.files
                    ON CONFLICT (file_id) DO UPDATE SET links = EXCLUDED.links;
                    ALTER TABLE public.files DROP COLUMN links;
                ELSIF links_type IN ('_text', '_varchar') THEN
                    INSERT INTO public.file_links (file_id, links)
                    SELECT f.id,
                           COALESCE(
                               (
                                   SELECT jsonb_agg(
                                       jsonb_build_array(source_link, NULL::text)
                                       ORDER BY source_order
                                   )
                                   FROM unnest(f.links) WITH ORDINALITY AS source(source_link, source_order)
                               ),
                               '[]'::jsonb
                           )
                    FROM public.files AS f
                    ON CONFLICT (file_id) DO UPDATE SET links = EXCLUDED.links;
                    ALTER TABLE public.files DROP COLUMN links;
                ELSIF links_type IS NOT NULL THEN
                    RAISE EXCEPTION 'Unsupported files.links type: %', links_type;
                END IF;

                INSERT INTO public.file_links (file_id, links)
                SELECT id, '[]'::jsonb
                FROM public.files
                ON CONFLICT (file_id) DO NOTHING;

                IF NOT EXISTS (
                    SELECT 1
                    FROM pg_catalog.pg_constraint
                    WHERE conrelid = 'public.file_links'::regclass
                      AND conname = 'file_links_file_id_fkey'
                      AND contype = 'f'
                      AND convalidated
                      AND confupdtype = 'c'
                      AND confdeltype = 'c'
                ) THEN
                    ALTER TABLE public.file_links
                        DROP CONSTRAINT IF EXISTS file_links_file_id_fkey;
                    ALTER TABLE public.file_links
                        ADD CONSTRAINT file_links_file_id_fkey
                        FOREIGN KEY (file_id) REFERENCES public.files(id)
                        ON UPDATE CASCADE ON DELETE CASCADE;
                END IF;
            END;
            $file_links_split_migration$;

            ALTER TABLE public.file_links OWNER TO postgres;
            ALTER TABLE public.file_links ENABLE ROW LEVEL SECURITY;
            REVOKE ALL ON TABLE public.file_links FROM PUBLIC, anon, authenticated;
            GRANT ALL PRIVILEGES ON TABLE public.file_links TO service_role;

            -- Give every directory a stable opaque public ID, including existing folders.
            ALTER TABLE directories ADD COLUMN IF NOT EXISTS public_slug TEXT;
            ALTER TABLE directories
                ALTER COLUMN public_slug SET DEFAULT replace(gen_random_uuid()::text, '-', '');

            UPDATE directories
            SET public_slug = replace(gen_random_uuid()::text, '-', '')
            WHERE public_slug IS NULL
               OR length(public_slug) <> 32
               OR public_slug !~ '^[0-9a-f]+$';

            ALTER TABLE directories ALTER COLUMN public_slug SET NOT NULL;
            CREATE UNIQUE INDEX IF NOT EXISTS uq_directories_public_slug
                ON directories (public_slug);

            ALTER TABLE directories DROP CONSTRAINT IF EXISTS ck_directories_public_slug_format;
            ALTER TABLE directories ADD CONSTRAINT ck_directories_public_slug_format
                CHECK (length(public_slug) = 32 AND public_slug ~ '^[0-9a-f]+$');

            -- Upgrade databases that already have the files table.
            ALTER TABLE files ADD COLUMN IF NOT EXISTS public_slug TEXT;
            ALTER TABLE files
                ALTER COLUMN public_slug SET DEFAULT replace(gen_random_uuid()::text, '-', '');

            -- If an older deployment still has public_links, copy its current IDs first.
            DO $public_link_migration$
            BEGIN
                IF to_regclass('public.public_links') IS NOT NULL THEN
                    EXECUTE '
                        UPDATE public.files AS f
                        SET public_slug = pl.slug
                        FROM public.public_links AS pl
                        WHERE pl.file_id = f.id
                          AND pl.username = f.username
                    ';
                END IF;
            END;
            $public_link_migration$;

            -- Give every file one canonical 32-character lowercase hexadecimal slug.
            UPDATE files
            SET public_slug = replace(gen_random_uuid()::text, '-', '')
            WHERE public_slug IS NULL
               OR length(public_slug) <> 32
               OR public_slug !~ '^[0-9a-f]+$';

            ALTER TABLE files ALTER COLUMN public_slug SET NOT NULL;

            CREATE UNIQUE INDEX IF NOT EXISTS uq_files_public_slug
                ON files (public_slug);

            -- Match active filenames without loading and deserializing the user's full Redis file cache.
            CREATE INDEX IF NOT EXISTS idx_files_active_name_lookup
                ON files (username, directory_id, name)
                WHERE deleted_at IS NULL;

            ALTER TABLE files DROP CONSTRAINT IF EXISTS ck_files_public_slug_format;
            ALTER TABLE files ADD CONSTRAINT ck_files_public_slug_format
                CHECK (length(public_slug) = 32 AND public_slug ~ '^[0-9a-f]+$');

            DROP TABLE IF EXISTS public_links;


            """
                )
        description_ready = """SELECT EXISTS (SELECT 1 FROM pg_catalog.pg_attribute a JOIN pg_catalog.pg_class c ON c.oid=a.attrelid JOIN pg_catalog.pg_namespace n ON n.oid=c.relnamespace WHERE n.nspname='public' AND c.relname='files' AND a.attname='description' AND a.attnum>0 AND NOT a.attisdropped) AS ready"""
        if not connection.execute(description_ready).fetchone()["ready"]:
            connection.execute("SELECT pg_advisory_xact_lock(1968347106)")
            if not connection.execute(description_ready).fetchone()["ready"]:
                connection.execute("ALTER TABLE public.files ADD COLUMN IF NOT EXISTS description TEXT")
        _ensure_session_schema(connection)
        # Positive device_sessions records supersede the old revocation-marker table.
        connection.execute("DROP TABLE IF EXISTS public.auth_sessions;")
        session_agent_ready = """
            SELECT EXISTS (
                SELECT 1 FROM pg_catalog.pg_attribute a
                JOIN pg_catalog.pg_class c ON c.oid = a.attrelid
                JOIN pg_catalog.pg_namespace n ON n.oid = c.relnamespace
                WHERE n.nspname = 'public' AND c.relname = 'device_sessions'
                AND a.attname = 'user_agent' AND a.attnum > 0 AND NOT a.attisdropped
            ) AS ready
        """
        if not connection.execute(session_agent_ready).fetchone()["ready"]:
            connection.execute("SELECT pg_advisory_xact_lock(1968347105)")
            if not connection.execute(session_agent_ready).fetchone()["ready"]:
                connection.execute("ALTER TABLE public.device_sessions ADD COLUMN user_agent TEXT NOT NULL DEFAULT ''")
        if not connection.execute("SELECT to_regclass('public.file_activity') IS NOT NULL AS ready").fetchone()["ready"]:
            connection.execute("SELECT pg_advisory_xact_lock(1968347104)")
            if not connection.execute("SELECT to_regclass('public.file_activity') IS NOT NULL AS ready").fetchone()["ready"]:
                connection.execute("""
                    CREATE TABLE public.file_activity (
                        username TEXT NOT NULL REFERENCES public.users(username) ON DELETE CASCADE,
                        file_id BIGINT NOT NULL REFERENCES public.files(id) ON DELETE CASCADE,
                        favorite BOOLEAN NOT NULL DEFAULT FALSE,
                        tags TEXT NOT NULL DEFAULT '',
                        last_opened TIMESTAMPTZ,
                        position_seconds DOUBLE PRECISION NOT NULL DEFAULT 0,
                        duration_seconds DOUBLE PRECISION NOT NULL DEFAULT 0,
                        resume_state JSONB NOT NULL DEFAULT '{}'::jsonb,
                        playback_updated TIMESTAMPTZ,
                        PRIMARY KEY (username, file_id),
                        CHECK (length(tags) <= 500),
                        CHECK (position_seconds >= 0 AND duration_seconds >= 0)
                    );
                    ALTER TABLE public.file_activity ENABLE ROW LEVEL SECURITY;
                    REVOKE ALL ON public.file_activity FROM PUBLIC;
                """)
        file_activity_resume_ready = """
            SELECT EXISTS (
                SELECT 1
                FROM pg_catalog.pg_attribute a
                JOIN pg_catalog.pg_class c ON c.oid = a.attrelid
                JOIN pg_catalog.pg_namespace n ON n.oid = c.relnamespace
                JOIN pg_catalog.pg_type t ON t.oid = a.atttypid
                WHERE n.nspname = 'public' AND c.relname = 'file_activity'
                  AND a.attname = 'resume_state' AND a.attnum > 0
                  AND NOT a.attisdropped AND t.typname = 'jsonb'
                  AND a.attnotnull AND a.atthasdef
            ) AS ready
        """
        if not connection.execute(file_activity_resume_ready).fetchone()["ready"]:
            connection.execute("SELECT pg_advisory_xact_lock(1968347107)")
            if not connection.execute(file_activity_resume_ready).fetchone()["ready"]:
                connection.execute(
                    "ALTER TABLE public.file_activity "
                    "ADD COLUMN IF NOT EXISTS resume_state JSONB NOT NULL DEFAULT '{}'::jsonb"
                )
        connection.commit()


except Exception as e:
    from core.storage import Database
    from core.utils import sanitize_sensitive_urls, write_log

    write_log(
        "ERROR",
        Database,
        "DATABASE INIT",
        "server",
        f"PostgreSQL connection or schema initialization failed: {type(e).__name__}: "
        f"{sanitize_sensitive_urls(str(e))[:300]}",
    )
    raise

