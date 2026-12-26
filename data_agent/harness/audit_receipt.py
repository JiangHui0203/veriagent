"""Deterministic audit receipts. All SQL evidence comes from sqlglot and DuckDB."""
from __future__ import annotations

import html
import json

import duckdb
from sqlglot import exp
from sqlglot.errors import SqlglotError
from sqlglot.optimizer.scope import Scope, traverse_scope

from ...core.ids import new_receipt_id
from ..tools.metric_rules import machine_rules
from .database import EvidenceDB, parse_query
from .probes import count_probes

ERRORS = (ValueError, SqlglotError, duckdb.Error, TimeoutError)


def sql(node):
    return node.sql(dialect="duckdb")


def context(node):
    """Describe the enclosing query block and its consuming projection, if any."""
    parts = []
    while node.parent is not None:
        parent = node.parent
        if isinstance(parent, exp.CTE):
            parts.append("CTE " + parent.alias)
        elif isinstance(parent, exp.Subquery):
            parts.append("子查询 " + parent.alias)
        elif isinstance(parent, exp.Select) and node in parent.expressions:
            parts.append("指标 " + (node.alias_or_name or sql(node)))
        elif isinstance(parent, exp.SetOperation):
            parts.append("左支" if node is parent.this else "右支")
        node = parent
    return " / ".join(["主查询", *(p.rstrip() for p in reversed(parts))])


def time_bounds(predicate, temporal):
    # Only combine conjuncts. Keep OR, NOT, casts and computed endpoints verbatim.
    ranges = {}
    for term in predicate.flatten() if isinstance(predicate, exp.And) else [predicate]:
        if isinstance(term, exp.Between):
            sides = [(term.this, ">=", term.args["low"]), (term.this, "<=", term.args["high"])]
        elif type(term) in (exp.LT, exp.LTE, exp.GT, exp.GTE, exp.EQ):
            op = {exp.LT: "<", exp.LTE: "<=", exp.GT: ">", exp.GTE: ">=", exp.EQ: "="}[type(term)]
            left, right = term.this, term.expression
            if not left.find(exp.Column) and right.find(exp.Column):
                left, right = right, left
                op = {"<": ">", "<=": ">=", ">": "<", ">=": "<=", "=": "="}[op]
            sides = [(left, op, right)]
        else:
            continue
        for field, op, bound in sides:
            if any(c.name.lower() in temporal for c in field.find_all(exp.Column)):
                ranges.setdefault(sql(field), []).append({"op": op, "value": sql(bound)})
    return ranges


def intervals(bounds):
    """Render single-sided and paired bounds; retain all terms for repeated bounds."""
    values = []
    for field, terms in bounds.items():
        lower = [v for v in terms if v["op"] in (">", ">=", "=")]
        upper = [v for v in terms if v["op"] in ("<", "<=", "=")]
        if len(lower) > 1 or len(upper) > 1:
            continue
        lo = lower[0] if lower else None
        hi = upper[0] if upper else None
        values.append({"field": field, "lower": lo["value"] if lo else None,
                       "lower_inclusive": bool(lo and lo["op"] != ">"),
                       "upper": hi["value"] if hi else None, "upper_inclusive": bool(hi and hi["op"] != "<")})
    return values


def active_scopes(tree):
    scopes = traverse_scope(tree)
    keep = set()
    stack = scopes[-1:]
    while stack:
        scope = stack.pop()
        if scope in keep:
            continue
        keep.add(scope)
        stack.extend(scope.subquery_scopes)
        stack.extend(scope.set_operation_scopes)
        stack.extend(src for _, src in scope.selected_sources.values() if isinstance(src, Scope))
    return [s for s in scopes if s in keep]


def conditions(tree, temporal, blocks):
    records = []
    for node in tree.walk():
        if isinstance(node, exp.Where):
            if isinstance(node.parent, exp.Filter):
                kind = "FILTER"
            elif node.parent is tree:
                kind = "全局 WHERE"
            else:
                kind = "查询块 WHERE"
            predicate = node.this
        elif isinstance(node, exp.If):
            kind, predicate = "CASE/IF", node.this
            if isinstance(node.parent, exp.Case) and node.parent.this is not None:
                predicate = node.parent.this.copy().eq(predicate.copy())
        elif isinstance(node, (exp.Having, exp.Qualify)):
            kind, predicate = node.key.upper(), node.this
        elif isinstance(node, exp.Join) and node.args.get("on"):
            kind, predicate = "JOIN ON", node.args["on"]
        else:
            continue
        if id(node.find_ancestor(exp.Select)) not in blocks:
            continue
        bounds = time_bounds(predicate, temporal)
        records.append({"scope": context(node), "kind": kind, "predicate": sql(predicate),
                        "time_bounds": bounds, "intervals": intervals(bounds)})
    return records


