"""Short JSON-only prompts for the three V0 model outputs."""

from __future__ import annotations

import json
from typing import Any

from ...core.hashing import short_hash
from ..trace import json_safe


def prompt_version(messages: list[dict[str, Any]]) -> str:
    """Return a deterministic short SHA-256 fingerprint for any prompt message payload."""
    return short_hash(json_safe(messages), length=12)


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


# ---------------------------------------------------------------------------
# Generic dataset-agnostic prompt builders (for arbitrary Workspaces)
# ---------------------------------------------------------------------------


def generic_analysis_messages(
    question: str,
    table_profiles: list[dict[str, Any]],
    *,
    relationships: list[dict[str, Any]] | None = None,
    temporal_coverage: dict[str, Any] | None = None,
    available_metrics: list[dict[str, Any]] | None = None,
    metric_knowledge: dict[str, Any] | None = None,
    mode: str = "open",
    handoff: list[dict[str, Any]] | None = None,
) -> list[dict[str, str]]:
    """Dataset-agnostic analysis planning prompt supporting scalar, grouped table, and time-series queries."""
    boundary_policy = [
        "Choose needed_tables ONLY from available_tables. Never invent physical table or column names.",
        "If the question requires a column, entity, or concept that does NOT exist in available_tables "
        "(and is not derivable from existing columns), OR requests a time window completely outside temporal_coverage, "
        "return status='unsupported' with refusal_reason citing the exact missing identifier or date range from the question, and needed_tables=[].",
        "Set result_shape to 'scalar' for single-row KPIs, 'series' for time-bucketed trends (by day/week/month/quarter/year), "
        "or 'table' for grouped rankings, comparisons, or multi-row breakdowns.",
        "Specify target_columns as valid, concise snake_case SQL output column aliases.",
    ]
    if mode == "contracted" and available_metrics:
        boundary_policy.append(
            "This workspace uses contracted metrics: prefer exact metric_id definitions from available_metrics; "
            "if a requested metric is explicitly unsupported or uncontracted, return status='unsupported'."
        )
    else:
        boundary_policy.append(
            "This workspace is in open exploration mode: you may compute any well-defined aggregation or breakdown "
            "directly from the profiled tables, while respecting any registered metric contracts if relevant."
        )

    payload: dict[str, Any] = {
        "question": question,
        "workspace_mode": mode,
        "available_tables": table_profiles,
        "relationships": relationships or [],
        "temporal_coverage": temporal_coverage or {},
        "boundary_policy": boundary_policy,
        "output_schema": {
            "status": "'answerable' or 'unsupported'",
            "analysis": "brief rationale",
            "needed_tables": ["table_name"],
            "result_shape": "'scalar' | 'table' | 'series'",
            "target_columns": ["sql_output_alias"],
            "metric_ids": ["optional registered metric_id"],
            "refusal_reason": "empty string if answerable, else cite exact missing identifier/date from question",
        },
    }
    if available_metrics:
        payload["available_metrics"] = available_metrics
    if metric_knowledge and metric_knowledge.get("hits"):
        payload["retrieved_metric_definitions"] = metric_knowledge["hits"]
    if handoff:
        payload["review_candidates"] = handoff
    return [
        {"role": "system", "content": SYSTEM_MESSAGE},
        {"role": "user", "content": json.dumps(payload, ensure_ascii=False)},
    ]


