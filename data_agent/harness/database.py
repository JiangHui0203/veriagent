"""Read-only DuckDB evidence with bounded, interruptible probes."""
from __future__ import annotations

from contextlib import closing
from decimal import Decimal
from functools import cached_property
import math
from pathlib import Path
from threading import Event, Thread
from time import monotonic

import duckdb
import sqlglot
from sqlglot import exp

from ..tools.sql_executor import validate_read_only_sql
from ..trace.events import json_safe
from .probes import connection


def parse_query(sql):
    statements = sqlglot.parse(sql, read="duckdb")
    if len(statements) != 1:
        raise ValueError("Expected one SQL statement")
    tree = statements[0]
    validate_read_only_sql(sql)
    if not isinstance(tree, exp.Query):
        raise ValueError("Expected a SELECT query")
    return tree


def ident(name):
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
    def __init__(self, path, timeout=2.0):
        if not 0 < timeout <= 60:
            raise ValueError("DuckDB timeout must be in (0, 60] seconds")
        self.path = Path(path).resolve(strict=True)
        self.timeout = timeout
        self._coverage = {}

    def _query(self, sql, *, timeout=None):
        duration = self.timeout if timeout is None else min(timeout, self.timeout)
        if duration <= 0:
            raise TimeoutError("DuckDB evidence deadline expired")
        end = monotonic() + duration
        with closing(connection(self.path)) as con:
            done = Event()

            def interrupt():
                if not done.wait(max(0, end - monotonic())):
                    while not done.is_set():
                        con.interrupt()
                        done.wait(0.01)

            watcher = Thread(target=interrupt, daemon=True)
            watcher.start()
            try:
                cur = con.execute(sql)
                columns = [col[0] for col in cur.description]
                rows = []
                while batch := cur.fetchmany(1024):
                    if monotonic() >= end:
                        raise TimeoutError("DuckDB evidence deadline expired")
                    rows.extend([result_cell(cell) for cell in row] for row in batch)
                if monotonic() >= end:
                    raise TimeoutError("DuckDB evidence deadline expired")
                return {"columns": columns, "rows": rows, "returned_rows": len(rows), "truncated": False}
            except duckdb.InterruptException as exc:
                raise TimeoutError("DuckDB evidence deadline expired") from exc
            finally:
                done.set()
                watcher.join()

    def execute(self, sql):
        parse_query(sql)
        return self._query(sql)

    @cached_property
    def schema(self):
        result = self._query("""SELECT table_name, column_name, data_type FROM information_schema.columns
            WHERE table_schema = 'main' ORDER BY table_name, ordinal_position""")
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
                        row = self._query(f"SELECT min({ident(col)}), max({ident(col)}) FROM {ident(table)}")
                    except (TimeoutError, duckdb.Error) as exc:
                        result[key] = {"error": str(exc)}
                        continue
                    self._coverage[key] = row["rows"][0]
                result[key] = self._coverage[key]
        return result