def visible_query(block, probe):
    """Recreate lexical WITH bindings outside an isolated CTE/filter probe."""
    node = block
    while node.parent is not None:
        parent = node.parent
        if isinstance(parent, exp.With):
            prefix = parent.expressions[:parent.expressions.index(node)]
            if parent.args.get("recursive"):
                raise ValueError("Recursive intermediate probe omitted")
            if prefix:
                wrapper = exp.select("*").from_(probe.subquery("_probe"))
                wrapper.set("with_", exp.With(expressions=[c.copy() for c in prefix]))
                probe = wrapper
        elif isinstance(parent, exp.Query) and parent.args.get("with_") and not isinstance(node, exp.With):
            wrapper = exp.select("*").from_(probe.subquery("_probe"))
            wrapper.set("with_", parent.args["with_"].copy())
            probe = wrapper
        node = parent
    return sql(probe)


def group_keys(source):
    if not isinstance(source, Scope) or not isinstance(source.expression, exp.Select):
        return []
    select = source.expression
    group = select.args.get("group")
    if group and group.expressions and not any(group.args.get(k) for k in ("rollup", "cube", "grouping_sets")):
        keys = []
        for term in group.expressions:
            output = next((p.alias_or_name for p in select.expressions
                           if (p.this if isinstance(p, exp.Alias) else p) == term), None)
            if not output:
                return []
            if source.outer_columns:
                output = dict(zip(select.named_selects, source.outer_columns)).get(output, output)
            keys.append(output)
        return keys

    # Also recognize `SELECT DISTINCT col1 [, col2 ...]` (without DISTINCT ON / windows) as unique keys.
    distinct = select.args.get("distinct")
    if distinct is not None and not distinct.args.get("on") and select.expressions:
        keys = []
        for proj in select.expressions:
            inner = proj.this if isinstance(proj, exp.Alias) else proj
            if isinstance(inner, (exp.Star, exp.Window)) or list(inner.find_all(exp.Window)):
                return []
            output = proj.alias_or_name
            if not output:
                return []
            if source.outer_columns:
                output = dict(zip(select.named_selects, source.outer_columns)).get(output, output)
            keys.append(output)
        return keys
    return []


def join_shapes(scope, detail_tables):
    """Report grain for relations actually consumed by this join block."""
    select = scope.expression
    if not isinstance(select, exp.Select) or not select.args.get("joins"):
        return []
    inputs = {}
    detail_inputs = set()
    for name, (_, source) in scope.selected_sources.items():
        physical = {source.name} if isinstance(source, exp.Table) else {
            table.name for inner in active_scopes(source.expression) for _, table in inner.selected_sources.values()
            if isinstance(table, exp.Table)}
        if physical.intersection(detail_tables):
            detail_inputs.add(name)
        inputs[name] = {"source": source.name if isinstance(source, exp.Table) else context(source.expression),
                        "group_keys": group_keys(source)}
    joins = []
    left = [select.args["from_"].this.alias_or_name] if select.args.get("from_") else []
    for join in select.args["joins"]:
        right = join.this.alias_or_name
        keys = {name: set() for name in [*left, right]}
        for col in join.args.get("using") or []:
            keys[right].add(col.name)
            if len(left) == 1:
                keys[left[0]].add(col.name)
        on = join.args.get("on")
        for term in on.flatten() if isinstance(on, exp.And) else [on]:
            if isinstance(term, exp.EQ):
                a, b = term.this, term.expression
                if (isinstance(a, exp.Column) and isinstance(b, exp.Column) and a.table != b.table
                        and right in (a.table, b.table) and a.table in keys and b.table in keys):
                    keys[a.table].add(a.name)
                    keys[b.table].add(b.name)
        protected = [name for name, cols in keys.items() if inputs.get(name, {}).get("group_keys")
                     and set(inputs[name]["group_keys"]).issubset(cols)]
        joins.append({"right": right, "type": " ".join(x for x in (join.side, join.kind, "JOIN") if x), "on": sql(on) if on else
                      ", ".join(sql(c) for c in join.args.get("using") or []),
                      "grouped_on_join_key": protected})
        left.append(right)
    protected = {name for j in joins for name in j["grouped_on_join_key"]}
    if len(detail_inputs) >= 2:
        status = "全部明细输入已按关联键预聚合" if detail_inputs <= protected else "存在未证明已按键预聚合的明细输入"
    elif len(protected) >= 2:
        status = "识别到多个按关联键预聚合的输入"
    else:
        status = "未识别到多个已知明细输入"
    return [{"scope": context(select), "inputs": inputs, "joins": joins, "detail_inputs": sorted(detail_inputs),
             "assessment": status}]


