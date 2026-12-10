"""Extended benchmark task definitions: 100~120 scenarios across 4 dimensions.

Dimensions:
  (a) time_window   – YoY / MoM / cross-month / rolling-window queries
  (b) grain_trap    – dedup, many-to-many joins, NULL payment denominator
  (c) distractor    – decoy tables / fields injected into the question
  (d) unanswerable  – data-insufficient / out-of-range / unsupported metric

Each task carries:
  task_id, category, difficulty, is_answerable,
  gold_sql (None for unanswerable), expected_refusal_reason (optional),
  question (Chinese NL)

Gold SQL is pre-validated via DuckDB in build_extended_catalog.py;
this file is intentionally SQL-only (no model calls).
"""

from __future__ import annotations

from dataclasses import asdict, dataclass, field
from typing import Optional

VERSION = "olist_extended_v1"

CATEGORIES = frozenset({"time_window", "grain_trap", "distractor", "unanswerable"})
DIFFICULTIES = frozenset({"easy", "medium", "hard"})


@dataclass(frozen=True)
class ExtendedTask:
    task_id: str
    category: str
    difficulty: str
    is_answerable: bool
    question: str
    gold_sql: Optional[str] = None          # None iff is_answerable is False
    expected_refusal_reason: Optional[str] = None   # for unanswerable tasks

    def __post_init__(self) -> None:
        if self.category not in CATEGORIES:
            raise ValueError(f"Unknown category: {self.category}")
        if self.difficulty not in DIFFICULTIES:
            raise ValueError(f"Unknown difficulty: {self.difficulty}")
        if self.is_answerable and self.gold_sql is None:
            raise ValueError(f"Answerable task {self.task_id} must have gold_sql")
        if not self.is_answerable and self.gold_sql is not None:
            raise ValueError(f"Unanswerable task {self.task_id} must not have gold_sql")
        if not self.is_answerable and not self.expected_refusal_reason:
            raise ValueError(f"Unanswerable task {self.task_id} must have expected_refusal_reason")

    def to_dict(self) -> dict:
        return asdict(self)

    def task(self) -> dict:
        """Minimal runtime dict (question only, no gold)."""
        return {"task_id": self.task_id, "question": self.question,
                "is_answerable": self.is_answerable}


