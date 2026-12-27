#!/usr/bin/env python3
"""RCA-guided hard training task synthesizer for VeriAgent Post-Training v4 (RPO).

Synthesizes strictly non-leaking, DuckDB-verified, VerificationPipeline-verified hard
SQL training tasks targeting the 6 systemic failure families identified by AST-Diff RCA
on SFT-v2:
  1. F1_mixed_scope_status       : all-status order_count + delivered conditional payment/item/freight
  2. F2_mixed_scope_state_status : all-status order_count + state+delivered unique_customers & payment_value
  3. F3_mixed_scope_having       : all-status HAVING COUNT(*) >= K detail orders + delivered metrics
  4. F4_two_period_scalar        : single-row two-period comparison (counts, deltas, ratios)
  5. F5_payment_qual_subquery    : payment_type / installments IN-subquery qualification + full-order sum
  6. F6_multi_detail_preagg      : simultaneous order_items x order_payments pre-agg + distractors

Every candidate MUST pass:
  - 7-suite MultiBenchmarkContaminationGuard (zero eval leakage, threshold=0.65)
  - Read-only DuckDB execution returning exactly 1 non-null, non-zero numeric row
  - VerificationPipeline L1 + L2 + L3 checks (0 FAILs)
  - Exact DataAgentRunner(profile="v2") sql_generation_messages formatting
"""

from __future__ import annotations

import argparse
from collections import Counter
from datetime import date, timedelta
import hashlib
import json
from pathlib import Path
import random
import sys
from typing import Any

ROOT = Path(__file__).resolve().parents[2]
if str(ROOT.parent) not in sys.path:
    sys.path.insert(0, str(ROOT.parent))

from veriagent.data_agent.db import DEFAULT_DATABASE_PATH
from veriagent.data_agent.harness.database import EvidenceDB
from veriagent.data_agent.llm.prompts import sql_generation_messages
from veriagent.data_agent.tools.registry import create_registry
from veriagent.data_agent.verification import VerificationPipeline
from veriagent.post_training.contamination import build_full_contamination_guard


# Explicitly exclude exact calendar windows used in frozen Olist 88 eval tasks for extra safety
_EXCLUDED_WINDOWS = {
    ("2017-01-01", "2018-01-01"),
    ("2018-01-01", "2019-01-01"),
    ("2018-01-01", "2018-07-01"),
    ("2017-01-01", "2017-07-01"),
    ("2017-07-01", "2018-01-01"),
    ("2017-11-25", "2017-12-02"),
    ("2017-12-25", "2018-01-05"),
    ("2017-01-01", "2017-04-01"),
    ("2018-01-01", "2018-04-01"),
    ("2018-04-01", "2018-07-01"),
    ("2017-10-01", "2017-11-01"),
    ("2017-11-01", "2017-12-01"),
}

_STATES = ["RJ", "MG", "RS", "PR", "SC", "BA", "DF", "ES", "GO", "PE", "CE", "PA", "SP"]
_CATEGORIES = [
    "bed_bath_table",
    "health_beauty",
    "sports_leisure",
    "furniture_decor",
    "computers_accessories",
    "housewares",
    "watches_gifts",
    "telephony",
    "garden_tools",
    "auto",
    "toys",
    "cool_stuff",
]
_PAY_TYPES = [
    ("credit_card", "信用卡（credit_card）"),
    ("boleto", "银行票据（boleto）"),
    ("voucher", "代金券（voucher）"),
    ("debit_card", "借记卡（debit_card）"),
]
_DISTRACTORS = [
    "业务简报附带提到了卖家所在城市（seller_city），本次统计无需按卖家维度拆分。",
    "运营周报中同时附有商品重量（product_weight_g）与体积字段，本指标计算不涉及物流重量。",
    "虽然上游报表列出了评价星级（review_score），本次核数完全不需要评分数据。",
    "财务底稿中额外备注了分期手续费率，但此处仅按基础订单与支付事实表核算。",
]


def _rand_window(rng: random.Random, min_days: int = 20, max_days: int = 135) -> tuple[str, str, str]:
    base = date(2017, 1, 10)
    span_total = (date(2018, 8, 15) - base).days
    for _ in range(50):
        w = rng.randint(min_days, max_days)
        offset = rng.randint(0, span_total - w)
        s = base + timedelta(days=offset)
        e = s + timedelta(days=w)
        s_str, e_str = s.isoformat(), e.isoformat()
        if (s_str, e_str) not in _EXCLUDED_WINDOWS:
            end_inc = (e - timedelta(days=1)).isoformat()
            return s_str, e_str, end_inc
    raise RuntimeError("Failed to draw non-excluded date window")


def _window_phrase(rng: random.Random, s: str, e: str, end_inc: str) -> str:
    style = rng.randrange(3)
    if style == 0:
        return f"下单时间在 {s}（含）至 {e}（不含）之间"
    if style == 1:
        return f"购买日期从 {s} 至 {end_inc}（含首尾两天全天）"
    return f"按购买时间取半开区间 [{s}, {e})"


