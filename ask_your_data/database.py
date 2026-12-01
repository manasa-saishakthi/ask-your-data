"""Connect to the data: a local SQLite file, or Microsoft Fabric.

Both classes offer the same three things:
  * ``dialect``       - which SQL flavour the assistant must write
  * ``describe()``    - tables, columns, types and example values
  * ``run_query()``   - run one read-only SELECT and return a DataFrame
"""

from __future__ import annotations

import os
import re
import sqlite3
import struct
import time
from dataclasses import dataclass, field
from pathlib import Path

import pandas as pd

from .safety import validate_sql

DEFAULT_MAX_ROWS = 1000
SAMPLE_VALUE_LIMIT = 15  # text columns with at most this many distinct values get examples


class QueryError(Exception):
    """The database rejected or failed to run the query."""


@dataclass
class Column:
    name: str
    type: str
    sample_values: list[str] = field(default_factory=list)


@dataclass
class Table:
    name: str
    columns: list[Column]
    row_count: int | None = None


@dataclass
class QueryResult:
    data: pd.DataFrame
    truncated: bool  # True when there were more rows than max_rows
    seconds: float


# --------------------------------------------------------------------------
# SQLite (local files, the sample database)
# --------------------------------------------------------------------------


class SQLiteDatabase:
    dialect = "SQLite"
    dialect_notes = (
        "Dates are stored as 'YYYY-MM-DD' text. Use date('now'), date('now', 'start of month', '-1 month'), "
        "strftime('%Y-%m', col) for months, and LIMIT n (not TOP). There is no FULL OUTER JOIN before SQLite 3.39."
    )

    def __init__(self, path: str | Path, timeout_seconds: float = 20, tables: list[str] | None = None):
        self.path = Path(path)
        if not self.path.exists():
            raise FileNotFoundError(f"Database file not found: {self.path}")
        self.timeout_seconds = timeout_seconds
        self.only_tables = tables or None
        self.label = f"SQLite: {self.path.name}"

    def _connect(self) -> sqlite3.Connection:
        # mode=ro: the file is opened read-only by SQLite itself.
        conn = sqlite3.connect(f"file:{self.path.as_posix()}?mode=ro", uri=True)
        conn.execute("PRAGMA query_only = ON")
        return conn

    def list_tables(self) -> list[str]:
        with self._connect() as conn:
            names = [r[0] for r in conn.execute(
                "SELECT name FROM sqlite_master WHERE type IN ('table','view') "
                "AND name NOT LIKE 'sqlite_%' ORDER BY name")]
        if self.only_tables:
            names = [n for n in names if n in self.only_tables]
        return names

    def describe(self, sample_values: bool = True) -> list[Table]:
        tables = []
        with self._connect() as conn:
            for name in self.list_tables():
                q = name.replace('"', '""')
                cols = [Column(r[1], r[2] or "ANY") for r in conn.execute(f'PRAGMA table_info("{q}")')]
                count = conn.execute(f'SELECT COUNT(*) FROM "{q}"').fetchone()[0]
                if sample_values:
                    for col in cols:
                        if col.type.upper() in ("TEXT", "VARCHAR", "CHAR", "ANY", ""):
                            c = col.name.replace('"', '""')
                            vals = [r[0] for r in conn.execute(
                                f'SELECT DISTINCT "{c}" FROM "{q}" WHERE "{c}" IS NOT NULL LIMIT {SAMPLE_VALUE_LIMIT + 1}')]
                            if len(vals) <= SAMPLE_VALUE_LIMIT:
                                col.sample_values = [str(v) for v in vals]
                tables.append(Table(name, cols, count))
        return tables

    def run_query(self, sql: str, max_rows: int = DEFAULT_MAX_ROWS) -> QueryResult:
        sql = validate_sql(sql)
        start = time.perf_counter()
        deadline = start + self.timeout_seconds
        conn = self._connect()
        # Abort queries that run too long (returning non-zero cancels the query).
        conn.set_progress_handler(lambda: int(time.perf_counter() > deadline), 10_000)
        try:
            cur = conn.execute(sql)
            columns = [d[0] for d in cur.description or []]
            rows = cur.fetchmany(max_rows + 1)
        except sqlite3.OperationalError as exc:
            if "interrupted" in str(exc):
                raise QueryError(f"The query took longer than {self.timeout_seconds:g} seconds and was stopped.") from exc
            raise QueryError(str(exc)) from exc
        except sqlite3.Error as exc:
            raise QueryError(str(exc)) from exc
        finally:
            conn.close()
        truncated = len(rows) > max_rows
        df = pd.DataFrame(rows[:max_rows], columns=columns)
        return QueryResult(df, truncated, time.perf_counter() - start)


