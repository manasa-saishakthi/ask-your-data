import sqlite3

import pytest

from ask_your_data import QueryError, SQLiteDatabase, UnsafeSQLError, validate_sql


@pytest.mark.parametrize("sql", [
    "SELECT 1",
    "select region, sum(net_amount) from fact_sales group by region;",
    "WITH m AS (SELECT 1 AS x) SELECT x FROM m",
    "SELECT * FROM fact_sales WHERE status = 'Update pending; DROP TABLE x'",  # keywords inside a string are fine
    "-- top regions\nSELECT region FROM dim_customer",
    'SELECT "delete" FROM t',  # quoted column name
    "SELECT REPLACE(customer_name, 'Co', 'Company') FROM dim_customer",
])
def test_allowed(sql):
    assert validate_sql(sql)


@pytest.mark.parametrize("sql", [
    "",
    "DELETE FROM fact_sales",
    "UPDATE fact_sales SET quantity = 0",
    "DROP TABLE fact_sales",
    "SELECT 1; DROP TABLE fact_sales",
    "SELECT * INTO backup FROM fact_sales",
    "WITH x AS (SELECT 1) DELETE FROM fact_sales",
    "PRAGMA table_info(fact_sales)",
    "ATTACH DATABASE 'x.db' AS x",
    "EXEC sp_who",
    "/* hi */ INSERT INTO t VALUES (1)",
    "SELECT 'unclosed",
])
def test_blocked(sql):
    with pytest.raises(UnsafeSQLError):
        validate_sql(sql)


def test_sqlite_connection_is_read_only_even_without_the_check(sample_db):
    db = SQLiteDatabase(sample_db)
    conn = db._connect()
    with pytest.raises(sqlite3.OperationalError):
        conn.execute("DELETE FROM fact_sales")
    conn.close()


def test_run_query_limits_rows_and_reports_errors(sample_db):
    db = SQLiteDatabase(sample_db)
    r = db.run_query("SELECT * FROM fact_sales", max_rows=50)
    assert len(r.data) == 50 and r.truncated
    r = db.run_query("SELECT COUNT(*) AS n FROM dim_product")
    assert r.data.iloc[0]["n"] == 30 and not r.truncated
    with pytest.raises(QueryError, match="no such column"):
        db.run_query("SELECT nope FROM fact_sales")


def test_slow_queries_are_stopped(sample_db):
    db = SQLiteDatabase(sample_db, timeout_seconds=0.2)
    slow = ("WITH RECURSIVE n(i) AS (SELECT 1 UNION ALL SELECT i + 1 FROM n WHERE i < 100000000) "
            "SELECT COUNT(*) FROM n")
    with pytest.raises(QueryError, match="longer than"):
        db.run_query(slow)
