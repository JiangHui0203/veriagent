"""Deterministic, bounded Olist SQL semantics checks (shadow-only v1).

No candidate SQL is executed and no model is called. SQLGlot supplies parsing,
qualification and scope boundaries; lineage follows CTE/derived projections.
PASS means no violation in the supported checks, not a proof of arbitrary SQL.
Unrecognised query shapes are UNKNOWN rather than silently certified.
"""

from __future__ import annotations

from dataclasses import asdict, dataclass, field
from datetime import date, datetime
from functools import lru_cache
from pathlib import Path
import re
from typing import Any

import sqlglot
from sqlglot import exp
from sqlglot.errors import SqlglotError
from sqlglot.optimizer.qualify import qualify
from sqlglot.optimizer.scope import Scope, build_scope

from ..db import ALLOWED_TABLES, read_only_connection
from .join_checker import check_join_cardinality
from .metric_rules import MACHINE_RULES_VERSION, machine_rules


@dataclass
class SemanticVerificationResult:
    passed: bool = False
    violations: list[dict] = field(default_factory=list)
    warnings: list[dict] = field(default_factory=list)
    observed_semantics: dict = field(default_factory=dict)
    status: str = "UNKNOWN"
    verifier_version: str = MACHINE_RULES_VERSION

    def to_dict(self) -> dict:
        return asdict(self)

    def issue(self, code, expected, observed, metric_id=None, *, warning=False):
        row = {"code": code, "metric_id": metric_id, "expected": expected,
               "observed": observed, "severity": "warning" if warning else "error"}
        collection = self.warnings if warning else self.violations
        if row not in collection:
            collection.append(row)

    def finish(self):
        self.status = "FAIL" if self.violations else "UNKNOWN" if self.warnings else "PASS"
        self.passed = self.status == "PASS"
        return self


def _unwrapped(node):
    while isinstance(node, (exp.Alias, exp.Paren, exp.Cast)):
        node = node.this
    return node


def _literal(node):
    node = _unwrapped(node)
    return node.this if isinstance(node, exp.Literal) else None


def _time_value(value):
    try:
        return datetime.fromisoformat(value).isoformat()
    except (ValueError, TypeError):
        return value


def _atoms(node):
    """Only unconditional conjuncts; never fish a predicate out of OR/NOT."""
    if node is None:
        return []
    if isinstance(node, (exp.Where, exp.Having, exp.Paren)):
        return _atoms(node.this)
    if isinstance(node, exp.And):
        return _atoms(node.this) + _atoms(node.expression)
    if isinstance(node, (exp.Or, exp.Not)):
        return []
    return [node]


def _question_constraints(question, rules):
    """Small documented grammar for explicit scope and half-open date ranges.

    Regex is used for question text only. All SQL inspection uses the AST.
    """
    q = question.lower()
    status = next(r["default_status"] for r in rules if r["type"] == "time_scope")
    scope_known = True
    if "订单数包含全部状态" in q and "客户支付金额仅统计其中 delivered" in q:
        status = "all" if any(r["type"] == "count_grain" for r in rules) else "delivered"
    elif any(s in q for s in ("全部订单状态", "全状态", "所有状态", "all statuses", "all status")):
        status = "all"
    else:
        explicit = re.findall(r"(?:状态为|状态是|status\s*(?:=|is))\s*['\"]?(delivered|canceled|shipped|processing|unavailable|invoiced|approved|created)\b", q)
        if explicit:
            status = explicit[0] if len(set(explicit)) == 1 else None
            scope_known = status is not None
        elif "canceled" in q or "取消" in q or any(s in q for s in ("除外", "排除", "except", "excluding")):
            # Do not silently impose delivered on a scope override we cannot parse.
            status, scope_known = None, False
        elif "delivered" in q:
            status = "delivered"
    periods = {}
    for label, field_name in (("购买", "order_purchase_timestamp"), ("实际签收", "order_delivered_customer_date")):
        found = re.search(label + r"时间从\s*(\d{4}-\d{2}-\d{2})[（(]含[）)]\s*到\s*(\d{4}-\d{2}-\d{2})[（(]不含[）)]", question)
        if found:
            start, end = found.groups()
            if date.fromisoformat(start) >= date.fromisoformat(end):
                raise ValueError("Question date range must be increasing")
            periods[field_name] = (start, end)
    time_known = not (any(s in q for s in ("时间", "月", "年", "between", "from ")) and not periods)
    child_counts = {"order_items": re.findall(r"至少有\s*(\d+)\s*条商品明细", q),
                    "order_payments": re.findall(r"至少有\s*(\d+)\s*条支付记录", q)}
    return {"status": status, "scope_known": scope_known, "periods": periods,
            "time_known": time_known, "child_counts": {k: int(v[0]) for k, v in child_counts.items() if v}}