# --------------------------------------------------------------------------
# Microsoft Fabric (Warehouse or Lakehouse SQL analytics endpoint)
# --------------------------------------------------------------------------

_SQL_COPT_SS_ACCESS_TOKEN = 1256
_SAFE_NAME = re.compile(r"^[\w ]+$")


class FabricSQLDatabase:
    """Query a Fabric Warehouse / Lakehouse SQL analytics endpoint over ODBC.

    Needs ``pip install "ask-your-data[fabric]"`` and Microsoft ODBC Driver 18.
    Find the server name in Fabric: Warehouse or SQL endpoint -> Settings ->
    "SQL connection string".

    Strongly recommended: sign in with an account (or service principal)
    that has READ-ONLY access, and list the tables the assistant may see.
    """

    dialect = "T-SQL (Microsoft Fabric Warehouse / SQL analytics endpoint)"
    dialect_notes = (
        "Use TOP n instead of LIMIT. Dates: GETDATE(), DATEADD, DATEDIFF, DATEFROMPARTS, EOMONTH, "
        "FORMAT(col, 'yyyy-MM') or YEAR()/MONTH(). Use schema-qualified names like dbo.table. "
        "Do not use ORDER BY in a subquery or CTE without TOP."
    )

    def __init__(
        self,
        server: str,
        database: str,
        auth: str = "default",
        tables: list[str] | None = None,
        driver: str = "ODBC Driver 18 for SQL Server",
        timeout_seconds: int = 60,
    ):
        if not server or not database:
            raise ValueError("Fabric needs a server and a database name")
        self.server, self.database, self.auth = server, database, auth
        self.only_tables = tables or None
        self.driver = driver
        self.timeout_seconds = timeout_seconds
        self.label = f"Fabric: {database}"

    def _connect(self):
        try:
            import pyodbc
        except ImportError as exc:
            raise QueryError('Fabric needs pyodbc: pip install "ask-your-data[fabric]"') from exc
        conn_str = (
            f"Driver={{{self.driver}}};Server=tcp:{self.server},1433;Database={self.database};"
            "Encrypt=yes;TrustServerCertificate=no;Connection Timeout=30;ApplicationIntent=ReadOnly;"
        )
        if self.auth == "interactive":
            conn = pyodbc.connect(conn_str + "Authentication=ActiveDirectoryInteractive;")
        elif self.auth == "service_principal":
            cid, secret = os.environ.get("FABRIC_CLIENT_ID"), os.environ.get("FABRIC_CLIENT_SECRET")
            if not cid or not secret:
                raise QueryError("Set FABRIC_CLIENT_ID and FABRIC_CLIENT_SECRET for service principal sign-in")
            conn = pyodbc.connect(conn_str + f"Authentication=ActiveDirectoryServicePrincipal;UID={cid};PWD={secret};")
        elif self.auth == "default":
            try:
                from azure.identity import DefaultAzureCredential
            except ImportError as exc:
                raise QueryError('auth "default" needs azure-identity: pip install "ask-your-data[fabric]"') from exc
            token = DefaultAzureCredential().get_token("https://database.windows.net/.default").token
            raw = token.encode("utf-16-le")
            conn = pyodbc.connect(conn_str, attrs_before={_SQL_COPT_SS_ACCESS_TOKEN: struct.pack(f"<I{len(raw)}s", len(raw), raw)})
        else:
            raise ValueError("auth must be default, interactive or service_principal")
        conn.timeout = self.timeout_seconds
        return conn

    def _fetch(self, conn, sql: str, params: tuple = ()) -> list[tuple]:
        cur = conn.cursor()
        cur.execute(sql, params)
        return [tuple(r) for r in cur.fetchall()]

    def list_tables(self) -> list[str]:
        conn = self._connect()
        try:
            rows = self._fetch(conn, "SELECT TABLE_SCHEMA, TABLE_NAME FROM INFORMATION_SCHEMA.TABLES "
                                     "WHERE TABLE_SCHEMA NOT IN ('sys','INFORMATION_SCHEMA','queryinsights') "
                                     "ORDER BY TABLE_SCHEMA, TABLE_NAME")
        finally:
            conn.close()
        names = [f"{s}.{t}" for s, t in rows]
        if self.only_tables:
            wanted = {n.lower() for n in self.only_tables}
            names = [n for n in names if n.lower() in wanted or n.split(".", 1)[1].lower() in wanted]
        return names

    def describe(self, sample_values: bool = True) -> list[Table]:
        tables = []
        names = self.list_tables()
        conn = self._connect()
        try:
            for full in names:
                schema, name = full.split(".", 1)
                if not (_SAFE_NAME.match(schema) and _SAFE_NAME.match(name)):
                    continue
                cols = [Column(c, t) for c, t in self._fetch(
                    conn, "SELECT COLUMN_NAME, DATA_TYPE FROM INFORMATION_SCHEMA.COLUMNS "
                          "WHERE TABLE_SCHEMA = ? AND TABLE_NAME = ? ORDER BY ORDINAL_POSITION", (schema, name))]
                if sample_values:
                    for col in cols:
                        if col.type.lower() in ("varchar", "nvarchar", "char", "nchar") and _SAFE_NAME.match(col.name):
                            vals = self._fetch(conn, f"SELECT DISTINCT TOP ({SAMPLE_VALUE_LIMIT + 1}) [{col.name}] "
                                                     f"FROM [{schema}].[{name}] WHERE [{col.name}] IS NOT NULL")
                            if len(vals) <= SAMPLE_VALUE_LIMIT:
                                col.sample_values = [str(v[0]) for v in vals]
                tables.append(Table(full, cols))
        finally:
            conn.close()
        return tables

    def run_query(self, sql: str, max_rows: int = DEFAULT_MAX_ROWS) -> QueryResult:
        sql = validate_sql(sql)
        start = time.perf_counter()
        conn = self._connect()
        try:
            cur = conn.cursor()
            cur.execute(sql)
            columns = [d[0] for d in cur.description or []]
            rows = [tuple(r) for r in cur.fetchmany(max_rows + 1)]
        except Exception as exc:  # pyodbc.Error and friends
            raise QueryError(str(exc)) from exc
        finally:
            conn.close()
        truncated = len(rows) > max_rows
        return QueryResult(pd.DataFrame(rows[:max_rows], columns=columns), truncated, time.perf_counter() - start)


def connect_from_env() -> SQLiteDatabase | FabricSQLDatabase:
    """Pick the database from environment variables (used by the app and CLI).

    ASK_DATA_SOURCE=sqlite (default) with ASK_DATA_SQLITE_PATH, or
    ASK_DATA_SOURCE=fabric with FABRIC_SQL_SERVER, FABRIC_SQL_DATABASE,
    FABRIC_AUTH (default|interactive|service_principal), FABRIC_TABLES (comma list).
    """
    source = os.environ.get("ASK_DATA_SOURCE", "sqlite").lower()
    if source == "fabric":
        tables = [t.strip() for t in os.environ.get("FABRIC_TABLES", "").split(",") if t.strip()]
        return FabricSQLDatabase(
            server=os.environ.get("FABRIC_SQL_SERVER", ""),
            database=os.environ.get("FABRIC_SQL_DATABASE", ""),
            auth=os.environ.get("FABRIC_AUTH", "default"),
            tables=tables,
        )
    default = Path(__file__).resolve().parents[1] / "sample_data" / "sales.db"
    return SQLiteDatabase(os.environ.get("ASK_DATA_SQLITE_PATH", default))
