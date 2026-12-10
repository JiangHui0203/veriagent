"""Offline proof for one bounded order-qualification / payment-sum contract.

All predicates on the live result path must be accounted for. An unrecognised
query is not proof that a qualification is absent. Candidate SQL is never run.
"""

from __future__ import annotations

from datetime import datetime
import re

import duckdb
import sqlglot
from sqlglot import exp

from ..db import read_only_connection
from .sql_semantic_verifier import SemanticVerificationResult
from . import sql_semantic_verifier_v2 as previous

VERSION = "olist_payment_qualification_v1_1"
METRIC = "payment_value"
_DATE = r"\d{4}-\d{2}-\d{2}(?:[ T]\d{2}:\d{2}:\d{2})?"
_QUESTION = re.compile(
    rf"购买时间从\s*(?P<start>{_DATE})\s*[(（]含[)）]\s*到\s*(?P<end>{_DATE})\s*[(（]不含[)）]"
    r"的已送达订单中[，,]\s*(?P<body>.+?)[？?]\s*无合格订单时金额为\s*null[。.]\s*",
    re.I,
)
_ALL = "至少有一笔voucher支付的订单，全部支付记录合计多少"
_EXTRA = "至少有一笔voucher支付且该笔支付至少分三期的订单，全部支付记录合计多少"
_TENDER = "只累计voucher支付记录的金额是多少"


def _route(question):
    match = _QUESTION.fullmatch(question.strip())
    if match:
        body = re.sub(r"\s+", "", match["body"].lower()).replace(",", "，")
        applicability = {_ALL: "applicable", _EXTRA: "partial", _TENDER: "not_applicable"}.get(body)
        if applicability:
            try:
                period = tuple(datetime.fromisoformat(match[k]) for k in ("start", "end"))
            except ValueError:
                return "undetermined", None
            return (applicability, period) if period[0] < period[1] else ("undetermined", None)
        return "undetermined", None
    if any(cue in question.lower() for cue in ("voucher", "用券", "代金券")):
        return "undetermined", None
    return "not_applicable", None


class Unproved(ValueError):
    pass


def need(ok, why):
    if not ok:
        raise Unproved(why)


def only(node, *keys):
    need(
        node is not None and not any(v and k not in keys for k, v in node.args.items()),
        f"unaccounted SQL clause: {node.key if node is not None else 'missing'}",
    )


def identifier(node):
    need(isinstance(node, exp.Identifier), "expected a simple identifier")
    return node.name.lower()


def alias_of(node, fallback):
    alias = node.args.get("alias")
    if alias is None:
        return fallback
    only(alias, "this")
    return identifier(alias.this)


def unwrap(node):
    while isinstance(node, exp.Paren):
        node = node.this
    return node


def col(node, alias, field, *, allow_bare=False):
    node = unwrap(node)
    return (
        isinstance(node, exp.Column)
        and not node.db
        and not node.catalog
        and isinstance(node.this, exp.Identifier)
        and node.name.lower() == field
        and (node.table.lower() == alias or (allow_bare and not node.table))
        and all(not v or k in {"this", "table"} for k, v in node.args.items())
    )


def literal(node, wanted):
    return isinstance(node, exp.Literal) and node.is_string and node.this == wanted


def both(node, left, right):
    return isinstance(node, exp.EQ) and (
        (left(node.this) and right(node.expression)) or (right(node.this) and left(node.expression))
    )


def atoms(node):
    node = unwrap(node)
    if isinstance(node, exp.And):
        yield from atoms(node.this)
        yield from atoms(node.expression)
    else:
        yield node


def location(node):
    segments, current = [], node
    while current.parent is not None:
        key = current.arg_key
        if current.index is not None:
            key += f"[{current.index}]"
        segments.append(key)
        current = current.parent
    return {"path": ".".join(segments[::-1]) or "$", "sql": node.sql(dialect="duckdb")}