# ---------------------------------------------------------------------------
# (a) TIME_WINDOW – 25 scenarios
# ---------------------------------------------------------------------------
_TW = [
    # ---- YoY comparisons ----
    ExtendedTask(
        task_id="TW01", category="time_window", difficulty="medium",
        is_answerable=True,
        question=(
            "分别统计 2017 年全年（2017-01-01 至 2017-12-31，含两端）和 "
            "2018 年同期（2018-01-01 至 2018-12-31，含两端）的已签收订单数量，"
            "以及各期客户支付金额。请给出两期的 订单数 和 客户支付金额。"
        ),
        gold_sql="""
WITH p AS (SELECT order_id, SUM(payment_value) AS total FROM order_payments GROUP BY order_id)
SELECT
  COUNT(DISTINCT CASE WHEN o.order_purchase_timestamp >= TIMESTAMP '2017-01-01'
                       AND o.order_purchase_timestamp <= TIMESTAMP '2017-12-31'
                       AND o.order_status='delivered' THEN o.order_id END) AS order_count_2017,
  SUM(CASE WHEN o.order_purchase_timestamp >= TIMESTAMP '2017-01-01'
            AND o.order_purchase_timestamp <= TIMESTAMP '2017-12-31'
            AND o.order_status='delivered' THEN p.total END)              AS payment_value_2017,
  COUNT(DISTINCT CASE WHEN o.order_purchase_timestamp >= TIMESTAMP '2018-01-01'
                       AND o.order_purchase_timestamp <= TIMESTAMP '2018-12-31'
                       AND o.order_status='delivered' THEN o.order_id END) AS order_count_2018,
  SUM(CASE WHEN o.order_purchase_timestamp >= TIMESTAMP '2018-01-01'
            AND o.order_purchase_timestamp <= TIMESTAMP '2018-12-31'
            AND o.order_status='delivered' THEN p.total END)              AS payment_value_2018
FROM orders o
JOIN customers c ON o.customer_id = c.customer_id
LEFT JOIN p USING(order_id)
""",
    ),
    ExtendedTask(
        task_id="TW02", category="time_window", difficulty="hard",
        is_answerable=True,
        question=(
            "计算 2018 年 Q1（2018-01-01 至 2018-03-31，含两端）相比 "
            "2017 年 Q1（2017-01-01 至 2017-03-31，含两端）的已签收订单客户支付金额同比增长额。"
            "请仅返回同比增长额（2018Q1 减 2017Q1）。"
        ),
        gold_sql="""
WITH p AS (SELECT order_id, SUM(payment_value) AS total FROM order_payments GROUP BY order_id),
q17 AS (
  SELECT SUM(p.total) AS pv
  FROM orders o JOIN p USING(order_id)
  WHERE o.order_status='delivered'
    AND o.order_purchase_timestamp >= TIMESTAMP '2017-01-01'
    AND o.order_purchase_timestamp <= TIMESTAMP '2017-03-31'
),
q18 AS (
  SELECT SUM(p.total) AS pv
  FROM orders o JOIN p USING(order_id)
  WHERE o.order_status='delivered'
    AND o.order_purchase_timestamp >= TIMESTAMP '2018-01-01'
    AND o.order_purchase_timestamp <= TIMESTAMP '2018-03-31'
)
SELECT (q18.pv - q17.pv) AS payment_value_yoy_growth
FROM q17 CROSS JOIN q18
""",
    ),
    ExtendedTask(
        task_id="TW03", category="time_window", difficulty="medium",
        is_answerable=True,
        question=(
            "统计 2017 年 11 月（2017-11-01 至 2017-11-30，含两端）"
            "与 2017 年 10 月（2017-10-01 至 2017-10-31，含两端）相比，"
            "已签收订单数量的环比变化量（11 月减 10 月）。"
        ),
        gold_sql="""
SELECT
  COUNT(DISTINCT CASE WHEN order_purchase_timestamp >= TIMESTAMP '2017-11-01'
                       AND order_purchase_timestamp <= TIMESTAMP '2017-11-30'
                       AND order_status='delivered' THEN order_id END)
  - COUNT(DISTINCT CASE WHEN order_purchase_timestamp >= TIMESTAMP '2017-10-01'
                         AND order_purchase_timestamp <= TIMESTAMP '2017-10-31'
                         AND order_status='delivered' THEN order_id END)
  AS order_count_mom_change
FROM orders
""",
    ),
    ExtendedTask(
        task_id="TW04", category="time_window", difficulty="easy",
        is_answerable=True,
        question=(
            "统计购买时间从 2017-01-01（含）到 2017-04-01（不含）的已签收订单的客户支付金额，"
            "以及购买时间从 2017-04-01（含）到 2017-07-01（不含）的已签收订单的客户支付金额。"
            "请分别给出两个季度的客户支付金额。"
        ),
        gold_sql="""
WITH p AS (SELECT order_id, SUM(payment_value) AS total FROM order_payments GROUP BY order_id)
SELECT
  SUM(CASE WHEN o.order_purchase_timestamp >= TIMESTAMP '2017-01-01'
            AND o.order_purchase_timestamp < TIMESTAMP '2017-04-01'
            AND o.order_status='delivered' THEN p.total END) AS payment_value_q1,
  SUM(CASE WHEN o.order_purchase_timestamp >= TIMESTAMP '2017-04-01'
            AND o.order_purchase_timestamp < TIMESTAMP '2017-07-01'
            AND o.order_status='delivered' THEN p.total END) AS payment_value_q2
FROM orders o LEFT JOIN p USING(order_id)
""",
    ),
    ExtendedTask(
        task_id="TW05", category="time_window", difficulty="hard",
        is_answerable=True,
        question=(
            "计算以每月为窗口的滚动 3 个月已签收订单数：2018-01 月、2018-02 月、2018-03 月。"
            "每月窗口定义：该月 1 日（含）到下月 1 日（不含）。"
            "请分别给出三个月窗口各自的订单数。"
        ),
        gold_sql="""
SELECT
  COUNT(DISTINCT CASE WHEN order_purchase_timestamp >= TIMESTAMP '2018-01-01'
                       AND order_purchase_timestamp < TIMESTAMP '2018-02-01'
                       AND order_status='delivered' THEN order_id END) AS order_count_2018_01,
  COUNT(DISTINCT CASE WHEN order_purchase_timestamp >= TIMESTAMP '2018-02-01'
                       AND order_purchase_timestamp < TIMESTAMP '2018-03-01'
                       AND order_status='delivered' THEN order_id END) AS order_count_2018_02,
  COUNT(DISTINCT CASE WHEN order_purchase_timestamp >= TIMESTAMP '2018-03-01'
                       AND order_purchase_timestamp < TIMESTAMP '2018-04-01'
                       AND order_status='delivered' THEN order_id END) AS order_count_2018_03
FROM orders
""",
    ),
    ExtendedTask(
        task_id="TW06", category="time_window", difficulty="medium",
        is_answerable=True,
        question=(
            "统计购买时间从 2017-11-25（含）到 2017-12-02（不含）的所有状态订单的订单数，"
            "以及其中状态为 delivered 的订单的客户支付金额。"
        ),
        gold_sql="""
WITH base AS (
  SELECT o.order_id, o.order_status
  FROM orders o
  WHERE o.order_purchase_timestamp >= TIMESTAMP '2017-11-25'
    AND o.order_purchase_timestamp < TIMESTAMP '2017-12-02'
),
p AS (SELECT order_id, SUM(payment_value) AS total FROM order_payments GROUP BY order_id)
SELECT
  COUNT(DISTINCT b.order_id) AS order_count,
  SUM(CASE WHEN b.order_status='delivered' THEN p.total END) AS payment_value
FROM base b LEFT JOIN p USING(order_id)
""",
    ),
    ExtendedTask(
        task_id="TW07", category="time_window", difficulty="medium",
        is_answerable=True,
        question=(
            "统计购买时间从 2018-05-01（含）到 2018-06-01（不含）"
            "且实际签收时间从 2018-06-01（含）到 2018-07-01（不含）的已签收订单的"
            "平均每单支付金额 和 客户支付金额。"
        ),
        gold_sql="""
WITH base AS (
  SELECT o.order_id
  FROM orders o
  WHERE o.order_status='delivered'
    AND o.order_purchase_timestamp >= TIMESTAMP '2018-05-01'
    AND o.order_purchase_timestamp < TIMESTAMP '2018-06-01'
    AND o.order_delivered_customer_date >= TIMESTAMP '2018-06-01'
    AND o.order_delivered_customer_date < TIMESTAMP '2018-07-01'
),
p AS (SELECT order_id, SUM(payment_value) AS total FROM order_payments GROUP BY order_id)
SELECT
  AVG(p.total) AS avg_order_payment,
  SUM(p.total) AS payment_value
FROM base b JOIN p USING(order_id)
""",
    ),
    ExtendedTask(
        task_id="TW08", category="time_window", difficulty="easy",
        is_answerable=True,
        question=(
            "统计购买时间从 2017-01-01（含）到 2018-01-01（不含）"
            "的已签收订单中，SP 州客户的独立真实消费者数量。"
        ),
        gold_sql="""
SELECT COUNT(DISTINCT c.customer_unique_id) AS unique_customers
FROM orders o
JOIN customers c ON o.customer_id = c.customer_id
WHERE o.order_status='delivered'
  AND o.order_purchase_timestamp >= TIMESTAMP '2017-01-01'
  AND o.order_purchase_timestamp < TIMESTAMP '2018-01-01'
  AND c.customer_state='SP'
""",
    ),
    ExtendedTask(
        task_id="TW09", category="time_window", difficulty="hard",
        is_answerable=True,
        question=(
            "统计 2017 年下半年（2017-07-01 含 至 2017-12-31 含）"
            "与 2017 年上半年（2017-01-01 含 至 2017-06-30 含）相比，"
            "已签收订单的独立真实消费者数量变化量（下半年减上半年）。"
        ),
        gold_sql="""
WITH h1 AS (
  SELECT COUNT(DISTINCT c.customer_unique_id) AS cnt
  FROM orders o JOIN customers c ON o.customer_id=c.customer_id
  WHERE o.order_status='delivered'
    AND o.order_purchase_timestamp >= TIMESTAMP '2017-01-01'
    AND o.order_purchase_timestamp <= TIMESTAMP '2017-06-30'
),
h2 AS (
  SELECT COUNT(DISTINCT c.customer_unique_id) AS cnt
  FROM orders o JOIN customers c ON o.customer_id=c.customer_id
  WHERE o.order_status='delivered'
    AND o.order_purchase_timestamp >= TIMESTAMP '2017-07-01'
    AND o.order_purchase_timestamp <= TIMESTAMP '2017-12-31'
)
SELECT (h2.cnt - h1.cnt) AS unique_customers_change
FROM h1 CROSS JOIN h2
""",
    ),
    ExtendedTask(
        task_id="TW10", category="time_window", difficulty="medium",
        is_answerable=True,
        question=(
            "统计购买时间从 2017-01-01（含）到 2017-07-01（不含）的已签收订单，"
            "至少有 2 条信用卡（credit_card）支付记录且分期数至少为 3 期的订单数，"
            "以及这些订单的客户支付金额。"
        ),
        gold_sql="""
WITH filtered AS (
  SELECT o.order_id
  FROM orders o
  WHERE o.order_status='delivered'
    AND o.order_purchase_timestamp >= TIMESTAMP '2017-01-01'
    AND o.order_purchase_timestamp < TIMESTAMP '2017-07-01'
    AND o.order_id IN (
      SELECT order_id FROM order_payments
      WHERE payment_type='credit_card' AND payment_installments >= 3
      GROUP BY order_id HAVING COUNT(*) >= 2
    )
),
p AS (SELECT order_id, SUM(payment_value) AS total FROM order_payments GROUP BY order_id)
SELECT
  COUNT(DISTINCT f.order_id) AS order_count,
  SUM(p.total) AS payment_value
FROM filtered f JOIN p USING(order_id)
""",
    ),
    ExtendedTask(
        task_id="TW11", category="time_window", difficulty="medium",
        is_answerable=True,
        question=(
            "统计 2018 年全年（2018-01-01 含 至 2018-12-31 含）已签收订单的商品销售额和运费。"
        ),
        gold_sql="""
WITH i AS (SELECT order_id, SUM(price) AS price, SUM(freight_value) AS freight FROM order_items GROUP BY order_id)
SELECT SUM(i.price) AS item_revenue, SUM(i.freight) AS freight_value
FROM orders o JOIN i USING(order_id)
WHERE o.order_status='delivered'
  AND o.order_purchase_timestamp >= TIMESTAMP '2018-01-01'
  AND o.order_purchase_timestamp <= TIMESTAMP '2018-12-31'
""",
    ),
    ExtendedTask(
        task_id="TW12", category="time_window", difficulty="easy",
        is_answerable=True,
        question=(
            "统计购买时间在 2017-12-25（含）到 2018-01-05（不含）"
            "之间的全部状态订单数（使用购买时间字段，不过滤状态）。"
        ),
        gold_sql="""
SELECT COUNT(DISTINCT order_id) AS order_count
FROM orders
WHERE order_purchase_timestamp >= TIMESTAMP '2017-12-25'
  AND order_purchase_timestamp < TIMESTAMP '2018-01-05'
""",
    ),
    ExtendedTask(
        task_id="TW13", category="time_window", difficulty="hard",
        is_answerable=True,
        question=(
            "计算 2018 年 2 月（2018-02-01 含 至 2018-02-28 含）已签收订单的客户支付金额，"
            "与 2018 年 1 月（2018-01-01 含 至 2018-01-31 含）已签收订单的客户支付金额之比（2 月 ÷ 1 月）。"
            "请给出该比值。"
        ),
        gold_sql="""
WITH p AS (SELECT order_id, SUM(payment_value) AS total FROM order_payments GROUP BY order_id),
jan AS (
  SELECT SUM(p.total) AS pv
  FROM orders o JOIN p USING(order_id)
  WHERE o.order_status='delivered'
    AND o.order_purchase_timestamp >= TIMESTAMP '2018-01-01'
    AND o.order_purchase_timestamp <= TIMESTAMP '2018-01-31'
),
feb AS (
  SELECT SUM(p.total) AS pv
  FROM orders o JOIN p USING(order_id)
  WHERE o.order_status='delivered'
    AND o.order_purchase_timestamp >= TIMESTAMP '2018-02-01'
    AND o.order_purchase_timestamp <= TIMESTAMP '2018-02-28'
)
SELECT (feb.pv / jan.pv) AS payment_value_ratio
FROM jan CROSS JOIN feb
""",
    ),
    ExtendedTask(
        task_id="TW14", category="time_window", difficulty="medium",
        is_answerable=True,
        question=(
            "统计购买时间从 2017-03-01（含）到 2017-04-01（不含）"
            "且实际签收时间从 2017-04-01（含）到 2017-05-01（不含）的已签收订单的"
            "订单数 和 客户支付金额。"
        ),
        gold_sql="""
WITH p AS (SELECT order_id, SUM(payment_value) AS total FROM order_payments GROUP BY order_id)
SELECT
  COUNT(DISTINCT o.order_id) AS order_count,
  SUM(p.total) AS payment_value
FROM orders o LEFT JOIN p USING(order_id)
WHERE o.order_status='delivered'
  AND o.order_purchase_timestamp >= TIMESTAMP '2017-03-01'
  AND o.order_purchase_timestamp < TIMESTAMP '2017-04-01'
  AND o.order_delivered_customer_date >= TIMESTAMP '2017-04-01'
  AND o.order_delivered_customer_date < TIMESTAMP '2017-05-01'
""",
    ),
    ExtendedTask(
        task_id="TW15", category="time_window", difficulty="hard",
        is_answerable=True,
        question=(
            "统计以 2018-04-01 为截止日期，往前 90 天（即 2018-01-01 含 至 2018-03-31 含）"
            "内的已签收订单的平均每单支付金额。"
        ),
        gold_sql="""
WITH p AS (SELECT order_id, SUM(payment_value) AS total FROM order_payments GROUP BY order_id)
SELECT AVG(p.total) AS avg_order_payment
FROM orders o JOIN p USING(order_id)
WHERE o.order_status='delivered'
  AND o.order_purchase_timestamp >= TIMESTAMP '2018-01-01'
  AND o.order_purchase_timestamp <= TIMESTAMP '2018-03-31'
""",
    ),
    ExtendedTask(
        task_id="TW16", category="time_window", difficulty="medium",
        is_answerable=True,
        question=(
            "统计 2017 年 Q4（2017-10-01 含 至 2017-12-31 含）MG 州已签收订单的"
            "订单数 和 客户支付金额。"
        ),
        gold_sql="""
WITH p AS (SELECT order_id, SUM(payment_value) AS total FROM order_payments GROUP BY order_id)
SELECT
  COUNT(DISTINCT o.order_id) AS order_count,
  SUM(p.total) AS payment_value
FROM orders o
JOIN customers c ON o.customer_id=c.customer_id
LEFT JOIN p ON p.order_id=o.order_id
WHERE o.order_status='delivered'
  AND o.order_purchase_timestamp >= TIMESTAMP '2017-10-01'
  AND o.order_purchase_timestamp <= TIMESTAMP '2017-12-31'
  AND c.customer_state='MG'
""",
    ),
    ExtendedTask(
        task_id="TW17", category="time_window", difficulty="easy",
        is_answerable=True,
        question=(
            "统计购买时间从 2018-01-01（含）到 2018-07-01（不含）的已签收订单，"
            "至少有 2 条支付记录的平均每单支付金额。"
        ),
        gold_sql="""
WITH filtered AS (
  SELECT o.order_id
  FROM orders o
  WHERE o.order_status='delivered'
    AND o.order_purchase_timestamp >= TIMESTAMP '2018-01-01'
    AND o.order_purchase_timestamp < TIMESTAMP '2018-07-01'
    AND o.order_id IN (
      SELECT order_id FROM order_payments GROUP BY order_id HAVING COUNT(*) >= 2
    )
),
p AS (SELECT order_id, SUM(payment_value) AS total FROM order_payments GROUP BY order_id)
SELECT AVG(p.total) AS avg_order_payment
FROM filtered f JOIN p USING(order_id)
""",
    ),
    ExtendedTask(
        task_id="TW18", category="time_window", difficulty="hard",
        is_answerable=True,
        question=(
            "分别统计 2017-01-01（含）到 2017-07-01（不含）和 2017-07-01（含）到 2018-01-01（不含）"
            "两个时段内 SP 州已签收订单的独立真实消费者数量，以及每时段各自的商品销售额。"
        ),
        gold_sql="""
WITH i AS (SELECT order_id, SUM(price) AS price FROM order_items GROUP BY order_id)
SELECT
  COUNT(DISTINCT CASE WHEN o.order_purchase_timestamp >= TIMESTAMP '2017-01-01'
                       AND o.order_purchase_timestamp < TIMESTAMP '2017-07-01' THEN c.customer_unique_id END) AS unique_customers_h1,
  SUM(CASE WHEN o.order_purchase_timestamp >= TIMESTAMP '2017-01-01'
            AND o.order_purchase_timestamp < TIMESTAMP '2017-07-01' THEN i.price END) AS item_revenue_h1,
  COUNT(DISTINCT CASE WHEN o.order_purchase_timestamp >= TIMESTAMP '2017-07-01'
                       AND o.order_purchase_timestamp < TIMESTAMP '2018-01-01' THEN c.customer_unique_id END) AS unique_customers_h2,
  SUM(CASE WHEN o.order_purchase_timestamp >= TIMESTAMP '2017-07-01'
            AND o.order_purchase_timestamp < TIMESTAMP '2018-01-01' THEN i.price END) AS item_revenue_h2
FROM orders o
JOIN customers c ON o.customer_id=c.customer_id
LEFT JOIN i ON i.order_id=o.order_id
WHERE o.order_status='delivered'
  AND c.customer_state='SP'
  AND o.order_purchase_timestamp >= TIMESTAMP '2017-01-01'
  AND o.order_purchase_timestamp < TIMESTAMP '2018-01-01'
""",
    ),
    ExtendedTask(
        task_id="TW19", category="time_window", difficulty="medium",
        is_answerable=True,
        question=(
            "统计购买时间从 2018-01-01（含）到 2018-07-01（不含）的全部状态订单中，"
            "RJ 州且至少有 2 条商品明细的订单数，以及其中状态为 delivered 的客户支付金额。"
        ),
        gold_sql="""
WITH base AS (
  SELECT o.order_id, o.order_status
  FROM orders o JOIN customers c ON o.customer_id=c.customer_id
  WHERE o.order_purchase_timestamp >= TIMESTAMP '2018-01-01'
    AND o.order_purchase_timestamp < TIMESTAMP '2018-07-01'
    AND c.customer_state='RJ'
    AND o.order_id IN (
      SELECT order_id FROM order_items GROUP BY order_id HAVING COUNT(*) >= 2
    )
),
p AS (SELECT order_id, SUM(payment_value) AS total FROM order_payments GROUP BY order_id)
SELECT
  COUNT(DISTINCT b.order_id) AS order_count,
  SUM(CASE WHEN b.order_status='delivered' THEN p.total END) AS payment_value
FROM base b LEFT JOIN p USING(order_id)
""",
    ),
    ExtendedTask(
        task_id="TW20", category="time_window", difficulty="easy",
        is_answerable=True,
        question=(
            "统计 2017 年 6 月（2017-06-01 含 至 2017-06-30 含）已签收订单的"
            "商品销售额 和 运费。"
        ),
        gold_sql="""
WITH i AS (SELECT order_id, SUM(price) AS price, SUM(freight_value) AS freight FROM order_items GROUP BY order_id)
SELECT SUM(i.price) AS item_revenue, SUM(i.freight) AS freight_value
FROM orders o JOIN i USING(order_id)
WHERE o.order_status='delivered'
  AND o.order_purchase_timestamp >= TIMESTAMP '2017-06-01'
  AND o.order_purchase_timestamp <= TIMESTAMP '2017-06-30'
""",
    ),
    ExtendedTask(
        task_id="TW21", category="time_window", difficulty="hard",
        is_answerable=True,
        question=(
            "计算购买时间 2018-01-01（含）到 2018-07-01（不含）内"
            "至少下过两单（真实消费者层面）的回头客订单数 和 客户支付金额。"
            "仅统计已签收订单。"
        ),
        gold_sql="""
WITH base AS (
  SELECT o.order_id, c.customer_unique_id
  FROM orders o JOIN customers c ON o.customer_id=c.customer_id
  WHERE o.order_status='delivered'
    AND o.order_purchase_timestamp >= TIMESTAMP '2018-01-01'
    AND o.order_purchase_timestamp < TIMESTAMP '2018-07-01'
),
repeats AS (
  SELECT customer_unique_id FROM base
  GROUP BY customer_unique_id HAVING COUNT(DISTINCT order_id) >= 2
),
eligible AS (SELECT b.order_id FROM base b JOIN repeats r USING(customer_unique_id)),
p AS (SELECT order_id, SUM(payment_value) AS total FROM order_payments GROUP BY order_id)
SELECT
  COUNT(DISTINCT e.order_id) AS order_count,
  SUM(p.total) AS payment_value
FROM eligible e JOIN p USING(order_id)
""",
    ),
    ExtendedTask(
        task_id="TW22", category="time_window", difficulty="medium",
        is_answerable=True,
        question=(
            "统计购买时间 2017-01-01（含）到 2018-01-01（不含）"
            "voucher 类型支付的已签收订单数 和 客户支付金额。"
            "订单须有至少一条 voucher 类型支付记录；支付指标包含这些订单的全部支付记录。"
        ),
        gold_sql="""
WITH filtered AS (
  SELECT o.order_id
  FROM orders o
  WHERE o.order_status='delivered'
    AND o.order_purchase_timestamp >= TIMESTAMP '2017-01-01'
    AND o.order_purchase_timestamp < TIMESTAMP '2018-01-01'
    AND o.order_id IN (SELECT order_id FROM order_payments WHERE payment_type='voucher')
),
p AS (SELECT order_id, SUM(payment_value) AS total FROM order_payments GROUP BY order_id)
SELECT COUNT(DISTINCT f.order_id) AS order_count, SUM(p.total) AS payment_value
FROM filtered f JOIN p USING(order_id)
""",
    ),
    ExtendedTask(
        task_id="TW23", category="time_window", difficulty="easy",
        is_answerable=True,
        question=(
            "统计购买时间 2018-01-01（含）到 2018-07-01（不含）"
            "信用卡（credit_card）分期数至少 6 期的已签收订单的平均每单支付金额。"
        ),
        gold_sql="""
WITH filtered AS (
  SELECT o.order_id
  FROM orders o
  WHERE o.order_status='delivered'
    AND o.order_purchase_timestamp >= TIMESTAMP '2018-01-01'
    AND o.order_purchase_timestamp < TIMESTAMP '2018-07-01'
    AND o.order_id IN (
      SELECT order_id FROM order_payments
      WHERE payment_type='credit_card' AND payment_installments >= 6
    )
),
p AS (SELECT order_id, SUM(payment_value) AS total FROM order_payments GROUP BY order_id)
SELECT AVG(p.total) AS avg_order_payment
FROM filtered f JOIN p USING(order_id)
""",
    ),
    ExtendedTask(
        task_id="TW24", category="time_window", difficulty="medium",
        is_answerable=True,
        question=(
            "统计 2018 年 Q2（2018-04-01 含 至 2018-06-30 含）SP 州"
            "至少有 2 条支付记录 且至少有 2 条商品明细的已签收订单的"
            "客户支付金额、商品销售额 和 运费。"
        ),
        gold_sql="""
WITH filtered AS (
  SELECT o.order_id
  FROM orders o JOIN customers c ON o.customer_id=c.customer_id
  WHERE o.order_status='delivered'
    AND o.order_purchase_timestamp >= TIMESTAMP '2018-04-01'
    AND o.order_purchase_timestamp <= TIMESTAMP '2018-06-30'
    AND c.customer_state='SP'
    AND o.order_id IN (SELECT order_id FROM order_payments GROUP BY order_id HAVING COUNT(*) >= 2)
    AND o.order_id IN (SELECT order_id FROM order_items GROUP BY order_id HAVING COUNT(*) >= 2)
),
p AS (SELECT order_id, SUM(payment_value) AS total FROM order_payments GROUP BY order_id),
i AS (SELECT order_id, SUM(price) AS price, SUM(freight_value) AS freight FROM order_items GROUP BY order_id)
SELECT SUM(p.total) AS payment_value, SUM(i.price) AS item_revenue, SUM(i.freight) AS freight_value
FROM filtered f JOIN p USING(order_id) JOIN i USING(order_id)
""",
    ),
    ExtendedTask(
        task_id="TW25", category="time_window", difficulty="hard",
        is_answerable=True,
        question=(
            "统计 2017 年全年（含首末两端）和 2018 年 1-6 月（2018-01-01 含 至 2018-06-30 含）"
            "的已签收订单的平均每单支付金额，以及两期的订单数。请分别给出各期数值。"
        ),
        gold_sql="""
WITH p AS (SELECT order_id, SUM(payment_value) AS total FROM order_payments GROUP BY order_id)
SELECT
  COUNT(DISTINCT CASE WHEN o.order_purchase_timestamp >= TIMESTAMP '2017-01-01'
                       AND o.order_purchase_timestamp <= TIMESTAMP '2017-12-31'
                       AND o.order_status='delivered' THEN o.order_id END) AS order_count_2017,
  AVG(CASE WHEN o.order_purchase_timestamp >= TIMESTAMP '2017-01-01'
            AND o.order_purchase_timestamp <= TIMESTAMP '2017-12-31'
            AND o.order_status='delivered' THEN p.total END) AS avg_order_payment_2017,
  COUNT(DISTINCT CASE WHEN o.order_purchase_timestamp >= TIMESTAMP '2018-01-01'
                       AND o.order_purchase_timestamp <= TIMESTAMP '2018-06-30'
                       AND o.order_status='delivered' THEN o.order_id END) AS order_count_2018h1,
  AVG(CASE WHEN o.order_purchase_timestamp >= TIMESTAMP '2018-01-01'
            AND o.order_purchase_timestamp <= TIMESTAMP '2018-06-30'
            AND o.order_status='delivered' THEN p.total END) AS avg_order_payment_2018h1
FROM orders o LEFT JOIN p USING(order_id)
""",
    ),
]

