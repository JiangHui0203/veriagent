"""Automatic read-only DuckDB schema, value, temporal, and join-relationship profiler."""

from __future__ import annotations

from datetime import date, datetime
from decimal import Decimal
from pathlib import Path
from typing import Any

import duckdb


NUMERIC_PREFIXES = ("TINYINT", "SMALLINT", "INTEGER", "BIGINT", "HUGEINT", "UTINYINT", "USMALLINT",
                    "UINTEGER", "UBIGINT", "FLOAT", "DOUBLE", "DECIMAL", "NUMERIC", "INT")
TEMPORAL_PREFIXES = ("DATE", "TIMESTAMP")
STRING_TYPES = ("VARCHAR", "TEXT", "STRING", "CHAR")


def _quote(ident: str) -> str:
    return '"' + ident.replace('"', '""') + '"'


def _json_scalar(value: Any) -> Any:
    if value is None or isinstance(value, (str, int, float, bool)):
        return value
    if isinstance(value, (date, datetime)):
        return value.isoformat()
    if isinstance(value, Decimal):
        return float(value)
    return str(value)


def _is_numeric(dtype: str) -> bool:
    upper = dtype.upper()
    return any(upper.startswith(prefix) for prefix in NUMERIC_PREFIXES)


def _is_temporal(dtype: str) -> bool:
    upper = dtype.upper()
    return any(upper.startswith(prefix) for prefix in TEMPORAL_PREFIXES)


def _is_string(dtype: str) -> bool:
    upper = dtype.upper()
    return any(upper.startswith(prefix) for prefix in STRING_TYPES)


def _is_key_like(col_name: str, dtype: str) -> bool:
    if _is_temporal(dtype) or dtype.upper().startswith(("DOUBLE", "FLOAT", "DECIMAL", "BOOLEAN")):
        return False
    lower = col_name.lower()
    return lower == "id" or lower.endswith("_id") or lower.endswith("_key") or lower.endswith("_code")


