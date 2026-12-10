"""Short JSON-only prompts for the three V0 model outputs."""

from __future__ import annotations

import json
from typing import Any

from ..trace import json_safe


SYSTEM_MESSAGE = (
    "You are a data-analysis component. Return only the requested JSON object. "
    "Give concise analysis/reason fields, not hidden chain-of-thought. "
    "Never substitute an unavailable business metric with a supported metric; "
    "preserve the requested metric phrase so the deterministic contract lookup can reject it. "
    "Never invent unavailable data."
)


def _human_contracts(metrics):
    # Shadow verification must not alter the model's inputs.
    return [{key: value for key, value in metric.items() if key != "machine_rules"} for metric in metrics]


def analysis_messages(
    question: str,
    available_metrics: list[dict[str, Any]],
    experiences: list[dict[str, Any]] | None = None,
    available_tables: list[dict[str, str]] | None = None,
    *,
    profile: str = "baseline",
    data_coverage: dict[str, Any] | None = None,
    metric_knowledge: dict[str, Any] | None = None,
) -> list[dict[str, str]]:
    payload: dict[str, Any] = {
        "question": question,
        "available_metrics": available_metrics,
        "output_schema": {
            "analysis": "brief rationale",
            "metrics": ["metric_id or unsupported metric phrase"],
            "needed_tables": ["table_name"],
        },
    }
    if available_tables is not None:
        payload["available_tables"] = available_tables
        payload["table_policy"] = "Choose needed_tables only from this catalog, including tables needed by question filters. Do not invent aliases as physical table names."
    if data_coverage is not None:
        payload["data_coverage"] = data_coverage
    if metric_knowledge is not None:
        payload["retrieved_metric_definitions"] = metric_knowledge["hits"]
        payload["knowledge_policy"] = "Use the definitions to disambiguate metrics. Only supported_in_v0 IDs have executable contracts."
    if profile == "v2":
        payload["boundary_policy"] = [
            "Only the 6 metric_ids in available_metrics and physical tables in available_tables are supported. "
            "If the question ONLY mentions an external table/column as a distractor saying it is NOT needed (e.g. '无需使用/不需要该维度/不在分析范围内，本题只统计...'), ignore the distractor and resolve the actual requested metrics.",
            "However, if answering the question ACTUALLY REQUIRES missing tables/fields (e.g. order_reviews, review_score, NPS, sellers/seller_id, order_taxes, refunds/order_refunds), "
            "uncontracted metrics/breakdowns (e.g. average delivery duration/物流时长, customer lifetime value/CLV, lifetime repeat-purchase conversion/复购转化率, net revenue/净收入, per-category share/类目占比, TOP-N seller ranking), "
            "or an entire purchase time window completely outside data_coverage, you MUST refuse by returning metrics=[\"UNSUPPORTED: <reason>\"] and needed_tables=[].",
            "When the question IS answerable (including multi-period or rolling-window queries), ALWAYS pick exact base metric_id values from available_metrics (e.g. 'order_count', never period-suffixed variants like 'order_count_2018_01').",
        ]
    if experiences:
        payload["relevant_experiences"] = experiences
        payload["experience_policy"] = "Use these prior lessons as advice. The current question and metric contracts remain authoritative."
    return [
        {"role": "system", "content": SYSTEM_MESSAGE},
        {"role": "user", "content": json.dumps(payload, ensure_ascii=False)},
    ]


def table_selection_messages(question, resolved_metrics, available_tables, original_tables, *, diagnostic=None):
    payload = {
        "question": question,
        "resolved_metric_definitions": _human_contracts(resolved_metrics),
        "available_tables": available_tables,
        "previous_needed_tables": original_tables,
        "requirements": [
            "Select the physical tables needed for this question again, using only available_tables.",
            "Preserve the question and resolved metrics. Include tables required by additional conditions.",
            "Return only needed_tables and reason; do not generate SQL or modify metrics.",
        ],
        "output_schema": {"needed_tables": ["table_name"], "reason": "brief explanation"},
    }
    if diagnostic is not None:
        payload["schema_diagnostic"] = diagnostic
    return [{"role": "system", "content": SYSTEM_MESSAGE},
            {"role": "user", "content": json.dumps(payload, ensure_ascii=False)}]