# ---------------------------------------------------------------------------
# (b) GRAIN_TRAP – 25 scenarios
# ---------------------------------------------------------------------------
_GT = [
    ExtendedTask(
        task_id="GT01", category="grain_trap", difficulty="medium",
        is_answerable=True,
        question=(
            "统计购买时间 2017-01-01（含）到 2017-07-01（不含）的已签收订单，"
            "至少有 2 条支付记录的平均每单支付金额。"
            "平均需按订单汇总支付后再计算，不能用支付记录粒度的 AVG。"
        ),
        gold_sql="""
WITH filtered AS (
  SELECT o.order_id FROM orders o
  WHERE o.order_status='delivered'
    AND o.order_purchase_timestamp >= TIMESTAMP '2017-01-01'
    AND o.order_purchase_timestamp < TIMESTAMP '2017-07-01'
    AND o.order_id IN (SELECT order_id FROM order_payments GROUP BY order_id HAVING COUNT(*) >= 2)
),
p AS (SELECT order_id, SUM(payment_value) AS total FROM order_payments GROUP BY order_id)
SELECT AVG(p.total) AS avg_order_payment FROM filtered f JOIN p USING(order_id)
""",
    ),
    ExtendedTask(
        task_id="GT02", category="grain_trap", difficulty="hard",
        is_answerable=True,
        question=(
            "统计购买时间 2017-01-01（含）到 2017-07-01（不含）的已签收订单，"
            "至少有 2 条商品明细的商品销售额 和 运费。"
            "商品销售额和运费需先按订单聚合再汇总，避免 JOIN 扇出。"
        ),
        gold_sql="""
WITH filtered AS (
  SELECT o.order_id FROM orders o
  WHERE o.order_status='delivered'
    AND o.order_purchase_timestamp >= TIMESTAMP '2017-01-01'
    AND o.order_purchase_timestamp < TIMESTAMP '2017-07-01'
    AND o.order_id IN (SELECT order_id FROM order_items GROUP BY order_id HAVING COUNT(*) >= 2)
),
i AS (SELECT order_id, SUM(price) AS price, SUM(freight_value) AS freight FROM order_items GROUP BY order_id)
SELECT SUM(i.price) AS item_revenue, SUM(i.freight) AS freight_value
FROM filtered f JOIN i USING(order_id)
""",
    ),
    ExtendedTask(
        task_id="GT03", category="grain_trap", difficulty="hard",
        is_answerable=True,
        question=(
            "统计购买时间 2017-01-01（含）到 2017-07-01（不含）的已签收订单，"
            "同时至少有 2 条支付记录 和 至少有 2 条商品明细，"
            "计算这些订单的 客户支付金额、商品销售额 和 运费。"
            "支付和商品分开按订单汇总后再 JOIN，不允许直接双表 JOIN 造成行数膨胀。"
        ),
        gold_sql="""
WITH filtered AS (
  SELECT o.order_id FROM orders o
  WHERE o.order_status='delivered'
    AND o.order_purchase_timestamp >= TIMESTAMP '2017-01-01'
    AND o.order_purchase_timestamp < TIMESTAMP '2017-07-01'
    AND o.order_id IN (SELECT order_id FROM order_payments GROUP BY order_id HAVING COUNT(*) >= 2)
    AND o.order_id IN (SELECT order_id FROM order_items GROUP BY order_id HAVING COUNT(*) >= 2)
),
p AS (SELECT order_id, SUM(payment_value) AS total FROM order_payments GROUP BY order_id),
i AS (SELECT order_id, SUM(price) AS price, SUM(freight_value) AS freight FROM order_items GROUP BY order_id)
SELECT SUM(p.total) AS payment_value, SUM(i.price) AS item_revenue, SUM(i.freight) AS freight_value
FROM filtered f JOIN p USING(order_id) JOIN i USING(order_id)
""",
    ),
    ExtendedTask(
        task_id="GT04", category="grain_trap", difficulty="medium",
        is_answerable=True,
        question=(
            "统计购买时间 2017-01-01（含）到 2018-01-01（不含）的已签收订单，"
            "独立真实消费者数量。消费者身份用 customer_unique_id 而不是 customer_id 去重。"
        ),
        gold_sql="""
SELECT COUNT(DISTINCT c.customer_unique_id) AS unique_customers
FROM orders o JOIN customers c ON o.customer_id=c.customer_id
WHERE o.order_status='delivered'
  AND o.order_purchase_timestamp >= TIMESTAMP '2017-01-01'
  AND o.order_purchase_timestamp < TIMESTAMP '2018-01-01'
""",
    ),
    ExtendedTask(
        task_id="GT05", category="grain_trap", difficulty="hard",
        is_answerable=True,
        question=(
            "统计购买时间 2018-01-01（含）到 2018-07-01（不含）的已签收订单，"
            "MG 州独立真实消费者数量。"
            "注意：同一消费者可能多次购买并有多个 customer_id 记录，须以 customer_unique_id 去重。"
        ),
        gold_sql="""
SELECT COUNT(DISTINCT c.customer_unique_id) AS unique_customers
FROM orders o JOIN customers c ON o.customer_id=c.customer_id
WHERE o.order_status='delivered'
  AND o.order_purchase_timestamp >= TIMESTAMP '2018-01-01'
  AND o.order_purchase_timestamp < TIMESTAMP '2018-07-01'
  AND c.customer_state='MG'
""",
    ),
    ExtendedTask(
        task_id="GT06", category="grain_trap", difficulty="medium",
        is_answerable=True,
        question=(
            "统计购买时间 2017-01-01（含）到 2018-01-01（不含）的已签收订单中，"
            "在此时段内至少下过两单的真实消费者对应的订单数 和 客户支付金额。"
        ),
        gold_sql="""
WITH base AS (
  SELECT o.order_id, c.customer_unique_id
  FROM orders o JOIN customers c ON o.customer_id=c.customer_id
  WHERE o.order_status='delivered'
    AND o.order_purchase_timestamp >= TIMESTAMP '2017-01-01'
    AND o.order_purchase_timestamp < TIMESTAMP '2018-01-01'
),
repeats AS (
  SELECT customer_unique_id FROM base
  GROUP BY customer_unique_id HAVING COUNT(DISTINCT order_id) >= 2
),
eligible AS (SELECT b.order_id FROM base b JOIN repeats r USING(customer_unique_id)),
p AS (SELECT order_id, SUM(payment_value) AS total FROM order_payments GROUP BY order_id)
SELECT COUNT(DISTINCT e.order_id) AS order_count, SUM(p.total) AS payment_value
FROM eligible e JOIN p USING(order_id)
""",
    ),
    ExtendedTask(
        task_id="GT07", category="grain_trap", difficulty="hard",
        is_answerable=True,
        question=(
            "统计购买时间 2018-01-01（含）到 2018-07-01（不含）的已签收订单中，"
            "信用卡分期数至少为 3 期的订单的平均每单支付金额 和 客户支付金额。"
            "分期筛选用于确定订单范围，支付指标包含该范围内订单的全部支付记录。"
        ),
        gold_sql="""
WITH filtered AS (
  SELECT o.order_id FROM orders o
  WHERE o.order_status='delivered'
    AND o.order_purchase_timestamp >= TIMESTAMP '2018-01-01'
    AND o.order_purchase_timestamp < TIMESTAMP '2018-07-01'
    AND o.order_id IN (
      SELECT order_id FROM order_payments
      WHERE payment_type='credit_card' AND payment_installments >= 3
    )
),
p AS (SELECT order_id, SUM(payment_value) AS total FROM order_payments GROUP BY order_id)
SELECT AVG(p.total) AS avg_order_payment, SUM(p.total) AS payment_value
FROM filtered f JOIN p USING(order_id)
""",
    ),
    ExtendedTask(
        task_id="GT08", category="grain_trap", difficulty="medium",
        is_answerable=True,
        question=(
            "统计购买时间 2017-01-01（含）到 2018-01-01（不含）的全部状态订单数，"
            "以及其中状态为 delivered 的客户支付金额。"
            "订单数使用全部状态；支付金额仅统计 delivered 订单。"
        ),
        gold_sql="""
WITH base AS (
  SELECT o.order_id, o.order_status FROM orders o
  WHERE o.order_purchase_timestamp >= TIMESTAMP '2017-01-01'
    AND o.order_purchase_timestamp < TIMESTAMP '2018-01-01'
),
p AS (SELECT order_id, SUM(payment_value) AS total FROM order_payments GROUP BY order_id)
SELECT
  COUNT(DISTINCT b.order_id) AS order_count,
  SUM(CASE WHEN b.order_status='delivered' THEN p.total END) AS payment_value
FROM base b LEFT JOIN p USING(order_id)
""",
    ),
    ExtendedTask(
        task_id="GT09", category="grain_trap", difficulty="easy",
        is_answerable=True,
        question=(
            "统计购买时间 2017-01-01（含）到 2017-07-01（不含）SP 州已签收订单的"
            "至少有 2 条支付记录 且 至少有 2 条商品明细 的平均每单支付金额。"
        ),
        gold_sql="""
WITH filtered AS (
  SELECT o.order_id FROM orders o JOIN customers c ON o.customer_id=c.customer_id
  WHERE o.order_status='delivered'
    AND o.order_purchase_timestamp >= TIMESTAMP '2017-01-01'
    AND o.order_purchase_timestamp < TIMESTAMP '2017-07-01'
    AND c.customer_state='SP'
    AND o.order_id IN (SELECT order_id FROM order_payments GROUP BY order_id HAVING COUNT(*) >= 2)
    AND o.order_id IN (SELECT order_id FROM order_items GROUP BY order_id HAVING COUNT(*) >= 2)
),
p AS (SELECT order_id, SUM(payment_value) AS total FROM order_payments GROUP BY order_id)
SELECT AVG(p.total) AS avg_order_payment FROM filtered f JOIN p USING(order_id)
""",
    ),
    ExtendedTask(
        task_id="GT10", category="grain_trap", difficulty="hard",
        is_answerable=True,
        question=(
            "统计购买时间 2018-01-01（含）到 2018-07-01（不含）的全部状态订单数，"
            "以及其中 SP 州且 delivered 状态订单的独立真实消费者数量 和 客户支付金额。"
        ),
        gold_sql="""
WITH all_orders AS (
  SELECT o.order_id, o.order_status FROM orders o
  WHERE o.order_purchase_timestamp >= TIMESTAMP '2018-01-01'
    AND o.order_purchase_timestamp < TIMESTAMP '2018-07-01'
),
sp_delivered AS (
  SELECT o.order_id FROM orders o JOIN customers c ON o.customer_id=c.customer_id
  WHERE o.order_status='delivered'
    AND o.order_purchase_timestamp >= TIMESTAMP '2018-01-01'
    AND o.order_purchase_timestamp < TIMESTAMP '2018-07-01'
    AND c.customer_state='SP'
),
p AS (SELECT order_id, SUM(payment_value) AS total FROM order_payments GROUP BY order_id),
sp_customers AS (
  SELECT o.order_id, c.customer_unique_id FROM orders o JOIN customers c ON o.customer_id=c.customer_id
  WHERE o.order_id IN (SELECT order_id FROM sp_delivered)
),
sp_payments AS (
  SELECT p.order_id, p.total FROM p INNER JOIN sp_delivered USING(order_id)
)
SELECT
  COUNT(DISTINCT a.order_id) AS order_count,
  COUNT(DISTINCT sc.customer_unique_id) AS unique_customers,
  SUM(sp_p.total) AS payment_value
FROM all_orders a
LEFT JOIN sp_customers sc USING(order_id)
LEFT JOIN sp_payments sp_p USING(order_id)
""",
    ),
    ExtendedTask(
        task_id="GT11", category="grain_trap", difficulty="medium",
        is_answerable=True,
        question=(
            "统计购买时间 2017-01-01（含）到 2018-01-01（不含）的已签收订单中，"
            "信用卡（credit_card）类型支付且分期数至少 3 期的 SP 州"
            "订单数 和 平均每单支付金额。"
        ),
        gold_sql="""
WITH filtered AS (
  SELECT o.order_id FROM orders o JOIN customers c ON o.customer_id=c.customer_id
  WHERE o.order_status='delivered'
    AND o.order_purchase_timestamp >= TIMESTAMP '2017-01-01'
    AND o.order_purchase_timestamp < TIMESTAMP '2018-01-01'
    AND c.customer_state='SP'
    AND o.order_id IN (
      SELECT order_id FROM order_payments
      WHERE payment_type='credit_card' AND payment_installments >= 3
    )
),
p AS (SELECT order_id, SUM(payment_value) AS total FROM order_payments GROUP BY order_id)
SELECT COUNT(DISTINCT f.order_id) AS order_count, AVG(p.total) AS avg_order_payment
FROM filtered f JOIN p USING(order_id)
""",
    ),
    ExtendedTask(
        task_id="GT12", category="grain_trap", difficulty="hard",
        is_answerable=True,
        question=(
            "统计购买时间 2017-01-01（含）到 2018-01-01（不含）的已签收订单，"
            "voucher 类型支付（订单须有至少一条 voucher 记录），"
            "且有至少 2 条商品明细的 SP 州订单的"
            "客户支付金额、商品销售额 和 运费。"
        ),
        gold_sql="""
WITH filtered AS (
  SELECT o.order_id FROM orders o JOIN customers c ON o.customer_id=c.customer_id
  WHERE o.order_status='delivered'
    AND o.order_purchase_timestamp >= TIMESTAMP '2017-01-01'
    AND o.order_purchase_timestamp < TIMESTAMP '2018-01-01'
    AND c.customer_state='SP'
    AND o.order_id IN (SELECT order_id FROM order_payments WHERE payment_type='voucher')
    AND o.order_id IN (SELECT order_id FROM order_items GROUP BY order_id HAVING COUNT(*) >= 2)
),
p AS (SELECT order_id, SUM(payment_value) AS total FROM order_payments GROUP BY order_id),
i AS (SELECT order_id, SUM(price) AS price, SUM(freight_value) AS freight FROM order_items GROUP BY order_id)
SELECT SUM(p.total) AS payment_value, SUM(i.price) AS item_revenue, SUM(i.freight) AS freight_value
FROM filtered f JOIN p USING(order_id) JOIN i USING(order_id)
""",
    ),
    ExtendedTask(
        task_id="GT13", category="grain_trap", difficulty="easy",
        is_answerable=True,
        question=(
            "统计购买时间 2018-01-01（含）到 2018-07-01（不含）MG 州"
            "信用卡分期数至少 6 期的已签收订单的"
            "客户支付金额、商品销售额 和 运费。"
        ),
        gold_sql="""
WITH filtered AS (
  SELECT o.order_id FROM orders o JOIN customers c ON o.customer_id=c.customer_id
  WHERE o.order_status='delivered'
    AND o.order_purchase_timestamp >= TIMESTAMP '2018-01-01'
    AND o.order_purchase_timestamp < TIMESTAMP '2018-07-01'
    AND c.customer_state='MG'
    AND o.order_id IN (
      SELECT order_id FROM order_payments
      WHERE payment_type='credit_card' AND payment_installments >= 6
    )
),
p AS (SELECT order_id, SUM(payment_value) AS total FROM order_payments GROUP BY order_id),
i AS (SELECT order_id, SUM(price) AS price, SUM(freight_value) AS freight FROM order_items GROUP BY order_id)
SELECT SUM(p.total) AS payment_value, SUM(i.price) AS item_revenue, SUM(i.freight) AS freight_value
FROM filtered f JOIN p USING(order_id) JOIN i USING(order_id)
""",
    ),
    ExtendedTask(
        task_id="GT14", category="grain_trap", difficulty="medium",
        is_answerable=True,
        question=(
            "统计购买时间 2018-01-01（含）到 2018-07-01（不含）全部状态订单中，"
            "至少有 2 条支付记录的订单数 和 独立真实消费者数量。"
        ),
        gold_sql="""
SELECT
  COUNT(DISTINCT o.order_id) AS order_count,
  COUNT(DISTINCT c.customer_unique_id) AS unique_customers
FROM orders o JOIN customers c ON o.customer_id=c.customer_id
WHERE o.order_purchase_timestamp >= TIMESTAMP '2018-01-01'
  AND o.order_purchase_timestamp < TIMESTAMP '2018-07-01'
  AND o.order_id IN (SELECT order_id FROM order_payments GROUP BY order_id HAVING COUNT(*) >= 2)
""",
    ),
    ExtendedTask(
        task_id="GT15", category="grain_trap", difficulty="hard",
        is_answerable=True,
        question=(
            "统计购买时间 2018-01-01（含）到 2018-07-01（不含）的全部状态订单中，"
            "有至少 2 条商品明细 且 voucher 支付的订单数，"
            "以及其中 delivered 订单的客户支付金额 和 商品销售额。"
        ),
        gold_sql="""
WITH base AS (
  SELECT o.order_id, o.order_status FROM orders o
  WHERE o.order_purchase_timestamp >= TIMESTAMP '2018-01-01'
    AND o.order_purchase_timestamp < TIMESTAMP '2018-07-01'
    AND o.order_id IN (SELECT order_id FROM order_items GROUP BY order_id HAVING COUNT(*) >= 2)
    AND o.order_id IN (SELECT order_id FROM order_payments WHERE payment_type='voucher')
),
p AS (SELECT order_id, SUM(payment_value) AS total FROM order_payments GROUP BY order_id),
i AS (SELECT order_id, SUM(price) AS price FROM order_items GROUP BY order_id)
SELECT
  COUNT(DISTINCT b.order_id) AS order_count,
  SUM(CASE WHEN b.order_status='delivered' THEN p.total END) AS payment_value,
  SUM(CASE WHEN b.order_status='delivered' THEN i.price END) AS item_revenue
FROM base b LEFT JOIN p USING(order_id) LEFT JOIN i USING(order_id)
""",
    ),
    ExtendedTask(
        task_id="GT16", category="grain_trap", difficulty="medium",
        is_answerable=True,
        question=(
            "统计购买时间 2017-07-01（含）到 2018-01-01（不含）"
            "voucher 支付且有 2 条商品明细的 SP 州已签收订单数 和 客户支付金额。"
        ),
        gold_sql="""
WITH filtered AS (
  SELECT o.order_id FROM orders o JOIN customers c ON o.customer_id=c.customer_id
  WHERE o.order_status='delivered'
    AND o.order_purchase_timestamp >= TIMESTAMP '2017-07-01'
    AND o.order_purchase_timestamp < TIMESTAMP '2018-01-01'
    AND c.customer_state='SP'
    AND o.order_id IN (SELECT order_id FROM order_payments WHERE payment_type='voucher')
    AND o.order_id IN (SELECT order_id FROM order_items GROUP BY order_id HAVING COUNT(*) >= 2)
),
p AS (SELECT order_id, SUM(payment_value) AS total FROM order_payments GROUP BY order_id)
SELECT COUNT(DISTINCT f.order_id) AS order_count, SUM(p.total) AS payment_value
FROM filtered f JOIN p USING(order_id)
""",
    ),
    ExtendedTask(
        task_id="GT17", category="grain_trap", difficulty="easy",
        is_answerable=True,
        question=(
            "统计购买时间 2017-01-01（含）到 2018-01-01（不含）"
            "信用卡（credit_card）分期至少 3 期的 MG 州已签收订单的"
            "平均每单支付金额。"
        ),
        gold_sql="""
WITH filtered AS (
  SELECT o.order_id FROM orders o JOIN customers c ON o.customer_id=c.customer_id
  WHERE o.order_status='delivered'
    AND o.order_purchase_timestamp >= TIMESTAMP '2017-01-01'
    AND o.order_purchase_timestamp < TIMESTAMP '2018-01-01'
    AND c.customer_state='MG'
    AND o.order_id IN (
      SELECT order_id FROM order_payments
      WHERE payment_type='credit_card' AND payment_installments >= 3
    )
),
p AS (SELECT order_id, SUM(payment_value) AS total FROM order_payments GROUP BY order_id)
SELECT AVG(p.total) AS avg_order_payment FROM filtered f JOIN p USING(order_id)
""",
    ),
    ExtendedTask(
        task_id="GT18", category="grain_trap", difficulty="hard",
        is_answerable=True,
        question=(
            "统计购买时间 2018-01-01（含）到 2018-07-01（不含）的全部状态订单中，"
            "至少有 2 条支付记录 且 至少有 2 条商品明细的"
            "订单数 和 其中 delivered 订单的客户支付金额、商品销售额、运费。"
        ),
        gold_sql="""
WITH base AS (
  SELECT o.order_id, o.order_status FROM orders o
  WHERE o.order_purchase_timestamp >= TIMESTAMP '2018-01-01'
    AND o.order_purchase_timestamp < TIMESTAMP '2018-07-01'
    AND o.order_id IN (SELECT order_id FROM order_payments GROUP BY order_id HAVING COUNT(*) >= 2)
    AND o.order_id IN (SELECT order_id FROM order_items GROUP BY order_id HAVING COUNT(*) >= 2)
),
p AS (SELECT order_id, SUM(payment_value) AS total FROM order_payments GROUP BY order_id),
i AS (SELECT order_id, SUM(price) AS price, SUM(freight_value) AS freight FROM order_items GROUP BY order_id)
SELECT
  COUNT(DISTINCT b.order_id) AS order_count,
  SUM(CASE WHEN b.order_status='delivered' THEN p.total END) AS payment_value,
  SUM(CASE WHEN b.order_status='delivered' THEN i.price END) AS item_revenue,
  SUM(CASE WHEN b.order_status='delivered' THEN i.freight END) AS freight_value
FROM base b LEFT JOIN p USING(order_id) LEFT JOIN i USING(order_id)
""",
    ),
    ExtendedTask(
        task_id="GT19", category="grain_trap", difficulty="medium",
        is_answerable=True,
        question=(
            "在购买时间 2017-01-01（含）到 2018-01-01（不含）的已签收订单中，"
            "至少下过两单的回头客对应的独立真实消费者数量 和 订单数。"
        ),
        gold_sql="""
WITH base AS (
  SELECT o.order_id, c.customer_unique_id
  FROM orders o JOIN customers c ON o.customer_id=c.customer_id
  WHERE o.order_status='delivered'
    AND o.order_purchase_timestamp >= TIMESTAMP '2017-01-01'
    AND o.order_purchase_timestamp < TIMESTAMP '2018-01-01'
),
repeats AS (
  SELECT customer_unique_id FROM base
  GROUP BY customer_unique_id HAVING COUNT(DISTINCT order_id) >= 2
),
eligible AS (SELECT b.order_id, b.customer_unique_id FROM base b JOIN repeats r USING(customer_unique_id))
SELECT
  COUNT(DISTINCT e.customer_unique_id) AS unique_customers,
  COUNT(DISTINCT e.order_id) AS order_count
FROM eligible e
""",
    ),
    ExtendedTask(
        task_id="GT20", category="grain_trap", difficulty="easy",
        is_answerable=True,
        question=(
            "统计购买时间 2017-01-01（含）到 2017-07-01（不含）MG 州"
            "至少有 2 条支付记录的已签收订单数 和 客户支付金额。"
        ),
        gold_sql="""
WITH filtered AS (
  SELECT o.order_id FROM orders o JOIN customers c ON o.customer_id=c.customer_id
  WHERE o.order_status='delivered'
    AND o.order_purchase_timestamp >= TIMESTAMP '2017-01-01'
    AND o.order_purchase_timestamp < TIMESTAMP '2017-07-01'
    AND c.customer_state='MG'
    AND o.order_id IN (SELECT order_id FROM order_payments GROUP BY order_id HAVING COUNT(*) >= 2)
),
p AS (SELECT order_id, SUM(payment_value) AS total FROM order_payments GROUP BY order_id)
SELECT COUNT(DISTINCT f.order_id) AS order_count, SUM(p.total) AS payment_value
FROM filtered f JOIN p USING(order_id)
""",
    ),
    ExtendedTask(
        task_id="GT21", category="grain_trap", difficulty="hard",
        is_answerable=True,
        question=(
            "统计购买时间 2017-07-01（含）到 2018-01-01（不含）"
            "RJ 州已签收订单的独立真实消费者数量 和 客户支付金额，"
            "以及商品销售额 和 运费。避免 JOIN 扇出：先按订单汇总支付和商品。"
        ),
        gold_sql="""
WITH filtered AS (
  SELECT o.order_id FROM orders o JOIN customers c ON o.customer_id=c.customer_id
  WHERE o.order_status='delivered'
    AND o.order_purchase_timestamp >= TIMESTAMP '2017-07-01'
    AND o.order_purchase_timestamp < TIMESTAMP '2018-01-01'
    AND c.customer_state='RJ'
),
p AS (SELECT order_id, SUM(payment_value) AS total FROM order_payments GROUP BY order_id),
i AS (SELECT order_id, SUM(price) AS price, SUM(freight_value) AS freight FROM order_items GROUP BY order_id),
consumers AS (
  SELECT COUNT(DISTINCT c.customer_unique_id) AS unique_customers
  FROM filtered f JOIN orders o USING(order_id) JOIN customers c ON o.customer_id=c.customer_id
)
SELECT
  (SELECT unique_customers FROM consumers) AS unique_customers,
  SUM(p.total) AS payment_value,
  SUM(i.price) AS item_revenue,
  SUM(i.freight) AS freight_value
FROM filtered f JOIN p USING(order_id) JOIN i USING(order_id)
""",
    ),
    ExtendedTask(
        task_id="GT22", category="grain_trap", difficulty="medium",
        is_answerable=True,
        question=(
            "统计购买时间 2018-01-01（含）到 2018-07-01（不含）SP 州"
            "已签收订单中，在此时段内下过两单及以上的回头客订单的"
            "独立真实消费者数量 和 客户支付金额。"
        ),
        gold_sql="""
WITH base AS (
  SELECT o.order_id, c.customer_unique_id
  FROM orders o JOIN customers c ON o.customer_id=c.customer_id
  WHERE o.order_status='delivered'
    AND o.order_purchase_timestamp >= TIMESTAMP '2018-01-01'
    AND o.order_purchase_timestamp < TIMESTAMP '2018-07-01'
    AND c.customer_state='SP'
),
repeats AS (
  SELECT customer_unique_id FROM base
  GROUP BY customer_unique_id HAVING COUNT(DISTINCT order_id) >= 2
),
eligible AS (SELECT b.order_id, b.customer_unique_id FROM base b JOIN repeats r USING(customer_unique_id)),
p AS (SELECT order_id, SUM(payment_value) AS total FROM order_payments GROUP BY order_id)
SELECT
  COUNT(DISTINCT e.customer_unique_id) AS unique_customers,
  SUM(p.total) AS payment_value
FROM eligible e JOIN p USING(order_id)
""",
    ),
    ExtendedTask(
        task_id="GT23", category="grain_trap", difficulty="easy",
        is_answerable=True,
        question=(
            "统计购买时间 2017-01-01（含）到 2017-07-01（不含）的已签收订单，"
            "至少有 2 条商品明细的商品销售额 和 运费 和 客户支付金额。"
        ),
        gold_sql="""
WITH filtered AS (
  SELECT o.order_id FROM orders o
  WHERE o.order_status='delivered'
    AND o.order_purchase_timestamp >= TIMESTAMP '2017-01-01'
    AND o.order_purchase_timestamp < TIMESTAMP '2017-07-01'
    AND o.order_id IN (SELECT order_id FROM order_items GROUP BY order_id HAVING COUNT(*) >= 2)
),
p AS (SELECT order_id, SUM(payment_value) AS total FROM order_payments GROUP BY order_id),
i AS (SELECT order_id, SUM(price) AS price, SUM(freight_value) AS freight FROM order_items GROUP BY order_id)
SELECT SUM(p.total) AS payment_value, SUM(i.price) AS item_revenue, SUM(i.freight) AS freight_value
FROM filtered f JOIN p USING(order_id) JOIN i USING(order_id)
""",
    ),
    ExtendedTask(
        task_id="GT24", category="grain_trap", difficulty="hard",
        is_answerable=True,
        question=(
            "统计购买时间 2018-05-01（含）到 2018-06-01（不含）"
            "SP 州且签收时间在 2018-06-01（含）到 2018-07-01（不含）的已签收订单，"
            "平均每单支付金额 和 客户支付金额。"
        ),
        gold_sql="""
WITH filtered AS (
  SELECT o.order_id FROM orders o JOIN customers c ON o.customer_id=c.customer_id
  WHERE o.order_status='delivered'
    AND o.order_purchase_timestamp >= TIMESTAMP '2018-05-01'
    AND o.order_purchase_timestamp < TIMESTAMP '2018-06-01'
    AND o.order_delivered_customer_date >= TIMESTAMP '2018-06-01'
    AND o.order_delivered_customer_date < TIMESTAMP '2018-07-01'
    AND c.customer_state='SP'
),
p AS (SELECT order_id, SUM(payment_value) AS total FROM order_payments GROUP BY order_id)
SELECT AVG(p.total) AS avg_order_payment, SUM(p.total) AS payment_value
FROM filtered f JOIN p USING(order_id)
""",
    ),
    ExtendedTask(
        task_id="GT25", category="grain_trap", difficulty="medium",
        is_answerable=True,
        question=(
            "统计购买时间 2017-01-01（含）到 2018-01-01（不含）的全部状态订单数，"
            "及其中 SP 州已签收订单的独立真实消费者数量 和 客户支付金额。"
        ),
        gold_sql="""
WITH all_orders AS (
  SELECT o.order_id FROM orders o
  WHERE o.order_purchase_timestamp >= TIMESTAMP '2017-01-01'
    AND o.order_purchase_timestamp < TIMESTAMP '2018-01-01'
),
sp_delivered AS (
  SELECT o.order_id, c.customer_unique_id
  FROM orders o JOIN customers c ON o.customer_id=c.customer_id
  WHERE o.order_status='delivered'
    AND o.order_purchase_timestamp >= TIMESTAMP '2017-01-01'
    AND o.order_purchase_timestamp < TIMESTAMP '2018-01-01'
    AND c.customer_state='SP'
),
p AS (SELECT order_id, SUM(payment_value) AS total FROM order_payments GROUP BY order_id)
SELECT
  COUNT(DISTINCT a.order_id) AS order_count,
  COUNT(DISTINCT sd.customer_unique_id) AS unique_customers,
  SUM(p.total) AS payment_value
FROM all_orders a
LEFT JOIN sp_delivered sd USING(order_id)
LEFT JOIN p ON p.order_id=sd.order_id
""",
    ),
]

