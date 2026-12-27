"""Deterministic SQL AST-Diff Root Cause Analyzer backed by sqlglot (DuckDB dialect).

Decomposes opaque `scope_error` / `join_error` SQL failures by comparing the
candidate SQL AST against the gold SQL AST across 8 orthogonal dimensions:
  1. Output column count & aliases
  2. Physical table set (excluding CTE names)
  3. Pre-aggregation CTE presence (JOIN fanout risk)
  4. Time column selection
  5. Time boundary literals & closed vs half-open operators (including gold-bug detection!)
  6. Entity status filter (`order_status` / `status`)
  7. Business filter columns in WHERE / HAVING / CASE
  8. Aggregation functions & DISTINCT / GROUP BY grain
"""

from __future__ import annotations

import re
from dataclasses import asdict, dataclass, field
from datetime import date, timedelta
from typing import Any, Optional

import sqlglot
from sqlglot import exp
from sqlglot.errors import SqlglotError


_TIME_COL_RE = re.compile(r"(timestamp|date|_at$|_time$|month|year|quarter)", re.I)
_STATUS_COL_RE = re.compile(r"(^status$|_status$)", re.I)
_ISO_DATE_RE = re.compile(r"(\d{4}-\d{2}-\d{2})(?:\s+(\d{2}:\d{2}:\d{2}))?")
_CLOSED_MIDNIGHT_RE = re.compile(
    r"<=\s*(?:TIMESTAMP\s+)?['\"](\d{4}-\d{2}-\d{2})(?:\s+00:00:00)?['\"]",
    re.I,
)
_HALF_OPEN_UPPER_RE = re.compile(
    r"<\s*(?:TIMESTAMP\s+)?['\"](\d{4}-\d{2}-\d{2})(?:\s+00:00:00)?['\"]",
    re.I,
)


@dataclass(frozen=True)
class SQLSignature:
    parsed: bool
    parse_error: Optional[str] = None
    tables: tuple[str, ...] = ()
    cte_names: tuple[str, ...] = ()
    has_preagg_cte: bool = False
    has_unaggregated_multi_detail_join: bool = False
    output_aliases: tuple[str, ...] = ()
    time_columns: tuple[str, ...] = ()
    time_dates: tuple[str, ...] = ()
    time_operators: tuple[str, ...] = ()
    status_values: tuple[str, ...] = ()
    global_status_values: tuple[str, ...] = ()
    conditional_status_values: tuple[str, ...] = ()
    has_unfiltered_orders_branch: bool = False
    filter_columns: tuple[str, ...] = ()
    having_signatures: tuple[str, ...] = ()
    group_by_columns: tuple[str, ...] = ()
    aggregations: tuple[str, ...] = ()
    join_count: int = 0
    has_group_by: bool = False
    has_distinct: bool = False
    limit: Optional[int] = None

    def to_dict(self) -> dict[str, Any]:
        return {
            **asdict(self),
            "tables": list(self.tables),
            "cte_names": list(self.cte_names),
            "output_aliases": list(self.output_aliases),
            "time_columns": list(self.time_columns),
            "time_dates": list(self.time_dates),
            "time_operators": list(self.time_operators),
            "status_values": list(self.status_values),
            "global_status_values": list(self.global_status_values),
            "conditional_status_values": list(self.conditional_status_values),
            "filter_columns": list(self.filter_columns),
            "having_signatures": list(self.having_signatures),
            "group_by_columns": list(self.group_by_columns),
            "aggregations": list(self.aggregations),
        }


@dataclass(frozen=True)
class ASTDiffFinding:
    dimension: str
    sub_type: str
    severity: str  # "primary" | "secondary" | "info"
    summary: str
    generated_value: Any = None
    gold_value: Any = None

    def to_dict(self) -> dict[str, Any]:
        return asdict(self)


@dataclass(frozen=True)
class ASTDiffReport:
    parsed_both: bool
    primary_sub_type: str
    direct_cause: str
    upstream_trigger: Optional[str]
    is_eval_gold_suspect: bool
    findings: tuple[ASTDiffFinding, ...] = ()
    generated_signature: Optional[SQLSignature] = None
    gold_signature: Optional[SQLSignature] = None

    def to_dict(self) -> dict[str, Any]:
        return {
            "parsed_both": self.parsed_both,
            "primary_sub_type": self.primary_sub_type,
            "direct_cause": self.direct_cause,
            "upstream_trigger": self.upstream_trigger,
            "is_eval_gold_suspect": self.is_eval_gold_suspect,
            "findings": [f.to_dict() for f in self.findings],
            "generated_signature": self.generated_signature.to_dict() if self.generated_signature else None,
            "gold_signature": self.gold_signature.to_dict() if self.gold_signature else None,
        }