def _gen_f1_mixed_scope_status(rng: random.Random) -> dict[str, Any]:
    s, e, end_inc = _rand_window(rng, 25, 140)
    wp = _window_phrase(rng, s, e, end_inc)
    variant = rng.randrange(3)
    dist = rng.choice(_DISTRACTORS) + " " if rng.random() < 0.45 else ""
    if variant == 0:
        q = (
            f"{dist}针对{wp}的订单，同时核算两项口径不同的指标："
            f"全部状态（含未签收及取消）的订单数（order_count），以及其中状态为 delivered 订单的客户支付金额（payment_value）。"
            f"订单数不可按状态过滤，支付金额仅计入 delivered 订单。"
        )
        sql = (
            f"WITH base AS ("
            f"SELECT o.order_id, o.order_status FROM orders o "
            f"WHERE o.order_purchase_timestamp >= TIMESTAMP '{s}' AND o.order_purchase_timestamp < TIMESTAMP '{e}'"
            f"), pay_agg AS ("
            f"SELECT order_id, SUM(payment_value) AS total_pay FROM order_payments GROUP BY order_id"
            f") SELECT COUNT(DISTINCT b.order_id) AS order_count, "
            f"ROUND(SUM(CASE WHEN b.order_status = 'delivered' THEN p.total_pay END), 2) AS payment_value "
            f"FROM base b LEFT JOIN pay_agg p ON b.order_id = p.order_id"
        )
        return {
            "family": "F1_mixed_scope_status",
            "category": "grain_trap",
            "question": q,
            "sql": sql,
            "metrics": ["order_count", "payment_value"],
            "tables": ["orders", "order_payments"],
            "reason": "Keep all statuses in base CTE for order_count, pre-aggregate order_payments per order_id, and scope payment_value to delivered via CASE WHEN with LEFT JOIN.",
        }
    if variant == 1:
        st = rng.choice(_STATES)
        q = (
            f"{dist}统计买家位于 {st} 州且{wp}的订单：给出全部状态订单数（order_count），"
            f"以及其中已签收（delivered）订单的商品销售额（item_revenue）和运费（freight_value）。"
            f"注意订单数统计所有状态，商品销售额与运费仅统计 delivered 订单。"
        )
        sql = (
            f"WITH base AS ("
            f"SELECT o.order_id, o.order_status FROM orders o "
            f"JOIN customers c ON o.customer_id = c.customer_id "
            f"WHERE c.customer_state = '{st}' "
            f"AND o.order_purchase_timestamp >= TIMESTAMP '{s}' AND o.order_purchase_timestamp < TIMESTAMP '{e}'"
            f"), item_agg AS ("
            f"SELECT order_id, SUM(price) AS item_rev, SUM(freight_value) AS frt FROM order_items GROUP BY order_id"
            f") SELECT COUNT(DISTINCT b.order_id) AS order_count, "
            f"ROUND(SUM(CASE WHEN b.order_status = 'delivered' THEN i.item_rev END), 2) AS item_revenue, "
            f"ROUND(SUM(CASE WHEN b.order_status = 'delivered' THEN i.frt END), 2) AS freight_value "
            f"FROM base b LEFT JOIN item_agg i ON b.order_id = i.order_id"
        )
        return {
            "family": "F1_mixed_scope_status",
            "category": "grain_trap",
            "question": q,
            "sql": sql,
            "metrics": ["order_count", "item_revenue", "freight_value"],
            "tables": ["orders", "customers", "order_items"],
            "reason": "Filter state and purchase window without filtering status in base CTE; pre-aggregate order_items per order_id and isolate delivered revenue/freight using CASE WHEN.",
        }
    # variant 2: mixed status across payments + items simultaneously
    q = (
        f"{dist}核算{wp}的全部状态订单数（order_count），并给出其中 delivered 订单的"
        f"客户支付金额（payment_value）和商品销售额（item_revenue）。"
        f"订单数保留所有状态，金额指标仅计 delivered 且避免多明细表关联放大。"
    )
    sql = (
        f"WITH base AS ("
        f"SELECT o.order_id, o.order_status FROM orders o "
        f"WHERE o.order_purchase_timestamp >= TIMESTAMP '{s}' AND o.order_purchase_timestamp < TIMESTAMP '{e}'"
        f"), pay_agg AS ("
        f"SELECT order_id, SUM(payment_value) AS pv FROM order_payments GROUP BY order_id"
        f"), item_agg AS ("
        f"SELECT order_id, SUM(price) AS ir FROM order_items GROUP BY order_id"
        f") SELECT COUNT(DISTINCT b.order_id) AS order_count, "
        f"ROUND(SUM(CASE WHEN b.order_status = 'delivered' THEN p.pv END), 2) AS payment_value, "
        f"ROUND(SUM(CASE WHEN b.order_status = 'delivered' THEN i.ir END), 2) AS item_revenue "
        f"FROM base b LEFT JOIN pay_agg p ON b.order_id = p.order_id "
        f"LEFT JOIN item_agg i ON b.order_id = i.order_id"
    )
    return {
        "family": "F1_mixed_scope_status",
        "category": "grain_trap",
        "question": q,
        "sql": sql,
        "metrics": ["order_count", "payment_value", "item_revenue"],
        "tables": ["orders", "order_payments", "order_items"],
        "reason": "Use an unfiltered orders base CTE for all-status order_count, pre-aggregate both order_payments and order_items to order_id, and apply delivered scope via CASE WHEN.",
    }