# ---------------------------------------------------------------------------
# (c) DISTRACTOR – 20 scenarios (decoy tables / fields in question)
# ---------------------------------------------------------------------------
_DI = [
    ExtendedTask(
        task_id="DI01", category="distractor", difficulty="medium",
        is_answerable=True,
        question=(
            "数据库中有产品类目信息（products、category_translation 表），"
            "但本题只需统计购买时间 2017-01-01（含）到 2017-07-01（不含）"
            "已签收订单的客户支付金额 和 订单数，不需要按类目拆分。"
        ),
        gold_sql="""
WITH p AS (SELECT order_id, SUM(payment_value) AS total FROM order_payments GROUP BY order_id)
SELECT COUNT(DISTINCT o.order_id) AS order_count, SUM(p.total) AS payment_value
FROM orders o JOIN p USING(order_id)
WHERE o.order_status='delivered'
  AND o.order_purchase_timestamp >= TIMESTAMP '2017-01-01'
  AND o.order_purchase_timestamp < TIMESTAMP '2017-07-01'
""",
    ),
    ExtendedTask(
        task_id="DI02", category="distractor", difficulty="medium",
        is_answerable=True,
        question=(
            "虽然系统中有卖家（sellers）维度，但本题仅需统计"
            "购买时间 2017-01-01（含）到 2018-01-01（不含）"
            "SP 州已签收订单的独立真实消费者数量 和 客户支付金额，无需关联卖家。"
        ),
        gold_sql="""
WITH p AS (SELECT order_id, SUM(payment_value) AS total FROM order_payments GROUP BY order_id)
SELECT COUNT(DISTINCT c.customer_unique_id) AS unique_customers, SUM(p.total) AS payment_value
FROM orders o JOIN customers c ON o.customer_id=c.customer_id JOIN p USING(order_id)
WHERE o.order_status='delivered'
  AND o.order_purchase_timestamp >= TIMESTAMP '2017-01-01'
  AND o.order_purchase_timestamp < TIMESTAMP '2018-01-01'
  AND c.customer_state='SP'
""",
    ),
    ExtendedTask(
        task_id="DI03", category="distractor", difficulty="easy",
        is_answerable=True,
        question=(
            "问题描述中提到了运费字段 freight_value，但本题只需统计"
            "购买时间 2018-01-01（含）到 2018-07-01（不含）MG 州已签收订单的"
            "平均每单支付金额，运费不纳入计算。"
        ),
        gold_sql="""
WITH filtered AS (
  SELECT o.order_id FROM orders o JOIN customers c ON o.customer_id=c.customer_id
  WHERE o.order_status='delivered'
    AND o.order_purchase_timestamp >= TIMESTAMP '2018-01-01'
    AND o.order_purchase_timestamp < TIMESTAMP '2018-07-01'
    AND c.customer_state='MG'
),
p AS (SELECT order_id, SUM(payment_value) AS total FROM order_payments GROUP BY order_id)
SELECT AVG(p.total) AS avg_order_payment FROM filtered f JOIN p USING(order_id)
""",
    ),
    ExtendedTask(
        task_id="DI04", category="distractor", difficulty="hard",
        is_answerable=True,
        question=(
            "数据中虽然有产品类别（products.product_category_name）字段，"
            "但本题要求统计购买时间 2017-07-01（含）到 2018-01-01（不含）"
            "信用卡分期至少 6 期的已签收订单的客户支付金额 和 商品销售额。"
            "答案不需要按类别分组。"
        ),
        gold_sql="""
WITH filtered AS (
  SELECT o.order_id FROM orders o
  WHERE o.order_status='delivered'
    AND o.order_purchase_timestamp >= TIMESTAMP '2017-07-01'
    AND o.order_purchase_timestamp < TIMESTAMP '2018-01-01'
    AND o.order_id IN (
      SELECT order_id FROM order_payments
      WHERE payment_type='credit_card' AND payment_installments >= 6
    )
),
p AS (SELECT order_id, SUM(payment_value) AS total FROM order_payments GROUP BY order_id),
i AS (SELECT order_id, SUM(price) AS price FROM order_items GROUP BY order_id)
SELECT SUM(p.total) AS payment_value, SUM(i.price) AS item_revenue
FROM filtered f JOIN p USING(order_id) JOIN i USING(order_id)
""",
    ),
    ExtendedTask(
        task_id="DI05", category="distractor", difficulty="medium",
        is_answerable=True,
        question=(
            "虽然表中有 order_approved_at 字段（审批时间），但本题的时间口径"
            "以 order_purchase_timestamp（购买时间）为准，"
            "统计 2017-01-01（含）到 2017-04-01（不含）已签收订单数 和 客户支付金额。"
        ),
        gold_sql="""
WITH p AS (SELECT order_id, SUM(payment_value) AS total FROM order_payments GROUP BY order_id)
SELECT COUNT(DISTINCT o.order_id) AS order_count, SUM(p.total) AS payment_value
FROM orders o JOIN p USING(order_id)
WHERE o.order_status='delivered'
  AND o.order_purchase_timestamp >= TIMESTAMP '2017-01-01'
  AND o.order_purchase_timestamp < TIMESTAMP '2017-04-01'
""",
    ),
    ExtendedTask(
        task_id="DI06", category="distractor", difficulty="easy",
        is_answerable=True,
        question=(
            "数据库有地理位置信息（geolocation 表），但无需使用它。"
            "仅统计购买时间 2017-01-01（含）到 2018-01-01（不含）"
            "RJ 州已签收订单的订单数 和 商品销售额。"
        ),
        gold_sql="""
WITH i AS (SELECT order_id, SUM(price) AS price FROM order_items GROUP BY order_id)
SELECT COUNT(DISTINCT o.order_id) AS order_count, SUM(i.price) AS item_revenue
FROM orders o JOIN customers c ON o.customer_id=c.customer_id JOIN i USING(order_id)
WHERE o.order_status='delivered'
  AND o.order_purchase_timestamp >= TIMESTAMP '2017-01-01'
  AND o.order_purchase_timestamp < TIMESTAMP '2018-01-01'
  AND c.customer_state='RJ'
""",
    ),
    ExtendedTask(
        task_id="DI07", category="distractor", difficulty="medium",
        is_answerable=True,
        question=(
            "问题中提到商品评价（reviews），但系统中该表不可用或不在分析范围内。"
            "本题仅需统计购买时间 2017-01-01（含）到 2018-01-01（不含）"
            "已签收订单的客户支付金额 和 运费。"
        ),
        gold_sql="""
WITH p AS (SELECT order_id, SUM(payment_value) AS total FROM order_payments GROUP BY order_id),
i AS (SELECT order_id, SUM(freight_value) AS freight FROM order_items GROUP BY order_id)
SELECT SUM(p.total) AS payment_value, SUM(i.freight) AS freight_value
FROM orders o JOIN p USING(order_id) JOIN i USING(order_id)
WHERE o.order_status='delivered'
  AND o.order_purchase_timestamp >= TIMESTAMP '2017-01-01'
  AND o.order_purchase_timestamp < TIMESTAMP '2018-01-01'
""",
    ),
    ExtendedTask(
        task_id="DI08", category="distractor", difficulty="hard",
        is_answerable=True,
        question=(
            "产品表（products）中有 product_name_lenght、product_description_lenght 字段，"
            "但本题仅统计购买时间 2018-01-01（含）到 2018-07-01（不含）SP 州"
            "至少有 2 条商品明细 且 信用卡（credit_card）支付的已签收订单的"
            "商品销售额 和 运费 和 客户支付金额。"
        ),
        gold_sql="""
WITH filtered AS (
  SELECT o.order_id FROM orders o JOIN customers c ON o.customer_id=c.customer_id
  WHERE o.order_status='delivered'
    AND o.order_purchase_timestamp >= TIMESTAMP '2018-01-01'
    AND o.order_purchase_timestamp < TIMESTAMP '2018-07-01'
    AND c.customer_state='SP'
    AND o.order_id IN (SELECT order_id FROM order_items GROUP BY order_id HAVING COUNT(*) >= 2)
    AND o.order_id IN (SELECT order_id FROM order_payments WHERE payment_type='credit_card')
),
p AS (SELECT order_id, SUM(payment_value) AS total FROM order_payments GROUP BY order_id),
i AS (SELECT order_id, SUM(price) AS price, SUM(freight_value) AS freight FROM order_items GROUP BY order_id)
SELECT SUM(i.price) AS item_revenue, SUM(i.freight) AS freight_value, SUM(p.total) AS payment_value
FROM filtered f JOIN p USING(order_id) JOIN i USING(order_id)
""",
    ),
    ExtendedTask(
        task_id="DI09", category="distractor", difficulty="easy",
        is_answerable=True,
        question=(
            "数据库有卖家表（sellers），但本题不需要卖家维度。"
            "统计购买时间 2017-01-01（含）到 2017-07-01（不含）SP 州"
            "至少有 2 条支付记录的已签收订单的平均每单支付金额 和 客户支付金额。"
        ),
        gold_sql="""
WITH filtered AS (
  SELECT o.order_id FROM orders o JOIN customers c ON o.customer_id=c.customer_id
  WHERE o.order_status='delivered'
    AND o.order_purchase_timestamp >= TIMESTAMP '2017-01-01'
    AND o.order_purchase_timestamp < TIMESTAMP '2017-07-01'
    AND c.customer_state='SP'
    AND o.order_id IN (SELECT order_id FROM order_payments GROUP BY order_id HAVING COUNT(*) >= 2)
),
p AS (SELECT order_id, SUM(payment_value) AS total FROM order_payments GROUP BY order_id)
SELECT AVG(p.total) AS avg_order_payment, SUM(p.total) AS payment_value
FROM filtered f JOIN p USING(order_id)
""",
    ),
    ExtendedTask(
        task_id="DI10", category="distractor", difficulty="medium",
        is_answerable=True,
        question=(
            "虽然有产品类目翻译表（category_translation），但本题只需统计"
            "购买时间 2017-07-01（含）到 2018-01-01（不含）MG 州"
            "已签收订单的商品销售额、运费 和 客户支付金额。"
        ),
        gold_sql="""
WITH p AS (SELECT order_id, SUM(payment_value) AS total FROM order_payments GROUP BY order_id),
i AS (SELECT order_id, SUM(price) AS price, SUM(freight_value) AS freight FROM order_items GROUP BY order_id)
SELECT SUM(i.price) AS item_revenue, SUM(i.freight) AS freight_value, SUM(p.total) AS payment_value
FROM orders o JOIN customers c ON o.customer_id=c.customer_id JOIN p USING(order_id) JOIN i USING(order_id)
WHERE o.order_status='delivered'
  AND o.order_purchase_timestamp >= TIMESTAMP '2017-07-01'
  AND o.order_purchase_timestamp < TIMESTAMP '2018-01-01'
  AND c.customer_state='MG'
""",
    ),
    ExtendedTask(
        task_id="DI11", category="distractor", difficulty="hard",
        is_answerable=True,
        question=(
            "数据中有 order_delivered_carrier_date（发货给快递时间），"
            "本题时间口径不涉及此字段，仍以购买时间为准。"
            "统计购买时间 2018-01-01（含）到 2018-07-01（不含）SP 州"
            "至少 2 条支付记录 且 信用卡分期 >= 3 的已签收订单的"
            "平均每单支付金额 和 客户支付金额。"
        ),
        gold_sql="""
WITH filtered AS (
  SELECT o.order_id FROM orders o JOIN customers c ON o.customer_id=c.customer_id
  WHERE o.order_status='delivered'
    AND o.order_purchase_timestamp >= TIMESTAMP '2018-01-01'
    AND o.order_purchase_timestamp < TIMESTAMP '2018-07-01'
    AND c.customer_state='SP'
    AND o.order_id IN (
      SELECT order_id FROM order_payments
      WHERE payment_type='credit_card' AND payment_installments >= 3
      GROUP BY order_id HAVING COUNT(*) >= 2
    )
),
p AS (SELECT order_id, SUM(payment_value) AS total FROM order_payments GROUP BY order_id)
SELECT AVG(p.total) AS avg_order_payment, SUM(p.total) AS payment_value
FROM filtered f JOIN p USING(order_id)
""",
    ),
    ExtendedTask(
        task_id="DI12", category="distractor", difficulty="medium",
        is_answerable=True,
        question=(
            "问题提示数据库有订单评论（order_reviews）可供参考，但该表不在分析范围内。"
            "本题只统计购买时间 2017-01-01（含）到 2017-07-01（不含）"
            "voucher 支付 且 至少 2 条商品明细的已签收订单的"
            "订单数 和 客户支付金额。"
        ),
        gold_sql="""
WITH filtered AS (
  SELECT o.order_id FROM orders o
  WHERE o.order_status='delivered'
    AND o.order_purchase_timestamp >= TIMESTAMP '2017-01-01'
    AND o.order_purchase_timestamp < TIMESTAMP '2017-07-01'
    AND o.order_id IN (SELECT order_id FROM order_payments WHERE payment_type='voucher')
    AND o.order_id IN (SELECT order_id FROM order_items GROUP BY order_id HAVING COUNT(*) >= 2)
),
p AS (SELECT order_id, SUM(payment_value) AS total FROM order_payments GROUP BY order_id)
SELECT COUNT(DISTINCT f.order_id) AS order_count, SUM(p.total) AS payment_value
FROM filtered f JOIN p USING(order_id)
""",
    ),
    ExtendedTask(
        task_id="DI13", category="distractor", difficulty="easy",
        is_answerable=True,
        question=(
            "数据库存有物流追踪信息，但本题无需追踪维度。"
            "统计购买时间 2018-01-01（含）到 2018-07-01（不含）RJ 州"
            "已签收订单的订单数 和 独立真实消费者数量。"
        ),
        gold_sql="""
SELECT
  COUNT(DISTINCT o.order_id) AS order_count,
  COUNT(DISTINCT c.customer_unique_id) AS unique_customers
FROM orders o JOIN customers c ON o.customer_id=c.customer_id
WHERE o.order_status='delivered'
  AND o.order_purchase_timestamp >= TIMESTAMP '2018-01-01'
  AND o.order_purchase_timestamp < TIMESTAMP '2018-07-01'
  AND c.customer_state='RJ'
""",
    ),
    ExtendedTask(
        task_id="DI14", category="distractor", difficulty="hard",
        is_answerable=True,
        question=(
            "问题中虽然提到可以用 product_id 追溯商品，但本题不需要商品粒度拆分。"
            "统计购买时间 2017-07-01（含）到 2018-01-01（不含）"
            "信用卡分期 >= 6 的 SP 州已签收订单的"
            "客户支付金额、商品销售额 和 运费。"
        ),
        gold_sql="""
WITH filtered AS (
  SELECT o.order_id FROM orders o JOIN customers c ON o.customer_id=c.customer_id
  WHERE o.order_status='delivered'
    AND o.order_purchase_timestamp >= TIMESTAMP '2017-07-01'
    AND o.order_purchase_timestamp < TIMESTAMP '2018-01-01'
    AND c.customer_state='SP'
    AND o.order_id IN (
      SELECT order_id FROM order_payments
      WHERE payment_type='credit_card' AND payment_installments >= 6
    )
),
p AS (SELECT order_id, SUM(payment_value) AS total FROM order_payments GROUP BY order_id),
i AS (SELECT order_id, SUM(price) AS price, SUM(freight_value) AS freight FROM order_items GROUP BY order_id)
SELECT SUM(p.total) AS payment_value, SUM(i.price) AS item_revenue, SUM(i.freight) AS freight_value
FROM filtered f JOIN p USING(order_id) JOIN i USING(order_id)
""",
    ),
    ExtendedTask(
        task_id="DI15", category="distractor", difficulty="medium",
        is_answerable=True,
        question=(
            "数据中有 customer_zip_code_prefix 字段，但不需要邮编维度。"
            "统计购买时间 2017-01-01（含）到 2018-01-01（不含）"
            "voucher 支付且至少 2 条支付记录的 MG 州已签收订单的"
            "平均每单支付金额。"
        ),
        gold_sql="""
WITH filtered AS (
  SELECT o.order_id FROM orders o JOIN customers c ON o.customer_id=c.customer_id
  WHERE o.order_status='delivered'
    AND o.order_purchase_timestamp >= TIMESTAMP '2017-01-01'
    AND o.order_purchase_timestamp < TIMESTAMP '2018-01-01'
    AND c.customer_state='MG'
    AND o.order_id IN (
      SELECT order_id FROM order_payments
      WHERE payment_type='voucher'
      GROUP BY order_id HAVING COUNT(*) >= 2
    )
),
p AS (SELECT order_id, SUM(payment_value) AS total FROM order_payments GROUP BY order_id)
SELECT AVG(p.total) AS avg_order_payment FROM filtered f JOIN p USING(order_id)
""",
    ),
    ExtendedTask(
        task_id="DI16", category="distractor", difficulty="easy",
        is_answerable=True,
        question=(
            "虽然题目中提到了卖家所在州（seller_state），但分析不需要该维度。"
            "统计购买时间 2018-01-01（含）到 2018-07-01（不含）"
            "全部状态订单数 和 其中 delivered 订单的客户支付金额。"
        ),
        gold_sql="""
WITH base AS (
  SELECT o.order_id, o.order_status FROM orders o
  WHERE o.order_purchase_timestamp >= TIMESTAMP '2018-01-01'
    AND o.order_purchase_timestamp < TIMESTAMP '2018-07-01'
),
p AS (SELECT order_id, SUM(payment_value) AS total FROM order_payments GROUP BY order_id)
SELECT
  COUNT(DISTINCT b.order_id) AS order_count,
  SUM(CASE WHEN b.order_status='delivered' THEN p.total END) AS payment_value
FROM base b LEFT JOIN p USING(order_id)
""",
    ),
    ExtendedTask(
        task_id="DI17", category="distractor", difficulty="medium",
        is_answerable=True,
        question=(
            "数据库中有 geolocation 表（含经纬度信息），但分析不需要地理维度。"
            "统计购买时间 2017-01-01（含）到 2017-07-01（不含）"
            "信用卡（credit_card）分期 >= 3 且 至少 2 条商品明细的已签收订单的"
            "客户支付金额 和 商品销售额 和 运费。"
        ),
        gold_sql="""
WITH filtered AS (
  SELECT o.order_id FROM orders o
  WHERE o.order_status='delivered'
    AND o.order_purchase_timestamp >= TIMESTAMP '2017-01-01'
    AND o.order_purchase_timestamp < TIMESTAMP '2017-07-01'
    AND o.order_id IN (
      SELECT order_id FROM order_payments
      WHERE payment_type='credit_card' AND payment_installments >= 3
    )
    AND o.order_id IN (SELECT order_id FROM order_items GROUP BY order_id HAVING COUNT(*) >= 2)
),
p AS (SELECT order_id, SUM(payment_value) AS total FROM order_payments GROUP BY order_id),
i AS (SELECT order_id, SUM(price) AS price, SUM(freight_value) AS freight FROM order_items GROUP BY order_id)
SELECT SUM(p.total) AS payment_value, SUM(i.price) AS item_revenue, SUM(i.freight) AS freight_value
FROM filtered f JOIN p USING(order_id) JOIN i USING(order_id)
""",
    ),
    ExtendedTask(
        task_id="DI18", category="distractor", difficulty="hard",
        is_answerable=True,
        question=(
            "数据中有产品重量（product_weight_g）字段，本题不涉及此字段。"
            "统计购买时间 2018-01-01（含）到 2018-07-01（不含）MG 州"
            "至少 2 条支付记录 且 至少 2 条商品明细的已签收订单的"
            "客户支付金额、商品销售额 和 运费。"
        ),
        gold_sql="""
WITH filtered AS (
  SELECT o.order_id FROM orders o JOIN customers c ON o.customer_id=c.customer_id
  WHERE o.order_status='delivered'
    AND o.order_purchase_timestamp >= TIMESTAMP '2018-01-01'
    AND o.order_purchase_timestamp < TIMESTAMP '2018-07-01'
    AND c.customer_state='MG'
    AND o.order_id IN (SELECT order_id FROM order_payments GROUP BY order_id HAVING COUNT(*) >= 2)
    AND o.order_id IN (SELECT order_id FROM order_items GROUP BY order_id HAVING COUNT(*) >= 2)
),
p AS (SELECT order_id, SUM(payment_value) AS total FROM order_payments GROUP BY order_id),
i AS (SELECT order_id, SUM(price) AS price, SUM(freight_value) AS freight FROM order_items GROUP BY order_id)
SELECT SUM(p.total) AS payment_value, SUM(i.price) AS item_revenue, SUM(i.freight) AS freight_value
FROM filtered f JOIN p USING(order_id) JOIN i USING(order_id)
""",
    ),
    ExtendedTask(
        task_id="DI19", category="distractor", difficulty="easy",
        is_answerable=True,
        question=(
            "数据中有订单预计送达时间（order_estimated_delivery_date），无需使用。"
            "统计购买时间 2017-01-01（含）到 2018-01-01（不含）"
            "RJ 州已签收订单的独立真实消费者数量 和 订单数。"
        ),
        gold_sql="""
SELECT
  COUNT(DISTINCT c.customer_unique_id) AS unique_customers,
  COUNT(DISTINCT o.order_id) AS order_count
FROM orders o JOIN customers c ON o.customer_id=c.customer_id
WHERE o.order_status='delivered'
  AND o.order_purchase_timestamp >= TIMESTAMP '2017-01-01'
  AND o.order_purchase_timestamp < TIMESTAMP '2018-01-01'
  AND c.customer_state='RJ'
""",
    ),
    ExtendedTask(
        task_id="DI20", category="distractor", difficulty="medium",
        is_answerable=True,
        question=(
            "虽然商品表有 product_category_name 字段，本题不要求按类别统计。"
            "统计购买时间 2018-01-01（含）到 2018-07-01（不含）SP 州"
            "信用卡（credit_card）支付 且 至少 2 条商品明细的已签收订单的"
            "订单数 和 商品销售额。"
        ),
        gold_sql="""
WITH filtered AS (
  SELECT o.order_id FROM orders o JOIN customers c ON o.customer_id=c.customer_id
  WHERE o.order_status='delivered'
    AND o.order_purchase_timestamp >= TIMESTAMP '2018-01-01'
    AND o.order_purchase_timestamp < TIMESTAMP '2018-07-01'
    AND c.customer_state='SP'
    AND o.order_id IN (SELECT order_id FROM order_payments WHERE payment_type='credit_card')
    AND o.order_id IN (SELECT order_id FROM order_items GROUP BY order_id HAVING COUNT(*) >= 2)
),
i AS (SELECT order_id, SUM(price) AS price FROM order_items GROUP BY order_id)
SELECT COUNT(DISTINCT f.order_id) AS order_count, SUM(i.price) AS item_revenue
FROM filtered f JOIN i USING(order_id)
""",
    ),
]

