"""Canonical numeric and tabular comparison helpers for benchmark scoring."""

from __future__ import annotations

from decimal import Decimal, InvalidOperation
from typing import Any, Mapping, Optional

COUNT_COLUMNS = frozenset({
    "order_count",
    "unique_customers",
    "order_count_2017",
    "order_count_2018",
    "order_count_2018_01",
    "order_count_2018_02",
    "order_count_2018_03",
    "order_count_2018h1",
    "order_count_mom_change",
    "unique_customers_change",
    "unique_customers_h1",
    "unique_customers_h2",
})

_NON_COUNT_SUFFIXES = (
    "_ratio",
    "_rate",
    "_pct",
    "_share",
    "_avg",
    "_mean",
    "_growth_rate",
)


def is_count_column(column: str) -> bool:
    """Return True when `column` represents an exact integer count metric."""
    col = str(column).strip().lower()
    if col in COUNT_COLUMNS:
        return True
    if col.endswith(_NON_COUNT_SUFFIXES):
        return False
    return col.startswith(("order_count", "unique_customers"))


def to_decimal(value: Any) -> Optional[Decimal]:
    """Parse finite numeric scalars into Decimal; booleans and None return None."""
    if value is None or isinstance(value, bool):
        return None
    try:
        d = Decimal(str(value).strip())
        return d if d.is_finite() else None
    except InvalidOperation:
        return None


def numeric_equal(
    got: Any,
    expected: Any,
    *,
    column: str = "",
    is_count: Optional[bool] = None,
    abs_tol: Decimal = Decimal("0.02"),
) -> bool:
    """Compare two numeric values with strict equality for counts and bounded tolerance for floats."""
    g, e = to_decimal(got), to_decimal(expected)
    if g is None or e is None:
        return False
    exact = is_count_column(column) if is_count is None else bool(is_count)
    tol = Decimal(0) if exact else abs_tol
    return abs(g - e) <= tol


def results_match(
    exec_result: Mapping[str, Any],
    gold_result: Mapping[str, Any],
    *,
    abs_tol: Decimal = Decimal("0.02"),
) -> bool:
    """Compare a single-row DuckDB result dict against a gold `{column: value}` mapping."""
    if not isinstance(exec_result, Mapping) or not isinstance(gold_result, Mapping) or not gold_result:
        return False
    if "columns" in exec_result and "rows" in exec_result:
        rows = exec_result.get("rows", [])
        cols = exec_result.get("columns", [])
        if len(rows) != 1 or len(cols) != len(rows[0]):
            return False
        observed: Mapping[str, Any] = dict(zip(cols, rows[0]))
    else:
        observed = exec_result

    obs_lower = {str(k).lower(): v for k, v in observed.items()}
    gold_lower = {str(k).lower(): (str(k), v) for k, v in gold_result.items()}
    if len(obs_lower) != len(observed) or set(obs_lower) != set(gold_lower):
        return False
    for col_lower, (orig_col, gold_val) in gold_lower.items():
        if not numeric_equal(obs_lower[col_lower], gold_val, column=orig_col, abs_tol=abs_tol):
            return False
    return True


def _cell_equal(got: Any, expected: Any, *, abs_tol: Decimal = Decimal("0.02")) -> bool:
    if got is None and expected is None:
        return True
    if got is None or expected is None:
        return False
    g_dec = to_decimal(got)
    e_dec = to_decimal(expected)
    if g_dec is not None and e_dec is not None:
        return abs(g_dec - e_dec) <= abs_tol
    return str(got).strip().casefold() == str(expected).strip().casefold()


def tabular_results_match(
    actual_result: Mapping[str, Any],
    expected_result: Mapping[str, Any],
    *,
    abs_tol: Decimal = Decimal("0.02"),
    order_sensitive: bool = False,
) -> bool:
    """Compare two tabular `{columns, rows}` results (single-row or multi-row).

    Matches by positionally aligned columns when column names differ (e.g. aliases
    like `total_payment` vs `payment_value` in free-form SQL), provided column count
    and row count match and every row aligns cell-by-cell within `abs_tol`.
    """
    if not isinstance(actual_result, Mapping) or not isinstance(expected_result, Mapping):
        return False
    a_cols = list(actual_result.get("columns") or [])
    e_cols = list(expected_result.get("columns") or [])
    a_rows = list(actual_result.get("rows") or [])
    e_rows = list(expected_result.get("rows") or [])

    if len(a_cols) != len(e_cols) or len(a_rows) != len(e_rows):
        return False
    if not e_rows:
        return True

    # If column names match as a set (case-insensitively), reorder actual columns to match expected.
    a_lower = [str(c).lower() for c in a_cols]
    e_lower = [str(c).lower() for c in e_cols]
    if len(set(a_lower)) == len(a_lower) and set(a_lower) == set(e_lower):
        perm = [a_lower.index(col) for col in e_lower]
        a_rows = [[row[i] for i in perm] for row in a_rows]

    def rows_equal(r1: list[Any], r2: list[Any]) -> bool:
        if len(r1) != len(r2):
            return False
        for idx, (c1, c2) in enumerate(zip(r1, r2)):
            col_name = e_cols[idx] if idx < len(e_cols) else ""
            if is_count_column(col_name):
                if not numeric_equal(c1, c2, is_count=True):
                    return False
            elif not _cell_equal(c1, c2, abs_tol=abs_tol):
                return False
        return True

    if order_sensitive:
        return all(rows_equal(r1, r2) for r1, r2 in zip(a_rows, e_rows))

    # Order-insensitive bipartite greedy match (each expected row matches a distinct actual row).
    unmatched = list(range(len(a_rows)))
    for e_row in e_rows:
        matched_pos = None
        for pos, a_idx in enumerate(unmatched):
            if rows_equal(a_rows[a_idx], e_row):
                matched_pos = pos
                break
        if matched_pos is None:
            return False
        unmatched.pop(matched_pos)
    return True