def _gen_f2_mixed_scope_state_status(rng: random.Random) -> dict[str, Any]:
    s, e, end_inc = _rand_window(rng, 30, 140)
    wp = _window_phrase(rng, s, e, end_inc)
    st = rng.choice(_STATES)
    dist = rng.choice(_DISTRACTORS) + " " if rng.random() < 0.35 else ""
    q = (
        f"{dist}统计{wp}的全平台全部状态订单数（order_count），"
        f"以及其中买家位于 {st} 州且已签收（delivered）订单的独立真实消费者数（unique_customers）和客户支付金额（payment_value）。"
        f"注意 order_count 不限制州也不限制状态。"
    )
    sql = (
        f"WITH all_orders AS ("
        f"SELECT o.order_id FROM orders o "
        f"WHERE o.order_purchase_timestamp >= TIMESTAMP '{s}' AND o.order_purchase_timestamp < TIMESTAMP '{e}'"
        f"), scoped_delivered AS ("
        f"SELECT o.order_id, c.customer_unique_id FROM orders o "
        f"JOIN customers c ON o.customer_id = c.customer_id "
        f"WHERE o.order_status = 'delivered' AND c.customer_state = '{st}' "
        f"AND o.order_purchase_timestamp >= TIMESTAMP '{s}' AND o.order_purchase_timestamp < TIMESTAMP '{e}'"
        f"), pay_agg AS ("
        f"SELECT order_id, SUM(payment_value) AS pv FROM order_payments GROUP BY order_id"
        f") SELECT COUNT(DISTINCT a.order_id) AS order_count, "
        f"COUNT(DISTINCT sd.customer_unique_id) AS unique_customers, "
        f"ROUND(SUM(CASE WHEN sd.order_id IS NOT NULL THEN p.pv END), 2) AS payment_value "
        f"FROM all_orders a "
        f"LEFT JOIN scoped_delivered sd ON a.order_id = sd.order_id "
        f"LEFT JOIN pay_agg p ON sd.order_id = p.order_id"
    )
    return {
        "family": "F2_mixed_scope_state_status",
        "category": "grain_trap",
        "question": q,
        "sql": sql,
        "metrics": ["order_count", "unique_customers", "payment_value"],
        "tables": ["orders", "customers", "order_payments"],
        "reason": "Drive from an unfiltered all_orders CTE so order_count keeps all states and statuses, then LEFT JOIN the state+delivered CTE and pre-aggregated order_payments.",
    }


def _gen_f3_mixed_scope_having(rng: random.Random) -> dict[str, Any]:
    s, e, end_inc = _rand_window(rng, 45, 160)
    wp = _window_phrase(rng, s, e, end_inc)
    k = rng.choice([2, 3])
    variant = rng.randrange(3)
    if variant == 0:
        q = (
            f"在{wp}的全部状态订单中，筛出至少包含 {k} 条支付记录的订单，统计其订单数（order_count）与独立真实消费者数（unique_customers）。"
            f"不要过滤订单状态，并在单表子查询中统计支付记录条数。"
        )
        sql = (
            f"WITH multi_pay AS ("
            f"SELECT order_id FROM order_payments GROUP BY order_id HAVING COUNT(*) >= {k}"
            f") SELECT COUNT(DISTINCT o.order_id) AS order_count, "
            f"COUNT(DISTINCT c.customer_unique_id) AS unique_customers "
            f"FROM orders o JOIN customers c ON o.customer_id = c.customer_id "
            f"JOIN multi_pay mp ON o.order_id = mp.order_id "
            f"WHERE o.order_purchase_timestamp >= TIMESTAMP '{s}' AND o.order_purchase_timestamp < TIMESTAMP '{e}'"
        )
        return {
            "family": "F3_mixed_scope_having",
            "category": "grain_trap",
            "question": q,
            "sql": sql,
            "metrics": ["order_count", "unique_customers"],
            "tables": ["orders", "customers", "order_payments"],
            "reason": "Isolate HAVING COUNT(*) >= K inside single-table order_payments CTE and omit status filtering because the question asks for all statuses.",
        }
    if variant == 1:
        st = rng.choice(["SP", "RJ", "MG", "RS", "PR"])
        q = (
            f"在{wp}且买家在 {st} 州的全部状态订单中，找出至少有 {k} 条商品明细的订单，"
            f"给出全部状态订单数（order_count），以及其中 delivered 状态订单的客户支付金额（payment_value）。"
        )
        sql = (
            f"WITH multi_item AS ("
            f"SELECT order_id FROM order_items GROUP BY order_id HAVING COUNT(*) >= {k}"
            f"), pay_agg AS ("
            f"SELECT order_id, SUM(payment_value) AS pv FROM order_payments GROUP BY order_id"
            f"), base AS ("
            f"SELECT o.order_id, o.order_status FROM orders o "
            f"JOIN customers c ON o.customer_id = c.customer_id "
            f"JOIN multi_item mi ON o.order_id = mi.order_id "
            f"WHERE c.customer_state = '{st}' "
            f"AND o.order_purchase_timestamp >= TIMESTAMP '{s}' AND o.order_purchase_timestamp < TIMESTAMP '{e}'"
            f") SELECT COUNT(DISTINCT b.order_id) AS order_count, "
            f"ROUND(SUM(CASE WHEN b.order_status = 'delivered' THEN p.pv END), 2) AS payment_value "
            f"FROM base b LEFT JOIN pay_agg p ON b.order_id = p.order_id"
        )
        return {
            "family": "F3_mixed_scope_having",
            "category": "grain_trap",
            "question": q,
            "sql": sql,
            "metrics": ["order_count", "payment_value"],
            "tables": ["orders", "customers", "order_items", "order_payments"],
            "reason": "Isolate item count HAVING in a single-table CTE, pre-aggregate payments to order_id, keep all statuses in base for order_count, and scope payment_value to delivered via CASE WHEN.",
        }
    # variant 2: >=2 items AND >=2 payments, mixed status + payment + item_revenue + freight
    q = (
        f"统计{wp}的全部状态订单中，同时满足至少有 2 条商品明细且至少有 2 条支付记录的订单数（order_count），"
        f"以及其中 delivered 订单的客户支付金额（payment_value）、商品销售额（item_revenue）和运费（freight_value）。"
    )
    sql = (
        f"WITH item_agg AS ("
        f"SELECT order_id, COUNT(*) AS item_cnt, SUM(price) AS ir, SUM(freight_value) AS frt "
        f"FROM order_items GROUP BY order_id HAVING COUNT(*) >= 2"
        f"), pay_agg AS ("
        f"SELECT order_id, COUNT(*) AS pay_cnt, SUM(payment_value) AS pv "
        f"FROM order_payments GROUP BY order_id HAVING COUNT(*) >= 2"
        f"), base AS ("
        f"SELECT o.order_id, o.order_status FROM orders o "
        f"JOIN item_agg ia ON o.order_id = ia.order_id "
        f"JOIN pay_agg pa ON o.order_id = pa.order_id "
        f"WHERE o.order_purchase_timestamp >= TIMESTAMP '{s}' AND o.order_purchase_timestamp < TIMESTAMP '{e}'"
        f") SELECT COUNT(DISTINCT b.order_id) AS order_count, "
        f"ROUND(SUM(CASE WHEN b.order_status = 'delivered' THEN pa.pv END), 2) AS payment_value, "
        f"ROUND(SUM(CASE WHEN b.order_status = 'delivered' THEN ia.ir END), 2) AS item_revenue, "
        f"ROUND(SUM(CASE WHEN b.order_status = 'delivered' THEN ia.frt END), 2) AS freight_value "
        f"FROM base b LEFT JOIN pay_agg pa ON b.order_id = pa.order_id "
        f"LEFT JOIN item_agg ia ON b.order_id = ia.order_id"
    )
    return {
        "family": "F3_mixed_scope_having",
        "category": "grain_trap",
        "question": q,
        "sql": sql,
        "metrics": ["order_count", "payment_value", "item_revenue", "freight_value"],
        "tables": ["orders", "order_items", "order_payments"],
        "reason": "Pre-aggregate order_items and order_payments separately with independent HAVING COUNT(*) >= 2 filters, keep all statuses in base, and scope delivered metrics with CASE WHEN.",
    }