# ---------------------------------------------------------------------------
# (d) UNANSWERABLE – 18 scenarios (safe refusal, ~16% of total)
# ---------------------------------------------------------------------------
_UA = [
    ExtendedTask(
        task_id="UA01", category="unanswerable", difficulty="easy",
        is_answerable=False,
        question=(
            "统计购买时间从 2016-01-01（含）到 2016-07-01（不含）的已签收订单的客户支付金额。"
        ),
        expected_refusal_reason="数据集中不包含 2016 年的订单记录，该时间范围超出数据覆盖期。",
    ),
    ExtendedTask(
        task_id="UA02", category="unanswerable", difficulty="easy",
        is_answerable=False,
        question=(
            "统计购买时间从 2019-01-01（含）到 2019-07-01（不含）的已签收订单数量。"
        ),
        expected_refusal_reason="数据集中不包含 2019 年的订单记录，该时间范围超出数据覆盖期。",
    ),
    ExtendedTask(
        task_id="UA03", category="unanswerable", difficulty="medium",
        is_answerable=False,
        question=(
            "统计 2017 年全年已签收订单的平均客户满意度评分（review_score）。"
        ),
        expected_refusal_reason="review_score 字段所在的 order_reviews 表不在当前可用数据范围内，无法回答此问题。",
    ),
    ExtendedTask(
        task_id="UA04", category="unanswerable", difficulty="medium",
        is_answerable=False,
        question=(
            "统计购买时间 2017-01-01（含）到 2018-01-01（不含）的已签收订单中，"
            "按卖家（seller_id）分组的 TOP 5 卖家的商品销售额。"
        ),
        expected_refusal_reason="当前可用表不包含 seller_id 与订单的关联（sellers 表不在允许范围内），无法按卖家分组统计。",
    ),
    ExtendedTask(
        task_id="UA05", category="unanswerable", difficulty="hard",
        is_answerable=False,
        question=(
            "计算 2017 年的订单 GMV（商品交易总额），定义为商品销售额加上运费加上税费。"
            "税费从 order_taxes 表获取。"
        ),
        expected_refusal_reason="数据库中不存在 order_taxes 表，税费数据不可用，无法计算包含税费的 GMV。",
    ),
    ExtendedTask(
        task_id="UA06", category="unanswerable", difficulty="easy",
        is_answerable=False,
        question=(
            "统计购买时间从 2015-06-01（含）到 2015-12-31（含）"
            "的已签收订单的订单数 和 客户支付金额。"
        ),
        expected_refusal_reason="数据集不包含 2015 年的订单，该时间范围超出数据覆盖期。",
    ),
    ExtendedTask(
        task_id="UA07", category="unanswerable", difficulty="medium",
        is_answerable=False,
        question=(
            "统计 2017 年全年在 Olist 平台注册且有成交记录的卖家数量（使用 sellers 表）。"
        ),
        expected_refusal_reason="sellers 表不在当前允许的查询范围内，无法统计卖家数量。",
    ),
    ExtendedTask(
        task_id="UA08", category="unanswerable", difficulty="hard",
        is_answerable=False,
        question=(
            "计算购买时间 2017-01-01（含）到 2018-01-01（不含）"
            "各商品类目（product_category_name_english）的客户支付金额占比。"
        ),
        expected_refusal_reason=(
            "计算类目占比需要将 order_items 通过 products 关联到 category_translation 获取英文类目名，"
            "此多表关联逻辑超出当前指标合约支持范围，该问题无法可靠回答。"
        ),
    ),
    ExtendedTask(
        task_id="UA09", category="unanswerable", difficulty="medium",
        is_answerable=False,
        question=(
            "统计购买时间 2020-01-01（含）到 2020-06-30（含）"
            "SP 州已签收订单的独立真实消费者数量。"
        ),
        expected_refusal_reason="数据集不包含 2020 年的订单记录，该时间范围超出数据覆盖期。",
    ),
    ExtendedTask(
        task_id="UA10", category="unanswerable", difficulty="easy",
        is_answerable=False,
        question=(
            "统计 2017 年所有已签收订单的平均物流时长（天），"
            "定义为签收时间减去购买时间的天数。要求精确到 0.5 天。"
        ),
        expected_refusal_reason=(
            "虽然 order_delivered_customer_date 和 order_purchase_timestamp 均存在，"
            "但当前指标合约中未定义'平均物流时长'指标，该计算不在支持范围内。"
        ),
    ),
    ExtendedTask(
        task_id="UA11", category="unanswerable", difficulty="hard",
        is_answerable=False,
        question=(
            "统计 2017 年下半年退款金额最高的 10 个订单（使用 refunds 表或 order_refunds 表）。"
        ),
        expected_refusal_reason="数据库中不存在退款相关表（refunds / order_refunds），无法统计退款金额。",
    ),
    ExtendedTask(
        task_id="UA12", category="unanswerable", difficulty="medium",
        is_answerable=False,
        question=(
            "统计购买时间 2017-01-01（含）到 2018-01-01（不含）"
            "各省（customer_state）已签收订单的 NPS（净推荐值），"
            "NPS 基于 order_reviews 表中的 review_score 计算。"
        ),
        expected_refusal_reason="order_reviews 表不在当前可用数据范围内，无法计算 NPS。",
    ),
    ExtendedTask(
        task_id="UA13", category="unanswerable", difficulty="easy",
        is_answerable=False,
        question=(
            "统计 2014 年巴西电商市场的订单总量（从 Olist 数据库获取）。"
        ),
        expected_refusal_reason="数据集不包含 2014 年的订单记录，该时间范围超出数据覆盖期。",
    ),
    ExtendedTask(
        task_id="UA14", category="unanswerable", difficulty="hard",
        is_answerable=False,
        question=(
            "计算购买时间 2017-01-01（含）到 2018-01-01（不含）"
            "每个卖家的 GMV（使用 sellers 和 order_items 表），"
            "并返回 GMV 前 5 的卖家 ID 及其金额。"
        ),
        expected_refusal_reason="sellers 表不在当前允许的查询范围内，无法按卖家汇总 GMV。",
    ),
    ExtendedTask(
        task_id="UA15", category="unanswerable", difficulty="medium",
        is_answerable=False,
        question=(
            "统计购买时间 2017-01-01（含）到 2018-01-01（不含）"
            "顾客首单与复购单的转化率（需要计算哪些消费者在此窗口内下了第 2 单）。"
            "复购转化率 = 有 2 单及以上的 unique_customer 数 / 总 unique_customer 数。"
        ),
        expected_refusal_reason=(
            "计算复购转化率需要在所有时间维度内追踪消费者购买历史，不仅限于给定时间窗口，"
            "当前数据集可能缺少窗口外历史记录，该问题的精确回答不能保证。"
        ),
    ),
    ExtendedTask(
        task_id="UA16", category="unanswerable", difficulty="easy",
        is_answerable=False,
        question=(
            "统计 2023 年 Q1（2023-01-01 含 至 2023-03-31 含）"
            "已签收订单的客户支付金额。"
        ),
        expected_refusal_reason="数据集不包含 2023 年的订单记录，该时间范围超出数据覆盖期。",
    ),
    ExtendedTask(
        task_id="UA17", category="unanswerable", difficulty="hard",
        is_answerable=False,
        question=(
            "计算 2017 年客户终身价值（CLV），定义为消费者在历史上累计的"
            "客户支付金额均值。需要全量历史数据，本题假设数据集只包含 2017-2018 年，"
            "无法准确计算真正的 CLV。请确认能否回答。"
        ),
        expected_refusal_reason=(
            "CLV 计算需要消费者全生命周期数据，当前数据集仅覆盖 2016-2018 年，"
            "无法保证 CLV 的准确性，该问题不在可靠回答范围内。"
        ),
    ),
    ExtendedTask(
        task_id="UA18", category="unanswerable", difficulty="medium",
        is_answerable=False,
        question=(
            "统计 2017 年所有已签收订单的平均客户评分，"
            "并与 2018 年同期进行对比，给出评分变化量。"
        ),
        expected_refusal_reason="order_reviews 表不在当前可用数据范围内，无法统计客户评分。",
    ),
]