def inspect_ast(tree, db, metric_ids=(), *, detail_tables=None):
    temporal = {c.lower() for cols in db.schema.values() for c, t in cols.items()
                if t == "DATE" or t.startswith("TIMESTAMP")}
    scopes = active_scopes(tree)
    blocks = {id(s.expression) for s in scopes}
    details = {t for mid in metric_ids for rule in machine_rules(mid)
               if rule["type"] == "join_fanout" for t in rule["child_tables"]}
    if detail_tables:
        details.update(detail_tables)
    tables = sorted({source.name for scope in scopes for _, source in scope.selected_sources.values()
                     if isinstance(source, exp.Table)})
    return {"tables": tables, "conditions": conditions(tree, temporal, blocks),
            "time_columns": sorted({sql(c) for c in tree.find_all(exp.Column) if c.name.lower() in temporal
                                    and id(c.find_ancestor(exp.Select)) in blocks}),
            "projections": {context(s.expression): [sql(p) for p in s.expression.expressions]
                            for s in scopes if isinstance(s.expression, exp.Select)},
            "join_grain": [j for s in scopes for j in join_shapes(s, details)]}


def intermediate_counts(tree, db, max_probes=12):
    probes = []
    for scope in active_scopes(tree):
        block = scope.expression
        if len(probes) >= max_probes:
            break
        try:
            if isinstance(block.parent, exp.CTE):
                probes.append({"stage": context(block), "query": visible_query(block, block.copy())})
            if isinstance(block, exp.Select) and block.args.get("where"):
                # Count input after FROM/JOIN/WHERE, before grouping, projection and LIMIT.
                probe = exp.select("1")
                for k in ("with_", "from_", "joins", "where"):
                    v = block.args.get(k)
                    if v:
                        probe.set(k, [x.copy() for x in v] if isinstance(v, list) else v.copy())
                probes.append({"stage": context(block) + " · WHERE 后", "query": visible_query(block, probe)})
        except ERRORS as exc:
            probes.append({"stage": context(block), "error": str(exc)})
    probes = probes[:max_probes]
    pending = [p for p in probes if "query" in p]
    counts = count_probes(db.path, [p.pop("query") for p in pending], db.timeout)
    for entry, count in zip(pending, counts, strict=True):
        entry.update(count)
    return probes


def branch_summary(candidate, db, *, detail_tables=None):
    query = candidate.get("sql")
    ast = {}
    if query:
        try:
            ast = inspect_ast(parse_query(query), db, candidate.get("metric_ids", []), detail_tables=detail_tables)
        except ERRORS as exc:
            ast = {"error": str(exc)}
    return {"sample": candidate["sample"], "sql": query, "result": candidate.get("result"),
            "error": candidate.get("error"), "gap": candidate.get("gap"), "ast": ast}


def signatures(ast):
    terms = {f"{c['scope']} · {c['kind']} · {c['predicate']}" for c in ast.get("conditions", [])}
    for label, projections in ast.get("projections", {}).items():
        terms.update(f"{label} · SELECT · {p}" for p in projections)
    for shape in ast.get("join_grain", []):
        terms.update(f"{shape['scope']} · {j['type']} {j['right']} · {j['on']}" for j in shape["joins"])
    terms.update("FROM " + t for t in ast.get("tables", []))
    return terms


def build_receipt(
    candidate,
    db: EvidenceDB,
    *,
    decision,
    votes,
    total,
    alternatives=(),
    detail_tables=None,
    receipt_id=None,
    run_id=None,
    trace_id=None,
    task_id=None,
    versions=None,
    candidates_summary=None,
    checks=None,
):
    query = candidate.get("sql")
    scope = {}
    counts = []
    parsed = None
    if query:
        try:
            tree = parse_query(query)
            parsed = True
            scope = inspect_ast(tree, db, candidate.get("metric_ids", []), detail_tables=detail_tables)
            counts = intermediate_counts(tree, db)
        except ERRORS as exc:
            parsed = parsed is True
            scope["error"] = str(exc)
    branches = [branch_summary(c, db, detail_tables=detail_tables) for c in alternatives[:2]]
    if len(branches) == 2:
        a, b = [signatures(c["ast"]) for c in branches]
        for branch, delta in zip(branches, (a - b, b - a)):
            branch["distinct_terms"] = sorted(delta)
    result = candidate.get("result")
    receipt = {
        "receipt_id": receipt_id or new_receipt_id(),
        "parsed": parsed,
        "scope": scope,
        "cardinality": {
            "main_rows": result["returned_rows"] if result else None,
            "execution_error": candidate.get("execution_error"),
            "probes": counts,
        },
        "confidence": {
            "decision": decision,
            "votes": votes,
            "total": total,
            "repairs": candidate.get("repairs", 0),
            "branches": branches,
            "gap_evidence": candidate.get("gap"),
            "error": candidate.get("error"),
        },
        "reproduce": {
            "sql": query,
            "metric_ids": candidate.get("metric_ids", []),
            "database": db.path.name,
            "coverage": db.coverage(scope.get("tables") or None),
        },
        "result": result,
    }
    if run_id is not None:
        receipt["run_id"] = run_id
    if trace_id is not None:
        receipt["trace_id"] = trace_id
    if task_id is not None:
        receipt["task_id"] = task_id
    if versions is not None:
        receipt["versions"] = versions
    if candidates_summary is not None:
        receipt["candidates_summary"] = candidates_summary
    if checks is not None:
        receipt["checks"] = checks
    return receipt