def _col_name(node: exp.Column) -> str:
    return (node.name or "").strip().lower()


def _extract_output_aliases(tree: exp.Expression) -> tuple[str, ...]:
    select = tree if isinstance(tree, exp.Select) else tree.find(exp.Select)
    # Prefer top-level query (not inner CTEs): if tree is Select/Union, inspect its own expressions.
    if isinstance(tree, exp.Union):
        select = tree.this if isinstance(tree.this, exp.Select) else select
    if not isinstance(select, exp.Select):
        return ()
    aliases: list[str] = []
    for expr in select.expressions:
        if isinstance(expr, exp.Alias):
            aliases.append(expr.alias.strip().lower())
        elif isinstance(expr, exp.Column):
            aliases.append(_col_name(expr))
        elif isinstance(expr, exp.Star):
            aliases.append("*")
        else:
            aliases.append(expr.sql(dialect="duckdb").strip().lower()[:60])
    return tuple(aliases)


_DETAIL_TABLES = frozenset(
    {"order_payments", "order_items", "invoice_payments", "invoice_line_items"}
)
_LINK_KEY_COLS = frozenset({"order_id", "invoice_id", "subscription_id"})


def _direct_select_tables(select: exp.Select) -> list[str]:
    """Return physical/CTE source names directly in FROM / JOIN of `select` (not subqueries)."""
    sources: list[str] = []
    from_clause = select.args.get("from_")
    if from_clause is not None and isinstance(from_clause.this, exp.Table):
        sources.append((from_clause.this.name or "").strip().lower())
    for j in select.args.get("joins") or ():
        if isinstance(j.this, exp.Table):
            sources.append((j.this.name or "").strip().lower())
    return [s for s in sources if s]


def _detect_unaggregated_multi_detail_join(tree: exp.Expression) -> bool:
    """Detect any SELECT computing SUM/AVG while joining >=2 unaggregated 1:N detail sources."""
    cte_is_preagg: dict[str, bool] = {}
    cte_is_detail_multi: dict[str, bool] = {}

    for cte in tree.find_all(exp.CTE):
        alias = (cte.alias or "").strip().lower()
        body = cte.this
        if not alias or not isinstance(body, exp.Select):
            continue
        has_gb = body.args.get("group") is not None
        has_dist = body.args.get("distinct") is not None
        cte_is_preagg[alias] = bool(has_gb or has_dist)
        direct_srcs = _direct_select_tables(body)
        # A CTE is multi-row detail if it reads from a detail table (or another multi-row CTE)
        # without GROUP BY or DISTINCT.
        if not cte_is_preagg[alias] and any(
            (s in _DETAIL_TABLES or cte_is_detail_multi.get(s, False)) for s in direct_srcs
        ):
            cte_is_detail_multi[alias] = True
        else:
            cte_is_detail_multi[alias] = False

    for sel in tree.find_all(exp.Select):
        has_sum_avg = any(
            isinstance(agg, (exp.Sum, exp.Avg)) and agg.find_ancestor(exp.Select) is sel
            for agg in sel.find_all((exp.Sum, exp.Avg))
        )
        if not has_sum_avg:
            continue
        direct_srcs = _direct_select_tables(sel)
        unagg_detail = [
            s
            for s in direct_srcs
            if (s in _DETAIL_TABLES or cte_is_detail_multi.get(s, False))
            and not cte_is_preagg.get(s, False)
        ]
        if len(unagg_detail) >= 2:
            return True
    return False


def _values_match_gold_ignoring_aliases(
    generated_result: Optional[dict[str, Any]],
    gold_result: Optional[dict[str, Any]],
) -> bool:
    """Return True if single-row generated numeric values match gold_result values regardless of aliases."""
    if not isinstance(generated_result, dict) or not isinstance(gold_result, dict) or not gold_result:
        return False
    rows = generated_result.get("rows")
    if not isinstance(rows, list) or len(rows) != 1:
        return False
    gen_vals = rows[0]
    if not isinstance(gen_vals, list) or len(gen_vals) != len(gold_result):
        return False
    try:
        g_nums = sorted(float(v) for v in gen_vals)
        ref_nums = sorted(float(v) for v in gold_result.values())
    except (TypeError, ValueError):
        return False
    for a, b in zip(g_nums, ref_nums):
        tol = max(0.01, abs(b) * 1e-4)
        if abs(a - b) > tol:
            return False
    return True