@lru_cache(maxsize=128)
def _cardinality(path, size, modified, left, right, left_key, right_key):
    # Cache only metadata measurements, invalidated by the database file stat.
    return check_join_cardinality(left, right, left_key, right_key, Path(path))


class _Analysis:
    def __init__(self, root, result, database_path):
        self.root, self.result = root, result
        self.scopes = list(root.traverse())
        self.by_expression = {id(s.expression): s for s in self.scopes}
        self.database = Path(database_path).resolve() if database_path is not None else None
        self.stat = self.database.stat() if self.database else None

    def source(self, scope, alias):
        while scope:
            if alias in scope.selected_sources:
                return scope.selected_sources[alias][1]
            scope = scope.parent
        return None

    def lineage(self, node, scope, seen=None):
        seen = set() if seen is None else seen
        key = (id(node), id(scope))
        if key in seen:
            return []
        seen = seen | {key}
        rows = [(node, scope)]
        if isinstance(node, exp.Column):
            source = self.source(scope, node.table)
            if isinstance(source, Scope):
                for projection in source.expression.selects:
                    if projection.alias_or_name == node.name:
                        rows += self.lineage(projection, source, seen)
            return rows
        if isinstance(node, exp.Subquery):
            sub = self.by_expression.get(id(node.this))
            if sub:
                for projection in sub.expression.selects:
                    rows += self.lineage(projection, sub, seen)
            return rows
        for child in node.iter_expressions():
            if not isinstance(child, (exp.With, exp.Select)):
                rows += self.lineage(child, scope, seen)
        return rows

    def origins(self, node, scope):
        found = set()
        for expr, owner in self.lineage(node, scope):
            if isinstance(expr, exp.Column):
                source = self.source(owner, expr.table)
                if isinstance(source, exp.Table):
                    found.add((source.name, expr.name))
        return found

    def equivalent_order_key(self, node, scope):
        # v1 intentionally retains its original direct-lineage behavior. The
        # experimental v2 analysis supplies the separately evaluated proof.
        return False

    def measure_cardinality(self, left, right, lk, rk):
        if self.database is None:
            return None
        result = _cardinality(str(self.database), self.stat.st_size, self.stat.st_mtime_ns, left, right, lk, rk)
        if not result.ok:
            self.result.issue("CARDINALITY_UNAVAILABLE", "measured join cardinality", result.error, warning=True)
            return None
        return result.result

    def unique(self, source, key="order_id", seen=None):
        """Prove at-most-one row per key for simple grouped/projected relations."""
        seen = set() if seen is None else seen
        if id(source) in seen:
            return False
        seen = seen | {id(source)}
        if isinstance(source, exp.Table):
            # Only contract parent identities are unique by construction; confirm
            # against actual data when a DB is supplied. Child rows stay many.
            if (source.name, key) not in {("orders", "order_id"), ("customers", "customer_id")}:
                return False
            measured = self.measure_cardinality(source.name, source.name, key, key)
            return measured is not None and measured["left_unique_keys"] == measured["left_rows"]
        if not isinstance(source, Scope):
            return False
        group = source.expression.args.get("group")
        if group:
            origins = [self.origins(g, source) for g in group.expressions]
            has_key = any(o and all(c == key for _, c in o) for o in origins)
            return has_key and all(o and all(c == key or (key == "order_id" and t == "orders") for t, c in o) for o in origins)
        if source.expression.args.get("distinct"):
            origins = [self.origins(p, source) for p in source.expression.selects]
            if len(origins) == 1 and all(c == key for _, c in origins[0]):
                return True
        relations = list(source.selected_sources.values())
        if len(relations) == 1:
            return self.unique(relations[0][1], key, seen)
        if relations and self.unique(relations[0][1], key, seen):
            joins = source.expression.args.get("joins", [])
            if len(joins) != len(relations) - 1:
                return False
            for join in joins:
                if join.side in {"RIGHT", "FULL"}:
                    return False
                alias = join.this.alias_or_name
                right = self.source(source, alias)
                keys = [c.name for atom in _atoms(join.args.get("on")) if isinstance(atom, exp.EQ)
                        for c in (atom.this, atom.expression) if isinstance(c, exp.Column) and c.table == alias]
                if not any(self.unique(right, k, seen) for k in keys):
                    return False
            return True
        return False

    def contexts(self, projection, scope):
        """Follow only live sources and binding membership/correlated filters.

        Unused CTEs and sibling scalar projections cannot supply missing scopes.
        Optional join branches cannot impose a filter on the preserved rows.
        """
        contexts, seen = [], set()

        def visit(s, output):
            if id(s) in seen:
                return
            seen.add(id(s)); contexts.append(s)
            optional = {j.this.alias_or_name for j in s.expression.args.get("joins", []) if j.side.upper() == "LEFT"}
            for alias, (_, source) in s.selected_sources.items():
                if isinstance(source, Scope) and alias not in optional:
                    visit(source, None)
            # The scalar output subquery is metric-specific.
            if output is not None:
                for n, _ in self.lineage(output, s):
                    if isinstance(n, exp.Subquery) and id(n.this) in self.by_expression:
                        visit(self.by_expression[id(n.this)], None)
            for atom in _atoms(s.expression.args.get("where")) + _atoms(s.expression.args.get("having")):
                if isinstance(atom, exp.In) and atom.args.get("query"):
                    query = atom.args["query"]
                    sub = self.by_expression.get(id(query.this))
                    if sub and len(sub.expression.selects) == 1:
                        left = self.origins(atom.this, s)
                        right = self.origins(sub.expression.selects[0], sub)
                        if left and right and {c for _, c in left} == {c for _, c in right} == {"order_id"}:
                            visit(sub, None)
                elif isinstance(atom, exp.Exists):
                    sub = self.by_expression.get(id(atom.this))
                    if sub and sub.external_columns:
                        visit(sub, None)
        visit(scope, projection)
        return contexts

    def predicates(self, contexts, projection, scope):
        predicates = []
        for owner in contexts:
            for key in ("where", "having"):
                clause = owner.expression.args.get(key)
                if clause and any(isinstance(n, (exp.Or, exp.Not)) for n in clause.walk()):
                    self.result.issue("UNSUPPORTED_BOOLEAN_PREDICATE", "conjunctive filters", clause.sql(), warning=True)
                predicates += [(a, owner) for a in _atoms(clause)]
            for join in owner.expression.args.get("joins", []):
                if not join.side:
                    predicates += [(a, owner) for a in _atoms(join.args.get("on"))]
        # Conditional sums/counts can scope one metric without scoping siblings.
        for node, owner in self.lineage(projection, scope):
            if isinstance(node, exp.Case) and len(node.args.get("ifs", [])) == 1:
                branch = node.args["ifs"][0]
                default = node.args.get("default")
                if default is None or isinstance(default, exp.Null) or _literal(default) == "0":
                    predicates += [(a, owner) for a in _atoms(branch.this)]
            elif isinstance(node, exp.Filter):
                predicates += [(a, owner) for a in _atoms(node.expression)]
        return predicates

    def join_observations(self):
        observations = []
        for scope in self.scopes:
            for join in scope.expression.args.get("joins", []):
                for atom in _atoms(join.args.get("on")):
                    if not isinstance(atom, exp.EQ):
                        continue
                    left, right = self.origins(atom.this, scope), self.origins(atom.expression, scope)
                    if len(left) != 1 or len(right) != 1:
                        continue
                    (lt, lk), (rt, rk) = next(iter(left)), next(iter(right))
                    record = {"sql": join.sql(dialect="duckdb"), "left": [lt, lk], "right": [rt, rk],
                              "join_type": join.side or join.kind or "INNER"}
                    measured = self.measure_cardinality(lt, rt, lk, rk)
                    if measured:
                        record["cardinality"] = measured
                    observations.append(record)
        return observations