def render_json(receipt):
    return json.dumps(receipt, ensure_ascii=False, indent=2, allow_nan=False)


def inline(value):
    return json.dumps(value, ensure_ascii=False)


def cell(value):
    return "<code>" + html.escape(value).replace("|", "&#124;").replace("\n", "<br>") + "</code>"


def render_markdown(r):
    s, b, c, path = (r[k] for k in ("scope", "cardinality", "confidence", "reproduce"))
    lines = ["#### 口径与范围", "", "物理表 " + (", ".join(s.get("tables", [])) or "—"),
             "", "时间列 " + (", ".join(s.get("time_columns", [])) or "—"), ""]
    for row in s.get("conditions", []):
        lines.append(f"- {row['scope']} · {row['kind']}　`{row['predicate']}`")
        for interval in row["intervals"]:
            left = "[" if interval["lower_inclusive"] else "("
            right = "]" if interval["upper_inclusive"] else ")"
            lines.append(f"  - `{interval['field']}`　`{left}{interval['lower'] or '−∞'}, "
                         f"{interval['upper'] or '+∞'}{right}`")
    if s.get("error"):
        lines.append(s["error"])
    lines += ["", "#### 防放大与中间基数", "", f"主查询返回行数　{b['main_rows']}", ""]
    for shape in s.get("join_grain", []):
        lines.append(f"- {shape['scope']}　{shape['assessment']}")
        for j in shape["joins"]:
            protected = ", ".join(j["grouped_on_join_key"]) or "未识别到按本次关联键预聚合的输入"
            lines.append(f"- {shape['scope']} 关联 `{j['right']}`（`{j['on']}`）。按键预聚合　{protected}")
    for probe in b["probes"]:
        lines.append(f"- {probe['stage']}　{probe.get('rows', probe.get('error'))}")
    lines += ["", "#### 置信度与分支分歧", "",
              f"{c['decision']} · 一致票 {c['votes']}/{c['total']} · 代表分支 SQL 修复 {c['repairs']} 次", ""]
    if c["gap_evidence"] or c["error"]:
        lines.append(inline(c["gap_evidence"] or c["error"]))
    if c["decision"] == "NEEDS_HUMAN_REVIEW" and len(c["branches"]) < 2:
        lines.append("本题只有一个可展示的分支，缺少第二个独立结果。")
        lines.append("")
    if c["branches"]:
        branches = c["branches"]
        lines += ["| 证据 | " + " | ".join(f"候选 {v['sample']}" for v in branches) + " |",
                  "|---|" + "---|" * len(branches)]
        for key, label in (("distinct_terms", "独有 AST 条件与投影"), ("result", "DuckDB 实算"),
                           ("sql", "SQL"), ("error", "错误"), ("gap", "拒答依据")):
            lines.append("| " + label + " | " + " | ".join(cell(v[key] if isinstance(v.get(key), str)
                         else inline(v.get(key))) for v in branches) + " |")
    lines += ["", "#### 可复现路径", "", "指标 ID　" + ", ".join(path["metric_ids"]),
              "", f"数据库　`{path['database']}`", ""]
    for field, extent in path["coverage"].items():
        lines.append(f"- `{field}`　{inline(extent)}")
    if path["sql"]:
        lines += ["", "```sql", path["sql"], "```"]
    if r["result"]:
        lines += ["", "DuckDB 实算（前两行）", "", "```json",
                  inline({"columns": r["result"]["columns"], "rows": r["result"]["rows"][:2]}), "```"]
    return "\n".join(lines) + "\n"
