"""Pure-Python PostgreSQL adapter used by the embedded Android runtime.

The desktop build continues to use psycopg_pool. Android uses pg8000 (pure
Python) with the same POOL.connection()/execute()/fetchone() interface.
"""

from __future__ import annotations

import json
import os
import ssl

import certifi
from contextlib import contextmanager
from pathlib import Path
from typing import Any, Iterator, Mapping
from urllib.parse import parse_qs, unquote, urlsplit

from backend.database.postgres_types import Jsonb
from backend.database.sql_script import split_sql_statements



class DictCursor:
    """Wrap a pg8000 cursor and return psycopg-style dictionaries."""

    def __init__(self, cursor: Any) -> None:
        self._cursor = cursor
        self.rowcount = cursor.rowcount

    def _names(self) -> list[str]:
        return [str(column[0]) for column in (self._cursor.description or [])]

    def fetchone(self) -> dict[str, object] | None:
        row = self._cursor.fetchone()
        if row is None:
            return None
        return dict(zip(self._names(), row))

    def fetchall(self) -> list[dict[str, object]]:
        names = self._names()
        return [dict(zip(names, row)) for row in self._cursor.fetchall()]

    def close(self) -> None:
        self._cursor.close()


class AndroidPostgresConnection:
    """Small adapter preserving the project's psycopg connection call shape."""

    def __init__(self, connection: Any) -> None:
        self._connection = connection

    @staticmethod
    def _prepare(
        statement: str,
        params: object,
    ) -> tuple[str, tuple[object, ...] | Mapping[str, object] | None]:
        if params is None:
            return statement, None

        if isinstance(params, Mapping):
            values = dict(params)
            for key, value in values.items():
                if isinstance(value, Jsonb):
                    values[key] = json.dumps(value.obj, default=str)
                    statement = statement.replace(f"%({key})s", f"CAST(%({key})s AS jsonb)")
            return statement, values

        if not isinstance(params, (tuple, list)):
            params = (params,)

        values = list(params)
        search_from = 0
        for index, value in enumerate(values):
            # Advance over the placeholder for *every* positional parameter.
            # Only searching when the current value is Jsonb incorrectly casts
            # the first SQL placeholder, even when the Jsonb value belongs to a
            # later parameter (for example files.directory_id is BIGINT).
            placeholder = statement.find("%s", search_from)
            if placeholder < 0:
                continue

            if isinstance(value, Jsonb):
                replacement = "CAST(%s AS jsonb)"
                statement = (
                    statement[:placeholder]
                    + replacement
                    + statement[placeholder + 2:]
                )
                search_from = placeholder + len(replacement)
                values[index] = json.dumps(value.obj, default=str)
            else:
                search_from = placeholder + 2

        return statement, tuple(values)

    def execute(self, statement: str, params: object = None) -> DictCursor:
        if params is None:
            statements = split_sql_statements(statement)
            if len(statements) > 1:
                last_cursor: DictCursor | None = None
                try:
                    for sql_statement in statements:
                        if last_cursor is not None:
                            last_cursor.close()
                        last_cursor = self.execute(sql_statement)
                except Exception:
                    if last_cursor is not None:
                        last_cursor.close()
                    raise
                if last_cursor is None:
                    raise ValueError("PostgreSQL script did not contain an executable statement.")
                return last_cursor

        statement, params = self._prepare(statement, params)
        cursor = self._connection.cursor()
        # pg8000's DB-API cursor expects execute(sql) when there are no
        # parameters. Passing None as the second argument reaches its
        # parameter-count check and raises TypeError: len(None).
        if params is None:
            cursor.execute(statement)
        else:
            cursor.execute(statement, params)
        return DictCursor(cursor)

    def commit(self) -> None:
        self._connection.commit()

    def rollback(self) -> None:
        self._connection.rollback()

    def close(self) -> None:
        self._connection.close()


class AndroidPostgresPool:
    """Open short-lived PostgreSQL connections using the configured Supabase URL."""

    def __init__(self, database_url: str) -> None:
        parsed = urlsplit(database_url)
        if parsed.scheme not in {"postgres", "postgresql"}:
            raise ValueError("DATABASE_URL must be a PostgreSQL connection URL")
        if not parsed.hostname or not parsed.username or not parsed.path.strip("/"):
            raise ValueError("DATABASE_URL must include host, username and database name")

        query = parse_qs(parsed.query)
        ssl_mode = str(query.get("sslmode", ["require"])[0]).lower()
        if ssl_mode in {"disable", "allow", "prefer"}:
            raise ValueError("Android PostgreSQL connections require TLS (sslmode=require or stricter)")

        # Trust public roots from Certifi and, optionally, an explicitly
        # supplied database CA certificate. This supports providers which use
        # a private/self-signed CA without disabling TLS verification.
        ssl_context = ssl.create_default_context(cafile=certifi.where())
        ca_file = os.environ.get("STORELIMITLESS_POSTGRES_CA_FILE", "").strip()
        if ca_file and Path(ca_file).is_file():
            ssl_context.load_verify_locations(cafile=ca_file)

        self._connect_args = {
            "user": unquote(parsed.username),
            "password": unquote(parsed.password or ""),
            "host": parsed.hostname,
            "port": parsed.port or 5432,
            "database": unquote(parsed.path.lstrip("/")),
            "ssl_context": ssl_context,
            "timeout": 20,
            "application_name": "StoreLimitless Android",
        }

    @contextmanager
    def connection(self) -> Iterator[AndroidPostgresConnection]:
        import pg8000.dbapi

        raw = pg8000.dbapi.connect(**self._connect_args)
        connection = AndroidPostgresConnection(raw)
        try:
            yield connection
        except Exception:
            try:
                connection.rollback()
            finally:
                connection.close()
            raise
        else:
            connection.close()
