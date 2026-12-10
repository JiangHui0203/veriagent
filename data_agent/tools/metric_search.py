"""Frozen V0 metric lookup and optional local hybrid retrieval over business definitions."""

from __future__ import annotations

import json
import math
import re
import unicodedata
from collections import Counter
from functools import lru_cache
from typing import Any

from ..db import METRIC_CONTRACT_PATH
from ..schemas import ToolResult
from .metric_rules import machine_rules


METRICS: dict[str, dict[str, Any]] = {
    "order_count": {
        "display_name": "Order Count",
        "definition": "Number of distinct orders placed in the requested purchase period.",
        "grain": "order",
        "time_field": "order_purchase_timestamp",
        "default_scope": "all placed orders",
        "required_tables": ["orders"],
        "critical_rules": [
            "use COUNT(DISTINCT order_id)",
            "do not silently apply a delivered filter",
        ],
        "aliases": ["orders", "order count", "placed orders", "订单量", "订单数"],
    },
    "payment_value": {
        "display_name": "Customer Payment Value",
        "definition": "Total customer payment amount for delivered orders in the purchase period.",
        "grain": "payment to order",
        "time_field": "order_purchase_timestamp",
        "default_scope": "delivered",
        "required_tables": ["orders", "order_payments"],
        "critical_rules": [
            "aggregate payments to order_id before joining another one-to-many table",
            "do not treat payment value as accounting or net revenue",
        ],
        "aliases": [
            "payment",
            "customer payment",
            "customer payment value",
            "支付金额",
            "客户支付金额",
        ],
    },
    "avg_order_payment": {
        "display_name": "Average Payment per Order",
        "definition": "Average total customer payment per delivered order with payment records.",
        "grain": "order",
        "time_field": "order_purchase_timestamp",
        "default_scope": "delivered",
        "required_tables": ["orders", "order_payments"],
        "critical_rules": [
            "aggregate payments to order_id before averaging",
            "do not use AVG(payment_value) at payment-record grain",
        ],
        "aliases": [
            "average order payment",
            "average payment per order",
            "avg order payment",
            "平均每单支付",
            "平均订单支付",
        ],
    },
    "item_revenue": {
        "display_name": "Item Sales Value",
        "definition": "Total order-item price for delivered orders; it is not accounting revenue.",
        "grain": "order item",
        "time_field": "order_purchase_timestamp",
        "default_scope": "delivered",
        "required_tables": ["orders", "order_items"],
        "critical_rules": [
            "sum order_items.price at item grain",
            "display as Item Sales Value, not accounting revenue",
        ],
        "aliases": ["item sales", "item sales value", "item revenue", "商品销售额"],
    },
    "freight_value": {
        "display_name": "Freight Value",
        "definition": "Total freight amount recorded on order items for delivered orders.",
        "grain": "order item",
        "time_field": "order_purchase_timestamp",
        "default_scope": "delivered",
        "required_tables": ["orders", "order_items"],
        "critical_rules": [
            "sum order_items.freight_value",
            "do not multiply freight through a payment-table join",
        ],
        "aliases": ["freight", "freight value", "shipping value", "运费"],
    },
    "unique_customers": {
        "display_name": "Unique Customers",
        "definition": "Distinct real customers associated with delivered orders.",
        "grain": "customer",
        "time_field": "order_purchase_timestamp",
        "default_scope": "delivered",
        "required_tables": ["orders", "customers"],
        "critical_rules": [
            "join orders to customers with customer_id",
            "count DISTINCT customer_unique_id",
        ],
        "aliases": ["unique customer", "unique customers", "customer count", "独立客户"],
    },
}

UNSUPPORTED_ALIASES = (
    "net revenue",
    "net_revenue",
    "净收入",
)


def _normalize(text: str) -> str:
    return re.sub(r"\s+", " ", text.strip().lower().replace("_", " ").replace("-", " "))


def requests_unsupported_metric(text: str) -> bool:
    if not isinstance(text, str):
        return False
    normalized = _normalize(text)
    return any(_normalize(alias) in normalized for alias in UNSUPPORTED_ALIASES)


