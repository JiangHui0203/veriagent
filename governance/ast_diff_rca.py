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
    output_aliases: tuple[str, ...] = ()
    time_columns: tuple[str, ...] = ()
    time_dates: tuple[str, ...] = ()
    time_operators: tuple[str, ...] = ()
    status_values: tuple[str, ...] = ()
    filter_columns: tuple[str, ...] = ()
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
            "filter_columns": list(self.filter_columns),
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

    time_cols: set[str] = set()
    status_vals: set[str] = set()
    filter_cols: set[str] = set()
    time_ops: set[str] = set()

    # Inspect predicates inside WHERE, HAVING, JOIN ON, and CASE WHEN.
    pred_containers = (
        list(tree.find_all(exp.Where))
        + list(tree.find_all(exp.Having))
        + list(tree.find_all(exp.If))
        + list(tree.find_all(exp.Case))
    )
    cmp_types = (exp.EQ, exp.NEQ, exp.GT, exp.GTE, exp.LT, exp.LTE, exp.Between, exp.In)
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

    for container in pred_containers:
        for col in container.find_all(exp.Column):
            cname = _col_name(col)
            if not cname:
                continue
            if _TIME_COL_RE.search(cname):
                time_cols.add(cname)
            elif _STATUS_COL_RE.search(cname):
                pass
            else:
                filter_cols.add(cname)

        for node in container.find_all(cmp_types):
            cols_in_node = [_col_name(c) for c in node.find_all(exp.Column)]
            lits_in_node = [
                str(lit.this).strip().lower()
                for lit in node.find_all(exp.Literal)
                if lit.is_string
            ]
            if any(_TIME_COL_RE.search(c) for c in cols_in_node) or any(
                _ISO_DATE_RE.search(s) for s in lits_in_node
            ):
                time_ops.add(op_labels.get(type(node), type(node).__name__))
            if any(_STATUS_COL_RE.search(c) for c in cols_in_node):
                for val in lits_in_node:
                    status_vals.add(val)

    # Also catch EXTRACT(... FROM col) or strftime(col, ...) anywhere in the tree.
    for col in tree.find_all(exp.Column):
        cname = _col_name(col)
        if _TIME_COL_RE.search(cname) and cname not in {"order_month", "order_quarter"}:
            time_cols.add(cname)

    time_dates = sorted({m.group(1) for m in _ISO_DATE_RE.finditer(sql)})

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
        output_aliases=output_aliases,
        time_columns=tuple(sorted(time_cols)),
        time_dates=tuple(time_dates),
        time_operators=tuple(sorted(time_ops)),
        status_values=tuple(sorted(status_vals)),
        filter_columns=tuple(sorted(filter_cols)),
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

    # 2. JOIN fanout / missing pre-aggregation CTE
    multi_detail_tables = {"order_payments", "order_items"}
    gold_uses_detail = bool(multi_detail_tables & set(gold_sig.tables))
    if (
        "JOIN_FANOUT" in violations
        or (gold_sig.has_preagg_cte and not gen_sig.has_preagg_cte and gen_sig.join_count >= 1 and gold_uses_detail)
    ):
        findings.append(
            ASTDiffFinding(
                dimension="preagg_cte",
                sub_type="join_fanout",
                severity="primary",
                summary=(
                    "Gold SQL pre-aggregates one-to-many detail table(s) in a CTE before joining, "
                    "whereas generated SQL joins without pre-aggregation."
                ),
                generated_value={"has_preagg_cte": gen_sig.has_preagg_cte, "join_count": gen_sig.join_count},
                gold_value={"has_preagg_cte": gold_sig.has_preagg_cte, "join_count": gold_sig.join_count},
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

    # 6. Entity status filter mismatch
    gen_status = set(gen_sig.status_values)
    gold_status = set(gold_sig.status_values)
    if gen_status != gold_status:
        findings.append(
            ASTDiffFinding(
                dimension="status_filter",
                sub_type="missing_status_filter",
                severity="primary",
                summary=(
                    f"Status filter mismatch: generated={sorted(gen_status)}, gold={sorted(gold_status)}."
                ),
                generated_value=sorted(gen_status),
                gold_value=sorted(gold_status),
            )
        )

    # 7. Physical table set mismatch
    gen_tables = set(gen_sig.tables)
    gold_tables = set(gold_sig.tables)
    missing_tables = sorted(gold_tables - gen_tables)
    extra_tables = sorted(gen_tables - gold_tables)
    if missing_tables or extra_tables:
        # Ignore benign join to `customers` in gold when customer columns are unused (e.g. legacy TW01)
        findings.append(
            ASTDiffFinding(
                dimension="tables",
                sub_type="table_join_mismatch",
                severity="secondary" if (missing_tables == ["customers"] and not extra_tables) else "primary",
                summary=f"Physical tables differ: missing={missing_tables}, extra={extra_tables}.",
                generated_value=sorted(gen_tables),
                gold_value=sorted(gold_tables),
            )
        )

    # 8. Other WHERE/HAVING filter columns
    gen_fcols = set(gen_sig.filter_columns)
    gold_fcols = set(gold_sig.filter_columns)
    missing_fcols = sorted(gold_fcols - gen_fcols)
    extra_fcols = sorted(gen_fcols - gold_fcols)
    if missing_fcols or extra_fcols:
        findings.append(
            ASTDiffFinding(
                dimension="filter_predicates",
                sub_type="filter_predicate_mismatch",
                severity="primary",
                summary=f"Business filter columns differ: missing={missing_fcols}, extra={extra_fcols}.",
                generated_value=sorted(gen_fcols),
                gold_value=sorted(gold_fcols),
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
                severity="primary",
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

    # Priority ordering for primary root cause selection
    priority = [
        "eval_gold_time_boundary_bug",
        "join_fanout",
        "wrong_time_column",
        "missing_status_filter",
        "filter_predicate_mismatch",
        "grain_aggregation_error",
        "time_boundary_mismatch",
        "output_column_mismatch",
        "table_join_mismatch",
        "numeric_formula_mismatch",
    ]
    by_sub = {f.sub_type: f for f in findings}
    primary = next((by_sub[s] for s in priority if s in by_sub), findings[0])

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
