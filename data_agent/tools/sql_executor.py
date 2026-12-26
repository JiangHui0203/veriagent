"""Read-only, AST-validated, row- and resource-bounded SQL execution."""

from __future__ import annotations

from pathlib import Path
from typing import Optional

from sqlglot.errors import SqlglotError

from ...core.sql_sandbox import (
    SQLForbiddenFunctionError,
    SQLNotReadOnlyError,
    execute_readonly_query,
    parse_readonly_query,
    validate_readonly_sql,
)
from ..db import resolve_database_path
from ..schemas import ToolResult


DEFAULT_EXECUTE_TIMEOUT_SECONDS = 10.0


def validate_read_only_sql(sql: str) -> None:
    """Validate that `sql` is a single read-only SELECT/WITH query via DuckDB AST."""
    validate_readonly_sql(sql)


def execute_sql(
    sql: str,
    max_rows: int = 200,
    database_path: Optional[Path] = None,
    *,
    timeout_seconds: float = DEFAULT_EXECUTE_TIMEOUT_SECONDS,
) -> ToolResult:
    if not isinstance(max_rows, int) or isinstance(max_rows, bool) or max_rows < 1:
        return ToolResult(
            tool="execute_sql",
            ok=False,
            error_type="INVALID_ARGUMENT",
            error="max_rows must be a positive integer",
            retryable=False,
        )
    try:
        parse_readonly_query(sql)
    except SQLNotReadOnlyError as error:
        return ToolResult(
            tool="execute_sql",
            ok=False,
            error_type="SQL_NOT_READ_ONLY",
            error=str(error),
            retryable=False,
        )
    except SQLForbiddenFunctionError as error:
        return ToolResult(
            tool="execute_sql",
            ok=False,
            error_type="SQL_EXECUTION_ERROR",
            error=str(error),
            retryable=False,
        )
    except SqlglotError as error:
        return ToolResult(
            tool="execute_sql",
            ok=False,
            error_type="SQL_EXECUTION_ERROR",
            error=str(error),
            retryable=True,
        )

    try:
        resolved = resolve_database_path(database_path)
        result = execute_readonly_query(
            resolved,
            sql,
            max_rows=max_rows,
            timeout_seconds=timeout_seconds,
            validate=False,
        )
        return ToolResult(tool="execute_sql", ok=True, result=result)
    except TimeoutError as error:
        return ToolResult(
            tool="execute_sql",
            ok=False,
            error_type="SQL_TIMEOUT",
            error=str(error),
            retryable=False,
        )
    except Exception as error:
        return ToolResult(
            tool="execute_sql",
            ok=False,
            error_type="SQL_EXECUTION_ERROR",
            error=str(error),
            retryable=True,
        )
