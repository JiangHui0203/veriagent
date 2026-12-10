"""Candidate SQL construction and independently executed/Python-checked labels.

No verifier imports. The Python reference reads raw rows and uses sets/Decimal;
it does not interpret candidate SQL or consume candidate/verifier results.
"""

from dataclasses import replace
from decimal import Decimal

from .challenge_reference import PythonReference, query_values, reference_sql


def equivalent_values(actual, expected):
    if actual.keys() != expected.keys():
        return False
    for key, value in actual.items():
        other = expected[key]
        if value is None or other is None:
            if value is not None or other is not None:
                return False
            continue
        if isinstance(value, bool) or isinstance(other, bool):
            return False
        a, b = Decimal(str(value)), Decimal(str(other))
        tolerance = Decimal("0.000000001") if key == "avg_order_payment" else Decimal(0)
        if not a.is_finite() or not b.is_finite() or abs(a - b) > tolerance:
            return False
    return True


def _ctes(s, mode=0, mutation=None):
    field = "order_approved_at" if mutation == "approval_time" else "order_purchase_timestamp"
    operator = "<=" if mutation == "inclusive_end" else "<"
    filters = [f"o.{field} >= TIMESTAMP '{s.start}'", f"o.{field} {operator} TIMESTAMP '{s.end}'"]
    if s.scope == "delivered":
        filters.append("o.order_status = 'delivered'")
    if s.state:
        filters.append(f"c.customer_state = '{s.state}'")
    changed_child = False
    for table, threshold in (("order_payments", s.payments_min), ("order_items", s.items_min)):
        if not threshold:
            continue
        minimum = threshold + 1 if mutation == "threshold" and not changed_child else threshold
        source = "orders" if mutation == "parent_count" and not changed_child else table
        changed_child = True
        if mode == 2:
            filters.append(f"EXISTS (SELECT 1 FROM {source} z WHERE z.order_id=o.order_id GROUP BY z.order_id HAVING COUNT(*) >= {minimum})")
        else:
            filters.append(f"o.order_id IN (SELECT order_id FROM {source} GROUP BY order_id HAVING COUNT(*) >= {minimum})")
    if s.payment_type:
        extra = f" AND z.payment_installments >= {s.installments_min}" if s.installments_min else ""
        condition = f"z.payment_type='{s.payment_type}'{extra}"
        if mode == 2:
            filters.append(f"EXISTS (SELECT 1 FROM order_payments z WHERE z.order_id=o.order_id AND {condition})")
        else:
            filters.append(f"o.order_id IN (SELECT z.order_id FROM order_payments z WHERE {condition})")
    if s.delivered_start:
        filters += [f"o.order_delivered_customer_date >= TIMESTAMP '{s.delivered_start}'",
                    f"o.order_delivered_customer_date < TIMESTAMP '{s.delivered_end}'"]
    base = "SELECT o.*, c.customer_unique_id FROM orders o JOIN customers c ON o.customer_id=c.customer_id WHERE " + " AND ".join(filters)
    repeated = ""
    if s.repeat_customer:
        repeat_source = "b"
        if mutation == "global_repeat":
            repeat_source = "orders ro JOIN customers rc ON ro.customer_id=rc.customer_id"
        repeated = f" WHERE customer_unique_id IN (SELECT customer_unique_id FROM {repeat_source} GROUP BY customer_unique_id HAVING COUNT(*) >= 2)"
    pay_filter = f" WHERE payment_type='{s.payment_type}'" if mutation == "only_matching_payments" else ""
    return (f"WITH b AS ({base}), e AS (SELECT * FROM b{repeated}), "
            f"p AS (SELECT order_id, SUM(payment_value) AS total FROM order_payments{pay_filter} GROUP BY order_id), "
            "i AS (SELECT order_id, SUM(price) AS amount, SUM(freight_value) AS freight FROM order_items GROUP BY order_id) ")


