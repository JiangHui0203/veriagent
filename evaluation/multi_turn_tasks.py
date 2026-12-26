"""Independent 12-conversation (3-5 turns each) multi-turn analytical benchmark catalog.

Completely separate from the frozen 88-task single-turn Olist benchmark.
"""

from __future__ import annotations

from typing import Any


MULTI_TURN_BENCHMARK: list[dict[str, Any]] = [
    {
        "dialog_id": "MT01",
        "title": "2017季度支付金额连续探索（筛选+下钻+归因）",
        "turns": [
            {
                "turn": 1,
                "question": "统计2017年各季度已签收订单的支付金额。",
                "expected_intent": "NEW_TASK",
                "expected_inherited": [],
                "expected_added": ["2017年", "已签收订单", "按季度", "支付金额"],
                "expected_updated": [],
                "expected_removed": [],
                "expected_requires_execution": True,
                "expected_semantics": "2017 delivered orders payment_value grouped by quarter",
                "expected_outcome": "AUTO_DELIVER",
            },
            {
                "turn": 2,
                "question": "哪个季度最高？",
                "expected_intent": "EXPLAIN",
                "expected_inherited": ["2017年", "已签收订单", "按季度", "支付金额"],
                "expected_added": [],
                "expected_updated": [],
                "expected_removed": [],
                "expected_requires_execution": False,
                "expected_semantics": "argmax quarter from verified turn 1 result",
                "expected_outcome": "AUTO_DELIVER",
            },
            {
                "turn": 3,
                "question": "排除SP州之后重新计算。",
                "expected_intent": "REFINE",
                "expected_inherited": ["2017年", "已签收订单", "按季度", "支付金额"],
                "expected_added": ["排除SP州"],
                "expected_updated": [],
                "expected_removed": [],
                "expected_requires_execution": True,
                "expected_semantics": "2017 delivered non-SP orders payment_value grouped by quarter",
                "expected_outcome": "AUTO_DELIVER",
            },
            {
                "turn": 4,
                "question": "把第四季度按照月份拆开。",
                "expected_intent": "DRILL_DOWN",
                "expected_inherited": ["已签收订单", "排除SP州", "支付金额"],
                "expected_added": [],
                "expected_updated": ["2017 -> 2017-Q4", "quarter -> month"],
                "expected_removed": [],
                "expected_requires_execution": True,
                "expected_semantics": "2017-Q4 delivered non-SP orders payment_value grouped by month",
                "expected_outcome": "AUTO_DELIVER",
            },
            {
                "turn": 5,
                "question": "为什么12月份的金额比较高？",
                "expected_intent": "EXPLAIN",
                "expected_inherited": ["2017-Q4", "已签收订单", "排除SP州"],
                "expected_added": ["因素分解"],
                "expected_updated": [],
                "expected_removed": [],
                "expected_requires_execution": True,
                "expected_semantics": "factor breakdown of 2017-12 vs Q4 months (order_count, avg_order_payment)",
                "expected_outcome": "AUTO_DELIVER",
            },
        ],
    },
    {
        "dialog_id": "MT02",
        "title": "口径核查与新任务彻底重置",
        "turns": [
            {
                "turn": 1,
                "question": "统计2017年已签收订单的支付金额。",
                "expected_intent": "NEW_TASK",
                "expected_inherited": [],
                "expected_added": ["2017年", "已签收订单", "支付金额"],
                "expected_updated": [],
                "expected_removed": [],
                "expected_requires_execution": True,
                "expected_semantics": "2017 delivered payment_value scalar",
                "expected_outcome": "AUTO_DELIVER",
            },
            {
                "turn": 2,
                "question": "你这个数字是怎么计算的？",
                "expected_intent": "VERIFY",
                "expected_inherited": ["2017年", "已签收订单", "支付金额"],
                "expected_added": [],
                "expected_updated": [],
                "expected_removed": [],
                "expected_requires_execution": False,
                "expected_semantics": "inspect SQL, tables, filters, metric contract, and receipt of turn 1",
                "expected_outcome": "AUTO_DELIVER",
            },
            {
                "turn": 3,
                "question": "现在分析2018年的全部订单。",
                "expected_intent": "NEW_TASK",
                "expected_inherited": [],
                "expected_added": ["2018年", "全部状态订单"],
                "expected_updated": [],
                "expected_removed": ["2017年", "已签收订单"],
                "expected_requires_execution": True,
                "expected_semantics": "2018 all-status order_count without 2017/delivered constraints",
                "expected_outcome": "AUTO_DELIVER",
            },
        ],
    },
    {
        "dialog_id": "MT03",
        "title": "地域条件修改与跨州对比",
        "turns": [
            {
                "turn": 1,
                "question": "统计2017年SP州已签收订单的商品销售额。",
                "expected_intent": "NEW_TASK",
                "expected_inherited": [],
                "expected_added": ["2017年", "SP州", "已签收订单", "商品销售额"],
                "expected_updated": [],
                "expected_removed": [],
                "expected_requires_execution": True,
                "expected_semantics": "2017 SP delivered item_revenue",
                "expected_outcome": "AUTO_DELIVER",
            },
            {
                "turn": 2,
                "question": "把地域改成RJ州。",
                "expected_intent": "REFINE",
                "expected_inherited": ["2017年", "已签收订单", "商品销售额"],
                "expected_added": [],
                "expected_updated": ["SP州 -> RJ州"],
                "expected_removed": [],
                "expected_requires_execution": True,
                "expected_semantics": "2017 RJ delivered item_revenue",
                "expected_outcome": "AUTO_DELIVER",
            },
            {
                "turn": 3,
                "question": "对比SP和RJ两个州。",
                "expected_intent": "COMPARE",
                "expected_inherited": ["2017年", "已签收订单", "商品销售额"],
                "expected_added": ["对比SP与RJ"],
                "expected_updated": [],
                "expected_removed": [],
                "expected_requires_execution": True,
                "expected_semantics": "2017 delivered item_revenue grouped by state in (SP, RJ)",
                "expected_outcome": "AUTO_DELIVER",
            },
            {
                "turn": 4,
                "question": "哪个州更高？",
                "expected_intent": "EXPLAIN",
                "expected_inherited": ["2017年", "已签收订单", "商品销售额"],
                "expected_added": [],
                "expected_updated": [],
                "expected_removed": [],
                "expected_requires_execution": False,
                "expected_semantics": "argmax state from turn 3 verified result",
                "expected_outcome": "AUTO_DELIVER",
            },
        ],
    },
    {
        "dialog_id": "MT04",
        "title": "歧义代词澄清与明确移除条件",
        "turns": [
            {
                "turn": 1,
                "question": "统计2017年SP州信用卡已签收订单的支付金额。",
                "expected_intent": "NEW_TASK",
                "expected_inherited": [],
                "expected_added": ["2017年", "SP州", "信用卡", "已签收订单"],
                "expected_updated": [],
                "expected_removed": [],
                "expected_requires_execution": True,
                "expected_semantics": "2017 SP credit_card delivered payment_value",
                "expected_outcome": "AUTO_DELIVER",
            },
            {
                "turn": 2,
                "question": "把这个去掉。",
                "expected_intent": "CLARIFY",
                "expected_inherited": ["2017年", "SP州", "信用卡", "已签收订单"],
                "expected_added": [],
                "expected_updated": [],
                "expected_removed": [],
                "expected_requires_execution": False,
                "expected_semantics": "request clarification for ambiguous pronoun target",
                "expected_outcome": "NEEDS_CLARIFICATION",
            },
            {
                "turn": 3,
                "question": "去掉信用卡限制，重新算。",
                "expected_intent": "REFINE",
                "expected_inherited": ["2017年", "SP州", "已签收订单"],
                "expected_added": [],
                "expected_updated": [],
                "expected_removed": ["信用卡"],
                "expected_requires_execution": True,
                "expected_semantics": "2017 SP delivered payment_value without credit_card filter",
                "expected_outcome": "AUTO_DELIVER",
            },
            {
                "turn": 4,
                "question": "按季度展示。",
                "expected_intent": "DRILL_DOWN",
                "expected_inherited": ["2017年", "SP州", "已签收订单"],
                "expected_added": ["按季度"],
                "expected_updated": [],
                "expected_removed": [],
                "expected_requires_execution": True,
                "expected_semantics": "2017 SP delivered payment_value grouped by quarter",
                "expected_outcome": "AUTO_DELIVER",
            },
        ],
    },
    {
        "dialog_id": "MT05",
        "title": "指标扩展与月度下钻极值查询",
        "turns": [
            {
                "turn": 1,
                "question": "统计2018年第一季度已签收订单的运费总额。",
                "expected_intent": "NEW_TASK",
                "expected_inherited": [],
                "expected_added": ["2018-Q1", "已签收订单", "运费"],
                "expected_updated": [],
                "expected_removed": [],
                "expected_requires_execution": True,
                "expected_semantics": "2018-Q1 delivered freight_value",
                "expected_outcome": "AUTO_DELIVER",
            },
            {
                "turn": 2,
                "question": "同时加上商品销售额一起看。",
                "expected_intent": "REFINE",
                "expected_inherited": ["2018-Q1", "已签收订单", "运费"],
                "expected_added": ["商品销售额"],
                "expected_updated": [],
                "expected_removed": [],
                "expected_requires_execution": True,
                "expected_semantics": "2018-Q1 delivered freight_value and item_revenue",
                "expected_outcome": "AUTO_DELIVER",
            },
            {
                "turn": 3,
                "question": "按月份拆开。",
                "expected_intent": "DRILL_DOWN",
                "expected_inherited": ["2018-Q1", "已签收订单", "运费", "商品销售额"],
                "expected_added": ["按月"],
                "expected_updated": [],
                "expected_removed": [],
                "expected_requires_execution": True,
                "expected_semantics": "2018-Q1 monthly delivered freight_value and item_revenue",
                "expected_outcome": "AUTO_DELIVER",
            },
            {
                "turn": 4,
                "question": "哪个月运费最高？",
                "expected_intent": "EXPLAIN",
                "expected_inherited": ["2018-Q1", "按月", "运费"],
                "expected_added": [],
                "expected_updated": [],
                "expected_removed": [],
                "expected_requires_execution": False,
                "expected_semantics": "argmax month by freight_value from turn 3",
                "expected_outcome": "AUTO_DELIVER",
            },
        ],
    },
    {
        "dialog_id": "MT06",
        "title": "时间越界拒答后的范围修正恢复",
        "turns": [
            {
                "turn": 1,
                "question": "统计 2025-01-01 到 2025-12-31 的全部订单量。",
                "expected_intent": "NEW_TASK",
                "expected_inherited": [],
                "expected_added": ["2025年", "订单量"],
                "expected_updated": [],
                "expected_removed": [],
                "expected_requires_execution": True,
                "expected_semantics": "out-of-coverage 2025 order_count -> refusal",
                "expected_outcome": "STOP_WITH_DATA_GAP",
            },
            {
                "turn": 2,
                "question": "那改成统计2017年的全部订单量。",
                "expected_intent": "REFINE",
                "expected_inherited": ["订单量"],
                "expected_added": [],
                "expected_updated": ["2025 -> 2017"],
                "expected_removed": [],
                "expected_requires_execution": True,
                "expected_semantics": "2017 all-status order_count",
                "expected_outcome": "AUTO_DELIVER",
            },
            {
                "turn": 3,
                "question": "只看已签收的订单。",
                "expected_intent": "REFINE",
                "expected_inherited": ["2017年", "订单量"],
                "expected_added": ["已签收订单"],
                "expected_updated": [],
                "expected_removed": [],
                "expected_requires_execution": True,
                "expected_semantics": "2017 delivered order_count",
                "expected_outcome": "AUTO_DELIVER",
            },
        ],
    },
    {
        "dialog_id": "MT07",
        "title": "独立客户 Top-K 下钻与新任务切换",
        "turns": [
            {
                "turn": 1,
                "question": "统计2017年已签收订单的独立客户数。",
                "expected_intent": "NEW_TASK",
                "expected_inherited": [],
                "expected_added": ["2017年", "已签收订单", "独立客户"],
                "expected_updated": [],
                "expected_removed": [],
                "expected_requires_execution": True,
                "expected_semantics": "2017 delivered unique_customers",
                "expected_outcome": "AUTO_DELIVER",
            },
            {
                "turn": 2,
                "question": "按客户所在州统计前5名。",
                "expected_intent": "DRILL_DOWN",
                "expected_inherited": ["2017年", "已签收订单", "独立客户"],
                "expected_added": ["按州分组", "Top 5"],
                "expected_updated": [],
                "expected_removed": [],
                "expected_requires_execution": True,
                "expected_semantics": "2017 delivered unique_customers top 5 states",
                "expected_outcome": "AUTO_DELIVER",
            },
            {
                "turn": 3,
                "question": "排名第一的是哪个州？",
                "expected_intent": "EXPLAIN",
                "expected_inherited": ["2017年", "已签收订单", "独立客户"],
                "expected_added": [],
                "expected_updated": [],
                "expected_removed": [],
                "expected_requires_execution": False,
                "expected_semantics": "top 1 state from verified turn 2 result",
                "expected_outcome": "AUTO_DELIVER",
            },
            {
                "turn": 4,
                "question": "换个问题，统计2018年已签收订单的平均每单支付金额。",
                "expected_intent": "NEW_TASK",
                "expected_inherited": [],
                "expected_added": ["2018年", "已签收订单", "平均每单支付"],
                "expected_updated": [],
                "expected_removed": ["2017年", "按州分组"],
                "expected_requires_execution": True,
                "expected_semantics": "2018 delivered avg_order_payment",
                "expected_outcome": "AUTO_DELIVER",
            },
        ],
    },
    {
        "dialog_id": "MT08",
        "title": "季度对比与时间字段核查",
        "turns": [
            {
                "turn": 1,
                "question": "统计2017年第四季度各月已签收订单的支付金额。",
                "expected_intent": "NEW_TASK",
                "expected_inherited": [],
                "expected_added": ["2017-Q4", "按月", "已签收订单", "支付金额"],
                "expected_updated": [],
                "expected_removed": [],
                "expected_requires_execution": True,
                "expected_semantics": "2017-Q4 monthly delivered payment_value",
                "expected_outcome": "AUTO_DELIVER",
            },
            {
                "turn": 2,
                "question": "对比2017年第三季度和第四季度的总支付金额。",
                "expected_intent": "COMPARE",
                "expected_inherited": ["已签收订单", "支付金额"],
                "expected_added": ["对比Q3与Q4"],
                "expected_updated": ["2017-Q4 -> 2017 Q3 vs Q4"],
                "expected_removed": [],
                "expected_requires_execution": True,
                "expected_semantics": "2017 Q3 vs Q4 delivered payment_value",
                "expected_outcome": "AUTO_DELIVER",
            },
            {
                "turn": 3,
                "question": "上一轮用了什么时间字段和过滤条件？",
                "expected_intent": "VERIFY",
                "expected_inherited": ["已签收订单", "支付金额"],
                "expected_added": [],
                "expected_updated": [],
                "expected_removed": [],
                "expected_requires_execution": False,
                "expected_semantics": "inspect time_columns and WHERE predicates from turn 2 receipt",
                "expected_outcome": "AUTO_DELIVER",
            },
        ],
    },
    {
        "dialog_id": "MT09",
        "title": "分期筛选增删与单均变化解释",
        "turns": [
            {
                "turn": 1,
                "question": "统计2017年已签收订单的平均每单支付金额。",
                "expected_intent": "NEW_TASK",
                "expected_inherited": [],
                "expected_added": ["2017年", "已签收订单", "平均每单支付"],
                "expected_updated": [],
                "expected_removed": [],
                "expected_requires_execution": True,
                "expected_semantics": "2017 delivered avg_order_payment",
                "expected_outcome": "AUTO_DELIVER",
            },
            {
                "turn": 2,
                "question": "只看使用信用卡且分期大于等于3期的订单。",
                "expected_intent": "REFINE",
                "expected_inherited": ["2017年", "已签收订单", "平均每单支付"],
                "expected_added": ["信用卡分期>=3"],
                "expected_updated": [],
                "expected_removed": [],
                "expected_requires_execution": True,
                "expected_semantics": "2017 delivered orders qualified by credit_card installments>=3 avg_order_payment",
                "expected_outcome": "AUTO_DELIVER",
            },
            {
                "turn": 3,
                "question": "去掉分期期数限制，保留信用卡条件。",
                "expected_intent": "REFINE",
                "expected_inherited": ["2017年", "已签收订单", "平均每单支付", "信用卡"],
                "expected_added": [],
                "expected_updated": [],
                "expected_removed": ["分期>=3"],
                "expected_requires_execution": True,
                "expected_semantics": "2017 delivered credit_card orders avg_order_payment",
                "expected_outcome": "AUTO_DELIVER",
            },
            {
                "turn": 4,
                "question": "为什么加上分期限制后平均每单金额变高了？",
                "expected_intent": "EXPLAIN",
                "expected_inherited": ["2017年", "已签收订单", "平均每单支付"],
                "expected_added": ["分期分布因素分解"],
                "expected_updated": [],
                "expected_removed": [],
                "expected_requires_execution": True,
                "expected_semantics": "statistical breakdown of order payment by installment bucket",
                "expected_outcome": "AUTO_DELIVER",
            },
        ],
    },
    {
        "dialog_id": "MT10",
        "title": "Top-K 调整、极值读取与口径核验",
        "turns": [
            {
                "turn": 1,
                "question": "统计2017年已签收订单商品销售额前5名的州。",
                "expected_intent": "NEW_TASK",
                "expected_inherited": [],
                "expected_added": ["2017年", "已签收订单", "商品销售额", "Top 5 州"],
                "expected_updated": [],
                "expected_removed": [],
                "expected_requires_execution": True,
                "expected_semantics": "2017 delivered item_revenue top 5 states",
                "expected_outcome": "AUTO_DELIVER",
            },
            {
                "turn": 2,
                "question": "把前5改成前10。",
                "expected_intent": "REFINE",
                "expected_inherited": ["2017年", "已签收订单", "商品销售额", "按州"],
                "expected_added": [],
                "expected_updated": ["Top 5 -> Top 10"],
                "expected_removed": [],
                "expected_requires_execution": True,
                "expected_semantics": "2017 delivered item_revenue top 10 states",
                "expected_outcome": "AUTO_DELIVER",
            },
            {
                "turn": 3,
                "question": "其中最低的是哪个州？",
                "expected_intent": "EXPLAIN",
                "expected_inherited": ["2017年", "已签收订单", "商品销售额", "Top 10 州"],
                "expected_added": [],
                "expected_updated": [],
                "expected_removed": [],
                "expected_requires_execution": False,
                "expected_semantics": "argmin state in verified turn 2 top-10 result",
                "expected_outcome": "AUTO_DELIVER",
            },
            {
                "turn": 4,
                "question": "查看商品销售额的SQL和指标定义。",
                "expected_intent": "VERIFY",
                "expected_inherited": ["商品销售额"],
                "expected_added": [],
                "expected_updated": [],
                "expected_removed": [],
                "expected_requires_execution": False,
                "expected_semantics": "inspect SQL and item_revenue metric contract",
                "expected_outcome": "AUTO_DELIVER",
            },
        ],
    },
    {
        "dialog_id": "MT11",
        "title": "跨轮指定引用与红灯不污染上文",
        "turns": [
            {
                "turn": 1,
                "question": "统计2018年第一季度已签收订单数。",
                "expected_intent": "NEW_TASK",
                "expected_inherited": [],
                "expected_added": ["2018-Q1", "已签收订单", "订单量"],
                "expected_updated": [],
                "expected_removed": [],
                "expected_requires_execution": True,
                "expected_semantics": "2018-Q1 delivered order_count",
                "expected_outcome": "AUTO_DELIVER",
            },
            {
                "turn": 2,
                "question": "加上MG州过滤条件。",
                "expected_intent": "REFINE",
                "expected_inherited": ["2018-Q1", "已签收订单", "订单量"],
                "expected_added": ["MG州"],
                "expected_updated": [],
                "expected_removed": [],
                "expected_requires_execution": True,
                "expected_semantics": "2018-Q1 MG delivered order_count",
                "expected_outcome": "AUTO_DELIVER",
            },
            {
                "turn": 3,
                "question": "统计 2023-01-01 到 2023-03-31 MG州的订单数。",
                "expected_intent": "REFINE",
                "expected_inherited": ["MG州", "订单量"],
                "expected_added": [],
                "expected_updated": ["2018-Q1 -> 2023-Q1"],
                "expected_removed": [],
                "expected_requires_execution": True,
                "expected_semantics": "out-of-coverage 2023-Q1 -> refusal",
                "expected_outcome": "STOP_WITH_DATA_GAP",
            },
            {
                "turn": 4,
                "question": "回到第1轮结果，看是哪张表算的？",
                "expected_intent": "VERIFY",
                "expected_inherited": ["2018-Q1", "已签收订单", "订单量"],
                "expected_added": [],
                "expected_updated": [],
                "expected_removed": [],
                "expected_requires_execution": False,
                "expected_semantics": "inspect turn 1 receipt tables",
                "expected_outcome": "AUTO_DELIVER",
            },
        ],
    },
    {
        "dialog_id": "MT12",
        "title": "未契约指标拒答后切换合法指标并下钻",
        "turns": [
            {
                "turn": 1,
                "question": "统计2017年的净收入（net_revenue）。",
                "expected_intent": "NEW_TASK",
                "expected_inherited": [],
                "expected_added": ["2017年", "net_revenue"],
                "expected_updated": [],
                "expected_removed": [],
                "expected_requires_execution": True,
                "expected_semantics": "unsupported net_revenue -> refusal",
                "expected_outcome": "STOP_WITH_DATA_GAP",
            },
            {
                "turn": 2,
                "question": "那改用客户支付金额统计2017年已签收订单。",
                "expected_intent": "REFINE",
                "expected_inherited": ["2017年"],
                "expected_added": ["已签收订单"],
                "expected_updated": ["net_revenue -> payment_value"],
                "expected_removed": [],
                "expected_requires_execution": True,
                "expected_semantics": "2017 delivered payment_value",
                "expected_outcome": "AUTO_DELIVER",
            },
            {
                "turn": 3,
                "question": "按季度拆开。",
                "expected_intent": "DRILL_DOWN",
                "expected_inherited": ["2017年", "已签收订单", "支付金额"],
                "expected_added": ["按季度"],
                "expected_updated": [],
                "expected_removed": [],
                "expected_requires_execution": True,
                "expected_semantics": "2017 quarterly delivered payment_value",
                "expected_outcome": "AUTO_DELIVER",
            },
            {
                "turn": 4,
                "question": "哪个季度最低？",
                "expected_intent": "EXPLAIN",
                "expected_inherited": ["2017年", "已签收订单", "按季度", "支付金额"],
                "expected_added": [],
                "expected_updated": [],
                "expected_removed": [],
                "expected_requires_execution": False,
                "expected_semantics": "argmin quarter from verified turn 3 result",
                "expected_outcome": "AUTO_DELIVER",
            },
        ],
    },
]


