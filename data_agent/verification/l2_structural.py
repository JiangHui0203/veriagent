"""High-precision, zero-false-positive online L2 structural SQL verification checks."""

from __future__ import annotations

from typing import Any, Iterable, Optional

from sqlglot import exp

from ...core.contracts import VerificationCheck
from ..harness.audit_receipt import active_scopes, context, inspect_ast
from ..harness.database import EvidenceDB, parse_query


def _has_summing_or_averaging(select: exp.Select) -> bool:
    for node in select.expressions:
        for agg in node.find_all(exp.Sum, exp.Avg):
            if agg.find_ancestor(exp.Select) is select:
                return True
    return False


def _deduplicates_rows(select: exp.Select) -> bool:
    return bool(select.args.get("distinct") is not None or select.args.get("group") is not None)


def _join_keys_by_alias(select: exp.Select) -> dict[str, set[str]]:
    """Collect column names used in equi-join ON / USING clauses for each table alias in `select`."""
    keys: dict[str, set[str]] = {}
    from_ = select.args.get("from_")
    left_aliases = [from_.this.alias_or_name] if from_ and from_.this else []
    for join in select.args.get("joins") or []:
        right = join.this.alias_or_name
        for col in join.args.get("using") or []:
            cname = col.name.lower()
            keys.setdefault(right, set()).add(cname)
            if len(left_aliases) == 1:
                keys.setdefault(left_aliases[0], set()).add(cname)
        on = join.args.get("on")
        if on is not None:
            for term in on.flatten() if isinstance(on, exp.And) else [on]:
                if isinstance(term, exp.EQ):
                    for side in (term.this, term.expression):
                        if isinstance(side, exp.Column) and side.table and side.name:
                            keys.setdefault(side.table, set()).add(side.name.lower())
        left_aliases.append(right)
    return keys


def _scope_feeds_sum_avg(target_scope: Any, all_scopes: list[Any]) -> bool:
    """Return True if `target_scope` itself computes SUM/AVG or feeds unaggregated rows into a SUM/AVG consumer."""
    sel = target_scope.expression
    if not isinstance(sel, exp.Select):
        return False
    if _has_summing_or_averaging(sel):
        return True
    # If this CTE/subquery already deduplicates (DISTINCT / GROUP BY), fanout does not propagate downstream.
    if _deduplicates_rows(sel):
        return False
    parent = sel.parent
    if not isinstance(parent, exp.CTE) or not parent.alias:
        return False

    frontier: list[str] = [parent.alias.lower()]
    visited: set[str] = set(frontier)
    while frontier:
        cte_name = frontier.pop(0)
        for sc in all_scopes:
            if not isinstance(sc.expression, exp.Select):
                continue
            referenced = {
                source.alias.lower()
                if isinstance(source, exp.CTE)
                else (
                    source.expression.parent.alias.lower()
                    if hasattr(source, "expression") and isinstance(getattr(source.expression, "parent", None), exp.CTE)
                    else ""
                )
                for _, source in sc.selected_sources.values()
            }
            # Also check raw Table references matching CTE name in case sqlglot represents CTE refs as Table.
            referenced.update(
                source.name.lower()
                for _, source in sc.selected_sources.values()
                if isinstance(source, exp.Table)
            )
            if cte_name not in referenced:
                continue
            if _has_summing_or_averaging(sc.expression):
                return True
            if not _deduplicates_rows(sc.expression):
                sc_parent = sc.expression.parent
                if isinstance(sc_parent, exp.CTE) and sc_parent.alias:
                    nxt = sc_parent.alias.lower()
                    if nxt not in visited:
                        visited.add(nxt)
                        frontier.append(nxt)
    return False


def _having_count_threshold(having: exp.Having) -> int | None:
    """Detect `HAVING COUNT(*) >= K` or `HAVING COUNT(...) > K` with K >= 2."""
    for comp in having.find_all(exp.GTE, exp.GT):
        if not list(comp.find_all(exp.Count)):
            continue
        for lit in comp.find_all(exp.Literal):
            if lit.is_int:
                try:
                    val = int(lit.this)
                except ValueError:
                    continue
                if isinstance(comp, exp.GTE) and val >= 2:
                    return val
                if isinstance(comp, exp.GT) and val >= 1:
                    return val + 1
    return None