def _schema(path):
    need(path is not None, "declared database keys and types required")
    with read_only_connection(path) as db:
        keys = db.execute(
            """SELECT table_name,constraint_type,constraint_column_names
            FROM duckdb_constraints() WHERE database_name=current_database() AND schema_name='main'
            AND table_name IN ('orders','order_payments')"""
        ).fetchall()
        columns = db.execute(
            """SELECT table_name,column_name,data_type,is_nullable
            FROM information_schema.columns WHERE table_catalog=current_database() AND table_schema='main'
            AND table_name IN ('orders','order_payments')"""
        ).fetchall()
    pks = {t: tuple(c) for t, k, c in keys if k == "PRIMARY KEY"}
    need(
        pks == {"orders": ("order_id",), "order_payments": ("order_id", "payment_sequential")},
        "unproved order or payment identity",
    )
    need(
        not any(k in {"UNIQUE", "CHECK"} for _, k, _ in keys),
        "stronger relation constraints not analysed",
    )
    types = {(t, c): (ty, n) for t, c, ty, n in columns}
    for t, c, ty in (
        ("orders", "order_purchase_timestamp", "TIMESTAMP"),
        ("orders", "order_status", "VARCHAR"),
        ("orders", "order_id", "VARCHAR"),
        ("order_payments", "order_id", "VARCHAR"),
        ("order_payments", "payment_type", "VARCHAR"),
        ("order_payments", "payment_value", "DECIMAL(18,2)"),
        ("order_payments", "payment_installments", "INTEGER"),
    ):
        need(types.get((t, c)) == (ty, "NO"), f"unsupported type/nullability: {t}.{c}")
    return {t: list(key) for t, key in pks.items()}


def physical(node):
    need(isinstance(node, exp.Table), "expected physical relation")
    only(node, "this", "alias")
    name = identifier(node.this)
    return name, alias_of(node, name)


def time_value(node):
    if type(node) is not exp.Cast or not isinstance(node.this, exp.Literal) or not node.this.is_string:
        return None
    only(node, "this", "to")
    if node.to.sql(dialect="duckdb") != "TIMESTAMP" or not re.fullmatch(_DATE, node.this.this):
        return None
    return datetime.fromisoformat(node.this.this)


def time_bound(node, order, period):
    for left, right, low, high in (
        (node.this, node.expression, exp.GTE, exp.LT),
        (node.expression, node.this, exp.LTE, exp.GT),
    ):
        if col(left, order, "order_purchase_timestamp"):
            value = time_value(right)
            if type(node) is low and value == period[0]:
                return "lower"
            if type(node) is high and value == period[1]:
                return "upper"
    return None


def child_filters(select, alias, allowed_bindings, partial):
    need(select.args.get("where") is not None, "missing eligibility predicate")
    found = {}
    for atom in atoms(select.args["where"].this):
        kind = None
        local = lambda n, field: col(n, alias, field, allow_bare=not allowed_bindings)
        if both(atom, lambda n: local(n, "payment_type"), lambda n: literal(n, "voucher")):
            kind = "qualifier"
        elif allowed_bindings and both(
            atom,
            lambda n: local(n, "order_id"),
            lambda n: any(col(n, a, "order_id") for a in allowed_bindings),
        ):
            kind = "binding"
        elif (
            partial
            and type(atom) is exp.GTE
            and local(atom.this, "payment_installments")
            and isinstance(atom.expression, exp.Literal)
            and not atom.expression.is_string
            and atom.expression.this == "3"
        ):
            kind = "installment"
        need(kind and kind not in found, "unverified predicate inside eligibility scope")
        found[kind] = atom
    need("qualifier" in found, "unproved voucher qualification")
    return found


def keyset(select, partial):
    need(isinstance(select, exp.Select), "expected eligible order SELECT")
    only(select, "expressions", "from_", "where", "distinct", "group")
    name, alias = physical(select.args["from_"].this)
    need(
        name == "order_payments" and len(select.selects) == 1,
        "eligibility projection is not a payment order key",
    )
    projection = select.selects[0]
    value = projection.this if isinstance(projection, exp.Alias) else projection
    need(col(value, alias, "order_id", allow_bare=True), "eligibility key lineage not proved")
    key = identifier(projection.args["alias"]) if isinstance(projection, exp.Alias) else "order_id"
    distinct, group = select.args.get("distinct"), select.args.get("group")
    if distinct:
        only(distinct)  # DISTINCT ON (...) is not the same proof.
    if group:
        only(group, "expressions")
        need(
            len(group.expressions) == 1 and col(group.expressions[0], alias, "order_id", allow_bare=True),
            "GROUP BY not exactly the order key",
        )
    return key, bool(distinct or group), child_filters(select, alias, set(), partial)