def generic_sql_generation_messages(
    question: str,
    schemas: list[dict[str, Any]],
    target_columns: list[str],
    *,
    result_shape: str = "scalar",
    relationships: list[dict[str, Any]] | None = None,
    resolved_metrics: list[dict[str, Any]] | None = None,
) -> list[dict[str, str]]:
    shape_rule = {
        "scalar": "Return one aggregate row with exactly the target_columns aliases.",
        "series": "Return a time-ordered multi-row result (ORDER BY the time bucket ascending) with exactly the target_columns aliases. For monthly series, format the bucket as 'YYYY-MM' using strftime(..., '%Y-%m').",
        "table": "Return a multi-row grouped/ranked result with deterministic ORDER BY and exactly the target_columns aliases.",
    }.get(result_shape, "Return a query with exactly the target_columns aliases.")

    requirements = [
        "Generate one read-only DuckDB-compatible SELECT or WITH query.",
        shape_rule,
        "Never use SQL reserved keywords (such as do, order, all, group, user, date) as table or CTE aliases.",
        "Check table relationships carefully: when joining a one-to-many (1:N) or many-to-many (M:N) detail table "
        "alongside another detail table or parent-level metric, pre-aggregate detail tables to the join key in a CTE to prevent fan-out duplication.",
        "Use exact enum/categorical values observed in column enum_values/sample_values when filtering.",
    ]
    payload: dict[str, Any] = {
        "question": question,
        "result_shape": result_shape,
        "target_columns": target_columns,
        "relevant_schemas": schemas,
        "relationships": relationships or [],
        "requirements": requirements,
        "output_schema": {"sql": "read-only DuckDB SQL", "reason": "brief rationale"},
    }
    if resolved_metrics:
        payload["resolved_metric_definitions"] = _human_contracts(resolved_metrics)
    return [
        {"role": "system", "content": SYSTEM_MESSAGE},
        {"role": "user", "content": json.dumps(payload, ensure_ascii=False)},
    ]


def generic_sql_repair_messages(
    question: str,
    schemas: list[dict[str, Any]],
    target_columns: list[str],
    previous_sql: str,
    diagnostic: str,
    *,
    result_shape: str = "scalar",
    relationships: list[dict[str, Any]] | None = None,
    resolved_metrics: list[dict[str, Any]] | None = None,
    hints: dict[str, Any] | None = None,
) -> list[dict[str, str]]:
    payload: dict[str, Any] = {
        "question": question,
        "result_shape": result_shape,
        "target_columns": target_columns,
        "relevant_schemas": schemas,
        "relationships": relationships or [],
        "previous_sql": previous_sql,
        "diagnostic": diagnostic,
        "requirements": [
            "Fix the SQL issue reported in diagnostic using DuckDB-compatible SQL.",
            "Avoid SQL reserved keywords as table or CTE aliases.",
            "Return exact target_columns aliases matching the requested result_shape.",
        ],
        "output_schema": {"sql": "repaired read-only SQL", "reason": "what was fixed"},
    }
    if resolved_metrics:
        payload["resolved_metric_definitions"] = _human_contracts(resolved_metrics)
    if hints is not None:
        payload["legal_columns"] = hints
    return [
        {"role": "system", "content": SYSTEM_MESSAGE},
        {"role": "user", "content": json.dumps(payload, ensure_ascii=False)},
    ]


def generic_final_answer_messages(
    question: str,
    sql_result: dict[str, Any],
    target_columns: list[str],
    *,
    result_shape: str = "scalar",
    resolved_metrics: list[dict[str, Any]] | None = None,
) -> list[dict[str, str]]:
    if result_shape == "scalar":
        requirements = [
            "Copy the SQL column names and exact values from the single row into key_values; include all target_columns and no extra keys.",
            "Do not round counts or invent derived values. The runtime will verify key_values against SQL.",
        ]
    else:
        requirements = [
            "Summarize the multi-row SQL result accurately and concisely in `answer`.",
            "In `key_values`, include `row_count` (exact returned_rows) and any exact headline numbers copied verbatim from sql_result rows (do NOT invent numbers not present in sql_result).",
            "Note any truncation or missing values in `limitations`.",
        ]
    payload: dict[str, Any] = {
        "question": question,
        "result_shape": result_shape,
        "target_columns": target_columns,
        "sql_result": json_safe(sql_result),
        "requirements": requirements,
        "output_schema": {
            "answer": "concise evidence-grounded answer",
            "key_values": {},
            "limitations": [],
        },
    }
    if resolved_metrics:
        payload["resolved_metric_definitions"] = _human_contracts(resolved_metrics)
    return [
        {"role": "system", "content": SYSTEM_MESSAGE},
        {"role": "user", "content": json.dumps(payload, ensure_ascii=False)},
    ]


