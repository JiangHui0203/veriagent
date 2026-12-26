"""Read-only DuckDB evidence with bounded, interruptible, row-capped probes."""
from __future__ import annotations

from decimal import Decimal
from functools import cached_property
import math
from pathlib import Path

import duckdb
from sqlglot import exp

from ...core.sql_sandbox import execute_readonly_query, parse_readonly_query
from ..trace.events import json_safe


DEFAULT_EVIDENCE_MAX_ROWS = 1000


def parse_query(sql: str) -> exp.Query:
    return parse_readonly_query(sql)


def ident(name: str) -> str:
    return exp.to_identifier(name, quoted=True).sql(dialect="duckdb")


def result_cell(value):
    if isinstance(value, Decimal):
        # Keep exact decimals that cannot round-trip through a JSON number.
        numeric = float(value)
        return numeric if Decimal(str(numeric)) == value else str(value)
    if isinstance(value, float) and not math.isfinite(value):
        return str(value)
    if isinstance(value, bytes):
        return {"hex": value.hex()}
    if isinstance(value, dict):
        return {str(k): result_cell(v) for k, v in value.items()}
    if isinstance(value, (list, tuple)):
        return [result_cell(v) for v in value]
    basic = json_safe(value)
    return basic if basic is None or isinstance(basic, (str, int, float, bool)) else str(basic)


class EvidenceDB:
    def __init__(self, path, timeout: float = 2.0, max_rows: int = DEFAULT_EVIDENCE_MAX_ROWS):
        if not 0 < timeout <= 60:
            raise ValueError("DuckDB timeout must be in (0, 60] seconds")
        if not isinstance(max_rows, int) or isinstance(max_rows, bool) or max_rows < 1:
            raise ValueError("DuckDB max_rows must be a positive integer")
        self.path = Path(path).resolve(strict=True)
        self.timeout = timeout
        self.max_rows = max_rows
        self._coverage = {}

    def _query(self, sql: str, *, timeout: float | None = None, max_rows: int | None = None):
        duration = self.timeout if timeout is None else min(timeout, self.timeout)
        if duration <= 0:
            raise TimeoutError("DuckDB evidence deadline expired")
        limit = self.max_rows if max_rows is None else max_rows
        try:
            return execute_readonly_query(
                self.path,
                sql,
                max_rows=limit,
                timeout_seconds=duration,
                cell_serializer=result_cell,
                validate=False,
            )
        except TimeoutError as exc:
            raise TimeoutError("DuckDB evidence deadline expired") from exc

    def execute(self, sql: str):
        parse_query(sql)
        return self._query(sql)

    @cached_property
    def schema(self):
        result = self._query(
            """SELECT table_name, column_name, data_type FROM information_schema.columns
            WHERE table_schema = 'main' ORDER BY table_name, ordinal_position""",
            max_rows=10_000,
        )
        schema = {}
        for table, name, dtype in result["rows"]:
            schema.setdefault(table, {})[name] = dtype
        return schema

    def coverage(self, tables=None):
        result = {}
        for table, cols in self.schema.items():
            if tables is not None and table not in tables:
                continue
            for col, typ in cols.items():
                if not (typ == "DATE" or typ.startswith("TIMESTAMP")):
                    continue
                key = f"{table}.{col}"
                if key not in self._coverage:
                    try:
                        row = self._query(
                            f"SELECT min({ident(col)}), max({ident(col)}) FROM {ident(table)}",
                            max_rows=1,
                        )
                    except (TimeoutError, duckdb.Error) as exc:
                        result[key] = {"error": str(exc)}
                        continue
                    self._coverage[key] = row["rows"][0]
                result[key] = self._coverage[key]
        return result
