"""Make sure generated SQL can only READ data.

This is one of three layers of protection:
  1. this check rejects anything that isn't a single SELECT query,
  2. the database connection itself is opened read-only,
  3. (your job in production) the database login only has read permission.

Never rely on layer 1 alone.
"""

from __future__ import annotations

import re


class UnsafeSQLError(ValueError):
    """The SQL was rejected before reaching the database."""


# Words that only appear in statements that change data, schema or settings.
_FORBIDDEN = {
    "insert", "update", "delete", "merge", "upsert", "drop", "alter", "create",
    "truncate", "rename", "grant", "revoke", "deny", "exec", "execute", "call",
    "attach", "detach", "pragma", "vacuum", "reindex", "analyze", "into",
    "copy", "load", "bulk", "openrowset", "opendatasource", "openquery",
    "xp_cmdshell", "sp_executesql", "shutdown", "kill", "backup", "restore",
    "dbcc", "set", "declare", "use", "commit", "rollback", "begin", "transaction",
}

_STRING = re.compile(r"'(?:[^']|'')*'")
_QUOTED_IDENT = re.compile(r'"(?:[^"]|"")*"|\[[^\]]*\]|`[^`]*`')
_LINE_COMMENT = re.compile(r"--[^\n]*")
_BLOCK_COMMENT = re.compile(r"/\*.*?\*/", re.S)


def _strip_comments(sql: str) -> str:
    return _LINE_COMMENT.sub(" ", _BLOCK_COMMENT.sub(" ", sql))


def validate_sql(sql: str) -> str:
    """Return a cleaned-up query, or raise UnsafeSQLError.

    Allowed: exactly one statement that starts with SELECT or WITH.
    """
    if not sql or not sql.strip():
        raise UnsafeSQLError("The query is empty.")

    cleaned = _strip_comments(sql).strip()
    # Look at the query with string literals and quoted names blanked out,
    # so a value like 'Update pending' doesn't count as a keyword.
    code_only = _QUOTED_IDENT.sub(" x ", _STRING.sub(" '' ", cleaned))
    if "'" in _STRING.sub("", code_only.replace("''", "")):
        raise UnsafeSQLError("The query has an unclosed quote.")

    body = code_only.rstrip().rstrip(";").rstrip()
    if ";" in body:
        raise UnsafeSQLError("Only one SQL statement is allowed.")

    words = re.findall(r"[A-Za-z_]+", body.lower())
    if not words or words[0] not in ("select", "with"):
        raise UnsafeSQLError("Only SELECT queries are allowed.")

    bad = sorted(set(words) & _FORBIDDEN)
    if bad:
        raise UnsafeSQLError(f"The query uses a blocked keyword: {', '.join(w.upper() for w in bad)}.")

    return cleaned.rstrip().rstrip(";").rstrip()
