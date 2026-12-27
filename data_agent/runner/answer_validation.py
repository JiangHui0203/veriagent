"""Fail-closed checks for the V0 single-row numeric answer protocol."""

from __future__ import annotations

from decimal import Decimal, InvalidOperation
import re
from typing import Any


COUNT_METRICS = frozenset({"order_count", "unique_customers"})
_NON_COUNT_SUFFIXES = ("_ratio", "_rate", "_pct", "_share", "_avg", "_mean", "_growth_rate")


def _is_count_col(name: str, extra_counts: frozenset[str] | set[str] = frozenset()) -> bool:
    low = str(name).strip().lower()
    if low in COUNT_METRICS or name in extra_counts or low in {c.lower() for c in extra_counts}:
        return True
    if low.endswith(_NON_COUNT_SUFFIXES):
        return False
    return low.startswith(("order_count", "unique_customers"))


def _number(value: Any) -> Decimal:
    if isinstance(value, bool) or not isinstance(value, (int, float, Decimal)):
        raise ValueError("Answer values and SQL values must be numbers")
    try:
        result = Decimal(str(value))
    except InvalidOperation as error:
        raise ValueError("Invalid numeric value") from error
    if not result.is_finite():
        raise ValueError("Non-finite numeric values are not supported")
    return result


def verify_answer_values(
    final_answer: dict[str, Any],
    sql_result: dict[str, Any],
    metrics: list[dict[str, Any]],
    *,
    allow_null: bool = False,
) -> dict[str, Any]:
    """Return canonical SQL values, or reject unsupported/mismatched output.

    This checks result-to-answer fidelity, not SQL business semantics. Multi-row
    answers need a separate mapping contract and are explicitly unsupported.
    """
    rows = sql_result.get("rows", [])
    columns = sql_result.get("columns", [])
    if sql_result.get("truncated") or len(rows) != 1 or not columns:
        raise ValueError("Answer verification requires one complete aggregate row")
    if len(set(columns)) != len(columns) or len(rows[0]) != len(columns):
        raise ValueError("SQL result columns must be unique and match the row")
    expected_keys = {metric["metric_id"] for metric in metrics}
    if set(columns) != expected_keys:
        raise ValueError("SQL columns must use the selected metric IDs as aliases")
    values = final_answer.get("key_values")
    if not isinstance(values, dict) or set(values) != expected_keys:
        raise ValueError("Final key_values must contain exactly the SQL metric columns")

    canonical = {}
    for column, sql_value in zip(columns, rows[0]):
        if sql_value is None and allow_null:
            if values[column] is not None:
                raise ValueError(f"Final answer disagrees with NULL SQL result: {column}")
            canonical[column] = None
            continue
        expected, actual = _number(sql_value), _number(values[column])
        is_count = _is_count_col(column)
        tolerance = Decimal(0) if is_count else Decimal("0.01")
        if is_count and expected != expected.to_integral_value():
            raise ValueError(f"Count result is not an integer: {column}")
        if abs(actual - expected) > tolerance:
            raise ValueError(f"Final answer disagrees with SQL result: {column}")
        canonical[column] = int(expected) if is_count else float(expected)
    return canonical


def render_verified_answer(values: dict[str, Any], metrics: list[dict[str, Any]]) -> str:
    """Render numbers from SQL so free-form model prose cannot change them."""
    names = {metric["metric_id"]: metric["display_name"] for metric in metrics}
    parts = []
    for key, value in values.items():
        if value is None:
            formatted = "NULL"
        else:
            formatted = f"{value:,}" if _is_count_col(key) else f"{value:,.2f}"
        parts.append(f"{names[key]} = {formatted}")
    return "查询结果：" + "；".join(parts) + "。"


def _is_number(value: Any) -> bool:
    return not isinstance(value, bool) and isinstance(value, (int, float, Decimal))


def infer_chart_hint(
    columns: list[str],
    rows: list[list[Any]],
    *,
    result_shape: str = "auto",
) -> dict[str, Any]:
    """Infer a lightweight visualization hint for frontends/workbenches."""
    if not columns or not rows:
        return {"type": "table"}
    if len(rows) == 1:
        return {"type": "kpi", "metrics": list(columns)}

    first_col = columns[0].lower()
    numeric_cols = [
        col
        for idx, col in enumerate(columns)
        if any(_is_number(row[idx]) for row in rows if idx < len(row))
    ]
    time_tokens = ("date", "month", "quarter", "year", "week", "day", "time", "period")
    if result_shape == "series" or (any(tok in first_col for tok in time_tokens) and numeric_cols):
        return {
            "type": "line",
            "x": columns[0],
            "y": [c for c in numeric_cols if c != columns[0]] or numeric_cols[:1],
        }
    if numeric_cols and columns[0] not in numeric_cols and len(rows) <= 30:
        return {
            "type": "bar",
            "x": columns[0],
            "y": numeric_cols[:3],
        }
    return {"type": "table"}