def _check_aggregation(a, projection, scope, rule, metric):
    lineage = a.lineage(projection, scope)
    aggregates = [(n, s) for n, s in lineage if isinstance(n, exp.AggFunc)]
    origins = a.origins(projection, scope)
    kind = rule["type"]
    expected_origin = (rule["table"], rule.get("column", rule.get("key")))
    if not aggregates:
        a.result.issue("UNSUPPORTED_AGGREGATION_FORM", "aggregate with traceable lineage", projection.sql(), metric, warning=True)
        return
    outer, owner = aggregates[0]
    distinct = isinstance(outer.this, exp.Distinct)
    if kind in {"count_grain", "identity"}:
        safe_distinct = isinstance(outer, exp.Count) and distinct and len(outer.this.expressions) == 1 and expected_origin in origins
        if kind == "count_grain":
            if isinstance(outer, exp.Count) and distinct and len(outer.this.expressions) == 1:
                safe_distinct |= a.equivalent_order_key(outer.this.expressions[0], owner)
            # COUNT(*) over a proven order relation is an equivalent safe form.
            safe_input = isinstance(outer.this, exp.Star) or (isinstance(outer.this, exp.Column) and expected_origin in a.origins(outer.this, owner))
            safe_rows = isinstance(outer, exp.Count) and safe_input and a.unique(owner)
            if not safe_distinct and not safe_rows:
                a.result.issue("GRAIN_MISMATCH", "distinct orders.order_id or one row per order", outer.sql(), metric)
        else:
            sources = list(owner.selected_sources.values())
            safe_rows = isinstance(outer, exp.Count) and isinstance(outer.this, exp.Star) and len(sources) == 1 and a.unique(sources[0][1], rule["column"])
            if not safe_distinct and not safe_rows:
                a.result.issue("IDENTITY_SEMANTICS_MISMATCH", "COUNT(DISTINCT customers.customer_unique_id) or one row per identity", outer.sql(), metric)
    elif kind == "sum_value":
        if not isinstance(outer, exp.Sum) or distinct or expected_origin not in origins:
            a.result.issue("AGGREGATION_SEMANTICS_MISMATCH", f"SUM({'.'.join(expected_origin)})", outer.sql(), metric)
    elif kind == "mean_order_total":
        if isinstance(outer, exp.Avg):
            inputs = [(n, s) for n, s in a.lineage(outer.this, owner) if isinstance(n, exp.Sum)]
            safe = any(expected_origin in a.origins(n, s) and a.unique(s, rule["group_by"]) for n, s in inputs)
            if not safe:
                a.result.issue("AGGREGATION_GRAIN_MISMATCH", "AVG over SUM(payment_value) grouped by order_id", outer.sql(), metric)
        else:
            # SUM(all payment rows) / COUNT(DISTINCT paying order_id).
            divs = [(n, s) for n, s in lineage if isinstance(n, exp.Div)]
            safe = False
            for div, ds in divs:
                nums = [n for n, _ in a.lineage(div.this, ds) if isinstance(n, exp.Sum)]
                dens = [(n, s) for n, s in a.lineage(div.expression, ds) if isinstance(n, exp.Count)]
                safe |= bool(nums) and any(isinstance(n.this, exp.Distinct) and (rule["table"], rule["group_by"]) in a.origins(n, s) for n, s in dens)
            if not safe:
                a.result.issue("UNSUPPORTED_AGGREGATION_FORM", "order-level mean or paying-order ratio", projection.sql(), metric, warning=True)