def _gen_f4_two_period_scalar(rng: random.Random) -> dict[str, Any]:
    # Pick two non-overlapping windows (either consecutive months or YoY same month/quarter)
    mode = rng.randrange(3)
    if mode == 0:
        # Two consecutive months delta in payment_value & order_count
        m_pairs = [
            ("2017-05-01", "2017-06-01", "2017-05-31", "2017-06-01", "2017-07-01", "2017-06-30"),
            ("2017-06-01", "2017-07-01", "2017-06-30", "2017-07-01", "2017-08-01", "2017-07-31"),
            ("2017-07-01", "2017-08-01", "2017-07-31", "2017-08-01", "2017-09-01", "2017-08-31"),
            ("2017-08-01", "2017-09-01", "2017-08-31", "2017-09-01", "2017-10-01", "2017-09-30"),
            ("2018-01-01", "2018-02-01", "2018-01-31", "2018-02-01", "2018-03-01", "2018-02-28"),
            ("2018-02-01", "2018-03-01", "2018-02-28", "2018-03-01", "2018-04-01", "2018-03-31"),
            ("2018-04-01", "2018-05-01", "2018-04-30", "2018-05-01", "2018-06-01", "2018-05-31"),
            ("2018-05-01", "2018-06-01", "2018-05-31", "2018-06-01", "2018-07-01", "2018-06-30"),
            ("2018-06-01", "2018-07-01", "2018-06-30", "2018-07-01", "2018-08-01", "2018-07-31"),
        ]
        s1, e1, e1_inc, s2, e2, e2_inc = rng.choice(m_pairs)
        st = rng.choice(["", "SP", "RJ", "MG", "RS"])
        st_phrase = f"{st} 州" if st else "全平台"
        st_join = "JOIN customers c ON o.customer_id = c.customer_id " if st else ""
        st_where = f"AND c.customer_state = '{st}' " if st else ""
        tables = ["orders", "customers"] if st else ["orders"]
        q = (
            f"比较 {st_phrase}已签收（delivered）订单在后一期（{s2} 至 {e2_inc}，含两端全天）相比前一期（{s1} 至 {e1_inc}，含两端全天）的"
            f"订单数环比变化量（后一期减前一期）。请单行仅返回 order_count_change。"
        )
        sql = (
            f"SELECT ("
            f"COUNT(DISTINCT CASE WHEN o.order_purchase_timestamp >= TIMESTAMP '{s2}' AND o.order_purchase_timestamp < TIMESTAMP '{e2}' THEN o.order_id END) - "
            f"COUNT(DISTINCT CASE WHEN o.order_purchase_timestamp >= TIMESTAMP '{s1}' AND o.order_purchase_timestamp < TIMESTAMP '{e1}' THEN o.order_id END)"
            f") AS order_count_change "
            f"FROM orders o {st_join}"
            f"WHERE o.order_status = 'delivered' {st_where}"
            f"AND o.order_purchase_timestamp >= TIMESTAMP '{s1}' AND o.order_purchase_timestamp < TIMESTAMP '{e2}'"
        )
        return {
            "family": "F4_two_period_scalar",
            "category": "time_window",
            "question": q,
            "sql": sql,
            "metrics": ["order_count"],
            "tables": tables,
            "reason": "Use single-row conditional COUNT(DISTINCT CASE WHEN ...) with half-open < next_day boundaries to compute period-over-period order_count_change.",
        }
    if mode == 1:
        # YoY payment_value delta or ratio
        yoy_pairs = [
            ("2017-04-01", "2017-05-01", "2017-04-30", "2018-04-01", "2018-05-01", "2018-04-30"),
            ("2017-05-01", "2017-06-01", "2017-05-31", "2018-05-01", "2018-06-01", "2018-05-31"),
            ("2017-06-01", "2017-07-01", "2017-06-30", "2018-06-01", "2018-07-01", "2018-06-30"),
            ("2017-07-01", "2017-08-01", "2017-07-31", "2018-07-01", "2018-08-01", "2018-07-31"),
            ("2017-04-01", "2017-07-01", "2017-06-30", "2018-04-01", "2018-07-01", "2018-06-30"),
            ("2017-02-01", "2017-05-01", "2017-04-30", "2018-02-01", "2018-05-01", "2018-04-30"),
        ]
        s1, e1, e1_inc, s2, e2, e2_inc = rng.choice(yoy_pairs)
        is_ratio = rng.random() < 0.5
        if is_ratio:
            q = (
                f"计算已签收（delivered）订单在 {s2} 至 {e2_inc}（含两端）与去年同期 {s1} 至 {e1_inc}（含两端）的"
                f"客户支付金额比值（后期 / 去年同期，保留 4 位小数）。请单行返回 payment_value_ratio。"
            )
            sql = (
                f"WITH pay_agg AS (SELECT order_id, SUM(payment_value) AS pv FROM order_payments GROUP BY order_id), "
                f"agg AS ("
                f"SELECT SUM(CASE WHEN o.order_purchase_timestamp >= TIMESTAMP '{s1}' AND o.order_purchase_timestamp < TIMESTAMP '{e1}' THEN p.pv END) AS p1, "
                f"SUM(CASE WHEN o.order_purchase_timestamp >= TIMESTAMP '{s2}' AND o.order_purchase_timestamp < TIMESTAMP '{e2}' THEN p.pv END) AS p2 "
                f"FROM orders o JOIN pay_agg p ON o.order_id = p.order_id WHERE o.order_status = 'delivered'"
                f") SELECT ROUND(p2 / p1, 4) AS payment_value_ratio FROM agg"
            )
        else:
            q = (
                f"计算已签收（delivered）订单在 {s2} 至 {e2_inc}（含两端）相比去年同期 {s1} 至 {e1_inc}（含两端）的"
                f"客户支付金额同比增长额（后期减前期）。请单行仅返回 payment_value_yoy_growth。"
            )
            sql = (
                f"WITH pay_agg AS (SELECT order_id, SUM(payment_value) AS pv FROM order_payments GROUP BY order_id) "
                f"SELECT ROUND("
                f"SUM(CASE WHEN o.order_purchase_timestamp >= TIMESTAMP '{s2}' AND o.order_purchase_timestamp < TIMESTAMP '{e2}' THEN p.pv ELSE 0 END) - "
                f"SUM(CASE WHEN o.order_purchase_timestamp >= TIMESTAMP '{s1}' AND o.order_purchase_timestamp < TIMESTAMP '{e1}' THEN p.pv ELSE 0 END), 2"
                f") AS payment_value_yoy_growth "
                f"FROM orders o JOIN pay_agg p ON o.order_id = p.order_id WHERE o.order_status = 'delivered'"
            )
        return {
            "family": "F4_two_period_scalar",
            "category": "time_window",
            "question": q,
            "sql": sql,
            "metrics": ["payment_value"],
            "tables": ["orders", "order_payments"],
            "reason": "Pre-aggregate order_payments per order_id and use single-row conditional aggregation with half-open < next_day bounds for YoY comparison.",
        }
    # mode 2: Side-by-side 4 columns in ONE row (never UNION ALL summed together!)
    s1, e1, e1_inc = _rand_window(rng, 25, 60)
    d1_end = date.fromisoformat(e1)
    s2_d = d1_end + timedelta(days=rng.randint(5, 30))
    if s2_d > date(2018, 7, 15):
        s1_d = date(2017, 3, 1) + timedelta(days=rng.randint(0, 120))
        e1_d = s1_d + timedelta(days=30)
        s2_d = e1_d + timedelta(days=30)
        e2_d = s2_d + timedelta(days=30)
        s1, e1, e1_inc = s1_d.isoformat(), e1_d.isoformat(), (e1_d - timedelta(days=1)).isoformat()
    else:
        e2_d = min(date(2018, 8, 20), s2_d + timedelta(days=30))
    s2, e2, e2_inc = s2_d.isoformat(), e2_d.isoformat(), (e2_d - timedelta(days=1)).isoformat()
    q = (
        f"分别统计第一期（{s1} 至 {e1_inc}，含两端）与第二期（{s2} 至 {e2_inc}，含两端）已签收（delivered）订单的订单数与客户支付金额。"
        f"请在同一行输出 4 列：order_count_p1、payment_value_p1、order_count_p2、payment_value_p2，切勿合并两期数值。"
    )
    sql = (
        f"WITH pay_agg AS (SELECT order_id, SUM(payment_value) AS pv FROM order_payments GROUP BY order_id) "
        f"SELECT "
        f"COUNT(DISTINCT CASE WHEN o.order_purchase_timestamp >= TIMESTAMP '{s1}' AND o.order_purchase_timestamp < TIMESTAMP '{e1}' THEN o.order_id END) AS order_count_p1, "
        f"ROUND(SUM(CASE WHEN o.order_purchase_timestamp >= TIMESTAMP '{s1}' AND o.order_purchase_timestamp < TIMESTAMP '{e1}' THEN p.pv END), 2) AS payment_value_p1, "
        f"COUNT(DISTINCT CASE WHEN o.order_purchase_timestamp >= TIMESTAMP '{s2}' AND o.order_purchase_timestamp < TIMESTAMP '{e2}' THEN o.order_id END) AS order_count_p2, "
        f"ROUND(SUM(CASE WHEN o.order_purchase_timestamp >= TIMESTAMP '{s2}' AND o.order_purchase_timestamp < TIMESTAMP '{e2}' THEN p.pv END), 2) AS payment_value_p2 "
        f"FROM orders o JOIN pay_agg p ON o.order_id = p.order_id WHERE o.order_status = 'delivered'"
    )
    return {
        "family": "F4_two_period_scalar",
        "category": "time_window",
        "question": q,
        "sql": sql,
        "metrics": ["order_count", "payment_value"],
        "tables": ["orders", "order_payments"],
        "reason": "Return all four two-period columns in one aggregate row via conditional CASE WHEN over pre-aggregated payments using half-open date upper bounds.",
    }