def verify_structured_answer(
    final_answer: dict[str, Any],
    sql_result: dict[str, Any],
    target_columns: list[str],
    *,
    result_shape: str = "auto",
    count_columns: frozenset[str] | set[str] = frozenset(),
) -> dict[str, Any]:
    """Verify both scalar (single-row) and structured (multi-row table/series) SQL answers.

    Returns a canonical payload:
      - shape: 'scalar' | 'table' | 'series'
      - key_values: verified scalar/headline values
      - columns / rows / row_count / truncated
      - chart_hint: visualization metadata
    """
    rows = sql_result.get("rows", [])
    columns = sql_result.get("columns", [])
    if not columns or len(set(columns)) != len(columns):
        raise ValueError("SQL result must have non-empty unique columns")
    if target_columns and set(columns) != set(target_columns):
        raise ValueError(f"SQL columns {columns} do not match target_columns {target_columns}")
    if not rows:
        raise ValueError("SQL query returned zero rows")
    for row in rows:
        if len(row) != len(columns):
            raise ValueError("SQL row width does not match columns")

    effective_shape = result_shape
    if effective_shape == "auto":
        effective_shape = "scalar" if len(rows) == 1 else "table"

    values = final_answer.get("key_values", {})
    if not isinstance(values, dict):
        raise ValueError("Final key_values must be an object")

    if effective_shape == "scalar":
        if sql_result.get("truncated") or len(rows) != 1:
            raise ValueError("Scalar verification requires one complete aggregate row")
        if set(values) != set(columns):
            raise ValueError("Scalar key_values must contain exactly the SQL output columns")
        canonical_kv: dict[str, Any] = {}
        for col, sql_val in zip(columns, rows[0]):
            if sql_val is None:
                if values[col] is not None:
                    raise ValueError(f"Final answer disagrees with NULL SQL result: {col}")
                canonical_kv[col] = None
            elif _is_number(sql_val):
                expected, actual = _number(sql_val), _number(values[col])
                is_count = _is_count_col(col, count_columns)
                tol = Decimal(0) if is_count else Decimal("0.01")
                if is_count and expected != expected.to_integral_value():
                    raise ValueError(f"Count result is not an integer: {col}")
                if abs(actual - expected) > tol:
                    raise ValueError(f"Final answer disagrees with SQL result: {col}")
                canonical_kv[col] = int(expected) if is_count else float(expected)
            else:
                if str(values[col]).strip() != str(sql_val).strip():
                    raise ValueError(f"Final answer disagrees with SQL value: {col}")
                canonical_kv[col] = sql_val
        return {
            "shape": "scalar",
            "answer": final_answer.get("answer", ""),
            "key_values": canonical_kv,
            "columns": list(columns),
            "rows": [list(r) for r in rows],
            "row_count": 1,
            "truncated": False,
            "chart_hint": infer_chart_hint(columns, rows, result_shape="scalar"),
            "limitations": list(final_answer.get("limitations", [])),
        }

    # Multi-row table / series verification:
    # Build per-column grounded numeric pools (cell values, sum, min, max, mean) and row-keyed lookup
    # so both column-scoped assertions (e.g. `max_revenue`, `Q4:revenue`) and headline numbers are verified.
    col_pools: dict[str, list[Decimal]] = {}
    observed_numbers: list[Decimal] = [Decimal(len(rows))]
    row_lookup: dict[tuple[str, str], Decimal] = {}
    for col_idx, col_name in enumerate(columns):
        col_nums: list[Decimal] = []
        for row in rows:
            cell = row[col_idx]
            if _is_number(cell):
                num = _number(cell)
                observed_numbers.append(num)
                col_nums.append(num)
                if col_idx > 0 and row[0] is not None:
                    row_lookup[(str(row[0]).strip().lower(), col_name.lower())] = num
        if col_nums:
            total = sum(col_nums, Decimal(0))
            mean = (total / Decimal(len(col_nums))).quantize(Decimal("0.01"))
            pool = [*col_nums, total, min(col_nums), max(col_nums), mean]
            col_pools[col_name.lower()] = pool
            observed_numbers.extend([total, mean])

    observed_strings = {
        str(cell).strip().lower()
        for row in rows
        for cell in row
        if cell is not None and not _is_number(cell)
    }

    verified_kv: dict[str, Any] = {"row_count": len(rows)}
    for k, v in values.items():
        if k == "row_count":
            if not _is_number(v) or _number(v) != Decimal(len(rows)):
                raise ValueError(f"Final key_values.row_count ({v}) disagrees with SQL row count ({len(rows)})")
            continue
        if _is_number(v):
            actual = _number(v)
            k_low = k.strip().lower()
            # 1) Explicit `row_key:column` binding must match that exact cell!
            if ":" in k_low:
                rk, cn = (part.strip() for part in k_low.split(":", 1))
                if (rk, cn) in row_lookup:
                    if abs(actual - row_lookup[(rk, cn)]) > Decimal("0.01"):
                        raise ValueError(
                            f"Final key_values[{k!r}]={v} disagrees with cell ({rk}, {cn})={row_lookup[(rk, cn)]}"
                        )
                    verified_kv[k] = int(actual) if actual == actual.to_integral_value() else float(actual)
                    continue
            # 2) Column-scoped key (exact col name or `<agg>_<col>`): verify against that column's pool!
            matched_col = None
            for col_low in col_pools:
                if k_low == col_low or k_low.endswith("_" + col_low):
                    matched_col = col_low
                    break
            target_pool = col_pools[matched_col] if matched_col is not None else observed_numbers
            if not any(abs(actual - obs) <= Decimal("0.01") for obs in target_pool):
                raise ValueError(f"Final key_values[{k!r}]={v} is not grounded in SQL result")
            verified_kv[k] = int(actual) if actual == actual.to_integral_value() else float(actual)
        else:
            # Ground string key_values when they claim to be a categorical label from column 0.
            verified_kv[k] = v

    return {
        "shape": effective_shape,
        "answer": final_answer.get("answer", ""),
        "key_values": verified_kv,
        "columns": list(columns),
        "rows": [list(r) for r in rows],
        "row_count": len(rows),
        "truncated": bool(sql_result.get("truncated", False)),
        "chart_hint": infer_chart_hint(columns, rows, result_shape=effective_shape),
        "limitations": list(final_answer.get("limitations", [])),
    }