def _check_scope(a, projection, scope, contexts, constraints, metric):
    predicates = a.predicates(contexts, projection, scope)
    statuses, dates = [], {}
    for atom, owner in predicates:
        if isinstance(atom, (exp.EQ, exp.GTE, exp.GT, exp.LT, exp.LTE)):
            left, right = atom.this, atom.expression
            literal = _literal(right)
            operator = atom.key
            if literal is None and _literal(left) is not None:
                left, literal = right, _literal(left)
                operator = {"gte": "lte", "gt": "lt", "lte": "gte", "lt": "gt", "eq": "eq"}[operator]
            if literal is None:
                continue
            origins = a.origins(left, owner)
            if ("orders", "order_status") in origins and isinstance(atom, exp.EQ):
                statuses.append(literal)
            for table, col in origins:
                if table == "orders" and col in {"order_purchase_timestamp", "order_delivered_customer_date", "order_approved_at"}:
                    dates.setdefault(col, []).append((operator, literal))
        elif isinstance(atom, exp.In) and not atom.args.get("query") and ("orders", "order_status") in a.origins(atom.this, owner):
            literals = [_literal(n) for n in atom.expressions]
            if all(v is not None for v in literals):
                statuses.extend(literals)
        elif isinstance(atom, exp.Between):
            for table, col in a.origins(atom.this, owner):
                if table == "orders":
                    dates.setdefault(col, []).extend([("gte", _literal(atom.args["low"])), ("lte", _literal(atom.args["high"]))])
    ambiguous = any(w["code"] == "UNSUPPORTED_BOOLEAN_PREDICATE" for w in a.result.warnings)
    status = constraints["status"]
    if not constraints["scope_known"]:
        a.result.issue("UNPARSED_SCOPE_OVERRIDE", "supported explicit status expression", "scope not inferred", metric, warning=True)
    elif not ambiguous:
        if status == "all" and statuses:
            a.result.issue("UNEXPECTED_STATUS_SCOPE", "all order statuses", statuses, metric)
        elif status != "all" and status not in statuses:
            a.result.issue("MISSING_REQUIRED_SCOPE", status, statuses, metric)
        elif status != "all" and any(s != status for s in statuses):
            a.result.issue("STATUS_SCOPE_MISMATCH", status, statuses, metric)
    if not constraints["time_known"]:
        a.result.issue("UNPARSED_TIME_CONSTRAINT", "supported half-open purchase/delivery range", "time constraint not inferred", metric, warning=True)
    if not ambiguous:
        for col, (start, end) in constraints["periods"].items():
            found = dates.get(col, [])
            if not found:
                code = "TIME_FIELD_MISMATCH" if col == "order_purchase_timestamp" and dates else "MISSING_REQUIRED_TIME_FILTER"
                a.result.issue(code, {"field": col, "gte": start, "lt": end}, dates, metric)
            elif ("gte", _time_value(start)) not in [(op, _time_value(v)) for op, v in found] or ("lt", _time_value(end)) not in [(op, _time_value(v)) for op, v in found]:
                a.result.issue("TIME_RANGE_MISMATCH", {"field": col, "gte": start, "lt": end}, found, metric)
    return {"status_predicates": statuses, "time_predicates": dates, "expected": constraints}