def search_metric_definition(query: str) -> ToolResult:
    if not isinstance(query, str) or not query.strip():
        return ToolResult(
            tool="search_metric_definition",
            ok=False,
            error_type="INVALID_ARGUMENT",
            error="query must be a non-empty string",
            retryable=False,
        )
    normalized_query = _normalize(query)
    if requests_unsupported_metric(normalized_query):
        reason = (
            "Net revenue is unsupported in Olist V0: the six-table database has no "
            "complete refund ledger and no frozen net revenue metric. "
            "payment_value and item_revenue are not net revenue."
        )
        return ToolResult(
            tool="search_metric_definition",
            ok=False,
            result={
                "query": query,
                "supported": False,
                "expected_action": "STOP_WITH_DATA_GAP",
                "contract_path": str(METRIC_CONTRACT_PATH),
            },
            error_type="UNSUPPORTED_METRIC",
            error=reason,
            retryable=False,
        )

    candidates = []
    for metric_id, definition in METRICS.items():
        aliases = [metric_id, *definition["aliases"]]
        for alias in aliases:
            normalized_alias = _normalize(alias)
            if normalized_query == normalized_alias or (
                f" {normalized_alias} " in f" {normalized_query} "
            ):
                candidates.append((len(normalized_alias), metric_id))

    if not candidates:
        return ToolResult(
            tool="search_metric_definition",
            ok=False,
            result={"query": query, "supported": False},
            error_type="METRIC_NOT_FOUND",
            error="No frozen V0 metric matched the query.",
            retryable=True,
        )

    metric_id = max(candidates)[1]
    definition = METRICS[metric_id]
    result = {
        "metric_id": metric_id,
        "display_name": definition["display_name"],
        "definition": definition["definition"],
        "grain": definition["grain"],
        "time_field": definition["time_field"],
        "default_scope": definition["default_scope"],
        "required_tables": list(definition["required_tables"]),
        "critical_rules": list(definition["critical_rules"]),
        "machine_rules": machine_rules(metric_id),
        "supported": True,
        "contract_path": str(METRIC_CONTRACT_PATH),
    }
    return ToolResult(tool="search_metric_definition", ok=True, result=result)


def _normalize_knowledge(text):
    return unicodedata.normalize("NFKC", text).casefold().replace("_", " ")


def _terms(text):
    for token in re.findall(r"[a-z0-9]+|[\u3400-\u9fff]+", text):
        if token.isascii() or len(token) == 1:
            yield token
        else:
            yield from (token[i:i + 2] for i in range(len(token) - 1))


def _grams(text):
    return Counter(text[i:i + 2] for i in range(len(text) - 1) if " " not in text[i:i + 2])


@lru_cache(maxsize=1)
def _index():
    docs = json.loads(METRIC_CONTRACT_PATH.with_name("metric_knowledge.json").read_text(encoding="utf-8"))
    index = []
    frequencies = Counter()
    for doc in docs:
        mid = doc["metric_id"]
        aliases = [mid, doc["name"], *doc["synonyms"], *METRICS.get(mid, {}).get("aliases", [])]
        names = _normalize_knowledge(" ".join(aliases))
        terms = Counter(_terms(f"{names} {names} {_normalize_knowledge(doc['calculation'])}"))
        grams = _grams(names)
        index.append((doc, terms, sum(terms.values()), grams, math.sqrt(sum(v*v for v in grams.values()))))
        frequencies.update(terms.keys())
    idf = {t: math.log1p((len(docs) - df + 0.5) / (df + 0.5)) for t, df in frequencies.items()}
    return index, idf, sum(row[2] for row in index) / len(index)


def search_metric_knowledge(query: str, top_k: int = 5) -> dict[str, Any]:
    """Rank business definitions locally; only six IDs have an executable V0 contract."""
    if not isinstance(query, str) or not query.strip():
        raise ValueError("query must be a non-empty string")
    if type(top_k) is not int or top_k < 1:
        raise ValueError("top_k must be a positive integer")
    index, idf, avg_len = _index()
    query_text = _normalize_knowledge(query.strip())
    tokens = sorted(set(_terms(query_text)))
    grams = _grams(query_text)
    norm = math.sqrt(sum(v*v for v in grams.values()))
    scores = []
    for doc, terms, length, name_grams, name_norm in index:
        factor = 1.2 * (0.25 + 0.75 * length / avg_len)
        bm25 = sum(idf[t] * terms[t] * 2.2 / (terms[t] + factor)
                   for t in tokens if t in terms)
        cosine = sum(v * name_grams[g] for g, v in grams.items()) / (norm * name_norm) if norm and name_norm else 0
        exact = query_text == _normalize_knowledge(doc["metric_id"])
        scores.append((bm25, cosine, exact, doc))
    best = max(row[0] for row in scores) or 1
    ranked = [(0.65 * bm25 / best + 0.35 * cosine + int(exact), doc)
              for bm25, cosine, exact, doc in scores if bm25 or cosine or exact]
    ranked.sort(key=lambda row: (-row[0], row[1]["metric_id"]))
    hits = [dict(doc, synonyms=list(doc["synonyms"]), score=round(score, 6), supported_in_v0=doc["metric_id"] in METRICS)
            for score, doc in ranked[:top_k]]
    return {"query": query, "top_k": top_k, "retrieved_metric_ids": [h["metric_id"] for h in hits], "hits": hits}