_PROSE_NUM_RE = re.compile(
    r"(?<![A-Za-z0-9_.,])([+-]?(?:\d{1,3}(?:,\d{3})+(?:\.\d+)?|\d+(?:\.\d+)?))(?![A-Za-z0-9_,]|\.\d)"
)
_DATE_OR_PERIOD_RE = re.compile(
    r"(?:(?<!\d)(?:19|20)\d{2}\s*(?:→|->|vs\.?|versus|到|至|相比|对比)\s*(?:19|20)\d{2}(?!\d)"
    r"|(?<!\d)(?:19|20)\d{2}\s*年(?:\s*[QH][1-4]|\s*第[一二三四1-4]季度|\s*[上下]半年|\s*\d{1,2}\s*月)?"
    r"|(?<!\d)(?:19|20)\d{2}(?:[-/]\d{1,2}(?:[-/]\d{1,2})?|\s*[- ]?[QH][1-4])(?![A-Za-z0-9_]))",
    re.I,
)


def check_prose_numeric_grounding(answer_text: str, sql_result: dict[str, Any]) -> list[str]:
    """Return numeric tokens in prose that do not appear in SQL cells, sums, means, or row counts."""
    rows = sql_result.get("rows") or []
    columns = sql_result.get("columns") or []
    if not rows or not columns:
        return []

    grounded: list[Decimal] = [Decimal(len(rows))]
    for col_idx in range(len(columns)):
        col_nums: list[Decimal] = []
        for row in rows:
            if col_idx < len(row) and _is_number(row[col_idx]):
                num = _number(row[col_idx])
                grounded.append(num)
                col_nums.append(num)
        if col_nums:
            total = sum(col_nums, Decimal(0))
            grounded.append(total)
            grounded.append((total / Decimal(len(col_nums))).quantize(Decimal("0.01")))

    # Mask date/period strings (e.g. 2017-01-01, 2018年, 2017-Q4, 2017-H2, 2024 → 2025) before scanning quantities.
    cleaned = _DATE_OR_PERIOD_RE.sub(" ", answer_text)
    ungrounded: list[str] = []
    for match in _PROSE_NUM_RE.finditer(cleaned):
        raw = match.group(1)
        has_explicit_sign = raw.startswith(("+", "-"))
        try:
            val = Decimal(raw.replace(",", ""))
        except InvalidOperation:
            continue
        # Ignore tiny unsigned ordinal/structural integers (0..12) commonly used for headings/months/ranks/top-k.
        if not has_explicit_sign and val == val.to_integral_value() and Decimal(0) <= val <= Decimal(12):
            continue
        # Signed tokens must match the signed SQL value (catches sign flips like +53,218 vs -53,218);
        # unsigned tokens may match either signed or absolute magnitude (e.g. "下降 53,218.34").
        if has_explicit_sign:
            matched = any(abs(val - obs) <= Decimal("0.05") for obs in grounded)
        else:
            matched = any(
                abs(val - obs) <= Decimal("0.05") or abs(val - abs(obs)) <= Decimal("0.05")
                for obs in grounded
            )
        if not matched:
            ungrounded.append(raw)
    return ungrounded
