"""Versioned executable companion to the unchanged human V0 metric contract.

Keeping this sidecar separate preserves historic catalog/memory hashes. The
metric lookup exposes both; prompts continue to use the human contract only.
"""

from copy import deepcopy

MACHINE_RULES_VERSION = "olist_semantics_v1"

_SPECIFIC = {
    "order_count": [{"type": "count_grain", "table": "orders", "key": "order_id", "grain": "order"}],
    "payment_value": [{"type": "sum_value", "table": "order_payments", "column": "payment_value"}],
    "avg_order_payment": [{"type": "mean_order_total", "table": "order_payments", "column": "payment_value",
                           "group_by": "order_id", "inner_aggregate": "SUM", "outer_aggregate": "AVG"}],
    "item_revenue": [{"type": "sum_value", "table": "order_items", "column": "price"}],
    "freight_value": [{"type": "sum_value", "table": "order_items", "column": "freight_value"}],
    "unique_customers": [{"type": "identity", "table": "customers", "column": "customer_unique_id",
                          "aggregate": "COUNT", "distinct": True,
                          "join": [["orders", "customer_id"], ["customers", "customer_id"]]}],
}


def machine_rules(metric_id: str) -> list[dict]:
    if metric_id not in _SPECIFIC:
        return []
    return deepcopy(_SPECIFIC[metric_id] + [
        {"type": "time_scope", "table": "orders", "time_field": "order_purchase_timestamp",
         "default_status": "all" if metric_id == "order_count" else "delivered", "explicit_override": True},
        {"type": "join_fanout", "key": "order_id", "child_tables": ["order_items", "order_payments"]},
        {"type": "child_row_eligibility", "parent_table": "orders", "parent_key": "order_id"},
    ])