def extract_sql_signature(sql: Optional[str]) -> SQLSignature:
    """Parse one DuckDB SQL query and extract normalized structural features."""
    if not sql or not sql.strip():
        return SQLSignature(parsed=False, parse_error="Empty SQL")
    try:
        tree = sqlglot.parse_one(sql, read="duckdb")
    except SqlglotError as exc:
        return SQLSignature(parsed=False, parse_error=str(exc))

    cte_names: set[str] = set()
    has_preagg_cte = False
    for cte in tree.find_all(exp.CTE):
        alias = (cte.alias or "").strip().lower()
        if alias:
            cte_names.add(alias)
        cte_body = cte.this
        if cte_body is not None:
            has_gb = cte_body.find(exp.Group) is not None
            has_dist = isinstance(cte_body, exp.Select) and cte_body.args.get("distinct") is not None
            if has_gb or has_dist:
                has_preagg_cte = True

    tables: set[str] = set()
    for tbl in tree.find_all(exp.Table):
        name = (tbl.name or "").strip().lower()
        if name and name not in cte_names:
            tables.add(name)

    output_aliases = _extract_output_aliases(tree)
    has_multi_detail_fanout = _detect_unaggregated_multi_detail_join(tree)

    time_cols: set[str] = set()
    global_status_vals: set[str] = set()
    cond_status_vals: set[str] = set()
    filter_cols: set[str] = set()
    time_ops: set[str] = set()
    having_sigs: set[str] = set()
    group_by_cols: set[str] = set()

    cmp_types = (exp.EQ, exp.NEQ, exp.GT, exp.GTE, exp.LT, exp.LTE, exp.Between, exp.In)
    range_types = (exp.GT, exp.GTE, exp.LT, exp.LTE, exp.Between)
    op_labels = {
        exp.EQ: "=",
        exp.NEQ: "!=",
        exp.GT: ">",
        exp.GTE: ">=",
        exp.LT: "<",
        exp.LTE: "<=",
        exp.Between: "BETWEEN",
        exp.In: "IN",
    }

    # Collect ONLY predicate expressions: WHERE, HAVING, and `WHEN` conditions of CASE/IF (NEVER THEN/ELSE!).
    where_nodes = list(tree.find_all(exp.Where))
    having_nodes = list(tree.find_all(exp.Having))
    cond_nodes = [if_node.this for if_node in tree.find_all(exp.If) if if_node.this is not None]

    def _inspect_pred_node(node: exp.Expression, *, is_conditional: bool) -> None:
        for cmp_node in node.find_all(cmp_types):
            # Ignore LHS link column of `order_id IN (SELECT ...)` (the subquery's own WHERE/HAVING holds the real filter).
            if isinstance(cmp_node, exp.In) and isinstance(cmp_node.args.get("query"), exp.Subquery):
                continue
            cols_in_node = [_col_name(c) for c in cmp_node.find_all(exp.Column) if _col_name(c)]
            lits_in_node = [
                str(lit.this).strip().lower()
                for lit in cmp_node.find_all(exp.Literal)
                if lit.is_string
            ]
            is_time_cmp = any(_TIME_COL_RE.search(c) for c in cols_in_node) or any(
                _ISO_DATE_RE.search(s) for s in lits_in_node
            )
            if is_time_cmp:
                time_ops.add(op_labels.get(type(cmp_node), type(cmp_node).__name__))
                if isinstance(cmp_node, range_types):
                    for c in cols_in_node:
                        if _TIME_COL_RE.search(c):
                            time_cols.add(c)
            elif any(_STATUS_COL_RE.search(c) for c in cols_in_node):
                target_set = cond_status_vals if is_conditional else global_status_vals
                for val in lits_in_node:
                    target_set.add(val)
            else:
                for c in cols_in_node:
                    if not _TIME_COL_RE.search(c) and not _STATUS_COL_RE.search(c) and c not in _LINK_KEY_COLS:
                        filter_cols.add(c)

    for w in where_nodes:
        _inspect_pred_node(w, is_conditional=False)
    for h in having_nodes:
        _inspect_pred_node(h, is_conditional=False)
        having_sql = re.sub(r"\s+", "", h.this.sql(dialect="duckdb")).lower() if h.this is not None else ""
        if having_sql:
            parent_sel = h.find_ancestor(exp.Select)
            srcs = tuple(sorted(_direct_select_tables(parent_sel))) if isinstance(parent_sel, exp.Select) else ()
            having_sigs.add(f"{','.join(srcs)}:{having_sql}")
    for c_node in cond_nodes:
        _inspect_pred_node(c_node, is_conditional=True)

    # Track whether the query genuinely has an all-status `orders` metric branch
    # (i.e., `orders` is read without WHERE status filter AND at least one outer SELECT metric does NOT filter status).
    has_unfiltered_orders_branch = False
    top_select = tree if isinstance(tree, exp.Select) else tree.find(exp.Select)
    all_outer_exprs_filter_status = False
    if isinstance(top_select, exp.Select) and top_select.expressions:
        all_outer_exprs_filter_status = all(
            any(_STATUS_COL_RE.search(_col_name(c)) for c in expr.find_all(exp.Column))
            for expr in top_select.expressions
        )
    if not all_outer_exprs_filter_status:
        for sel in tree.find_all(exp.Select):
            direct_srcs = _direct_select_tables(sel)
            if "orders" in direct_srcs:
                w = sel.args.get("where")
                w_has_status = False
                if w is not None:
                    for cmp_node in w.find_all(cmp_types):
                        if any(_STATUS_COL_RE.search(_col_name(c)) for c in cmp_node.find_all(exp.Column)):
                            w_has_status = True
                            break
                if not w_has_status:
                    has_unfiltered_orders_branch = True

    # Extract GROUP BY columns cleanly across all scopes
    for gb in tree.find_all(exp.Group):
        for col in gb.find_all(exp.Column):
            cname = _col_name(col)
            if cname:
                group_by_cols.add(cname)

    time_dates = sorted({m.group(1) for m in _ISO_DATE_RE.finditer(sql)})
    status_vals = global_status_vals | cond_status_vals

    aggs: set[str] = set()
    for agg in tree.find_all(exp.AggFunc):
        name = agg.sql_name().upper()
        if isinstance(agg, exp.Count) and isinstance(agg.this, exp.Distinct):
            aggs.add("COUNT(DISTINCT)")
        else:
            aggs.add(name)

    joins = list(tree.find_all(exp.Join))
    has_group_by = tree.find(exp.Group) is not None
    has_distinct = any(
        isinstance(sel, exp.Select) and sel.args.get("distinct") is not None
        for sel in tree.find_all(exp.Select)
    ) or any(isinstance(c.this, exp.Distinct) for c in tree.find_all(exp.Count))

    limit_val: Optional[int] = None
    limit_node = tree.args.get("limit")
    if isinstance(limit_node, exp.Limit) and isinstance(limit_node.expression, exp.Literal):
        try:
            limit_val = int(str(limit_node.expression.this))
        except ValueError:
            limit_val = None

    return SQLSignature(
        parsed=True,
        tables=tuple(sorted(tables)),
        cte_names=tuple(sorted(cte_names)),
        has_preagg_cte=has_preagg_cte,
        has_unaggregated_multi_detail_join=has_multi_detail_fanout,
        output_aliases=output_aliases,
        time_columns=tuple(sorted(time_cols)),
        time_dates=tuple(time_dates),
        time_operators=tuple(sorted(time_ops)),
        status_values=tuple(sorted(status_vals)),
        global_status_values=tuple(sorted(global_status_vals)),
        conditional_status_values=tuple(sorted(cond_status_vals)),
        has_unfiltered_orders_branch=has_unfiltered_orders_branch,
        filter_columns=tuple(sorted(filter_cols)),
        having_signatures=tuple(sorted(having_sigs)),
        group_by_columns=tuple(sorted(group_by_cols)),
        aggregations=tuple(sorted(aggs)),
        join_count=len(joins),
        has_group_by=has_group_by,
        has_distinct=has_distinct,
        limit=limit_val,
    )