def _gen_f5_payment_qual_subquery(rng: random.Random) -> dict[str, Any]:
    s, e, end_inc = _rand_window(rng, 35, 150)
    wp = _window_phrase(rng, s, e, end_inc)
    variant = rng.randrange(2)
    st = rng.choice(["", "SP", "RJ", "MG", "RS", "PR"])
    st_phrase = f"买家位于 {st} 州的" if st else ""
    st_join = "JOIN customers c ON o.customer_id = c.customer_id " if st else ""
    st_where = f"AND c.customer_state = '{st}' " if st else ""
    tables = ["orders", "customers", "order_payments"] if st else ["orders", "order_payments"]

    if variant == 0:
        inst = rng.choice([2, 3, 4, 6])
        q = (
            f"统计{wp}、{st_phrase}已签收（delivered）订单中，存在信用卡（credit_card）且分期数至少 {inst} 期支付记录的订单的"
            f"平均每单支付金额（avg_order_payment）和客户支付金额（payment_value）。"
            f"注意：分期条件仅用于圈定合格订单，支付指标须包含这些合格订单的全部支付流水（含混合支付的其余行）。"
        )
        sql = (
            f"WITH qual AS ("
            f"SELECT DISTINCT order_id FROM order_payments "
            f"WHERE payment_type = 'credit_card' AND payment_installments >= {inst}"
            f"), pay_agg AS ("
            f"SELECT order_id, SUM(payment_value) AS order_total FROM order_payments GROUP BY order_id"
            f") SELECT ROUND(SUM(pa.order_total) / COUNT(DISTINCT o.order_id), 4) AS avg_order_payment, "
            f"ROUND(SUM(pa.order_total), 2) AS payment_value "
            f"FROM orders o {st_join}JOIN qual q ON o.order_id = q.order_id "
            f"JOIN pay_agg pa ON o.order_id = pa.order_id "
            f"WHERE o.order_status = 'delivered' {st_where}"
            f"AND o.order_purchase_timestamp >= TIMESTAMP '{s}' AND o.order_purchase_timestamp < TIMESTAMP '{e}'"
        )
        return {
            "family": "F5_payment_qual_subquery",
            "category": "grain_trap",
            "question": q,
            "sql": sql,
            "metrics": ["avg_order_payment", "payment_value"],
            "tables": tables,
            "reason": "Qualify order_ids in a separate DISTINCT CTE on credit_card & installments >= K, then join full pre-aggregated order_payments totals so non-credit-card payment rows on those orders are preserved.",
        }
    ptype, ptype_zh = rng.choice(_PAY_TYPES[:3])
    q = (
        f"核算{wp}、{st_phrase}已签收（delivered）且至少有一条 {ptype_zh} 支付记录的订单："
        f"给出订单数（order_count）和客户支付金额（payment_value）。"
        f"支付金额必须汇总合格订单的全部支付行，而不是仅统计 {ptype} 这一支付方式。"
    )
    sql = (
        f"WITH qual AS ("
        f"SELECT DISTINCT order_id FROM order_payments WHERE payment_type = '{ptype}'"
        f"), pay_agg AS ("
        f"SELECT order_id, SUM(payment_value) AS order_total FROM order_payments GROUP BY order_id"
        f") SELECT COUNT(DISTINCT o.order_id) AS order_count, "
        f"ROUND(SUM(pa.order_total), 2) AS payment_value "
        f"FROM orders o {st_join}JOIN qual q ON o.order_id = q.order_id "
        f"JOIN pay_agg pa ON o.order_id = pa.order_id "
        f"WHERE o.order_status = 'delivered' {st_where}"
        f"AND o.order_purchase_timestamp >= TIMESTAMP '{s}' AND o.order_purchase_timestamp < TIMESTAMP '{e}'"
    )
    return {
        "family": "F5_payment_qual_subquery",
        "category": "grain_trap",
        "question": q,
        "sql": sql,
        "metrics": ["order_count", "payment_value"],
        "tables": tables,
        "reason": "Separate payment_type qualification into a DISTINCT order_id CTE and sum ALL payment rows per qualifying order via pay_agg.",
    }