def prove(root, period, partial):
    """Recognise a closed fragment of inner equijoins and account for every live predicate."""
    need(isinstance(root, exp.Select), "single scalar SELECT required")
    only(root, "expressions", "from_", "joins", "where", "with_")
    need(
        len(root.selects) == 1
        and isinstance(root.selects[0], exp.Alias)
        and root.selects[0].alias == METRIC,
        "expected one aliased scalar output",
    )
    output = root.selects[0].this
    amount = unwrap(output)
    forced_zero = isinstance(amount, exp.Coalesce)
    if forced_zero:
        only(amount, "this", "expressions")
        need(
            len(amount.expressions) == 1
            and isinstance(amount.expressions[0], exp.Literal)
            and not amount.expressions[0].is_string
            and amount.expressions[0].this == "0",
            "unknown scalar wrapper",
        )
        amount = unwrap(amount.this)
    need(isinstance(amount, exp.Sum), "expected scalar SUM")
    only(amount, "this")
    ctes = {}
    if root.args.get("with_"):
        w = root.args["with_"]
        only(w, "expressions")
        for cte in w.expressions:
            only(cte, "this", "alias")
            cname = alias_of(cte, None)
            need(
                cname and cname not in {"orders", "order_payments", *ctes}, "ambiguous/shadowed relation"
            )
            ctes[cname] = cte.this
    joins = root.args.get("joins", [])
    source_nodes = [root.args["from_"].this, *[j.this for j in joins]]
    roles, keys, physical_aliases, used = {}, {}, {}, set()
    inner, unique, child, member = None, None, {}, None
    ordered = []
    for source in source_nodes:
        sub = None
        if isinstance(source, exp.Subquery):
            only(source, "this", "alias")
            sub, alias = source.this, alias_of(source, None)
        else:
            name, alias = physical(source)
            if name in ctes:
                sub = ctes[name]
                used.add(name)
        need(alias and alias not in roles, "duplicate or missing relation alias")
        if sub is not None:
            need(member is None, "more than one membership relation")
            keys[alias], unique, child = keyset(sub, partial)
            inner, member, role = sub, alias, "membership"
        else:
            need(
                name in {"orders", "order_payments"} and name not in physical_aliases,
                "unproved join input",
            )
            physical_aliases[name] = alias
            role, keys[alias] = name, "order_id"
        ordered.append(alias)
        roles[alias] = role
    need(set(ctes) == used, "unused CTE is not evidence")
    need(
        set(physical_aliases) == {"orders", "order_payments"}, "expected one order and one payment input"
    )
    order, pay = physical_aliases["orders"], physical_aliases["order_payments"]
    need(col(amount.this, pay, "payment_value"), "SUM argument is not the full payment value column")
    where = root.args.get("where")
    need(where is not None, "missing order predicates")
    proof = {"amount": amount, "empty": output}
    edges = []
    predicates = []
    for n, j in enumerate(joins, 1):
        only(j, "this", "kind", "on")
        need(
            j.kind in {"", "INNER"} and j.args.get("on") is not None,
            "requires an inner join with an ON condition",
        )
        seen = set(ordered[: n + 1])
        bound = False
        for atom in atoms(j.args["on"]):
            # Do not accept qualification from nested or forward-referenced aliases.
            need(all(c.table.lower() in seen for c in atom.find_all(exp.Column)), "invisible join alias")
            if (
                type(atom) is exp.EQ
                and isinstance(atom.this, exp.Column)
                and isinstance(atom.expression, exp.Column)
            ):
                a, b = atom.this.table.lower(), atom.expression.table.lower()
                need(
                    a != b and col(atom.this, a, keys[a]) and col(atom.expression, b, keys[b]),
                    "incorrect order key",
                )
                edges.append((a, b, atom))
                bound |= ordered[n] in {a, b}
            else:
                predicates.append(atom)
        need(bound, "new relation is not connected by an order key")
    # Each previously joined relation was connected. Hence all order keys coincide.
    for a, b, atom in edges:
        if member in (a, b):
            proof["binding"] = atom
        else:
            proof["payment_join"] = atom
    # A unique keyset may link the two physical inputs transitively.
    if "payment_join" not in proof:
        need(member is not None and len(edges) >= 2, "payment-to-order join not proved")
        proof["payment_join"] = edges[-1][2]
    predicates += list(atoms(where.this))
    has_exists = False
    narrow = None
    for atom in predicates:
        if both(atom, lambda n: col(n, order, "order_status"), lambda n: literal(n, "delivered")):
            kind = "status"
        elif both(atom, lambda n: col(n, pay, "payment_type"), lambda n: literal(n, "voucher")):
            need(narrow is None, "multiple amount restrictions")
            narrow = atom
            continue
        elif isinstance(atom, exp.Exists):
            need(member is None and not has_exists, "multiple qualifications")
            only(atom, "this")
            sub = atom.this
            need(isinstance(sub, exp.Select), "unsupported EXISTS")
            only(sub, "from_", "expressions", "where")
            name, local = physical(sub.args["from_"].this)
            need(name == "order_payments" and local not in roles, "uncertain correlated scope")
            need(
                len(sub.selects) == 1
                and isinstance(sub.selects[0], exp.Literal)
                and not sub.selects[0].is_string
                and sub.selects[0].this == "1",
                "unsupported EXISTS projection",
            )
            child = child_filters(sub, local, {pay, order}, partial)
            need("binding" in child, "EXISTS not correlated to a live order key")
            proof["uniqueness"] = atom
            has_exists = True
            continue
        elif isinstance(atom, (exp.GT, exp.GTE, exp.LT, exp.LTE)):
            kind = time_bound(atom, order, period)
        else:
            kind = None
        need(kind and kind not in proof, "additional, missing or unproved order predicate")
        proof[kind] = atom
    need(
        all(k in proof for k in ("status", "lower", "upper")),
        "unverified status or half-open purchase period",
    )
    proof.update(child)
    if inner is not None:
        proof["uniqueness"] = inner
    faults = []
    # A filter on the measured payment rows also implies voucher membership;
    # it narrows the sum, not two separate defects.
    if not (member or has_exists) and narrow is None:
        faults.append(
            (
                "PAYMENT_QUALIFICATION_MISSING",
                "restrict orders by existence of a voucher",
                [where, *[j.args["on"] for j in joins]],
            )
        )
    if narrow is not None:
        faults.append(
            ("PAYMENT_SUM_SCOPE_NARROWED", "sum all payment types on the selected orders", [narrow])
        )
    if member and not unique:
        faults.append(
            (
                "PAYMENT_ROWS_MULTIPLIED",
                "at most one eligibility row per order",
                [inner, proof["binding"]],
            )
        )
    if forced_zero:
        faults.append(("EMPTY_SUM_FORCED_ZERO", "preserve NULL on empty input", [unwrap(output)]))
    return proof, faults


