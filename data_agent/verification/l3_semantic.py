"""Contract-aware L3 semantic verification (checks declared clauses; never blocks on UNKNOWN)."""

from __future__ import annotations

from datetime import datetime, timedelta
import re
from typing import Any, Iterable, Optional

from sqlglot import exp
from sqlglot.optimizer.scope import Scope, build_scope

from ...core.contracts import VerificationCheck
from ..harness.database import parse_query


_UNFILTERED_STATUS_PATTERNS = (
    re.compile(r"(?:全部|所有|全量|全|不限|不过滤|不区分|无论)状态"),
    re.compile(r"包含(?:全部|所有)状态"),
    re.compile(r"\ball[\s\-]+(?:order[\s\-]+|invoice[\s\-]+|subscription[\s\-]+)?status(?:es)?\b", re.IGNORECASE),
    re.compile(r"\b(?:regardless\s+of|without\s+(?:a\s+)?|unfiltered)\s+status\b", re.IGNORECASE),
)


def _question_requests_unfiltered_status(question: Optional[str]) -> bool:
    if not question:
        return False
    text = str(question)
    return any(pat.search(text) for pat in _UNFILTERED_STATUS_PATTERNS)


def _is_status_column_name(name: str) -> bool:
    norm = name.strip('"').strip("'").lower()
    return norm == "status" or norm.endswith("_status")


def _where_status_predicates(select_expr: exp.Select) -> list[str]:
    """Return direct WHERE equality/IN predicates filtering any `*status` column in this SELECT."""
    where = select_expr.args.get("where")
    if where is None:
        return []

    found: list[str] = []

    def _walk(node: exp.Expression) -> None:
        if isinstance(node, (exp.Select, exp.Subquery, exp.Union)):
            return
        if isinstance(node, exp.EQ):
            cols = [c for c in (node.this, node.expression) if isinstance(c, exp.Column)]
            lits = [v for v in (node.this, node.expression) if isinstance(v, exp.Literal)]
            if cols and lits and any(_is_status_column_name(c.name) for c in cols):
                found.append(node.sql(dialect="duckdb"))
                return
        elif isinstance(node, exp.In):
            if isinstance(node.this, exp.Column) and _is_status_column_name(node.this.name):
                if node.expressions:
                    found.append(node.sql(dialect="duckdb"))
                    return
        for child in node.iter_expressions():
            _walk(child)

    _walk(where.this)
    return found


def _scope_has_unfiltered_entity_path(
    scope: Scope,
    target_tables: set[str],
    memo: dict[int, bool],
) -> bool:
    """Return True if `scope` exposes at least one path reading `target_tables` without a WHERE `*status` filter."""
    sid = id(scope)
    if sid in memo:
        return memo[sid]
    memo[sid] = False  # cycle guard

    expr = scope.expression
    if isinstance(expr, exp.Union):
        ok = any(_scope_has_unfiltered_entity_path(u, target_tables, memo) for u in scope.union_scopes)
        memo[sid] = ok
        return ok

    if not isinstance(expr, exp.Select):
        return False

    if _where_status_predicates(expr):
        memo[sid] = False
        return False

    # Inspect FROM clause (driving relation) and JOINs; an INNER JOIN to a status-filtered source
    # restricts the base entity, whereas a LEFT JOIN from an unfiltered driving base preserves all rows.
    from_clause = expr.args.get("from_")
    driving_alias = from_clause.this.alias_or_name if (from_clause and from_clause.this) else None
    joins = expr.args.get("joins") or []
    inner_join_aliases = {
        j.this.alias_or_name
        for j in joins
        if j.this is not None and (j.side or "").upper() not in {"LEFT", "FULL"}
    }

    has_unfiltered_target = False
    restricted_by_inner = False

    for alias, (_, source) in scope.selected_sources.items():
        if isinstance(source, exp.Table):
            if source.name.lower() in target_tables:
                if alias == driving_alias or alias in inner_join_aliases or driving_alias is None:
                    has_unfiltered_target = True
        elif isinstance(source, Scope):
            touches_target = _scope_touches_tables(source, target_tables, set())
            if not touches_target:
                continue
            source_unfiltered = _scope_has_unfiltered_entity_path(source, target_tables, memo)
            if source_unfiltered:
                if alias == driving_alias or alias in inner_join_aliases or driving_alias is None:
                    has_unfiltered_target = True
            else:
                if alias == driving_alias or alias in inner_join_aliases:
                    restricted_by_inner = True

    ok = has_unfiltered_target and not restricted_by_inner
    if not ok:
        # Scalar subqueries in the SELECT list (e.g. `SELECT (SELECT COUNT(*) FROM unfiltered_cte), ...`)
        # preserve an independent unfiltered entity branch even when another branch/FROM is status-filtered.
        for sub in scope.subquery_scopes:
            if (
                sub.expression.find_ancestor(exp.Where) is None
                and _scope_has_unfiltered_entity_path(sub, target_tables, memo)
            ):
                ok = True
                break
    memo[sid] = ok
    return ok