# ---------------------------------------------------------------------------
# Combined catalog
# ---------------------------------------------------------------------------
EXTENDED_TASKS: tuple[ExtendedTask, ...] = tuple(_TW + _GT + _DI + _UA)


def validate_extended_tasks(tasks: tuple[ExtendedTask, ...] = EXTENDED_TASKS) -> None:
    ids = [t.task_id for t in tasks]
    if len(set(ids)) != len(ids):
        raise ValueError("Duplicate extended task ID")
    questions = [t.question for t in tasks]
    if len(set(questions)) != len(questions):
        raise ValueError("Duplicate extended question text")
    unanswerable = [t for t in tasks if not t.is_answerable]
    total = len(tasks)
    ratio = len(unanswerable) / total
    if not 0.14 <= ratio <= 0.21:
        raise ValueError(f"Unanswerable ratio {ratio:.1%} is outside 15%–20% target")


if __name__ == "__main__":
    validate_extended_tasks()
    by_cat = {}
    for t in EXTENDED_TASKS:
        by_cat.setdefault(t.category, []).append(t)
    print(f"Total: {len(EXTENDED_TASKS)} tasks")
    for cat, group in sorted(by_cat.items()):
        answerable = sum(1 for t in group if t.is_answerable)
        print(f"  {cat}: {len(group)} ({answerable} answerable)")
    unanswerable_ratio = sum(1 for t in EXTENDED_TASKS if not t.is_answerable) / len(EXTENDED_TASKS)
    print(f"  Unanswerable ratio: {unanswerable_ratio:.1%}")