def _is_raw_payment_record_avg(tree: exp.Query) -> bool:
    """Detect direct `AVG(payment_value)` computed at payment-record grain without order-level SUM."""
    for scope in active_scopes(tree):
        select = scope.expression
        if not isinstance(select, exp.Select):
            continue
        # Does this block read directly from physical order_payments?
        direct_payment_aliases = {
            alias
            for alias, (_, source) in scope.selected_sources.items()
            if isinstance(source, exp.Table) and source.name.lower() == "order_payments"
        }
        if not direct_payment_aliases:
            continue
        for avg in select.find_all(exp.Avg):
            if avg.find_ancestor(exp.Select) is not select:
                continue
            cols = [c for c in avg.find_all(exp.Column)]
            if len(cols) == 1 and cols[0].name.lower() == "payment_value":
                tbl = (cols[0].table or "").lower()
                if not tbl or tbl in {a.lower() for a in direct_payment_aliases}:
                    return True
    return False


def run_l2_structural_checks(
    sql: str,
    db: EvidenceDB,
    *,
    result: Optional[dict[str, Any]] = None,
    metric_ids: Iterable[str] = (),
    detail_tables: Optional[Iterable[str]] = None,
    unique_parent_tables: Optional[dict[str, set[str]]] = None,
    ast_scope: Optional[dict[str, Any]] = None,
) -> list[VerificationCheck]:
    """Run deterministic, zero-FP L2 structural checks on a candidate SQL query."""
    checks: list[VerificationCheck] = []
    metric_set = {str(m).strip().lower() for m in metric_ids}
    detail_set = {str(t).strip().lower() for t in (detail_tables or ())}

    try:
        tree = parse_query(sql)
    except Exception as exc:
        return [
            VerificationCheck(
                level="L1_EXEC",
                check_id="sql_ast_parse",
                status="FAIL",
                message=f"SQL failed DuckDB AST parsing: {exc}",
            )
        ]

    scope = ast_scope if ast_scope is not None else inspect_ast(
        tree, db, list(metric_set), detail_tables=list(detail_set) if detail_set else None
    )

    # 1. Duplicate output column names in result.
    if result is not None:
        cols = result.get("columns") or []
        if len(set(cols)) != len(cols):
            checks.append(
                VerificationCheck(
                    level="L2_LOGIC",
                    check_id="duplicate_output_columns",
                    status="FAIL",
                    message=f"Query produced duplicate output column names: {cols}",
                    evidence={"columns": cols},
                )
            )
        else:
            checks.append(
                VerificationCheck(
                    level="L2_LOGIC",
                    check_id="duplicate_output_columns",
                    status="PASS",
                    message="All output column names are unique.",
                )
            )

    # 2. Multi-detail-table join fanout when the target scope (or an unaggregated downstream consumer) sums/averages.
    parent_pk_map = {
        str(k).lower(): {str(c).lower() for c in v}
        for k, v in (unique_parent_tables or {"orders": {"order_id"}}).items()
    }
    fanout_scopes: list[dict[str, Any]] = []
    all_select_scopes = [s for s in active_scopes(tree) if isinstance(s.expression, exp.Select)]
    scopes_by_label = {context(s.expression): s for s in all_select_scopes}
    for shape in scope.get("join_grain") or []:
        if (
            shape.get("assessment") == "存在未证明已按键预聚合的明细输入"
            and len(shape.get("detail_inputs") or []) >= 2
        ):
            target_scope = scopes_by_label.get(shape.get("scope", ""))
            if target_scope is None or not _scope_feeds_sum_avg(target_scope, all_select_scopes):
                continue
            join_keys = _join_keys_by_alias(target_scope.expression)
            inputs = shape.get("inputs") or {}
            preagg_protected = {
                name
                for j in (shape.get("joins") or [])
                for name in (j.get("grouped_on_join_key") or [])
            }
            # Exclude physical tables acting as 1:1 unique parents via their own PK on this join
            # (e.g., `orders` in `customers 1:N orders 1:N order_payments` when joined on `orders.order_id`).
            effective_detail_inputs: list[str] = []
            for alias in shape.get("detail_inputs") or []:
                src = str((inputs.get(alias) or {}).get("source", "")).lower()
                pk_cols = parent_pk_map.get(src)
                used_cols = join_keys.get(alias, set())
                if pk_cols and used_cols and pk_cols.intersection(used_cols):
                    continue
                effective_detail_inputs.append(alias)
            unaggregated_detail_inputs = [a for a in effective_detail_inputs if a not in preagg_protected]
            if len(unaggregated_detail_inputs) >= 2:
                fanout_scopes.append(
                    {
                        "scope": shape["scope"],
                        "detail_inputs": unaggregated_detail_inputs,
                        "inputs": inputs,
                    }
                )
    if fanout_scopes:
        checks.append(
            VerificationCheck(
                level="L2_LOGIC",
                check_id="multi_detail_join_fanout",
                status="FAIL",
                message=(
                    "Detected unaggregated join across multiple one-to-many detail tables "
                    "while computing SUM/AVG; pre-aggregate each detail table by the join key in a CTE."
                ),
                evidence={"scopes": fanout_scopes},
            )
        )
    else:
        checks.append(
            VerificationCheck(
                level="L2_LOGIC",
                check_id="multi_detail_join_fanout",
                status="PASS",
                message="No unaggregated multi-detail join fanout detected.",
            )
        )

    # 3. Parent-table grain misuse: GROUP BY unique PK table HAVING COUNT(*) >= K (K >= 2).
    parent_grain_hits: list[dict[str, Any]] = []
    for sc in active_scopes(tree):
        sel = sc.expression
        if not isinstance(sel, exp.Select):
            continue
        having = sel.args.get("having")
        group = sel.args.get("group")
        if not having or not group or sel.args.get("joins"):
            continue
        threshold = _having_count_threshold(having)
        if threshold is None:
            continue
        sources = list(sc.selected_sources.values())
        if len(sources) != 1 or not isinstance(sources[0][1], exp.Table):
            continue
        table_name = sources[0][1].name.lower()
        pk_cols = parent_pk_map.get(table_name)
        if not pk_cols:
            continue
        grouped_cols = {
            c.name.lower()
            for term in group.expressions
            if isinstance(term, exp.Column)
            for c in [term]
        }
        if grouped_cols and grouped_cols.issubset(pk_cols):
            parent_grain_hits.append(
                {
                    "table": table_name,
                    "grouped_keys": sorted(grouped_cols),
                    "having_threshold": threshold,
                }
            )
    if parent_grain_hits:
        checks.append(
            VerificationCheck(
                level="L2_LOGIC",
                check_id="parent_grain_child_count",
                status="FAIL",
                message=(
                    "GROUP BY primary key with HAVING COUNT(*) >= K on a unique parent table "
                    "cannot match child-table row counts; count rows in the child table instead."
                ),
                evidence={"hits": parent_grain_hits},
            )
        )
    else:
        checks.append(
            VerificationCheck(
                level="L2_LOGIC",
                check_id="parent_grain_child_count",
                status="PASS",
                message="No parent-grain HAVING COUNT(*) misuse detected.",
            )
        )

    # 4. Raw payment-record AVG(payment_value) when avg_order_payment contract is active.
    if "avg_order_payment" in metric_set:
        if _is_raw_payment_record_avg(tree):
            checks.append(
                VerificationCheck(
                    level="L2_LOGIC",
                    check_id="avg_order_payment_grain",
                    status="FAIL",
                    message=(
                        "avg_order_payment must aggregate SUM(payment_value) per order_id first, "
                        "then take AVG over order totals — never AVG(payment_value) directly on order_payments."
                    ),
                    evidence={"metric_id": "avg_order_payment"},
                )
            )
        else:
            checks.append(
                VerificationCheck(
                    level="L2_LOGIC",
                    check_id="avg_order_payment_grain",
                    status="PASS",
                    message="No direct payment-record AVG(payment_value) grain error detected.",
                )
            )

    return checks