def _scope_touches_tables(scope: Scope, target_tables: set[str], seen: set[int]) -> bool:
    sid = id(scope)
    if sid in seen:
        return False
    seen.add(sid)
    if isinstance(scope.expression, exp.Union):
        return any(_scope_touches_tables(u, target_tables, seen) for u in scope.union_scopes)
    for _, source in scope.selected_sources.values():
        if isinstance(source, exp.Table) and source.name.lower() in target_tables:
            return True
        if isinstance(source, Scope) and _scope_touches_tables(source, target_tables, seen):
            return True
    return False


def _check_unfiltered_status_scope(
    question: Optional[str],
    sql: Optional[str],
) -> Optional[VerificationCheck]:
    if not sql or not _question_requests_unfiltered_status(question):
        return None
    try:
        tree = parse_query(sql)
        root = build_scope(tree)
    except Exception:
        return None
    if root is None:
        return None

    filtered_predicates: list[str] = []
    filtered_tables: set[str] = set()
    for scope in root.traverse():
        if not isinstance(scope.expression, exp.Select):
            continue
        preds = _where_status_predicates(scope.expression)
        if not preds:
            continue
        filtered_predicates.extend(preds)
        for _, source in scope.selected_sources.values():
            if isinstance(source, exp.Table):
                filtered_tables.add(source.name.lower())
            elif isinstance(source, Scope):
                for inner in source.traverse():
                    for _, inner_src in inner.selected_sources.values():
                        if isinstance(inner_src, exp.Table):
                            filtered_tables.add(inner_src.name.lower())

    if not filtered_predicates:
        return VerificationCheck(
            level="L3_SEMANTIC",
            check_id="unfiltered_status_scope_conflict",
            status="PASS",
            message="Question requests unfiltered status scope and SQL applies no global WHERE status filter.",
        )

    if not filtered_tables:
        return None

    has_unfiltered = _scope_has_unfiltered_entity_path(root, filtered_tables, {})
    if has_unfiltered:
        return VerificationCheck(
            level="L3_SEMANTIC",
            check_id="unfiltered_status_scope_conflict",
            status="PASS",
            message="Unfiltered entity branch preserved alongside status-scoped branch.",
        )

    return VerificationCheck(
        level="L3_SEMANTIC",
        check_id="unfiltered_status_scope_conflict",
        status="FAIL",
        message=(
            "Question explicitly requests an unfiltered/all-status metric, "
            "but every driving SQL path applies a global WHERE status filter "
            f"({sorted(set(filtered_predicates))}); use conditional aggregation (CASE WHEN) "
            "or a LEFT JOIN from an unfiltered base CTE."
        ),
        evidence={
            "status_predicates": sorted(set(filtered_predicates)),
            "filtered_tables": sorted(filtered_tables),
        },
    )


def _is_zero_or_null(value: Any) -> bool:
    if value is None:
        return True
    if isinstance(value, bool):
        return False
    if isinstance(value, (int, float)):
        return abs(float(value)) < 1e-12
    return False