def sql_generation_messages(
    question: str,
    resolved_metrics: list[dict[str, Any]],
    schemas: list[dict[str, Any]],
    experiences: list[dict[str, Any]] | None = None,
    *,
    profile: str = "baseline",
) -> list[dict[str, str]]:
    requirements = [
        "Generate one read-only SELECT or WITH query.",
        "Respect metric grain, time field, and default scope.",
        "For this V0 scalar workflow, return one aggregate row with exactly one column per selected metric; use metric_id as each column alias.",
    ]
    if profile == "v2":
        requirements.extend([
            "Never use SQL reserved keywords (such as do, order, all, group, user, date) as table or CTE aliases (e.g. use d_ord instead of do).",
            "When qualifying orders by payment_type or payment_installments (e.g. credit_card, voucher, installments >= k), filter qualifying order_ids via `o.order_id IN (SELECT order_id FROM order_payments WHERE ...)` and then sum ALL payment rows per order, unless explicitly asked to sum only that single payment type.",
            "When filtering orders with at least K items or payments (`至少有 K 条商品明细/支付记录`), always isolate `GROUP BY order_id HAVING COUNT(*) >= K` inside a single-table subquery (`order_items` or `order_payments`); NEVER count on `orders` alone or after joining multiple one-to-many tables.",
            "Never omit `o.order_status = 'delivered'` (even in YoY/MoM comparison CTEs) or geographic filters (`c.customer_state = '...'`) when required by the question and metric contracts; for two-period comparisons, prefer single-row conditional aggregation (`CASE WHEN ...`).",
        ])
    payload: dict[str, Any] = {
        "question": question,
        "resolved_metric_definitions": _human_contracts(resolved_metrics),
        "relevant_schemas": schemas,
        "requirements": requirements,
        "output_schema": {"sql": "read-only SQL", "reason": "brief rationale"},
    }
    if experiences:
        payload["relevant_experiences"] = experiences
        payload["experience_policy"] = "Use these prior lessons as advice. Recompute all values for the current question; follow current contracts and schemas."
    return [
        {"role": "system", "content": SYSTEM_MESSAGE},
        {"role": "user", "content": json.dumps(payload, ensure_ascii=False)},
    ]


def sql_repair_messages(
    question: str,
    resolved_metrics: list[dict[str, Any]],
    schemas: list[dict[str, Any]],
    previous_sql: str,
    diagnostic: str,
) -> list[dict[str, str]]:
    payload = {
        "question": question,
        "resolved_metric_definitions": _human_contracts(resolved_metrics),
        "relevant_schemas": schemas,
        "previous_sql": previous_sql,
        "diagnostic": diagnostic,
        "requirements": [
            "Fix the SQL issue reported in diagnostic using DuckDB-compatible SQL.",
            "Avoid SQL reserved keywords (do, order, all, group, user, date) as aliases.",
            "Ensure child-row filters like HAVING COUNT(*) >= K run inside subqueries on order_items/order_payments, not on orders.",
            "Return one aggregate row using exact metric_id column aliases.",
        ],
        "output_schema": {"sql": "repaired read-only SQL", "reason": "what was fixed"},
    }
    return [
        {"role": "system", "content": SYSTEM_MESSAGE},
        {"role": "user", "content": json.dumps(payload, ensure_ascii=False)},
    ]


def final_answer_messages(
    question: str,
    resolved_metrics: list[dict[str, Any]],
    sql_result: dict[str, Any],
    cross_check_result: Any = None,
) -> list[dict[str, str]]:
    payload = {
        "question": question,
        "resolved_metric_definitions": _human_contracts(resolved_metrics),
        "sql_result": json_safe(sql_result),
        "cross_check_result": json_safe(cross_check_result),
        "requirements": [
            "Copy the SQL column names and numeric values exactly into key_values; include all columns and no extra keys.",
            "Do not round counts or invent derived values. The runtime will verify key_values against SQL.",
        ],
        "output_schema": {
            "answer": "concise answer",
            "key_values": {},
            "limitations": [],
        },
    }
    return [
        {"role": "system", "content": SYSTEM_MESSAGE},
        {"role": "user", "content": json.dumps(payload, ensure_ascii=False)},
    ]
