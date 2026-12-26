"""Unified AST-validated, resource-bounded read-only DuckDB SQL sandbox."""

from __future__ import annotations

from contextlib import closing
from pathlib import Path
from threading import Event, Thread
from time import monotonic
from typing import Any, Callable, Optional

import duckdb
import sqlglot
from sqlglot import exp
from sqlglot.errors import SqlglotError


DEFAULT_MAX_SQL_CHARS = 128_000
DEFAULT_MAX_ROWS = 500
DEFAULT_TIMEOUT_SECONDS = 5.0
DEFAULT_MEMORY_LIMIT = "256MB"


class SQLNotReadOnlyError(ValueError):
    """Raised when SQL is empty, multi-statement, or contains write/DDL/session constructs."""


class SQLForbiddenFunctionError(ValueError):
    """Raised when SQL calls blocked filesystem, environment, secret, or host metadata functions."""


_FORBIDDEN_AST_NAMES = (
    "Insert",
    "Update",
    "Delete",
    "Drop",
    "Alter",
    "Create",
    "Copy",
    "Attach",
    "Detach",
    "Pragma",
    "Set",
    "Command",
    "Merge",
    "Load",
    "Install",
    "Transaction",
    "Commit",
    "Rollback",
    "Grant",
    "Revoke",
    "Use",
    "TruncateTable",
    "Export",
    "Import",
    "Describe",
    "Show",
    "Summarize",
    "Call",
    "Execute",
    "Prepare",
)

FORBIDDEN_AST_TYPES: tuple[type[exp.Expression], ...] = tuple(
    cls for name in _FORBIDDEN_AST_NAMES if (cls := getattr(exp, name, None)) is not None
)

FORBIDDEN_FUNCTIONS: frozenset[str] = frozenset(
    {
        # Filesystem / external readers
        "read_csv",
        "read_csv_auto",
        "read_parquet",
        "read_json",
        "read_json_auto",
        "read_ndjson",
        "read_ndjson_auto",
        "read_ndjson_objects",
        "read_json_objects",
        "read_text",
        "read_blob",
        "read_xlsx",
        "st_read",
        "glob",
        # Environment / secrets / host-path metadata
        "getenv",
        "current_setting",
        "duckdb_secrets",
        "which_secret",
        "duckdb_databases",
        "duckdb_settings",
        "duckdb_extensions",
        "duckdb_logs",
        "duckdb_temporary_files",
        "pragma_database_list",
        "pragma_version",
        "pragma_storage_info",
        "pragma_platform",
    }
)


def parse_readonly_query(
    sql: str,
    *,
    max_chars: int = DEFAULT_MAX_SQL_CHARS,
) -> exp.Query:
    """Parse and validate that `sql` is a single read-only DuckDB query AST.

    Raises:
      - SQLNotReadOnlyError: empty, oversized, multi-statement, or non-read-only AST.
      - SQLForbiddenFunctionError: invokes a forbidden filesystem/metadata function.
      - SqlglotError: genuine SQL syntax error.
    """
    if not isinstance(sql, str) or not sql.strip():
        raise SQLNotReadOnlyError("SQL must be a non-empty string")
    if len(sql) > max_chars:
        raise SQLNotReadOnlyError(f"SQL exceeds maximum allowed length of {max_chars} characters")

    parsed = sqlglot.parse(sql, read="duckdb")
    statements = [stmt for stmt in parsed if stmt is not None and not isinstance(stmt, exp.Semicolon)]
    if len(statements) != 1:
        raise SQLNotReadOnlyError("exactly one SQL statement is allowed")

    tree = statements[0]
    if not isinstance(tree, exp.Query):
        raise SQLNotReadOnlyError("only SELECT or WITH ... SELECT queries are allowed")

    for node in tree.walk():
        if isinstance(node, FORBIDDEN_AST_TYPES):
            raise SQLNotReadOnlyError(f"forbidden SQL construct: {type(node).__name__}")
        if isinstance(node, exp.Anonymous):
            fname = (node.name or "").strip().lower()
            if fname in FORBIDDEN_FUNCTIONS:
                raise SQLForbiddenFunctionError(f"forbidden SQL function: {fname}")
        elif isinstance(node, exp.Func):
            fname = (node.sql_name() or node.name or "").strip().lower()
            if fname in FORBIDDEN_FUNCTIONS:
                raise SQLForbiddenFunctionError(f"forbidden SQL function: {fname}")

    return tree


