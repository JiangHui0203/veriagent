"""Evaluator-only relevance labels for the frozen Olist extended catalog."""

from veriagent.data_agent.tools.metric_search import METRICS

# A refusal can still have a retrievable definition. These labels identify
# the requested concept independently of whether its data exists in V0.
_REFUSAL_METRICS = {
    "UA01": ["payment_value"], "UA02": ["order_count"], "UA03": ["mean_review_score"],
    "UA04": ["seller_item_sales"], "UA05": ["gross_with_tax"], "UA06": ["order_count", "payment_value"],
    "UA07": ["active_sellers"], "UA08": ["category_payment_share"], "UA09": ["unique_customers"],
    "UA10": ["mean_delivery_days"], "UA11": ["refunded_value"], "UA12": ["nps"],
    "UA13": ["market_order_count"], "UA14": ["seller_gmv"], "UA15": ["repeat_conversion"],
    "UA16": ["payment_value"], "UA17": ["customer_lifetime_value"], "UA18": ["mean_review_score"],
}


def gold_metrics(reference: dict) -> list[str]:
    if reference.get("gold_metric_ids"):
        return list(reference["gold_metric_ids"])
    if not reference["is_answerable"]:
        return list(_REFUSAL_METRICS[reference["task_id"]])
    # The gold SQL projection specifies the requested base contracts. Repeated
    # periods and derived comparisons use the same base metric only once.
    ids = []
    for column in reference["gold_result"]:
        metric = next((m for m in METRICS if column == m or column.startswith(m + "_")), None)
        if metric is None:
            raise ValueError(f"No metric relevance label for {column!r}")
        if metric not in ids:
            ids.append(metric)
    if not ids:
        raise ValueError("No gold projection for answerable task")
    return ids