# ---------------------------------------------------------------------------
# Multi-turn follow-up intent routing & context resolution prompt
# ---------------------------------------------------------------------------


def conversation_intent_messages(
    question: str,
    active_context: dict[str, Any],
    recent_turns: list[dict[str, Any]],
    table_catalog: list[dict[str, Any]],
    *,
    available_metrics: list[dict[str, Any]] | None = None,
    explicit_reference_turn_id: str | None = None,
    conversation_summary: str = "",
) -> list[dict[str, str]]:
    """Structured prompt for Follow-up Intent Router & Context Resolver."""
    payload: dict[str, Any] = {
        "current_user_question": question,
        "explicit_reference_turn_id": explicit_reference_turn_id,
        "active_analysis_context": active_context,
        "recent_turns": recent_turns,
        "conversation_summary": conversation_summary,
        "available_tables": table_catalog,
        "intent_definitions": {
            "NEW_TASK": "Starts an unrelated new analysis task; reset irrelevant prior constraints.",
            "REFINE": "Modifies filters, time range, metric, or exclusions on an existing analysis.",
            "DRILL_DOWN": "Breaks down an existing result into finer granularity or sub-dimensions (e.g., quarter -> month).",
            "COMPARE": "Adds comparison targets, periods, or YoY/MoM/group comparisons.",
            "EXPLAIN": "Asks why a trend/peak happened or asks for factor breakdown/interpretation.",
            "VERIFY": "Asks how a number was computed, what SQL/filters/tables/metrics were used, or inspects audit evidence.",
            "CLARIFY": "User request is genuinely ambiguous (e.g., unclear pronoun 'this/that' with multiple candidates).",
        },
        "rules": [
            "Inherit unchanged valid business constraints from the referenced turn or active_analysis_context ONLY when continuing that analysis.",
            "For NEW_TASK, do NOT inherit old filters, time ranges, or exclusions.",
            "Rewrite standalone_question as a self-contained, faithful question that preserves user intent without inventing unrequested conditions.",
            "If the user says 'remove this' or uses an ambiguous pronoun with multiple candidate filters/metrics, return intent='CLARIFY' with ambiguities and a concise clarification_question.",
            "Set requires_execution=false ONLY for VERIFY or direct deterministic reading of a complete, already-verified result (e.g., 'which quarter is highest?'); for REFINE, DRILL_DOWN, COMPARE, NEW_TASK, or EXPLAIN requiring factor queries, set requires_execution=true.",
        ],
        "output_schema": {
            "intent": "NEW_TASK | REFINE | DRILL_DOWN | COMPARE | EXPLAIN | VERIFY | CLARIFY",
            "referenced_turn_ids": ["turn_id"],
            "standalone_question": "self-contained rewritten question",
            "inherited_constraints": ["unchanged constraints kept from context"],
            "added_constraints": ["newly added constraints"],
            "updated_constraints": ["old -> new constraint updates"],
            "removed_constraints": ["explicitly removed constraints"],
            "requires_execution": True,
            "ambiguities": ["optional ambiguity descriptions"],
            "clarification_question": "empty unless intent=CLARIFY",
            "time_range": "optional updated time range string or null",
            "granularity": "optional updated granularity (e.g. month, quarter, year) or null",
            "group_by": ["optional updated group_by dimensions"],
            "comparison": "optional comparison target or null",
            "metric_ids": ["optional metric_ids"],
            "topic": "short analysis topic",
        },
    }
    if available_metrics:
        payload["available_metrics"] = available_metrics
    return [
        {"role": "system", "content": SYSTEM_MESSAGE},
        {"role": "user", "content": json.dumps(payload, ensure_ascii=False)},
    ]
