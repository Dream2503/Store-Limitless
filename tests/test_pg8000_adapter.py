"""Tests for the PostgreSQL script adapter used by the Android local server."""

from __future__ import annotations

import unittest

from backend.database.sql_script import split_sql_statements


class PostgreSQLScriptSplitTests(unittest.TestCase):
    def test_splits_regular_statements_and_preserves_semicolons_in_strings(self) -> None:
        script = """
        CREATE TABLE files (id BIGINT PRIMARY KEY);
        INSERT INTO files (id) VALUES (1), (2);
        UPDATE files SET id = 3 WHERE id = 1 AND 'left;right' <> '';
        """
        statements = split_sql_statements(script)
        self.assertEqual(len(statements), 3)
        self.assertTrue(statements[0].startswith("CREATE TABLE"))
        self.assertIn("'left;right'", statements[2])

    def test_preserves_dollar_quoted_do_blocks(self) -> None:
        script = """
        CREATE TABLE IF NOT EXISTS users (username TEXT PRIMARY KEY);
        DO $migration$
        BEGIN
            IF EXISTS (SELECT 1 FROM information_schema.tables WHERE table_name = 'old_files') THEN
                EXECUTE 'ALTER TABLE old_files ADD COLUMN note TEXT DEFAULT ''a;b''';
            END IF;
        END;
        $migration$;
        CREATE INDEX IF NOT EXISTS ix_users_username ON users (username);
        """
        statements = split_sql_statements(script)
        self.assertEqual(len(statements), 3)
        self.assertTrue(statements[1].startswith("DO $migration$"))
        self.assertIn("END;", statements[1])
        self.assertTrue(statements[2].startswith("CREATE INDEX"))

    def test_preserves_quoted_identifiers_and_comments(self) -> None:
        script = """
        -- a semicolon in this comment ; must not split
        CREATE TABLE "files;archive" ("id" BIGINT);
        /* a block comment ; with a nested /* inner ; */ comment */
        ALTER TABLE "files;archive" ADD COLUMN name TEXT;
        """
        statements = split_sql_statements(script)
        self.assertEqual(len(statements), 2)
        self.assertIn('"files;archive"', statements[0])
        self.assertIn("block comment", statements[1])

    def test_rejects_unterminated_dollar_quote(self) -> None:
        with self.assertRaises(ValueError):
            split_sql_statements("DO $migration$ BEGIN SELECT 1; END;")

    def test_ignores_empty_statements(self) -> None:
        self.assertEqual(
            split_sql_statements(" ; -- empty\n ; SELECT 1;; "),
            ["SELECT 1"],
        )


if __name__ == "__main__":
    unittest.main()
