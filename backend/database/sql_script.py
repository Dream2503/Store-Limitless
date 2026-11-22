"""Parser for PostgreSQL SQL scripts used by the Android DB-API adapter."""

from __future__ import annotations

import re
_DOLLAR_QUOTE = re.compile(r"\$(?:[A-Za-z_][A-Za-z0-9_]*)?\$")


def split_sql_statements(script: str) -> list[str]:
    """Split a PostgreSQL schema script without breaking quoted or procedural blocks.

    pg8000's DB-API path uses PostgreSQL's extended query protocol, which
    expects one statement at a time. This parser preserves semicolons inside
    strings, quoted identifiers, comments, and dollar-quoted DO blocks.
    """

    statements: list[str] = []
    current: list[str] = []
    single_quoted = False
    double_quoted = False
    line_comment = False
    block_depth = 0
    dollar_quote: str | None = None
    statement_has_code = False
    index = 0
    length = len(script)

    while index < length:
        char = script[index]
        next_char = script[index + 1] if index + 1 < length else ""

        if dollar_quote is not None:
            if script.startswith(dollar_quote, index):
                current.append(dollar_quote)
                index += len(dollar_quote)
                dollar_quote = None
            else:
                current.append(char)
                index += 1
            continue

        if line_comment:
            current.append(char)
            index += 1
            if char == "\n":
                line_comment = False
            continue

        if block_depth:
            if script.startswith("/*", index):
                current.append("/*")
                block_depth += 1
                index += 2
            elif script.startswith("*/", index):
                current.append("*/")
                block_depth -= 1
                index += 2
            else:
                current.append(char)
                index += 1
            continue

        if single_quoted:
            current.append(char)
            index += 1
            if char == "'" and next_char == "'":
                current.append(next_char)
                index += 1
            elif char == "'":
                single_quoted = False
            continue

        if double_quoted:
            current.append(char)
            index += 1
            if char == '"' and next_char == '"':
                current.append(next_char)
                index += 1
            elif char == '"':
                double_quoted = False
            continue

        if script.startswith("--", index):
            current.append("--")
            line_comment = True
            index += 2
            continue

        if script.startswith("/*", index):
            current.append("/*")
            block_depth = 1
            index += 2
            continue

        if char == "'":
            current.append(char)
            statement_has_code = True
            single_quoted = True
            index += 1
            continue

        if char == '"':
            current.append(char)
            statement_has_code = True
            double_quoted = True
            index += 1
            continue

        if char == "$":
            match = _DOLLAR_QUOTE.match(script, index)
            if match is not None:
                statement_has_code = True
                dollar_quote = match.group(0)
                current.append(dollar_quote)
                index += len(dollar_quote)
                continue

        if char == ";":
            statement = "".join(current).strip()
            if statement_has_code and statement:
                statements.append(statement)
            current.clear()
            statement_has_code = False
            index += 1
            continue

        current.append(char)
        if not char.isspace():
            statement_has_code = True
        index += 1

    if single_quoted or double_quoted or block_depth or dollar_quote is not None:
        raise ValueError("The PostgreSQL schema script contains an unterminated quoted section or comment.")

    trailing = "".join(current).strip()
    if statement_has_code and trailing:
        statements.append(trailing)

    return statements