def _result_is_empty_or_all_zero(result: Optional[dict[str, Any]]) -> bool:
    if not isinstance(result, dict):
        return False
    rows = result.get("rows")
    if rows is None:
        return False
    if len(rows) == 0:
        return True
    return all(
        isinstance(row, (list, tuple)) and len(row) > 0 and all(_is_zero_or_null(cell) for cell in row)
        for row in rows
    )


def _parse_iso_dt(raw: Any, *, end_of_day_if_date: bool = False) -> Optional[datetime]:
    if raw is None:
        return None
    s = str(raw).strip().strip("'").strip('"')
    if not s:
        return None
    # Strip trailing timezone Z or fractional precision artifacts cleanly
    s = s.replace("T", " ").rstrip("Z")
    if "+" in s[10:]:
        s = s[: s.find("+", 10)].strip()
    date_only = len(s) == 10 and s[4] == "-" and s[7] == "-"
    try:
        dt = datetime.fromisoformat(s)
    except ValueError:
        try:
            dt = datetime.fromisoformat(s[:19])
        except ValueError:
            return None
    if date_only and end_of_day_if_date:
        dt = dt.replace(hour=23, minute=59, second=59, microsecond=999999)
    return dt


def _unwrap_column(node: Optional[exp.Expression]) -> Optional[exp.Column]:
    cur = node
    while isinstance(cur, (exp.Paren, exp.Cast, exp.TryCast)):
        cur = cur.this
    return cur if isinstance(cur, exp.Column) else None


def _unwrap_literal_text(node: Optional[exp.Expression]) -> Optional[str]:
    cur = node
    trunc_types = tuple(t for t in (getattr(exp, "TimestampTrunc", None), getattr(exp, "DateTrunc", None)) if t is not None)
    while cur is not None:
        if isinstance(cur, exp.Literal):
            return str(cur.this)
        if isinstance(cur, (exp.Paren, exp.Cast, exp.TryCast)):
            cur = cur.this
            continue
        if trunc_types and isinstance(cur, trunc_types):
            cur = cur.this
            continue
        return None
    return None