def verify_sql_semantics(question, sql, resolved_metrics, schemas, database_path=None):
    route, period = _route(question)
    info = {"applicability": route, "complete": False, "unverified": [], "proof": {}}
    metrics = [m if isinstance(m, str) else m["metric_id"] for m in resolved_metrics]
    if route in {"not_applicable", "undetermined"}:
        ambiguous = _QUESTION.fullmatch(question.strip()) or question.strip().rstrip("。？?").lower() in {
            "用券金额",
            "voucher金额",
            "代金券金额",
        }
        result = (
            SemanticVerificationResult()
            if route == "undetermined" and ambiguous
            else previous.verify_sql_semantics(question, sql, resolved_metrics, schemas, database_path)
        )
        if route == "undetermined":
            info["unverified"].append("question_scope")
            result.issue(
                "PAYMENT_QUESTION_UNRESOLVED",
                "unambiguous full-order payment contract",
                "no complete question match",
                warning=True,
            )
    else:
        result = SemanticVerificationResult()
        try:
            need(metrics == [METRIC], "single payment_value metric required")
            info["primary_keys"] = _schema(database_path)
            statements = sqlglot.parse(sql, read="duckdb")
            need(len(statements) == 1, "single statement required")
            proof, faults = prove(statements[0], period, route == "partial")
            info["proof"] = {k: location(n) for k, n in proof.items()}
            if route == "partial":
                info["unverified"].append("payment_installments")
                result.issue(
                    "UNVERIFIED_BUSINESS_CONSTRAINT",
                    "verified installment qualification",
                    "outside the contract proof",
                    warning=True,
                )
                # The extra condition may alter which orders satisfy eligibility.
                faults = [f for f in faults if f[0] == "EMPTY_SUM_FORCED_ZERO"]
            for code, expected, nodes in faults:
                result.issue(code, expected, {"locations": [location(n) for n in nodes]}, METRIC)
            info["complete"] = route == "applicable" and not faults
        except (
            Unproved,
            sqlglot.errors.SqlglotError,
            KeyError,
            ValueError,
            OSError,
            duckdb.Error,
            RecursionError,
        ) as error:
            info["unverified"].append("unsupported_input")
            result.issue(
                "PAYMENT_PROOF_INCOMPLETE",
                "all conditions proved on the live scalar path",
                str(error),
                warning=True,
            )
    result.verifier_version = VERSION
    result.observed_semantics["payment_contract"] = info
    return result.finish()