def validate_readonly_sql(sql: str, *, max_chars: int = DEFAULT_MAX_SQL_CHARS) -> None:
    """Validate that `sql` is a single safe read-only query (raises ValueError on any rejection)."""
    try:
        parse_readonly_query(sql, max_chars=max_chars)
    except SqlglotError as exc:
        raise ValueError(f"invalid SQL syntax: {exc}") from exc


def sandbox_connection(
    database_path: Path,
    *,
    memory_limit: str = DEFAULT_MEMORY_LIMIT,
    threads: int = 1,
) -> duckdb.DuckDBPyConnection:
    """Open a resource-bounded, external-access-disabled read-only DuckDB connection."""
    resolved = Path(database_path).resolve(strict=True)
    return duckdb.connect(
        str(resolved),
        read_only=True,
        config={
            "enable_external_access": "false",
            "threads": str(threads),
            "memory_limit": memory_limit,
            "max_temp_directory_size": "0B",
        },
    )


def execute_readonly_query(
    database_path: Path,
    sql: str,
    *,
    max_rows: int = DEFAULT_MAX_ROWS,
    timeout_seconds: float = DEFAULT_TIMEOUT_SECONDS,
    memory_limit: str = DEFAULT_MEMORY_LIMIT,
    threads: int = 1,
    cell_serializer: Optional[Callable[[Any], Any]] = None,
    validate: bool = True,
) -> dict[str, Any]:
    """Execute one read-only DuckDB query with hard timeout, memory cap, and row truncation."""
    if not isinstance(max_rows, int) or isinstance(max_rows, bool) or max_rows < 1:
        raise ValueError("max_rows must be a positive integer")
    if not isinstance(timeout_seconds, (int, float)) or isinstance(timeout_seconds, bool) or not 0 < timeout_seconds <= 60:
        raise ValueError("timeout_seconds must be in (0, 60]")

    if validate:
        parse_readonly_query(sql)

    end = monotonic() + float(timeout_seconds)
    with closing(sandbox_connection(database_path, memory_limit=memory_limit, threads=threads)) as con:
        done = Event()

        def _interrupt() -> None:
            if not done.wait(max(0.0, end - monotonic())):
                while not done.is_set():
                    con.interrupt()
                    done.wait(0.01)

        watcher = Thread(target=_interrupt, daemon=True)
        watcher.start()
        try:
            cursor = con.execute(sql)
            columns = [col[0] for col in (cursor.description or [])]
            rows: list[Any] = []
            truncated = False
            while True:
                if monotonic() >= end:
                    raise TimeoutError("DuckDB query deadline expired")
                remaining = (max_rows + 1) - len(rows)
                if remaining <= 0:
                    truncated = True
                    break
                batch = cursor.fetchmany(min(1024, remaining))
                if not batch:
                    break
                if cell_serializer is not None:
                    rows.extend([cell_serializer(cell) for cell in row] for row in batch)
                else:
                    rows.extend(batch)
                if len(rows) > max_rows:
                    rows = rows[:max_rows]
                    truncated = True
                    break
            if monotonic() >= end:
                raise TimeoutError("DuckDB query deadline expired")
            return {
                "columns": columns,
                "rows": rows,
                "returned_rows": len(rows),
                "truncated": truncated,
            }
        except duckdb.InterruptException as exc:
            raise TimeoutError("DuckDB query deadline expired") from exc
        finally:
            done.set()
            watcher.join()