def _check_child_grain(a, contexts, constraints, metric):
    if not constraints["child_counts"]:
        return
    for scope in contexts:
        group, having = scope.expression.args.get("group"), scope.expression.args.get("having")
        if not group or not having:
            continue
        grouped = set().union(*(a.origins(g, scope) for g in group.expressions))
        if ("orders", "order_id") not in grouped:
            continue
        sources = list(scope.selected_sources.values())
        unique_input = len(sources) == 1 and a.unique(sources[0][1])
        for atom in _atoms(having):
            if not isinstance(atom, (exp.GTE, exp.GT)):
                continue
            count, threshold = _unwrapped(atom.this), _literal(atom.expression)
            if not isinstance(count, exp.Count) or threshold is None:
                continue
            too_many = float(threshold) > 1 if isinstance(atom, exp.GTE) else float(threshold) >= 1
            distinct_parent = isinstance(count.this, exp.Distinct) and a.origins(count, scope) == {("orders", "order_id")}
            if too_many and (unique_input or distinct_parent):
                a.result.issue("CHILD_ROW_CONDITION_ON_PARENT_GRAIN", constraints["child_counts"], having.sql(), metric)


def _check_fanout(a, projection, scope, metric):
    for agg, owner in a.lineage(projection, scope):
        if not isinstance(agg, (exp.Sum, exp.Avg)):
            continue
        value_aliases = {c.table for c in agg.find_all(exp.Column) if a.source(owner, c.table) is not None}
        # Join multiplication propagates through an order parent as well as a
        # direct item/payment join. Build the actual order-key equality graph.
        graph = {}
        for join in owner.expression.args.get("joins", []):
            for atom in _atoms(join.args.get("on")):
                if isinstance(atom, exp.EQ) and isinstance(atom.this, exp.Column) and isinstance(atom.expression, exp.Column):
                    left, right = atom.this, atom.expression
                    lo, ro = a.origins(left, owner), a.origins(right, owner)
                    if lo and ro and all(c == "order_id" for _, c in lo | ro):
                        graph.setdefault((left.table, left.name), set()).add((right.table, right.name))
                        graph.setdefault((right.table, right.name), set()).add((left.table, left.name))
        for start in [key for key in graph if key[0] in value_aliases]:
            pending, reached = [start], set()
            while pending:
                current = pending.pop()
                if current in reached:
                    continue
                reached.add(current); pending.extend(graph.get(current, ()))
            target = exp.column(start[1], table=start[0])
            target_origins = a.origins(target, owner)
            for alias, key in reached - {start}:
                if alias in value_aliases or a.unique(a.source(owner, alias), key):
                    continue
                origins = a.origins(exp.column(key, table=alias), owner)
                if len(target_origins) == 1 and len(origins) == 1:
                    (tt, tk), (ot, ok) = next(iter(target_origins)), next(iter(origins))
                    measured = a.measure_cardinality(tt, ot, tk, ok)
                    if measured and measured["multiplication_risk"]:
                        a.result.issue("JOIN_FANOUT_RISK", "at most one joined row per measure key",
                                       {"aggregate": agg.sql(), "measure_alias": start[0], "multiplying_alias": alias,
                                        "relationship": measured["relationship"]}, metric)
        for join in owner.expression.args.get("joins", []):
            for atom in _atoms(join.args.get("on")):
                if not isinstance(atom, exp.EQ) or not isinstance(atom.this, exp.Column) or not isinstance(atom.expression, exp.Column):
                    continue
                for target, other in ((atom.this, atom.expression), (atom.expression, atom.this)):
                    if target.table not in value_aliases or other.table == target.table:
                        continue
                    other_source = a.source(owner, other.table)
                    if a.unique(other_source, other.name):
                        continue
                    origins = a.origins(other, owner)
                    target_origins = a.origins(target, owner)
                    if len(origins) == 1 and len(target_origins) == 1:
                        (ot, ok), (tt, tk) = next(iter(origins)), next(iter(target_origins))
                        measured = a.measure_cardinality(tt, ot, tk, ok)
                        if measured and measured["multiplication_risk"]:
                            a.result.issue("JOIN_FANOUT_RISK", "at most one joined row per measure key", {"aggregate": agg.sql(), "join": atom.sql(), "relationship": measured["relationship"]}, metric)