def _unit_interval_from_dt(dt: datetime, unit: str) -> Optional[tuple[str, str]]:
    u = unit.strip().strip("'").strip('"').lower()
    if u == "year":
        start = datetime(dt.year, 1, 1)
        end = datetime(dt.year + 1, 1, 1)
    elif u == "quarter":
        q_month = ((dt.month - 1) // 3) * 3 + 1
        start = datetime(dt.year, q_month, 1)
        end = datetime(dt.year + (1 if q_month == 10 else 0), 1 if q_month == 10 else q_month + 3, 1)
    elif u == "month":
        start = datetime(dt.year, dt.month, 1)
        end = datetime(dt.year + (1 if dt.month == 12 else 0), 1 if dt.month == 12 else dt.month + 1, 1)
    elif u == "day":
        start = datetime(dt.year, dt.month, dt.day)
        end = start + timedelta(days=1)
    else:
        return None
    return start.strftime("%Y-%m-%d"), end.strftime("%Y-%m-%d")


def _extract_equality_temporal_intervals(sql: Optional[str]) -> list[dict[str, Any]]:
    """Extract conjunctive WHERE temporal equality predicates (DATE_TRUNC/EXTRACT/YEAR/DATE_PART/STRFTIME)."""
    if not sql:
        return []
    try:
        tree = parse_query(sql)
        root = build_scope(tree)
    except Exception:
        return []
    if root is None:
        return []

    trunc_types = tuple(t for t in (getattr(exp, "TimestampTrunc", None), getattr(exp, "DateTrunc", None)) if t is not None)
    intervals: list[dict[str, Any]] = []

    def _parse_side_pair(fn_node: exp.Expression, lit_node: exp.Expression) -> Optional[dict[str, Any]]:
        lit = _unwrap_literal_text(lit_node)
        if lit is None:
            return None

        # 1. DATE_TRUNC('year'|'quarter'|'month'|'day', col) = ...
        if trunc_types and isinstance(fn_node, trunc_types):
            col = _unwrap_column(fn_node.this)
            unit_arg = fn_node.args.get("unit")
            unit = unit_arg.name if isinstance(unit_arg, exp.Expression) else str(unit_arg or "")
            dt = _parse_iso_dt(lit)
            if col is not None and dt is not None:
                bounds = _unit_interval_from_dt(dt, unit)
                if bounds is not None:
                    return {
                        "field": col.name,
                        "lower": bounds[0],
                        "upper": bounds[1],
                        "lower_inclusive": True,
                        "upper_inclusive": False,
                    }
            return None

        # 2. EXTRACT(YEAR FROM col) = 2014
        if isinstance(fn_node, exp.Extract):
            part = fn_node.this.name.lower() if isinstance(fn_node.this, exp.Expression) else str(fn_node.this or "").lower()
            col = _unwrap_column(fn_node.expression)
            if part == "year" and col is not None and re.fullmatch(r"\d{4}", lit.strip()):
                yr = int(lit.strip())
                return {
                    "field": col.name,
                    "lower": f"{yr:04d}-01-01",
                    "upper": f"{yr + 1:04d}-01-01",
                    "lower_inclusive": True,
                    "upper_inclusive": False,
                }
            return None

        # 3. YEAR(col) = 2014
        if isinstance(fn_node, exp.Year):
            col = _unwrap_column(fn_node.this)
            if col is not None and re.fullmatch(r"\d{4}", lit.strip()):
                yr = int(lit.strip())
                return {
                    "field": col.name,
                    "lower": f"{yr:04d}-01-01",
                    "upper": f"{yr + 1:04d}-01-01",
                    "lower_inclusive": True,
                    "upper_inclusive": False,
                }
            return None

        # 4. DATE_PART('year', col) = 2014
        if isinstance(fn_node, exp.Anonymous) and str(fn_node.this or "").lower() == "date_part":
            args = list(fn_node.expressions or ())
            if len(args) == 2:
                part = (_unwrap_literal_text(args[0]) or "").lower()
                col = _unwrap_column(args[1])
                if part == "year" and col is not None and re.fullmatch(r"\d{4}", lit.strip()):
                    yr = int(lit.strip())
                    return {
                        "field": col.name,
                        "lower": f"{yr:04d}-01-01",
                        "upper": f"{yr + 1:04d}-01-01",
                        "lower_inclusive": True,
                        "upper_inclusive": False,
                    }
            return None

        # 5. STRFTIME(col, '%Y') = '2014' or STRFTIME(col, '%Y-%m') = '2014-03'
        if isinstance(fn_node, exp.TimeToStr):
            col = _unwrap_column(fn_node.this)
            fmt = _unwrap_literal_text(fn_node.args.get("format")) or ""
            if col is not None:
                if fmt == "%Y" and re.fullmatch(r"\d{4}", lit.strip()):
                    yr = int(lit.strip())
                    return {
                        "field": col.name,
                        "lower": f"{yr:04d}-01-01",
                        "upper": f"{yr + 1:04d}-01-01",
                        "lower_inclusive": True,
                        "upper_inclusive": False,
                    }
                if fmt == "%Y-%m" and re.fullmatch(r"\d{4}-\d{2}", lit.strip()):
                    dt = _parse_iso_dt(lit.strip() + "-01")
                    if dt is not None:
                        bounds = _unit_interval_from_dt(dt, "month")
                        if bounds is not None:
                            return {
                                "field": col.name,
                                "lower": bounds[0],
                                "upper": bounds[1],
                                "lower_inclusive": True,
                                "upper_inclusive": False,
                            }
            return None

        return None

    def _collect_conjuncts(node: Optional[exp.Expression]) -> None:
        if node is None or isinstance(node, (exp.Or, exp.Not, exp.Select, exp.Subquery, exp.Union)):
            return
        if isinstance(node, exp.Paren):
            _collect_conjuncts(node.this)
            return
        if isinstance(node, exp.And):
            _collect_conjuncts(node.this)
            _collect_conjuncts(node.expression)
            return
        if isinstance(node, exp.EQ):
            iv = _parse_side_pair(node.this, node.expression) or _parse_side_pair(node.expression, node.this)
            if iv is not None:
                intervals.append(iv)

    for scope in root.traverse():
        if isinstance(scope.expression, exp.Select):
            where = scope.expression.args.get("where")
            if where is not None:
                _collect_conjuncts(where.this)
    return intervals


def _check_temporal_coverage(
    ast_scope: dict[str, Any],
    result: Optional[dict[str, Any]],
    db: Optional[Any],
    *,
    sql: Optional[str] = None,
) -> Optional[VerificationCheck]:
    if db is None or not _result_is_empty_or_all_zero(result):
        return None
    schema = getattr(db, "schema", None)
    if not isinstance(schema, dict) or not schema:
        return None

    active_tables = [str(t) for t in (ast_scope.get("tables") or ())]
    intervals: list[dict[str, Any]] = []
    for cond in ast_scope.get("conditions") or ():
        for iv in cond.get("intervals") or ():
            if iv.get("field") and (iv.get("lower") or iv.get("upper")):
                intervals.append(iv)
    intervals.extend(_extract_equality_temporal_intervals(sql))
    if not intervals:
        return None

    schema_lower = {t.lower(): (t, {c.lower(): c for c in cols}) for t, cols in schema.items()}
    disjoint_hits: list[dict[str, Any]] = []

    for iv in intervals:
        col_norm = str(iv["field"]).split(".")[-1].strip('"').lower()
        candidate_tables = [
            schema_lower[t.lower()]
            for t in active_tables
            if t.lower() in schema_lower and col_norm in schema_lower[t.lower()][1]
        ]
        if not candidate_tables:
            continue

        # Only flag if disjoint from ALL active tables containing this temporal column
        table_ranges: list[dict[str, Any]] = []
        all_disjoint = True
        for real_table, col_map in candidate_tables:
            real_col = col_map[col_norm]
            try:
                probe_sql = (
                    f'SELECT CAST(MIN("{real_col}") AS VARCHAR), '
                    f'CAST(MAX("{real_col}") AS VARCHAR) FROM "{real_table}"'
                )
                probe_res = db.execute(probe_sql)
                prows = probe_res.get("rows") or []
                if not prows or prows[0][0] is None or prows[0][1] is None:
                    all_disjoint = False
                    break
                db_min_raw, db_max_raw = prows[0][0], prows[0][1]
                db_min = _parse_iso_dt(db_min_raw)
                db_max = _parse_iso_dt(db_max_raw, end_of_day_if_date=True)
                if db_min is None or db_max is None:
                    all_disjoint = False
                    break
            except Exception:
                all_disjoint = False
                break

            q_lower = _parse_iso_dt(iv.get("lower"))
            q_upper = _parse_iso_dt(iv.get("upper"), end_of_day_if_date=bool(iv.get("upper_inclusive")))
            upper_inc = bool(iv.get("upper_inclusive"))
            lower_inc = bool(iv.get("lower_inclusive", True))

            before_min = (
                q_upper is not None
                and (q_upper < db_min if upper_inc else q_upper <= db_min)
            )
            after_max = (
                q_lower is not None
                and (q_lower > db_max if lower_inc else q_lower >= db_max)
            )
            if before_min or after_max:
                table_ranges.append(
                    {
                        "table": real_table,
                        "column": real_col,
                        "db_min": str(db_min_raw),
                        "db_max": str(db_max_raw),
                        "queried_lower": iv.get("lower"),
                        "queried_upper": iv.get("upper"),
                    }
                )
            else:
                all_disjoint = False
                break

        if all_disjoint and table_ranges:
            disjoint_hits.extend(table_ranges)

    if disjoint_hits:
        first = disjoint_hits[0]
        return VerificationCheck(
            level="L3_SEMANTIC",
            check_id="temporal_interval_out_of_coverage",
            status="FAIL",
            message=(
                f"Query returned empty/all-zero result for {first['table']}.{first['column']} "
                f"[{first['queried_lower']}, {first['queried_upper']}), which lies completely outside "
                f"database coverage [{first['db_min']}, {first['db_max']}]."
            ),
            evidence={"disjoint_intervals": disjoint_hits},
        )
    return None


def run_l3_contract_checks(
    ast_scope: dict[str, Any],
    *,
    resolved_metrics: Optional[Iterable[dict[str, Any]]] = None,
    result: Optional[dict[str, Any]] = None,
    question: Optional[str] = None,
    sql: Optional[str] = None,
    db: Optional[Any] = None,
) -> list[VerificationCheck]:
    """Check explicitly declared MetricContract clauses and deterministic L3 semantic guards.

    Unlike Semantic Verifier v2's blocking UNKNOWN flood, undeclared or open-exploration
    clauses emit `UNKNOWN`/`SKIPPED` transparently and NEVER block valid execution.
    """
    metrics = list(resolved_metrics or ())
    checks: list[VerificationCheck] = []
    if not metrics:
        checks.append(
            VerificationCheck(
                level="L3_SEMANTIC",
                check_id="metric_contract_coverage",
                status="SKIPPED",
                message="No registered metric contract attached; open-exploration mode.",
            )
        )
    else:
        observed_tables = {str(t).lower() for t in (ast_scope.get("tables") or ())}
        observed_time_cols = {
            str(col).split(".")[-1].strip('"').lower()
            for col in (ast_scope.get("time_columns") or ())
        }

        for metric in metrics:
            mid = str(metric.get("metric_id", "unknown"))
            required = {str(t).lower() for t in (metric.get("required_tables") or ())}
            missing_tables = sorted(required - observed_tables)
            if required:
                if missing_tables:
                    checks.append(
                        VerificationCheck(
                            level="L3_SEMANTIC",
                            check_id=f"contract_required_tables:{mid}",
                            status="FAIL",
                            message=f"Metric {mid!r} requires table(s) {missing_tables} not present in active SQL scopes.",
                            evidence={"metric_id": mid, "required": sorted(required), "observed": sorted(observed_tables)},
                        )
                    )
                else:
                    checks.append(
                        VerificationCheck(
                            level="L3_SEMANTIC",
                            check_id=f"contract_required_tables:{mid}",
                            status="PASS",
                            message=f"Metric {mid!r} required tables present.",
                        )
                    )

            declared_time = metric.get("time_field")
            if declared_time and observed_time_cols:
                declared_norm = str(declared_time).split(".")[-1].lower()
                if declared_norm not in observed_time_cols:
                    checks.append(
                        VerificationCheck(
                            level="L3_SEMANTIC",
                            check_id=f"contract_time_field:{mid}",
                            status="WARN",
                            message=(
                                f"Metric {mid!r} declares time_field={declared_norm!r}, "
                                f"but SQL references {sorted(observed_time_cols)}."
                            ),
                            evidence={
                                "metric_id": mid,
                                "expected_time_field": declared_norm,
                                "observed_time_columns": sorted(observed_time_cols),
                            },
                        )
                    )
                else:
                    checks.append(
                        VerificationCheck(
                            level="L3_SEMANTIC",
                            check_id=f"contract_time_field:{mid}",
                            status="PASS",
                            message=f"Metric {mid!r} time field {declared_norm!r} matched.",
                        )
                    )

        # Flag inclusive `<=` midnight upper bounds on timestamp intervals as transparent L3 warning.
        midnight_warnings = []
        for cond in ast_scope.get("conditions") or []:
            for interval in cond.get("intervals") or []:
                upper = str(interval.get("upper") or "")
                if interval.get("upper_inclusive") and "23:59:59" not in upper and upper:
                    midnight_warnings.append({"field": interval.get("field"), "upper": upper})
        if midnight_warnings:
            checks.append(
                VerificationCheck(
                    level="L3_SEMANTIC",
                    check_id="inclusive_date_upper_bound",
                    status="WARN",
                    message="Inclusive upper date bound (`<=`) detected; confirm whether end-of-day timestamps should use `< next_day`.",
                    evidence={"intervals": midnight_warnings},
                )
            )

    status_guard = _check_unfiltered_status_scope(question, sql)
    if status_guard is not None:
        checks.append(status_guard)

    coverage_guard = _check_temporal_coverage(ast_scope, result, db, sql=sql)
    if coverage_guard is not None:
        checks.append(coverage_guard)

    return checks