# ---------------------------------------------------------------------------
# Deterministic DuckDB gold SQL for unambiguous executable Olist turns.
# Half-open timestamp intervals + order-level payment pre-aggregation prevent
# midnight truncation and JOIN fanout. Open-ended factor decompositions
# (MT01 T5, MT09 T4) and refusal / evidence-reuse turns are omitted here.
# ---------------------------------------------------------------------------

MULTI_TURN_GOLD_SQL: dict[tuple[str, int], str] = {
    ("MT01", 1): (
        "WITH pay AS (SELECT order_id, SUM(payment_value) AS pv FROM order_payments GROUP BY order_id) "
        "SELECT EXTRACT(QUARTER FROM o.order_purchase_timestamp) AS quarter, "
        "ROUND(SUM(p.pv), 2) AS payment_value "
        "FROM orders o JOIN pay p ON o.order_id = p.order_id "
        "WHERE o.order_status = 'delivered' "
        "AND o.order_purchase_timestamp >= TIMESTAMP '2017-01-01' "
        "AND o.order_purchase_timestamp < TIMESTAMP '2018-01-01' "
        "GROUP BY 1 ORDER BY 1"
    ),
    ("MT01", 3): (
        "WITH pay AS (SELECT order_id, SUM(payment_value) AS pv FROM order_payments GROUP BY order_id) "
        "SELECT EXTRACT(QUARTER FROM o.order_purchase_timestamp) AS quarter, "
        "ROUND(SUM(p.pv), 2) AS payment_value "
        "FROM orders o JOIN customers c ON o.customer_id = c.customer_id "
        "JOIN pay p ON o.order_id = p.order_id "
        "WHERE o.order_status = 'delivered' AND c.customer_state <> 'SP' "
        "AND o.order_purchase_timestamp >= TIMESTAMP '2017-01-01' "
        "AND o.order_purchase_timestamp < TIMESTAMP '2018-01-01' "
        "GROUP BY 1 ORDER BY 1"
    ),
    ("MT01", 4): (
        "WITH pay AS (SELECT order_id, SUM(payment_value) AS pv FROM order_payments GROUP BY order_id) "
        "SELECT strftime(o.order_purchase_timestamp, '%Y-%m') AS order_month, "
        "ROUND(SUM(p.pv), 2) AS payment_value "
        "FROM orders o JOIN customers c ON o.customer_id = c.customer_id "
        "JOIN pay p ON o.order_id = p.order_id "
        "WHERE o.order_status = 'delivered' AND c.customer_state <> 'SP' "
        "AND o.order_purchase_timestamp >= TIMESTAMP '2017-10-01' "
        "AND o.order_purchase_timestamp < TIMESTAMP '2018-01-01' "
        "GROUP BY 1 ORDER BY 1"
    ),
    ("MT02", 1): (
        "WITH pay AS (SELECT order_id, SUM(payment_value) AS pv FROM order_payments GROUP BY order_id) "
        "SELECT ROUND(SUM(p.pv), 2) AS payment_value "
        "FROM orders o JOIN pay p ON o.order_id = p.order_id "
        "WHERE o.order_status = 'delivered' "
        "AND o.order_purchase_timestamp >= TIMESTAMP '2017-01-01' "
        "AND o.order_purchase_timestamp < TIMESTAMP '2018-01-01'"
    ),
    ("MT02", 3): (
        "SELECT COUNT(DISTINCT order_id) AS order_count "
        "FROM orders "
        "WHERE order_purchase_timestamp >= TIMESTAMP '2018-01-01' "
        "AND order_purchase_timestamp < TIMESTAMP '2019-01-01'"
    ),
    ("MT03", 1): (
        "WITH items AS (SELECT order_id, SUM(price) AS rev FROM order_items GROUP BY order_id) "
        "SELECT ROUND(SUM(i.rev), 2) AS item_revenue "
        "FROM orders o JOIN customers c ON o.customer_id = c.customer_id "
        "JOIN items i ON o.order_id = i.order_id "
        "WHERE o.order_status = 'delivered' AND c.customer_state = 'SP' "
        "AND o.order_purchase_timestamp >= TIMESTAMP '2017-01-01' "
        "AND o.order_purchase_timestamp < TIMESTAMP '2018-01-01'"
    ),
    ("MT03", 2): (
        "WITH items AS (SELECT order_id, SUM(price) AS rev FROM order_items GROUP BY order_id) "
        "SELECT ROUND(SUM(i.rev), 2) AS item_revenue "
        "FROM orders o JOIN customers c ON o.customer_id = c.customer_id "
        "JOIN items i ON o.order_id = i.order_id "
        "WHERE o.order_status = 'delivered' AND c.customer_state = 'RJ' "
        "AND o.order_purchase_timestamp >= TIMESTAMP '2017-01-01' "
        "AND o.order_purchase_timestamp < TIMESTAMP '2018-01-01'"
    ),
    ("MT03", 3): (
        "WITH items AS (SELECT order_id, SUM(price) AS rev FROM order_items GROUP BY order_id) "
        "SELECT c.customer_state, ROUND(SUM(i.rev), 2) AS item_revenue "
        "FROM orders o JOIN customers c ON o.customer_id = c.customer_id "
        "JOIN items i ON o.order_id = i.order_id "
        "WHERE o.order_status = 'delivered' AND c.customer_state IN ('SP', 'RJ') "
        "AND o.order_purchase_timestamp >= TIMESTAMP '2017-01-01' "
        "AND o.order_purchase_timestamp < TIMESTAMP '2018-01-01' "
        "GROUP BY 1 ORDER BY 1"
    ),
    ("MT04", 1): (
        "WITH pay AS (SELECT order_id, SUM(payment_value) AS pv FROM order_payments GROUP BY order_id), "
        "cc AS (SELECT DISTINCT order_id FROM order_payments WHERE payment_type = 'credit_card') "
        "SELECT ROUND(SUM(p.pv), 2) AS payment_value "
        "FROM orders o JOIN customers c ON o.customer_id = c.customer_id "
        "JOIN cc ON o.order_id = cc.order_id "
        "JOIN pay p ON o.order_id = p.order_id "
        "WHERE o.order_status = 'delivered' AND c.customer_state = 'SP' "
        "AND o.order_purchase_timestamp >= TIMESTAMP '2017-01-01' "
        "AND o.order_purchase_timestamp < TIMESTAMP '2018-01-01'"
    ),
    ("MT04", 3): (
        "WITH pay AS (SELECT order_id, SUM(payment_value) AS pv FROM order_payments GROUP BY order_id) "
        "SELECT ROUND(SUM(p.pv), 2) AS payment_value "
        "FROM orders o JOIN customers c ON o.customer_id = c.customer_id "
        "JOIN pay p ON o.order_id = p.order_id "
        "WHERE o.order_status = 'delivered' AND c.customer_state = 'SP' "
        "AND o.order_purchase_timestamp >= TIMESTAMP '2017-01-01' "
        "AND o.order_purchase_timestamp < TIMESTAMP '2018-01-01'"
    ),
    ("MT04", 4): (
        "WITH pay AS (SELECT order_id, SUM(payment_value) AS pv FROM order_payments GROUP BY order_id) "
        "SELECT EXTRACT(QUARTER FROM o.order_purchase_timestamp) AS quarter, "
        "ROUND(SUM(p.pv), 2) AS payment_value "
        "FROM orders o JOIN customers c ON o.customer_id = c.customer_id "
        "JOIN pay p ON o.order_id = p.order_id "
        "WHERE o.order_status = 'delivered' AND c.customer_state = 'SP' "
        "AND o.order_purchase_timestamp >= TIMESTAMP '2017-01-01' "
        "AND o.order_purchase_timestamp < TIMESTAMP '2018-01-01' "
        "GROUP BY 1 ORDER BY 1"
    ),
    ("MT05", 1): (
        "WITH items AS (SELECT order_id, SUM(freight_value) AS fv FROM order_items GROUP BY order_id) "
        "SELECT ROUND(SUM(i.fv), 2) AS freight_value "
        "FROM orders o JOIN items i ON o.order_id = i.order_id "
        "WHERE o.order_status = 'delivered' "
        "AND o.order_purchase_timestamp >= TIMESTAMP '2018-01-01' "
        "AND o.order_purchase_timestamp < TIMESTAMP '2018-04-01'"
    ),
    ("MT05", 2): (
        "WITH items AS (SELECT order_id, SUM(freight_value) AS fv, SUM(price) AS rev FROM order_items GROUP BY order_id) "
        "SELECT ROUND(SUM(i.fv), 2) AS freight_value, ROUND(SUM(i.rev), 2) AS item_revenue "
        "FROM orders o JOIN items i ON o.order_id = i.order_id "
        "WHERE o.order_status = 'delivered' "
        "AND o.order_purchase_timestamp >= TIMESTAMP '2018-01-01' "
        "AND o.order_purchase_timestamp < TIMESTAMP '2018-04-01'"
    ),
    ("MT05", 3): (
        "WITH items AS (SELECT order_id, SUM(freight_value) AS fv, SUM(price) AS rev FROM order_items GROUP BY order_id) "
        "SELECT strftime(o.order_purchase_timestamp, '%Y-%m') AS order_month, "
        "ROUND(SUM(i.fv), 2) AS freight_value, ROUND(SUM(i.rev), 2) AS item_revenue "
        "FROM orders o JOIN items i ON o.order_id = i.order_id "
        "WHERE o.order_status = 'delivered' "
        "AND o.order_purchase_timestamp >= TIMESTAMP '2018-01-01' "
        "AND o.order_purchase_timestamp < TIMESTAMP '2018-04-01' "
        "GROUP BY 1 ORDER BY 1"
    ),
    ("MT06", 2): (
        "SELECT COUNT(DISTINCT order_id) AS order_count "
        "FROM orders "
        "WHERE order_purchase_timestamp >= TIMESTAMP '2017-01-01' "
        "AND order_purchase_timestamp < TIMESTAMP '2018-01-01'"
    ),
    ("MT06", 3): (
        "SELECT COUNT(DISTINCT order_id) AS order_count "
        "FROM orders "
        "WHERE order_status = 'delivered' "
        "AND order_purchase_timestamp >= TIMESTAMP '2017-01-01' "
        "AND order_purchase_timestamp < TIMESTAMP '2018-01-01'"
    ),
    ("MT07", 1): (
        "SELECT COUNT(DISTINCT c.customer_unique_id) AS unique_customers "
        "FROM orders o JOIN customers c ON o.customer_id = c.customer_id "
        "WHERE o.order_status = 'delivered' "
        "AND o.order_purchase_timestamp >= TIMESTAMP '2017-01-01' "
        "AND o.order_purchase_timestamp < TIMESTAMP '2018-01-01'"
    ),
    ("MT07", 2): (
        "SELECT c.customer_state, COUNT(DISTINCT c.customer_unique_id) AS unique_customers "
        "FROM orders o JOIN customers c ON o.customer_id = c.customer_id "
        "WHERE o.order_status = 'delivered' "
        "AND o.order_purchase_timestamp >= TIMESTAMP '2017-01-01' "
        "AND o.order_purchase_timestamp < TIMESTAMP '2018-01-01' "
        "GROUP BY 1 ORDER BY 2 DESC LIMIT 5"
    ),
    ("MT07", 4): (
        "WITH pay AS (SELECT order_id, SUM(payment_value) AS pv FROM order_payments GROUP BY order_id) "
        "SELECT ROUND(AVG(p.pv), 2) AS avg_order_payment "
        "FROM orders o JOIN pay p ON o.order_id = p.order_id "
        "WHERE o.order_status = 'delivered' "
        "AND o.order_purchase_timestamp >= TIMESTAMP '2018-01-01' "
        "AND o.order_purchase_timestamp < TIMESTAMP '2019-01-01'"
    ),
    ("MT08", 1): (
        "WITH pay AS (SELECT order_id, SUM(payment_value) AS pv FROM order_payments GROUP BY order_id) "
        "SELECT strftime(o.order_purchase_timestamp, '%Y-%m') AS order_month, "
        "ROUND(SUM(p.pv), 2) AS payment_value "
        "FROM orders o JOIN pay p ON o.order_id = p.order_id "
        "WHERE o.order_status = 'delivered' "
        "AND o.order_purchase_timestamp >= TIMESTAMP '2017-10-01' "
        "AND o.order_purchase_timestamp < TIMESTAMP '2018-01-01' "
        "GROUP BY 1 ORDER BY 1"
    ),
    ("MT08", 2): (
        "WITH pay AS (SELECT order_id, SUM(payment_value) AS pv FROM order_payments GROUP BY order_id) "
        "SELECT EXTRACT(QUARTER FROM o.order_purchase_timestamp) AS quarter, "
        "ROUND(SUM(p.pv), 2) AS payment_value "
        "FROM orders o JOIN pay p ON o.order_id = p.order_id "
        "WHERE o.order_status = 'delivered' "
        "AND o.order_purchase_timestamp >= TIMESTAMP '2017-07-01' "
        "AND o.order_purchase_timestamp < TIMESTAMP '2018-01-01' "
        "GROUP BY 1 ORDER BY 1"
    ),
    ("MT09", 1): (
        "WITH pay AS (SELECT order_id, SUM(payment_value) AS pv FROM order_payments GROUP BY order_id) "
        "SELECT ROUND(AVG(p.pv), 2) AS avg_order_payment "
        "FROM orders o JOIN pay p ON o.order_id = p.order_id "
        "WHERE o.order_status = 'delivered' "
        "AND o.order_purchase_timestamp >= TIMESTAMP '2017-01-01' "
        "AND o.order_purchase_timestamp < TIMESTAMP '2018-01-01'"
    ),
    ("MT09", 2): (
        "WITH pay AS (SELECT order_id, SUM(payment_value) AS pv FROM order_payments GROUP BY order_id), "
        "qual AS (SELECT DISTINCT order_id FROM order_payments WHERE payment_type = 'credit_card' AND payment_installments >= 3) "
        "SELECT ROUND(AVG(p.pv), 2) AS avg_order_payment "
        "FROM orders o JOIN qual q ON o.order_id = q.order_id "
        "JOIN pay p ON o.order_id = p.order_id "
        "WHERE o.order_status = 'delivered' "
        "AND o.order_purchase_timestamp >= TIMESTAMP '2017-01-01' "
        "AND o.order_purchase_timestamp < TIMESTAMP '2018-01-01'"
    ),
    ("MT09", 3): (
        "WITH pay AS (SELECT order_id, SUM(payment_value) AS pv FROM order_payments GROUP BY order_id), "
        "qual AS (SELECT DISTINCT order_id FROM order_payments WHERE payment_type = 'credit_card') "
        "SELECT ROUND(AVG(p.pv), 2) AS avg_order_payment "
        "FROM orders o JOIN qual q ON o.order_id = q.order_id "
        "JOIN pay p ON o.order_id = p.order_id "
        "WHERE o.order_status = 'delivered' "
        "AND o.order_purchase_timestamp >= TIMESTAMP '2017-01-01' "
        "AND o.order_purchase_timestamp < TIMESTAMP '2018-01-01'"
    ),
    ("MT10", 1): (
        "WITH items AS (SELECT order_id, SUM(price) AS rev FROM order_items GROUP BY order_id) "
        "SELECT c.customer_state, ROUND(SUM(i.rev), 2) AS item_revenue "
        "FROM orders o JOIN customers c ON o.customer_id = c.customer_id "
        "JOIN items i ON o.order_id = i.order_id "
        "WHERE o.order_status = 'delivered' "
        "AND o.order_purchase_timestamp >= TIMESTAMP '2017-01-01' "
        "AND o.order_purchase_timestamp < TIMESTAMP '2018-01-01' "
        "GROUP BY 1 ORDER BY 2 DESC LIMIT 5"
    ),
    ("MT10", 2): (
        "WITH items AS (SELECT order_id, SUM(price) AS rev FROM order_items GROUP BY order_id) "
        "SELECT c.customer_state, ROUND(SUM(i.rev), 2) AS item_revenue "
        "FROM orders o JOIN customers c ON o.customer_id = c.customer_id "
        "JOIN items i ON o.order_id = i.order_id "
        "WHERE o.order_status = 'delivered' "
        "AND o.order_purchase_timestamp >= TIMESTAMP '2017-01-01' "
        "AND o.order_purchase_timestamp < TIMESTAMP '2018-01-01' "
        "GROUP BY 1 ORDER BY 2 DESC LIMIT 10"
    ),
    ("MT11", 1): (
        "SELECT COUNT(DISTINCT order_id) AS order_count "
        "FROM orders "
        "WHERE order_status = 'delivered' "
        "AND order_purchase_timestamp >= TIMESTAMP '2018-01-01' "
        "AND order_purchase_timestamp < TIMESTAMP '2018-04-01'"
    ),
    ("MT11", 2): (
        "SELECT COUNT(DISTINCT o.order_id) AS order_count "
        "FROM orders o JOIN customers c ON o.customer_id = c.customer_id "
        "WHERE o.order_status = 'delivered' AND c.customer_state = 'MG' "
        "AND o.order_purchase_timestamp >= TIMESTAMP '2018-01-01' "
        "AND o.order_purchase_timestamp < TIMESTAMP '2018-04-01'"
    ),
    ("MT12", 2): (
        "WITH pay AS (SELECT order_id, SUM(payment_value) AS pv FROM order_payments GROUP BY order_id) "
        "SELECT ROUND(SUM(p.pv), 2) AS payment_value "
        "FROM orders o JOIN pay p ON o.order_id = p.order_id "
        "WHERE o.order_status = 'delivered' "
        "AND o.order_purchase_timestamp >= TIMESTAMP '2017-01-01' "
        "AND o.order_purchase_timestamp < TIMESTAMP '2018-01-01'"
    ),
    ("MT12", 3): (
        "WITH pay AS (SELECT order_id, SUM(payment_value) AS pv FROM order_payments GROUP BY order_id) "
        "SELECT EXTRACT(QUARTER FROM o.order_purchase_timestamp) AS quarter, "
        "ROUND(SUM(p.pv), 2) AS payment_value "
        "FROM orders o JOIN pay p ON o.order_id = p.order_id "
        "WHERE o.order_status = 'delivered' "
        "AND o.order_purchase_timestamp >= TIMESTAMP '2017-01-01' "
        "AND o.order_purchase_timestamp < TIMESTAMP '2018-01-01' "
        "GROUP BY 1 ORDER BY 1"
    ),
}