def profile_database(
    database_path: Path | str,
    *,
    max_enum_values: int = 12,
    max_sample_values: int = 5,
    allowed_tables: set[str] | frozenset[str] | None = None,
) -> dict[str, Any]:
    """Profile all tables in a DuckDB database in read-only mode.

    Produces:
      - tables: row counts, column types, null rates, NDV, uniqueness, min/max, enum/sample values
      - temporal_coverage: {"table.col": [min_iso, max_iso]}
      - primary_key_candidates: {"table": [col, ...]}
      - relationships: inferred cross-table join pairs with cardinality and fan-out risk
      - detail_tables: tables observed on the MANY side of inferred relationships
    """
    path = Path(database_path).resolve()
    if not path.is_file():
        raise FileNotFoundError(f"DuckDB database not found: {path}")

    con = duckdb.connect(
        str(path),
        read_only=True,
        config={"enable_external_access": False},
    )
    try:
        raw_tables = [
            row[0]
            for row in con.execute(
                "SELECT table_name FROM information_schema.tables "
                "WHERE table_schema = 'main' AND table_type = 'BASE TABLE' "
                "ORDER BY table_name"
            ).fetchall()
        ]
        table_names = [t for t in raw_tables if allowed_tables is None or t in allowed_tables]

        tables_profile: list[dict[str, Any]] = []
        temporal_coverage: dict[str, list[str | None]] = {}
        pk_candidates: dict[str, list[str]] = {}
        column_index: dict[str, list[dict[str, Any]]] = {}

        for table in table_names:
            t_sql = _quote(table)
            row_count = int(con.execute(f"SELECT COUNT(*) FROM {t_sql}").fetchone()[0])
            col_rows = con.execute(
                """
                SELECT column_name, data_type
                FROM information_schema.columns
                WHERE table_schema = 'main' AND table_name = ?
                ORDER BY ordinal_position
                """,
                [table],
            ).fetchall()

            cols_profile: list[dict[str, Any]] = []
            table_pks: list[str] = []

            for col_name, dtype in col_rows:
                c_sql = _quote(col_name)
                non_null, ndv = con.execute(
                    f"SELECT COUNT({c_sql}), COUNT(DISTINCT {c_sql}) FROM {t_sql}"
                ).fetchone()
                non_null = int(non_null)
                ndv = int(ndv)
                null_count = max(0, row_count - non_null)
                null_rate = round(null_count / row_count, 4) if row_count else 0.0
                is_unique = row_count > 0 and null_count == 0 and ndv == row_count

                col_info: dict[str, Any] = {
                    "name": col_name,
                    "type": dtype,
                    "null_count": null_count,
                    "null_rate": null_rate,
                    "distinct_count": ndv,
                    "is_unique": is_unique,
                }

                if _is_temporal(dtype) and non_null > 0:
                    lo, hi = con.execute(f"SELECT MIN({c_sql}), MAX({c_sql}) FROM {t_sql}").fetchone()
                    lo_s, hi_s = _json_scalar(lo), _json_scalar(hi)
                    col_info["min"] = lo_s
                    col_info["max"] = hi_s
                    temporal_coverage[f"{table}.{col_name}"] = [lo_s, hi_s]
                elif _is_numeric(dtype) and non_null > 0:
                    lo, hi = con.execute(f"SELECT MIN({c_sql}), MAX({c_sql}) FROM {t_sql}").fetchone()
                    col_info["min"] = _json_scalar(lo)
                    col_info["max"] = _json_scalar(hi)
                elif _is_string(dtype) and non_null > 0:
                    limit = max_enum_values if ndv <= max_enum_values else max_sample_values
                    top_vals = [
                        _json_scalar(r[0])
                        for r in con.execute(
                            f"SELECT {c_sql} FROM {t_sql} WHERE {c_sql} IS NOT NULL "
                            f"GROUP BY {c_sql} ORDER BY COUNT(*) DESC, {c_sql} ASC LIMIT {limit}"
                        ).fetchall()
                    ]
                    if ndv <= max_enum_values:
                        col_info["enum_values"] = top_vals
                    else:
                        col_info["sample_values"] = top_vals

                if is_unique and _is_key_like(col_name, dtype):
                    table_pks.append(col_name)

                cols_profile.append(col_info)
                column_index.setdefault(col_name.lower(), []).append(
                    {"table": table, "column": col_name, "type": dtype, "is_unique": is_unique, "ndv": ndv}
                )

            pk_candidates[table] = table_pks
            tables_profile.append(
                {
                    "table": table,
                    "row_count": row_count,
                    "columns": cols_profile,
                    "primary_key_candidates": table_pks,
                }
            )

        # Infer cross-table relationships on matching key-like column names.
        relationships: list[dict[str, Any]] = []
        detail_tables: set[str] = set()
        seen_pairs: set[tuple[str, str, str]] = set()

        for col_lower, occurrences in sorted(column_index.items()):
            if len(occurrences) < 2:
                continue
            for i in range(len(occurrences)):
                for j in range(i + 1, len(occurrences)):
                    left, right = occurrences[i], occurrences[j]
                    if left["table"] == right["table"]:
                        continue
                    if not (_is_key_like(left["column"], left["type"]) or left["is_unique"] or right["is_unique"]):
                        continue
                    if left["ndv"] == 0 or right["ndv"] == 0:
                        continue
                    pair_key = (left["table"], right["table"], col_lower)
                    if pair_key in seen_pairs:
                        continue
                    seen_pairs.add(pair_key)

                    l_t, r_t = _quote(left["table"]), _quote(right["table"])
                    l_c, r_c = _quote(left["column"]), _quote(right["column"])
                    try:
                        overlap = int(
                            con.execute(
                                f"SELECT COUNT(*) FROM ("
                                f"  SELECT DISTINCT CAST({l_c} AS VARCHAR) AS k FROM {l_t} WHERE {l_c} IS NOT NULL"
                                f"  INTERSECT "
                                f"  SELECT DISTINCT CAST({r_c} AS VARCHAR) AS k FROM {r_t} WHERE {r_c} IS NOT NULL"
                                f") _ov"
                            ).fetchone()[0]
                        )
                    except duckdb.Error:
                        continue
                    if overlap == 0:
                        continue

                    min_ndv = min(left["ndv"], right["ndv"])
                    overlap_rate = round(overlap / min_ndv, 4) if min_ndv else 0.0
                    if overlap_rate < 0.05:
                        continue

                    if left["is_unique"] and right["is_unique"]:
                        rel = "ONE_TO_ONE"
                        fanout_risk = False
                    elif left["is_unique"] and not right["is_unique"]:
                        rel = "ONE_TO_MANY"
                        fanout_risk = True
                        detail_tables.add(right["table"])
                    elif not left["is_unique"] and right["is_unique"]:
                        rel = "MANY_TO_ONE"
                        fanout_risk = True
                        detail_tables.add(left["table"])
                    else:
                        rel = "MANY_TO_MANY"
                        fanout_risk = True
                        detail_tables.add(left["table"])
                        detail_tables.add(right["table"])

                    relationships.append(
                        {
                            "left_table": left["table"],
                            "left_column": left["column"],
                            "right_table": right["table"],
                            "right_column": right["column"],
                            "relationship": rel,
                            "overlap_keys": overlap,
                            "overlap_rate": overlap_rate,
                            "fanout_risk": fanout_risk,
                        }
                    )

        return {
            "database_path": str(path),
            "tables": tables_profile,
            "temporal_coverage": temporal_coverage,
            "primary_key_candidates": pk_candidates,
            "relationships": relationships,
            "detail_tables": sorted(detail_tables),
        }
    finally:
        con.close()