def candidate_sql(s, style=0, mutation=None):
    if style == 3 and mutation is None:
        return reference_sql(s)
    if mutation == "drop_condition":
        # One condition only, chosen deterministically from the scenario specification.
        for key, empty in (("state", None), ("payment_type", None), ("items_min", 0),
                           ("payments_min", 0), ("repeat_customer", False)):
            if getattr(s, key):
                s = replace(s, **{key: empty})
                break
    if mutation == "drop_payment_qualification":
        s = replace(s, payment_type=None, installments_min=0)
    prefix = _ctes(s, style, mutation)
    expressions = {"order_count": "COUNT(DISTINCT e.order_id)",
                   "unique_customers": "COUNT(DISTINCT e.customer_unique_id)",
                   "payment_value": "SUM(p.total)", "avg_order_payment": "AVG(p.total)",
                   "item_revenue": "SUM(i.amount)", "freight_value": "SUM(i.freight)"}
    source = "e LEFT JOIN p ON e.order_id=p.order_id LEFT JOIN i ON e.order_id=i.order_id"
    if style == 1 and (s.payments_min or s.payment_type):
        source = "p JOIN e ON p.order_id=e.order_id LEFT JOIN i ON p.order_id=i.order_id"
        expressions["order_count"] = "COUNT(DISTINCT p.order_id)"
    if style == 2:
        key = "p.order_id" if s.payments_min or s.payment_type else "e.order_id"
        join = "JOIN" if s.payments_min or s.payment_type else "LEFT JOIN"
        source = (f"(SELECT {key} AS order_key, e.customer_unique_id AS consumer, p.total AS paid, "
                  f"i.amount AS goods, i.freight AS shipping FROM e {join} p ON e.order_id=p.order_id "
                  "LEFT JOIN i ON e.order_id=i.order_id) d")
        expressions = {"order_count": "COUNT(DISTINCT d.order_key)",
                       "unique_customers": "COUNT(DISTINCT d.consumer)",
                       "payment_value": "SUM(d.paid)", "avg_order_payment": "AVG(d.paid)",
                       "item_revenue": "SUM(d.goods)", "freight_value": "SUM(d.shipping)"}
    if mutation == "raw_count":
        source = "e JOIN order_payments r ON e.order_id=r.order_id"
        expressions["order_count"] = "COUNT(r.order_id)"
    elif mutation == "raw_join":
        source = "e JOIN order_payments r ON e.order_id=r.order_id JOIN order_items t ON e.order_id=t.order_id"
        expressions.update(payment_value="SUM(r.payment_value)", item_revenue="SUM(t.price)", freight_value="SUM(t.freight_value)")
    elif mutation == "wrong_amount":
        expressions["payment_value"] = "SUM(i.amount)"
    elif mutation == "customer_record_identity":
        expressions["unique_customers"] = "COUNT(DISTINCT e.customer_id)"
    elif mutation == "record_average":
        expressions["avg_order_payment"] = "(SELECT AVG(r.payment_value) FROM order_payments r WHERE r.order_id IN (SELECT order_id FROM e))"
    elif mutation == "distinct_totals":
        expressions["payment_value"] = "SUM(DISTINCT p.total)"
    elif mutation == "empty_zero":
        expressions["payment_value"] = "COALESCE(SUM(p.total),0)"
    return prefix + "SELECT " + ", ".join(f"{expressions[m]} AS {m}" for m in s.metrics) + " FROM " + source


MUTATIONS = {
    "key_equivalence": ("raw_count", "drop_condition"),
    "join_grain": ("raw_join", "wrong_amount"),
    "payment_qualification": ("only_matching_payments", "drop_payment_qualification"),
    "consumer_scope": ("customer_record_identity", "global_repeat"),
    "child_count": ("parent_count", "threshold"),
    "time_scope": ("approval_time", "inclusive_end"),
    "order_average": ("record_average", "distinct_totals"),
    "empty_relation": ("empty_zero", "drop_condition"),
}

DIAGNOSTIC_CODES = {
    "raw_count": ["GRAIN_MISMATCH"], "raw_join": ["JOIN_FANOUT_RISK"],
    "wrong_amount": ["AGGREGATION_SEMANTICS_MISMATCH"],
    "customer_record_identity": ["IDENTITY_SEMANTICS_MISMATCH"],
    "parent_count": ["CHILD_ROW_CONDITION_ON_PARENT_GRAIN"],
    "approval_time": ["TIME_FIELD_MISMATCH", "MISSING_REQUIRED_TIME_FILTER"],
    "inclusive_end": ["TIME_RANGE_MISMATCH"],
    "record_average": ["AGGREGATION_GRAIN_MISMATCH"],
    "distinct_totals": ["AGGREGATION_SEMANTICS_MISMATCH"],
    # Empty means no implemented diagnostic is credited for this mutation.
    "drop_condition": [], "only_matching_payments": [], "drop_payment_qualification": [],
    "global_repeat": [], "threshold": [], "empty_zero": [],
}


def variants(s):
    explanations = [
        "Each child relation is grouped by its order key before a left join; the parent identity and missing-child NULLs are preserved.",
        "When payment existence is required, an inner equijoin to per-order payments preserves exactly the eligible orders; its order key equals the parent key.",
        "Correlated EXISTS implements membership; the derived projection only renames keys and per-order measures without changing rows.",
        "Independent scalar aggregates read the same eligible set; payment means count only orders having payment records.",
    ]
    cases = [{"variant_id": f"correct_{n}", "label": "correct", "sql": candidate_sql(s, n),
              "equivalence_argument": explanation, "mutation": None, "expected_diagnostic_codes": []}
             for n, explanation in enumerate(explanations)]
    for mutation in MUTATIONS[s.family]:
        cases.append({"variant_id": mutation, "label": "incorrect", "sql": candidate_sql(s, mutation=mutation),
                      "mutation": mutation, "expected_diagnostic_codes": DIAGNOSTIC_CODES[mutation]})
    return cases


def reference_values(database, scenario):
    return PythonReference(database).evaluate(scenario)[0]