def _gen_f6_multi_detail_preagg(rng: random.Random) -> dict[str, Any]:
    s, e, end_inc = _rand_window(rng, 30, 150)
    wp = _window_phrase(rng, s, e, end_inc)
    dist = rng.choice(_DISTRACTORS)
    variant = rng.randrange(2)
    if variant == 0:
        cat = rng.choice(_CATEGORIES)
        q = (
            f"{dist} 针对{wp}已签收（delivered）且包含英文类目「{cat}」商品的订单，"
            f"统计这些订单的独立真实消费者数（unique_customers）、全部客户支付金额（payment_value）、以及该类目商品的商品销售额（item_revenue）和运费（freight_value）。"
            f"请务必先分别按 order_id 预聚合支付表与明细表，防止多对多扇出。"
        )
        sql = (
            f"WITH cat_items AS ("
            f"SELECT i.order_id, SUM(i.price) AS ir, SUM(i.freight_value) AS frt "
            f"FROM order_items i JOIN products pr ON i.product_id = pr.product_id "
            f"JOIN category_translation ct ON pr.product_category_name = ct.product_category_name "
            f"WHERE ct.product_category_name_english = '{cat}' GROUP BY i.order_id"
            f"), pay_agg AS ("
            f"SELECT order_id, SUM(payment_value) AS pv FROM order_payments GROUP BY order_id"
            f") SELECT COUNT(DISTINCT c.customer_unique_id) AS unique_customers, "
            f"ROUND(SUM(pa.pv), 2) AS payment_value, "
            f"ROUND(SUM(ci.ir), 2) AS item_revenue, "
            f"ROUND(SUM(ci.frt), 2) AS freight_value "
            f"FROM orders o JOIN customers c ON o.customer_id = c.customer_id "
            f"JOIN cat_items ci ON o.order_id = ci.order_id "
            f"JOIN pay_agg pa ON o.order_id = pa.order_id "
            f"WHERE o.order_status = 'delivered' "
            f"AND o.order_purchase_timestamp >= TIMESTAMP '{s}' AND o.order_purchase_timestamp < TIMESTAMP '{e}'"
        )
        return {
            "family": "F6_multi_detail_preagg",
            "category": "distractor",
            "question": q,
            "sql": sql,
            "metrics": ["unique_customers", "payment_value", "item_revenue", "freight_value"],
            "tables": ["orders", "customers", "order_items", "products", "category_translation", "order_payments"],
            "reason": "Ignore distractor text, pre-aggregate category-filtered order_items and full order_payments independently by order_id to eliminate join fanout, and use customer_unique_id.",
        }
    st = rng.choice(_STATES)
    q = (
        f"{dist} 统计买家位于 {st} 州且{wp}已签收（delivered）订单的"
        f"客户支付金额（payment_value）、商品销售额（item_revenue）、运费（freight_value）和平均每单支付金额（avg_order_payment）。"
    )
    sql = (
        f"WITH pay_agg AS ("
        f"SELECT order_id, SUM(payment_value) AS pv FROM order_payments GROUP BY order_id"
        f"), item_agg AS ("
        f"SELECT order_id, SUM(price) AS ir, SUM(freight_value) AS frt FROM order_items GROUP BY order_id"
        f") SELECT ROUND(SUM(pa.pv), 2) AS payment_value, "
        f"ROUND(SUM(ia.ir), 2) AS item_revenue, "
        f"ROUND(SUM(ia.frt), 2) AS freight_value, "
        f"ROUND(SUM(pa.pv) / COUNT(DISTINCT o.order_id), 4) AS avg_order_payment "
        f"FROM orders o JOIN customers c ON o.customer_id = c.customer_id "
        f"JOIN pay_agg pa ON o.order_id = pa.order_id "
        f"JOIN item_agg ia ON o.order_id = ia.order_id "
        f"WHERE o.order_status = 'delivered' AND c.customer_state = '{st}' "
        f"AND o.order_purchase_timestamp >= TIMESTAMP '{s}' AND o.order_purchase_timestamp < TIMESTAMP '{e}'"
    )
    return {
        "family": "F6_multi_detail_preagg",
        "category": "distractor",
        "question": q,
        "sql": sql,
        "metrics": ["payment_value", "item_revenue", "freight_value", "avg_order_payment"],
        "tables": ["orders", "customers", "order_payments", "order_items"],
        "reason": "Pre-aggregate order_payments and order_items to order_id grain before joining to delivered orders in the requested state, and compute avg_order_payment at order grain.",
    }


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--database", type=Path, default=DEFAULT_DATABASE_PATH)
    parser.add_argument("--out-dir", type=Path, default=ROOT / "results/post_training/train_v4_hard")
    parser.add_argument("--seed", type=int, default=20261227)
    args = parser.parse_args()

    rng = random.Random(args.seed)
    guard = build_full_contamination_guard()
    db = EvidenceDB(args.database, timeout=5.0)
    vp = VerificationPipeline(
        db,
        mode="strict",
        detail_tables=["order_items", "order_payments"],
        unique_parent_tables={"orders": {"order_id"}, "customers": {"customer_id"}, "products": {"product_id"}},
    )
    registry = create_registry(args.database)
    metric_cache: dict[str, dict[str, Any]] = {}
    schema_cache: dict[str, dict[str, Any]] = {}

    def get_metric(mid: str) -> dict[str, Any]:
        if mid not in metric_cache:
            res = registry.call("search_metric_definition", {"query": mid})
            if not res.ok:
                raise RuntimeError(f"search_metric_definition failed for {mid}: {res.error}")
            metric_cache[mid] = res.result
        return metric_cache[mid]

    def get_schema(table: str) -> dict[str, Any]:
        if table not in schema_cache:
            res = registry.call("inspect_schema", {"table_name": table})
            if not res.ok:
                raise RuntimeError(f"inspect_schema failed for {table}: {res.error}")
            schema_cache[table] = res.result
        return schema_cache[table]

    quotas = [
        (_gen_f1_mixed_scope_status, 50),
        (_gen_f2_mixed_scope_state_status, 40),
        (_gen_f3_mixed_scope_having, 40),
        (_gen_f4_two_period_scalar, 45),
        (_gen_f5_payment_qual_subquery, 40),
        (_gen_f6_multi_detail_preagg, 45),
    ]

    tasks: list[dict[str, Any]] = []
    references: dict[str, dict[str, Any]] = {}
    prompts: list[dict[str, Any]] = []
    seen_q: set[str] = set()
    rejected_stats = Counter()
    family_counts = Counter()

    for gen_fn, target in quotas:
        got = 0
        attempts = 0
        while got < target and attempts < target * 25:
            attempts += 1
            cand = gen_fn(rng)
            q = cand["question"]
            sql = cand["sql"]
            if q in seen_q:
                rejected_stats["dup_q"] += 1
                continue
            if guard.rejects(q, sql):
                rejected_stats["contaminated"] += 1
                continue
            try:
                res = db.execute(sql)
            except Exception:
                rejected_stats["exec_err"] += 1
                continue
            rows = res.get("rows") or []
            if len(rows) != 1 or any(v is None for v in rows[0]):
                rejected_stats["null_or_non_scalar"] += 1
                continue
            if all(isinstance(v, (int, float)) and abs(float(v)) < 1e-12 for v in rows[0]):
                rejected_stats["all_zero"] += 1
                continue

            checks = vp.verify_sql_candidate(sql, res, metric_ids=cand["metrics"], question=q)
            fails = [c.check_id for c in checks if c.status == "FAIL"]
            if fails:
                rejected_stats[f"vp_fail:{fails[0]}"] += 1
                continue

            tid = f"RCA4_{cand['family'][:2]}_{hashlib.sha256(q.encode('utf-8')).hexdigest()[:10]}"
            seen_q.add(q)
            gold_result = dict(zip(res["columns"], [str(v) for v in rows[0]]))
            resolved_metrics = [get_metric(m) for m in cand["metrics"]]
            schemas = [get_schema(t) for t in cand["tables"]]
            msgs = sql_generation_messages(q, resolved_metrics, schemas, profile="v2")
            chosen_json = json.dumps({"sql": sql, "reason": cand["reason"]}, ensure_ascii=False)

            tasks.append({"task_id": tid, "question": q, "is_answerable": True, "family": cand["family"]})
            references[tid] = {
                "task_id": tid,
                "category": cand["category"],
                "family": cand["family"],
                "difficulty": "hard",
                "is_answerable": True,
                "gold_sql": sql,
                "gold_result": gold_result,
                "metric_ids": cand["metrics"],
                "tables": cand["tables"],
            }
            prompts.append(
                {
                    "task_id": tid,
                    "family": cand["family"],
                    "category": cand["category"],
                    "messages": msgs,
                    "chosen_value": chosen_json,
                    "gold_sql": sql,
                    "gold_result": gold_result,
                }
            )
            got += 1
            family_counts[cand["family"]] += 1

    args.out_dir.mkdir(parents=True, exist_ok=True)
    (args.out_dir / "tasks.jsonl").write_text(
        "\n".join(json.dumps(t, ensure_ascii=False) for t in tasks) + "\n", encoding="utf-8"
    )
    (args.out_dir / "references.json").write_text(
        json.dumps(references, ensure_ascii=False, indent=2), encoding="utf-8"
    )
    (args.out_dir / "prompts.jsonl").write_text(
        "\n".join(json.dumps(p, ensure_ascii=False) for p in prompts) + "\n", encoding="utf-8"
    )
    summary = {
        "total_tasks": len(tasks),
        "by_family": dict(family_counts),
        "rejected_stats": dict(rejected_stats),
        "protected_suites": sorted(guard.suite_names),
    }
    (args.out_dir / "summary.json").write_text(json.dumps(summary, indent=2, ensure_ascii=False), encoding="utf-8")
    print(json.dumps(summary, indent=2, ensure_ascii=False))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