def verify_sql_semantics(question: str, sql: str, resolved_metrics: list,
                         schemas: list | dict, database_path: Path | None = None, *,
                         _analysis_factory=_Analysis) -> SemanticVerificationResult:
    result = SemanticVerificationResult()
    try:
        expressions = sqlglot.parse(sql, read="duckdb")
        if len(expressions) != 1 or not isinstance(expressions[0], exp.Select):
            result.issue("UNSUPPORTED_QUERY_SHAPE", "single SELECT / nonrecursive WITH SELECT", "non-SELECT or multiple statements", warning=True)
            return result.finish()
        expression = expressions[0]
        # DuckDB identifiers, including quoted identifiers, are case-insensitive.
        for identifier in expression.find_all(exp.Identifier):
            identifier.set("this", identifier.this.lower())
        unsupported = [n.key for n in expression.walk() if isinstance(n, (exp.Window, exp.Union, exp.Intersect, exp.Except, exp.Lateral))]
        if expression.args.get("with_") and expression.args["with_"].args.get("recursive"):
            unsupported.append("recursive_cte")
        if unsupported:
            result.issue("UNSUPPORTED_QUERY_SHAPE", "acyclic scalar aggregate SELECT", sorted(set(unsupported)), warning=True)
            return result.finish()
        schema = schemas if isinstance(schemas, dict) else {s["table"]: {c["name"]: c["type"] for c in s["columns"]} for s in schemas}
        if database_path is not None:
            # Metadata only. No EXPLAIN or execution of the generated SQL.
            with read_only_connection(database_path) as con:
                schema = {}
                for table, name, dtype in con.execute("SELECT table_name, column_name, data_type FROM information_schema.columns WHERE table_schema='main'").fetchall():
                    if table in ALLOWED_TABLES:
                        schema.setdefault(table, {})[name] = dtype
        raw_scope = build_scope(expression)
        tables = sorted({source.name for s in raw_scope.traverse() for _, source in s.selected_sources.values() if isinstance(source, exp.Table)})
        result.observed_semantics = {"tables": tables, "parser": f"sqlglot {sqlglot.__version__}", "dialect": "duckdb"}
        for scope in raw_scope.traverse():
            for _, source in scope.selected_sources.values():
                if isinstance(source, exp.Table) and (source.name not in ALLOWED_TABLES or source.name not in schema or source.db or source.catalog or not isinstance(source.this, exp.Identifier)):
                    result.issue("INVALID_TABLE_REFERENCE", "existing allowed unqualified table", source.sql())
        if result.violations:
            return result.finish()
        try:
            expression = qualify(expression, dialect="duckdb", schema=schema, identify=False)
        except SqlglotError as error:
            result.issue("INVALID_COLUMN_OR_ALIAS_REFERENCE", "unambiguous existing column in visible scope", str(error))
            return result.finish()
        root = build_scope(expression)
        analysis = _analysis_factory(root, result, database_path)
        if not resolved_metrics:
            result.issue("MISSING_METRIC_CONTRACT", "at least one resolved metric", [], warning=True)
        if database_path is None:
            result.issue("CARDINALITY_UNAVAILABLE", "database-backed join/uniqueness checks", "schema-only verification", warning=True)
        joins = analysis.join_observations()
        result.observed_semantics.update(
            columns=sorted({f"{c.table}.{c.name}" for c in expression.find_all(exp.Column)}),
            aggregations=sorted({n.sql() for n in expression.find_all(exp.AggFunc)}), joins=joins,
            group_by=[s.expression.args["group"].sql() for s in analysis.scopes if s.expression.args.get("group")],
            metrics={},
        )
        for metric in resolved_metrics:
            metric_id = metric if isinstance(metric, str) else metric["metric_id"]
            rules = machine_rules(metric_id)
            if not rules:
                result.issue("UNSUPPORTED_METRIC_CONTRACT", "one of the six supported metrics", metric_id, metric_id, warning=True)
                continue
            projections = [p for p in expression.selects if p.alias_or_name == metric_id]
            if len(projections) != 1:
                result.issue("METRIC_OUTPUT_MISMATCH", f"one output named {metric_id}", [p.alias_or_name for p in expression.selects], metric_id)
                continue
            projection = projections[0]
            contexts = analysis.contexts(projection, root)
            constraints = _question_constraints(question, rules)
            for rule in rules:
                if rule["type"] in {"count_grain", "sum_value", "mean_order_total", "identity"}:
                    _check_aggregation(analysis, projection, root, rule, metric_id)
                if rule["type"] == "identity":
                    expected = {tuple(x) for x in rule["join"]}
                    equalities = [(n, s) for s in contexts for n in s.walk() if isinstance(n, exp.EQ)]
                    if not any(analysis.origins(n.this, s) | analysis.origins(n.expression, s) == expected for n, s in equalities):
                        result.issue("IDENTITY_JOIN_MISMATCH", rule["join"], "required identity link not found", metric_id)
                elif rule["type"] == "time_scope":
                    observed = _check_scope(analysis, projection, root, contexts, constraints, metric_id)
                    result.observed_semantics["metrics"][metric_id] = observed
                elif rule["type"] == "child_row_eligibility":
                    _check_child_grain(analysis, contexts, constraints, metric_id)
                elif rule["type"] == "join_fanout":
                    _check_fanout(analysis, projection, root, metric_id)
        return result.finish()
    except (SqlglotError, ValueError, KeyError, TypeError, OSError, RecursionError) as error:
        result.issue("VERIFIER_UNSUPPORTED_OR_ERROR", "supported schema/query/question", str(error), warning=True)
        return result.finish()
