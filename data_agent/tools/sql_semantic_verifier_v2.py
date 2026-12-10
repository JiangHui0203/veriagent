"""Experimental, offline-first v2; the default runner still uses the v1 entry.

Only direct key projections and mandatory inner equalities propagate order-key
evidence. Remaining business-condition coverage is explicit and conservative.
This module does not execute candidate SQL, call a model, or enable enforcement.
"""

import re

from sqlglot import exp
from sqlglot.optimizer.scope import Scope

from . import sql_semantic_verifier as v1


VERSION = "olist_semantics_v2_candidate"


class _AnalysisV2(v1._Analysis):
    def equivalent_order_key(self, node, scope, seen=None):
        # Casts/arithmetic are deliberately not stripped: they can merge keys.
        while isinstance(node, (exp.Alias, exp.Paren)):
            node = node.this
        if not isinstance(node, exp.Column):
            return False
        seen = set() if seen is None else seen
        key = (id(scope), node.table, node.name)
        if key in seen:
            return False
        seen = seen | {key}
        joins = scope.expression.args.get("joins", [])
        if any(j.side in {"RIGHT", "FULL"} for j in joins):
            return False
        if node.table in {j.this.alias_or_name for j in joins if j.side == "LEFT"}:
            return False
        origins = self.origins(node, scope)
        allowed = {("orders", "order_id"), ("order_payments", "order_id"), ("order_items", "order_id")}
        if not origins or not origins.issubset(allowed):
            return False
        source = self.source(scope, node.table)
        if isinstance(source, exp.Table):
            if source.name == "orders" and node.name == "order_id":
                return True
        elif isinstance(source, Scope):
            for projection in source.expression.selects:
                if projection.alias_or_name == node.name and self.equivalent_order_key(projection, source, seen):
                    return True
        # Optional outer-join branches cannot establish matching parent keys.
        # A WHERE equality on an optional branch is also left unproved here.
        optional = {j.this.alias_or_name for j in scope.expression.args.get("joins", []) if j.side}
        atoms = v1._atoms(scope.expression.args.get("where"))
        for join in scope.expression.args.get("joins", []):
            if not join.side and join.kind in {"", "INNER"}:
                atoms += v1._atoms(join.args.get("on"))
        for atom in atoms:
            if not isinstance(atom, exp.EQ):
                continue
            for left, right in ((atom.this, atom.expression), (atom.expression, atom.this)):
                if not isinstance(left, exp.Column) or not isinstance(right, exp.Column):
                    continue
                if left.table in optional or right.table in optional:
                    continue
                if (left.table, left.name) == (node.table, node.name) and self.equivalent_order_key(right, scope, seen):
                    proofs = self.result.observed_semantics.setdefault("order_key_equivalences", [])
                    proof = {"column": node.sql(), "equal_to": right.sql(), "scope": scope.expression.sql(),
                             "rule": "direct_projection_and_mandatory_order_key_equality"}
                    if proof not in proofs:
                        proofs.append(proof)
                    return True
        return False


def _unverified_conditions(question, metrics):
    # These are coverage disclosures, not assertions that the SQL is wrong.
    q = question.lower()
    reasons = []
    if "客户所在州" in q:
        reasons.append("customer_state_filter")
    if "类型的支付记录" in q or "payment type" in q:
        reasons.append("payment_qualification_and_all_payments_scope")
    if "分期" in q or "installment" in q:
        reasons.append("payment_installment_qualification")
    if "真实消费者" in q and ("至少下过" in q or "对应的订单" in q):
        reasons.append("repeat_consumer_qualification_scope")
    if re.search(r"至少有\s*\d+\s*条(?:支付记录|商品明细)", q):
        reasons.append("exact_child_count_threshold")
    monetary = set(metrics) - {"order_count", "unique_customers"}
    if monetary and ("无合格记录" in q or "空集" in q or "null" in q):
        reasons.append("explicit_empty_result_contract")
    return reasons


def verify_sql_semantics(question, sql, resolved_metrics, schemas, database_path=None):
    result = v1.verify_sql_semantics(question, sql, resolved_metrics, schemas, database_path,
                                     _analysis_factory=_AnalysisV2)
    result.verifier_version = VERSION
    metrics = [m if isinstance(m, str) else m["metric_id"] for m in resolved_metrics]
    unverified = _unverified_conditions(question, metrics)
    result.observed_semantics["coverage"] = {
        "supported_checks_status": result.status,
        "unverified_question_constraints": unverified,
        "complete_question_validation": False,
        "scope": "bounded rules; absence of a coverage warning is not universal SQL certification",
    }
    if unverified:
        result.issue("UNVERIFIED_BUSINESS_CONSTRAINT", "separate validation of all requested business conditions",
                     unverified, warning=True)
    return result.finish()