def _detect_gold_midnight_bug(generated_sql: str, gold_sql: str) -> bool:
    """Return True if gold SQL uses `<= YYYY-MM-DD` (midnight truncation) while generated uses `< next_day`."""
    gold_closed = _CLOSED_MIDNIGHT_RE.findall(gold_sql)
    if not gold_closed:
        return False
    gen_half_open = set(_HALF_OPEN_UPPER_RE.findall(generated_sql))
    if not gen_half_open:
        return False
    for raw_date in gold_closed:
        try:
            next_day = (date.fromisoformat(raw_date) + timedelta(days=1)).isoformat()
        except ValueError:
            continue
        if next_day in gen_half_open:
            return True
    return False


def diff_sql_ast(
    generated_sql: Optional[str],
    gold_sql: Optional[str],
    *,
    generated_result: Optional[dict[str, Any]] = None,
    gold_result: Optional[dict[str, Any]] = None,
    semantic_violations: Optional[list[str]] = None,
) -> ASTDiffReport:
    """Compare generated SQL against gold SQL via DuckDB AST and produce ranked root-cause findings."""
    gen_sig = extract_sql_signature(generated_sql)
    gold_sig = extract_sql_signature(gold_sql)

    if not gen_sig.parsed:
        return ASTDiffReport(
            parsed_both=False,
            primary_sub_type="sql_syntax_error",
            direct_cause=f"Generated SQL failed DuckDB AST parsing: {gen_sig.parse_error}",
            upstream_trigger="sql_generation emitted malformed or empty SQL",
            is_eval_gold_suspect=False,
            findings=(
                ASTDiffFinding(
                    dimension="parse",
                    sub_type="sql_syntax_error",
                    severity="primary",
                    summary=f"Generated SQL parse error: {gen_sig.parse_error}",
                ),
            ),
            generated_signature=gen_sig,
            gold_signature=gold_sig if gold_sig.parsed else None,
        )

    if not gold_sig.parsed:
        return ASTDiffReport(
            parsed_both=False,
            primary_sub_type="numeric_formula_mismatch",
            direct_cause="No valid gold SQL available for AST comparison.",
            upstream_trigger=None,
            is_eval_gold_suspect=False,
            findings=(),
            generated_signature=gen_sig,
            gold_signature=gold_sig,
        )

    findings: list[ASTDiffFinding] = []
    violations = set(semantic_violations or [])

    # 1. Check for known gold catalog midnight-truncation defect first!
    gold_midnight_suspect = _detect_gold_midnight_bug(generated_sql or "", gold_sql or "")
    if gold_midnight_suspect:
        findings.append(
            ASTDiffFinding(
                dimension="eval_gold_boundary",
                sub_type="eval_gold_time_boundary_bug",
                severity="primary",
                summary=(
                    "Gold SQL uses closed midnight boundary `<= TIMESTAMP 'YYYY-MM-DD'` while "
                    "generated SQL uses half-open `< next_day`; inspect benchmark catalog v1 vs v2."
                ),
                generated_value=list(gen_sig.time_dates),
                gold_value=list(gold_sig.time_dates),
            )
        )

    # 1b. If every single numeric value already matches gold (ignoring column aliases),
    # the root cause is purely an output column alias mismatch (not SQL logic).
    if _values_match_gold_ignoring_aliases(generated_result, gold_result):
        gen_cols = sorted(str(c).strip().lower() for c in (generated_result or {}).get("columns") or gen_sig.output_aliases)
        gold_cols = sorted(str(k).strip().lower() for k in (gold_result or {}))
        if gen_cols != gold_cols:
            return ASTDiffReport(
                parsed_both=True,
                primary_sub_type="output_column_mismatch",
                direct_cause=(
                    f"Numeric values match gold exactly, but output column aliases differ "
                    f"(generated={gen_cols} vs gold={gold_cols})."
                ),
                upstream_trigger="sql_generation emitted non-canonical column aliases despite correct numeric values",
                is_eval_gold_suspect=False,
                findings=(
                    ASTDiffFinding(
                        dimension="output_columns",
                        sub_type="output_column_mismatch",
                        severity="primary",
                        summary=f"Numeric values match gold; column aliases differ ({gen_cols} vs {gold_cols}).",
                        generated_value=gen_cols,
                        gold_value=gold_cols,
                    ),
                ),
                generated_signature=gen_sig,
                gold_signature=gold_sig,
            )

    # 2. JOIN fanout: true per-scope unaggregated multi-detail join (replaces noisy has_preagg_cte heuristic)
    if (
        "JOIN_FANOUT" in violations
        or (gen_sig.has_unaggregated_multi_detail_join and not gold_sig.has_unaggregated_multi_detail_join)
    ):
        findings.append(
            ASTDiffFinding(
                dimension="preagg_cte",
                sub_type="join_fanout",
                severity="primary",
                summary=(
                    "Generated SQL joins multiple unaggregated one-to-many detail inputs while computing SUM/AVG, "
                    "causing multiplicative row fanout."
                ),
                generated_value={"has_unaggregated_multi_detail_join": gen_sig.has_unaggregated_multi_detail_join, "join_count": gen_sig.join_count},
                gold_value={"has_unaggregated_multi_detail_join": gold_sig.has_unaggregated_multi_detail_join, "join_count": gold_sig.join_count},
            )
        )

    # 2b. Multi-row output when gold is a single aggregate row
    if (
        isinstance(generated_result, dict)
        and isinstance(gold_result, dict)
        and gold_result
        and int(generated_result.get("returned_rows") or len(generated_result.get("rows") or []) or 0) > 1
    ):
        row_cnt = int(generated_result.get("returned_rows") or len(generated_result.get("rows") or []))
        findings.append(
            ASTDiffFinding(
                dimension="result_grain",
                sub_type="grain_aggregation_error",
                severity="primary",
                summary=f"Generated SQL returned {row_cnt} rows instead of 1 aggregate row (wrong GROUP BY / unaggregated grain).",
                generated_value={"returned_rows": row_cnt, "has_group_by": gen_sig.has_group_by},
                gold_value={"returned_rows": 1, "has_group_by": gold_sig.has_group_by},
            )
        )

    # 2c. Wrong GROUP BY entity key (e.g. grouping repeat buyers by customer_id instead of customer_unique_id)
    gen_gb = set(gen_sig.group_by_columns)
    gold_gb = set(gold_sig.group_by_columns)
    if ("customer_unique_id" in gold_gb and "customer_unique_id" not in gen_gb and "customer_id" in gen_gb) or (
        gold_gb and gen_gb and (gold_gb - gen_gb) and any(c.endswith("_unique_id") for c in (gold_gb - gen_gb))
    ):
        findings.append(
            ASTDiffFinding(
                dimension="group_by_grain",
                sub_type="grain_aggregation_error",
                severity="primary",
                summary=f"GROUP BY entity key mismatch: generated={sorted(gen_gb)} vs gold={sorted(gold_gb)}.",
                generated_value=sorted(gen_gb),
                gold_value=sorted(gold_gb),
            )
        )

    # 3. Output column count / alias mismatch (very common in multi-period comparisons like TW01/TW02!)
    gen_cols = set(gen_sig.output_aliases)
    gold_cols = set(gold_sig.output_aliases)
    if gold_result and isinstance(gold_result, dict):
        gold_cols = {str(k).strip().lower() for k in gold_result}
    if generated_result and isinstance(generated_result, dict):
        if "columns" in generated_result and isinstance(generated_result["columns"], list):
            gen_cols = {str(c).strip().lower() for c in generated_result["columns"]}
        elif generated_result:
            gen_cols = {str(k).strip().lower() for k in generated_result}

    missing_cols = sorted(gold_cols - gen_cols)
    extra_cols = sorted(gen_cols - gold_cols)
    if missing_cols or extra_cols:
        findings.append(
            ASTDiffFinding(
                dimension="output_columns",
                sub_type="output_column_mismatch",
                severity="primary" if len(gold_cols) != len(gen_cols) or missing_cols else "secondary",
                summary=(
                    f"Output columns differ from gold (missing={missing_cols}, extra={extra_cols})."
                ),
                generated_value=sorted(gen_cols),
                gold_value=sorted(gold_cols),
            )
        )

    # 4. Time column selection mismatch
    gen_tcols = set(gen_sig.time_columns)
    gold_tcols = set(gold_sig.time_columns)
    if gold_tcols and gen_tcols != gold_tcols:
        findings.append(
            ASTDiffFinding(
                dimension="time_column",
                sub_type="wrong_time_column",
                severity="primary",
                summary=(
                    f"Time column mismatch: generated uses {sorted(gen_tcols)}, gold uses {sorted(gold_tcols)}."
                ),
                generated_value=sorted(gen_tcols),
                gold_value=sorted(gold_tcols),
            )
        )

    # 5. Time window / date boundary mismatch
    if (
        not gold_midnight_suspect
        and (set(gen_sig.time_dates) != set(gold_sig.time_dates) or set(gen_sig.time_operators) != set(gold_sig.time_operators))
        and (gold_sig.time_dates or gen_sig.time_dates)
    ):
        findings.append(
            ASTDiffFinding(
                dimension="time_boundary",
                sub_type="time_boundary_mismatch",
                severity="primary",
                summary=(
                    f"Time window dates/operators differ: generated dates={list(gen_sig.time_dates)} ops={list(gen_sig.time_operators)} "
                    f"vs gold dates={list(gold_sig.time_dates)} ops={list(gold_sig.time_operators)}."
                ),
                generated_value={"dates": list(gen_sig.time_dates), "ops": list(gen_sig.time_operators)},
                gold_value={"dates": list(gold_sig.time_dates), "ops": list(gold_sig.time_operators)},
            )
        )

    # 6. Entity status filter mismatch OR global WHERE status scope leakage into all-status metric
    gen_status = set(gen_sig.status_values)
    gold_status = set(gold_sig.status_values)
    status_scope_leak = (
        bool(gen_sig.global_status_values)
        and not gen_sig.has_unfiltered_orders_branch
        and gold_sig.has_unfiltered_orders_branch
    )
    mixed_state_scope_leak = status_scope_leak and "customer_state" in set(gen_sig.filter_columns)
    if gen_status != gold_status or (status_scope_leak and not mixed_state_scope_leak):
        findings.append(
            ASTDiffFinding(
                dimension="status_filter",
                sub_type="missing_status_filter",
                severity="primary",
                summary=(
                    f"Global WHERE status filter {sorted(gen_sig.global_status_values)} leaked into all-status metric "
                    f"(gold keeps an unfiltered orders branch with conditional status filtering)."
                    if status_scope_leak
                    else f"Status filter mismatch: generated={sorted(gen_status)}, gold={sorted(gold_status)}."
                ),
                generated_value={
                    "global": sorted(gen_sig.global_status_values),
                    "conditional": sorted(gen_sig.conditional_status_values),
                },
                gold_value={
                    "global": sorted(gold_sig.global_status_values),
                    "conditional": sorted(gold_sig.conditional_status_values),
                },
            )
        )
    elif mixed_state_scope_leak:
        findings.append(
            ASTDiffFinding(
                dimension="filter_predicates",
                sub_type="filter_predicate_mismatch",
                severity="primary",
                summary=(
                    "Global WHERE status + state filters leaked into an all-status/all-state metric "
                    "(gold isolates filtered sub-scope from unfiltered orders branch)."
                ),
                generated_value={
                    "global_status": sorted(gen_sig.global_status_values),
                    "filter_columns": sorted(gen_sig.filter_columns),
                },
                gold_value={"has_unfiltered_orders_branch": True},
            )
        )

    # 7. Physical table set mismatch
    gen_tables = set(gen_sig.tables)
    gold_tables = set(gold_sig.tables)
    missing_tables = sorted(gold_tables - gen_tables)
    extra_tables = sorted(gen_tables - gold_tables)
    benign_customers_omission = (
        missing_tables == ["customers"]
        and not extra_tables
        and not any(c.startswith("customer_") for c in gold_sig.filter_columns)
    )
    if missing_tables or extra_tables:
        findings.append(
            ASTDiffFinding(
                dimension="tables",
                sub_type="table_join_mismatch",
                severity="secondary" if benign_customers_omission else "primary",
                summary=f"Physical tables differ: missing={missing_tables}, extra={extra_tables}.",
                generated_value=sorted(gen_tables),
                gold_value=sorted(gold_tables),
            )
        )

    # 8. Other WHERE/HAVING filter columns or HAVING predicate mismatch
    gen_fcols = set(gen_sig.filter_columns)
    gold_fcols = set(gold_sig.filter_columns)
    missing_fcols = sorted(gold_fcols - gen_fcols)
    extra_fcols = sorted(gen_fcols - gold_fcols)
    gen_having = set(gen_sig.having_signatures)
    gold_having = set(gold_sig.having_signatures)
    if missing_fcols or extra_fcols or gen_having != gold_having:
        findings.append(
            ASTDiffFinding(
                dimension="filter_predicates",
                sub_type="filter_predicate_mismatch",
                severity="primary",
                summary=(
                    f"Business filter predicates differ: missing_cols={missing_fcols}, extra_cols={extra_fcols}, "
                    f"gen_having={sorted(gen_having)}, gold_having={sorted(gold_having)}."
                ),
                generated_value={"filter_columns": sorted(gen_fcols), "having": sorted(gen_having)},
                gold_value={"filter_columns": sorted(gold_fcols), "having": sorted(gold_having)},
            )
        )

    # 9. Aggregation / DISTINCT mismatch
    gen_aggs = set(gen_sig.aggregations)
    gold_aggs = set(gold_sig.aggregations)
    if gen_aggs != gold_aggs:
        findings.append(
            ASTDiffFinding(
                dimension="aggregations",
                sub_type="grain_aggregation_error",
                severity="secondary",
                summary=f"Aggregation functions differ: generated={sorted(gen_aggs)}, gold={sorted(gold_aggs)}.",
                generated_value=sorted(gen_aggs),
                gold_value=sorted(gold_aggs),
            )
        )

    if not findings:
        return ASTDiffReport(
            parsed_both=True,
            primary_sub_type="numeric_formula_mismatch",
            direct_cause=(
                "SQL tables, aliases, time columns, and filter columns match gold structurally, "
                "but numeric formula/expression or literal predicate values produce a different result."
            ),
            upstream_trigger="sql_generation arithmetic/predicate literal error",
            is_eval_gold_suspect=False,
            findings=(
                ASTDiffFinding(
                    dimension="formula",
                    sub_type="numeric_formula_mismatch",
                    severity="primary",
                    summary="Structural signatures align; numeric expression or predicate literal differs.",
                ),
            ),
            generated_signature=gen_sig,
            gold_signature=gold_sig,
        )

    # Priority ordering for primary root cause selection:
    # Prefer `primary`-severity findings over `secondary` hygiene diffs.
    # If missing physical table cleanly accounts for missing filter columns (and no extra hallucinated filter),
    # prefer `table_join_mismatch` over `filter_predicate_mismatch`.
    table_caused_filter = (
        bool(missing_tables)
        and not extra_fcols
        and gen_having == gold_having
        and missing_tables == ["customers"]
        and missing_fcols == ["customer_state"]
    )
    priority = [
        "eval_gold_time_boundary_bug",
        "join_fanout",
        "wrong_time_column",
        "missing_status_filter",
        "time_boundary_mismatch",
        *(["table_join_mismatch", "filter_predicate_mismatch"] if table_caused_filter else ["filter_predicate_mismatch", "table_join_mismatch"]),
        "grain_aggregation_error",
        "output_column_mismatch",
        "numeric_formula_mismatch",
    ]
    # Note: multi-row / wrong GROUP BY grain errors outrank incidental HAVING/filter diffs
    primary_findings = [f for f in findings if f.severity == "primary"] or findings
    if any(f.dimension in {"result_grain", "group_by_grain"} for f in primary_findings) and not any(
        f.sub_type in {"eval_gold_time_boundary_bug", "join_fanout"} for f in primary_findings
    ):
        primary = next(f for f in primary_findings if f.dimension in {"result_grain", "group_by_grain"})
    else:
        by_sub: dict[str, ASTDiffFinding] = {}
        for f in primary_findings:
            by_sub.setdefault(f.sub_type, f)
        primary = next((by_sub[s] for s in priority if s in by_sub), primary_findings[0])

    # Determine upstream trigger from secondary structural clues
    upstream: Optional[str] = None
    if primary.sub_type == "output_column_mismatch" and any(f.sub_type == "time_boundary_mismatch" for f in findings):
        upstream = "multi-period comparison collapsed into single aggregate or wrong period column aliases"
    elif primary.sub_type == "join_fanout":
        upstream = "missing pre-aggregation CTE before joining one-to-many detail table"
    elif primary.sub_type == "table_join_mismatch":
        upstream = "table_selection omitted required table or included distractor table"
    elif primary.sub_type == "eval_gold_time_boundary_bug":
        upstream = "frozen evaluation catalog v1 used closed midnight TIMESTAMP predicate"
    else:
        upstream = f"sql_generation diverged on {primary.dimension}"

    return ASTDiffReport(
        parsed_both=True,
        primary_sub_type=primary.sub_type,
        direct_cause=primary.summary,
        upstream_trigger=upstream,
        is_eval_gold_suspect=gold_midnight_suspect,
        findings=tuple(findings),
        generated_signature=gen_sig,
        gold_signature=gold_sig,
    )
