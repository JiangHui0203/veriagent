"""Adversarial security, resource-cap, and concurrency tests for Kernel L0 SQL sandbox & storage."""

from __future__ import annotations

from concurrent.futures import ThreadPoolExecutor
import json
from pathlib import Path

import duckdb
import pytest

from veriagent.core.sql_sandbox import (
    SQLForbiddenFunctionError,
    SQLNotReadOnlyError,
    execute_readonly_query,
    parse_readonly_query,
)
from veriagent.core.storage import atomic_write_json, file_lock
from veriagent.data_agent.harness.database import EvidenceDB
from veriagent.data_agent.tools.sql_executor import execute_sql


@pytest.fixture()
def mini_db(tmp_path: Path) -> Path:
    db_path = tmp_path / "mini.duckdb"
    con = duckdb.connect(str(db_path))
    con.execute("CREATE TABLE orders (order_id VARCHAR, amount DOUBLE)")
    con.execute("INSERT INTO orders VALUES ('o1', 10.5), ('o2', 20.0)")
    con.close()
    return db_path


@pytest.mark.parametrize(
    "sql",
    [
        "SELECT $$'$$; CREATE TEMP TABLE pwn AS SELECT 1 AS a; SELECT * FROM pwn; -- '",
        "SELECT $$'$$; PRAGMA version; -- '",
        "SELECT $tag$'$tag$; PRAGMA version; -- '",
        "SELECT e'\\''; DROP TABLE orders; -- '",
        "SELECT 1; SELECT 2",
        "DELETE FROM orders",
        "PRAGMA database_list",
        "SET memory_limit='1GB'",
        "COPY orders TO '/tmp/leak.csv'",
        "ATTACH '/tmp/other.db' AS other",
        "EXPLAIN SELECT 1",
        "DESCRIBE orders",
        "",
        "   ",
    ],
)
def test_non_readonly_and_dollar_quote_injections_rejected(mini_db: Path, sql: str):
    with pytest.raises(SQLNotReadOnlyError):
        parse_readonly_query(sql)
    res = execute_sql(sql, database_path=mini_db)
    assert not res.ok
    assert res.error_type == "SQL_NOT_READ_ONLY"


@pytest.mark.parametrize(
    "sql",
    [
        "SELECT * FROM duckdb_databases()",
        "SELECT * FROM duckdb_settings()",
        "SELECT current_setting('threads')",
        "SELECT content FROM read_text('/etc/passwd')",
        "SELECT * FROM read_csv_auto('/etc/passwd')",
        "SELECT * FROM glob('/*')",
        "SELECT * FROM duckdb_secrets()",
        "SELECT getenv('PATH')",
    ],
)
def test_forbidden_metadata_and_filesystem_functions_blocked(mini_db: Path, sql: str):
    with pytest.raises(SQLForbiddenFunctionError):
        parse_readonly_query(sql)
    res = execute_sql(sql, database_path=mini_db)
    assert not res.ok
    assert res.error_type == "SQL_EXECUTION_ERROR"
    assert res.retryable is False


def test_legitimate_queries_with_trailing_semicolon_and_comment_succeed(mini_db: Path):
    res = execute_sql(
        "WITH cte AS (SELECT order_id, amount FROM orders) SELECT COUNT(*) AS n, SUM(amount) AS total FROM cte; -- ok",
        database_path=mini_db,
    )
    assert res.ok
    assert res.result["columns"] == ["n", "total"]
    assert res.result["rows"] == [(2, 30.5)]
    assert res.result["truncated"] is False


def test_syntax_error_is_retryable_execution_error_not_readonly_rejection(mini_db: Path):
    res = execute_sql("SELECT FROM orders WHERE", database_path=mini_db)
    assert not res.ok
    assert res.error_type == "SQL_EXECUTION_ERROR"
    assert res.retryable is True


def test_evidence_db_enforces_max_rows_truncation(mini_db: Path):
    db = EvidenceDB(mini_db, timeout=2.0, max_rows=50)
    out = db.execute("SELECT i FROM range(50000) t(i)")
    assert out["returned_rows"] == 50
    assert len(out["rows"]) == 50
    assert out["truncated"] is True


def test_execute_sql_enforces_timeout_on_heavy_query(mini_db: Path):
    heavy_sql = (
        "WITH RECURSIVE r(n) AS (SELECT 1 UNION ALL SELECT n + 1 FROM r WHERE n < 50000000) "
        "SELECT COUNT(*) FROM r"
    )
    res = execute_sql(heavy_sql, database_path=mini_db, timeout_seconds=0.15)
    assert not res.ok
    assert res.error_type == "SQL_TIMEOUT"


def test_execute_readonly_query_rejects_oversized_sql(mini_db: Path):
    huge = "SELECT " + "+".join(["1"] * 70_000)
    with pytest.raises(SQLNotReadOnlyError):
        execute_readonly_query(mini_db, huge)


def test_file_lock_and_atomic_write_json_concurrent_safety(tmp_path: Path):
    target = tmp_path / "counter.json"
    atomic_write_json(target, {"count": 0})

    def increment(_: int) -> None:
        with file_lock(target):
            # Also verify re-entrant acquisition on the same thread does not deadlock.
            with file_lock(target):
                data = json.loads(target.read_text(encoding="utf-8"))
                data["count"] += 1
                atomic_write_json(target, data)

    with ThreadPoolExecutor(max_workers=8) as pool:
        list(pool.map(increment, range(40)))

    assert json.loads(target.read_text(encoding="utf-8")) == {"count": 40}
