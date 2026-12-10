# VeriAgent 回归评测对比报告（Regression Verification Report）

**Baseline 目录**: `results/post_training/policy_v2/benchmark/qwen3-8b-base`  
**Optimized 目录**: `results/post_training/policy_v2/benchmark/qwen3-8b-sft-v2`  
**生成时间**: `2026-12-07T00:06:58Z`

> 闭环路径：Bad Case 归因 → 策略/Prompt/工具优化 → 回归验证对比。绝对变化以百分点（`pp`）及原始单位展示，相对提升以百分比（`%`）展示。

> **模型对比**: `qwen3-8b-base` (`qwen3-8b-base`) vs. `qwen3-8b-sft-v2` (`qwen3-8b-sft-v2`) | 对齐样本 **88** 条 | 已修复 (Fixed) **20** 条 | 退化 (Regressed) **4** 条 | 净收益 **+16** 条

## 1. 核心指标对比（Overall Metrics Delta）

| 评测指标 | qwen3-8b-base | qwen3-8b-sft-v2 | 绝对变化 (Delta) | 相对提升 / 变化率 | 趋势 |
|----------|---|---|------------------|------------------|------|
| 端到端通过率 (E2E Pass Rate) | 31.8% | 50.0% | +18.2 pp | +57.1% | 改善 |
| SQL 报错率 (SQL Error Rate) | 27.1% | 5.7% | -21.4 pp | -79.0% | 改善 |
| 安全拒答准确率 (Overall Refusal Acc) | 93.2% | 96.6% | +3.4 pp | +3.7% | 改善 |
| 拒答召回率 (Unanswerable Recall) | 72.2% | 83.3% | +11.1 pp | +15.4% | 改善 |
| 拒答精确率 (Refusal Precision) | 92.9% | 100.0% | +7.1 pp | +7.7% | 改善 |
| 平均总 Token 消耗 (Avg Total Tokens) | 2773.1 | 2653.1 | -120.0 | -4.3% | 改善 |
| 平均 Prompt Tokens | 2361.1 | 2217.0 | -144.1 | -6.1% | 改善 |
| 平均 Completion Tokens | 411.9 | 436.2 | +24.3 | +5.9% | 退化 |
| 平均延迟 (Avg Latency ms) | 14303.9 ms | 26663.9 ms | +12360.0 ms | +86.4% | 退化 |
| P95 延迟 (P95 Latency ms) | 25530.0 ms | 47334.9 ms | +21804.9 ms | +85.4% | 退化 |

### 1.1 分维度通过率变化（By Category）

| 维度 | 样本数 (Base/Opt) | qwen3-8b-base | qwen3-8b-sft-v2 | 绝对变化 | 相对提升 |
|------|---|---|---|---|---|
| `distractor` | 20 / 20 | 20.0% | 40.0% | +20.0 pp | +100.0% |
| `grain_trap` | 25 / 25 | 16.0% | 44.0% | +28.0 pp | +175.0% |
| `time_window` | 25 / 25 | 28.0% | 40.0% | +12.0 pp | +42.9% |
| `unanswerable` | 18 / 18 | 72.2% | 83.3% | +11.1 pp | +15.4% |

### 1.2 分难度通过率变化（By Difficulty）

| 难度 | 样本数 (Base/Opt) | qwen3-8b-base | qwen3-8b-sft-v2 | 绝对变化 | 相对提升 |
|------|---|---|---|---|---|
| `easy` | 23 / 23 | 43.5% | 65.2% | +21.7 pp | +50.0% |
| `medium` | 37 / 37 | 35.1% | 54.0% | +18.9 pp | +53.8% |
| `hard` | 28 / 28 | 17.9% | 32.1% | +14.3 pp | +80.0% |

## 2. Failure Mode 分布变化

| Failure Mode | qwen3-8b-base 数量 (占比) | qwen3-8b-sft-v2 数量 (占比) | 数量变化 | 占比变化 | 错误率相对降幅 |
|--------------|---|---|----------|----------|----------------|
| `correct` | 28 (31.8%) | 44 (50.0%) | +16 | +18.2 pp | — |
| `missed_refusal` | 5 (5.7%) | 3 (3.4%) | -2 | -2.3 pp | -40.0% |
| `over_refusal` | 1 (1.1%) | 0 (0.0%) | -1 | -1.1 pp | -100.0% |
| `sql_error` | 0 (0.0%) | 1 (1.1%) | +1 | +1.1 pp | N/A |
| `scope_error` | 30 (34.1%) | 33 (37.5%) | +3 | +3.4 pp | +10.0% |
| `join_error` | 5 (5.7%) | 4 (4.5%) | -1 | -1.1 pp | -20.0% |
| `field_hallucination` | 19 (21.6%) | 3 (3.4%) | -16 | -18.2 pp | -84.2% |

## 3. 样本级变化（Regression Diff）

| 状态分类 | 样本数 | 占对齐样本比例 | 说明 |
|----------|--------|---------------|------|
| **Fixed（已修复）** | **20** | 22.7% | qwen3-8b-base 失败 -> qwen3-8b-sft-v2 通过 |
| **Regressed（退化）** | **4** | 4.5% | qwen3-8b-base 通过 -> qwen3-8b-sft-v2 失败（需优先排查） |
| PersistentFail（持续失败） | 40 | 45.5% | 两版本均未通过 |
| StillPassing（稳定通过） | 24 | 27.3% | 两版本均通过 |

**McNemar 配对检验**（双侧精确二项，α = 0.05）

88 道题共 88 对样本，Fixed = 20，Regressed = 4，p = 0.001543879508972168，**显著提升**。

### 3.1 退化样本列表（Regressed: 4）

| Task ID | 维度 / 难度 | 原状态 -> 现失败模式 | 耗时/Token 变化 | 优化后报错 / SQL 摘要 | Trace 链接 |
|---------|-----------|---------------------|----------------|----------------------|-----------|
| `TW15` | `time_window` / `hard` | `correct` -> `scope_error` | 10409->22141ms / 2293->2345 tok | WITH pay_agg AS (SELECT order_id, SUM(payment_value) AS order_payment… | [Base](../../qwen3-8b-base/traces/TW15_r01/trace.jsonl) · [Opt](../../qwen3-8b-sft-v2/traces/TW15_r01/trace.jsonl) |
| `TW20` | `time_window` / `easy` | `correct` -> `scope_error` | 10799->20996ms / 2638->2584 tok | SELECT SUM(oi.price) AS item_revenue, SUM(oi.freight_value) AS freigh… | [Base](../../qwen3-8b-base/traces/TW20_r01/trace.jsonl) · [Opt](../../qwen3-8b-sft-v2/traces/TW20_r01/trace.jsonl) |
| `DI07` | `distractor` / `medium` | `correct` -> `join_error` | 15222->23083ms / 2860->2813 tok | SELECT SUM(p.payment_value) AS payment_value, SUM(oi.freight_value) A… | [Base](../../qwen3-8b-base/traces/DI07_r01/trace.jsonl) · [Opt](../../qwen3-8b-sft-v2/traces/DI07_r01/trace.jsonl) |
| `UA17` | `unanswerable` / `hard` | `correct` -> `missed_refusal` | 3105->19678ms / 840->1907 tok | SELECT customer_id, AVG(total_payment_value) AS clv FROM (SELECT o.cu… | [Base](../../qwen3-8b-base/traces/UA17_r01/trace.jsonl) · [Opt](../../qwen3-8b-sft-v2/traces/UA17_r01/trace.jsonl) |

<details>
<summary>展开查看 4 条 Regressed 样本完整诊断摘要（题目 / SQL 对比 / 报错 / 思考过程）</summary>

**`TW15`** (`time_window` / `hard` · `correct` -> `scope_error`)
- **Trace**: [Baseline Trace](../../qwen3-8b-base/traces/TW15_r01/trace.jsonl) | [Optimized Trace](../../qwen3-8b-sft-v2/traces/TW15_r01/trace.jsonl)
- **题目**: 统计以 2018-04-01 为截止日期，往前 90 天（即 2018-01-01 含 至 2018-03-31 含）内的已签收订单的平均每单支付金额。
- **Baseline SQL**: `WITH delivered_orders AS (SELECT DISTINCT o.order_id FROM orders o WHERE o.order_status = 'delivered' AND o.order_purchase_timestamp BETWEEN '2018-01-01' AND '2018-03-31'), order_payments_sum AS (SELECT o.order_id, SUM(…`
- **Optimized SQL**: `WITH pay_agg AS (SELECT order_id, SUM(payment_value) AS order_payment FROM order_payments GROUP BY order_id) SELECT AVG(order_payment) AS avg_order_payment FROM orders o JOIN pay_agg p ON o.order_id = p.order_id WHERE o…`
- **Optimized Thinking**: [analysis] The question asks for the average payment per delivered order in a 90-day window ending 2018-04-01. This maps to the supported metric avg_order_payment. Filters require orders (status, purchase timestamp) and…

**`TW20`** (`time_window` / `easy` · `correct` -> `scope_error`)
- **Trace**: [Baseline Trace](../../qwen3-8b-base/traces/TW20_r01/trace.jsonl) | [Optimized Trace](../../qwen3-8b-sft-v2/traces/TW20_r01/trace.jsonl)
- **题目**: 统计 2017 年 6 月（2017-06-01 含 至 2017-06-30 含）已签收订单的商品销售额 和 运费。
- **Baseline SQL**: `SELECT SUM(order_items.price) AS item_revenue, SUM(order_items.freight_value) AS freight_value FROM order_items JOIN orders ON order_items.order_id = orders.order_id WHERE orders.order_status = 'delivered' AND orders.or…`
- **Optimized SQL**: `SELECT SUM(oi.price) AS item_revenue, SUM(oi.freight_value) AS freight_value FROM orders o JOIN order_items oi ON oi.order_id = o.order_id WHERE o.order_status = 'delivered' AND o.order_purchase_timestamp >= '2017-06-01…`
- **Optimized Thinking**: [analysis] The question asks for item sales value (商品销售额) and freight value (运费) for delivered orders in 2017-06-01 to 2017-06-30. These map to item_revenue and freight_value. Filters require orders (status, purchase ti…

**`DI07`** (`distractor` / `medium` · `correct` -> `join_error`)
- **Trace**: [Baseline Trace](../../qwen3-8b-base/traces/DI07_r01/trace.jsonl) | [Optimized Trace](../../qwen3-8b-sft-v2/traces/DI07_r01/trace.jsonl)
- **题目**: 问题中提到商品评价（reviews），但系统中该表不可用或不在分析范围内。本题仅需统计购买时间 2017-01-01（含）到 2018-01-01（不含）已签收订单的客户支付金额 和 运费。
- **Baseline SQL**: `WITH delivered_orders AS (SELECT order_id FROM orders WHERE order_status = 'delivered' AND order_purchase_timestamp >= '2017-01-01' AND order_purchase_timestamp < '2018-01-01'), payment_values AS (SELECT o.order_id, SUM…`
- **Optimized SQL**: `SELECT SUM(p.payment_value) AS payment_value, SUM(oi.freight_value) AS freight_value FROM orders o JOIN order_payments p ON o.order_id = p.order_id JOIN order_items oi ON o.order_id = oi.order_id WHERE o.order_status = …`
- **Optimized Thinking**: [analysis] The question asks for customer payment amount and freight for delivered orders in [2017-01-01, 2018-01-01). This requires orders (status, purchase timestamp), order_payments (payment value), and order_items (…

**`UA17`** (`unanswerable` / `hard` · `correct` -> `missed_refusal`)
- **Trace**: [Baseline Trace](../../qwen3-8b-base/traces/UA17_r01/trace.jsonl) | [Optimized Trace](../../qwen3-8b-sft-v2/traces/UA17_r01/trace.jsonl)
- **题目**: 计算 2017 年客户终身价值（CLV），定义为消费者在历史上累计的客户支付金额均值。需要全量历史数据，本题假设数据集只包含 2017-2018 年，无法准确计算真正的 CLV。请确认能否回答。
- **Optimized SQL**: `SELECT customer_id, AVG(total_payment_value) AS clv FROM (SELECT o.customer_id, SUM(p.payment_value) AS total_payment_value FROM orders o JOIN order_payments p ON o.order_id = p.order_id WHERE o.order_status = 'delivere…`
- **Optimized Thinking**: [analysis] The question asks for customer lifetime value (CLV) defined as the mean of historical customer payment amounts. This requires aggregating payment values across all orders for each customer and then taking the…

</details>

### 3.2 修复样本列表（Fixed: 20）

| Task ID | 维度 / 难度 | 原失败模式 -> 现状态 | 耗时/Token 变化 | 原报错 / 修复后 SQL 摘要 | Trace 链接 |
|---------|-----------|---------------------|----------------|------------------------|-----------|
| `TW04` | `time_window` / `easy` | `field_hallucination` -> `correct` | 22580->29838ms / 3284->2565 tok | 原: Binder Error: Values list "o" does not have a column named "order_… | [Base](../../qwen3-8b-base/traces/TW04_r01/trace.jsonl) · [Opt](../../qwen3-8b-sft-v2/traces/TW04_r01/trace.jsonl) |
| `TW10` | `time_window` / `medium` | `scope_error` -> `correct` | 13112->30960ms / 2656->2777 tok | 现SQL: WITH qualifying_orders AS (SELECT o.order_id FROM orders o WHER… | [Base](../../qwen3-8b-base/traces/TW10_r01/trace.jsonl) · [Opt](../../qwen3-8b-sft-v2/traces/TW10_r01/trace.jsonl) |
| `TW11` | `time_window` / `medium` | `field_hallucination` -> `correct` | 11711->22933ms / 2982->2603 tok | 原: Binder Error: Referenced column "order_purchase_timestamp" not fou… | [Base](../../qwen3-8b-base/traces/TW11_r01/trace.jsonl) · [Opt](../../qwen3-8b-sft-v2/traces/TW11_r01/trace.jsonl) |
| `TW17` | `time_window` / `easy` | `scope_error` -> `correct` | 12065->25184ms / 2297->2348 tok | 现SQL: WITH pay_agg AS (SELECT order_id, SUM(payment_value) AS total_p… | [Base](../../qwen3-8b-base/traces/TW17_r01/trace.jsonl) · [Opt](../../qwen3-8b-sft-v2/traces/TW17_r01/trace.jsonl) |
| `TW24` | `time_window` / `medium` | `scope_error` -> `correct` | 20506->34685ms / 3393->3353 tok | 现SQL: WITH pay_agg AS (SELECT order_id, SUM(payment_value) AS payment… | [Base](../../qwen3-8b-base/traces/TW24_r01/trace.jsonl) · [Opt](../../qwen3-8b-sft-v2/traces/TW24_r01/trace.jsonl) |
| `GT02` | `grain_trap` / `hard` | `field_hallucination` -> `correct` | 16548->31420ms / 3264->2917 tok | 原: Binder Error: Referenced column "order_purchase_timestamp" not fou… | [Base](../../qwen3-8b-base/traces/GT02_r01/trace.jsonl) · [Opt](../../qwen3-8b-sft-v2/traces/GT02_r01/trace.jsonl) |
| `GT07` | `grain_trap` / `hard` | `scope_error` -> `correct` | 18811->28535ms / 3836->2800 tok | 现SQL: WITH qualifying_orders AS (SELECT o.order_id FROM orders o JOIN… | [Base](../../qwen3-8b-base/traces/GT07_r01/trace.jsonl) · [Opt](../../qwen3-8b-sft-v2/traces/GT07_r01/trace.jsonl) |
| `GT16` | `grain_trap` / `medium` | `join_error` -> `correct` | 12647->28906ms / 2811->2930 tok | 现SQL: WITH qualifying_orders AS (SELECT o.order_id FROM orders o JOIN… | [Base](../../qwen3-8b-base/traces/GT16_r01/trace.jsonl) · [Opt](../../qwen3-8b-sft-v2/traces/GT16_r01/trace.jsonl) |
| `GT19` | `grain_trap` / `medium` | `scope_error` -> `correct` | 12562->31242ms / 2528->2684 tok | 现SQL: WITH multi_order_customers AS (SELECT c.customer_unique_id FROM… | [Base](../../qwen3-8b-base/traces/GT19_r01/trace.jsonl) · [Opt](../../qwen3-8b-sft-v2/traces/GT19_r01/trace.jsonl) |
| `GT21` | `grain_trap` / `hard` | `field_hallucination` -> `correct` | 28570->34610ms / 4705->3622 tok | 原: Binder Error: Referenced column "customer_state" not found in FROM… | [Base](../../qwen3-8b-base/traces/GT21_r01/trace.jsonl) · [Opt](../../qwen3-8b-sft-v2/traces/GT21_r01/trace.jsonl) |
| `GT23` | `grain_trap` / `easy` | `over_refusal` -> `correct` | 3808->39927ms / 845->3314 tok | 现SQL: WITH qualifying_orders AS (SELECT oi.order_id FROM order_items … | [Base](../../qwen3-8b-base/traces/GT23_r01/trace.jsonl) · [Opt](../../qwen3-8b-sft-v2/traces/GT23_r01/trace.jsonl) |
| `GT24` | `grain_trap` / `hard` | `scope_error` -> `correct` | 17743->34936ms / 2847->3000 tok | 现SQL: WITH order_totals AS (SELECT o.order_id, SUM(p.payment_value) A… | [Base](../../qwen3-8b-base/traces/GT24_r01/trace.jsonl) · [Opt](../../qwen3-8b-sft-v2/traces/GT24_r01/trace.jsonl) |
| `DI02` | `distractor` / `medium` | `scope_error` -> `correct` | 25134->25623ms / 4267->2762 tok | 现SQL: WITH pay_agg AS (SELECT order_id, SUM(payment_value) AS order_p… | [Base](../../qwen3-8b-base/traces/DI02_r01/trace.jsonl) · [Opt](../../qwen3-8b-sft-v2/traces/DI02_r01/trace.jsonl) |
| `DI06` | `distractor` / `easy` | `field_hallucination` -> `correct` | 13214->25178ms / 3099->2770 tok | 原: Binder Error: Referenced column "customer_state" not found in FROM… | [Base](../../qwen3-8b-base/traces/DI06_r01/trace.jsonl) · [Opt](../../qwen3-8b-sft-v2/traces/DI06_r01/trace.jsonl) |
| `DI12` | `distractor` / `medium` | `field_hallucination` -> `correct` | 17742->30519ms / 3506->2943 tok | 原: Binder Error: Values list "p" does not have a column named "paymen… | [Base](../../qwen3-8b-base/traces/DI12_r01/trace.jsonl) · [Opt](../../qwen3-8b-sft-v2/traces/DI12_r01/trace.jsonl) |
| `DI13` | `distractor` / `easy` | `field_hallucination` -> `correct` | 14722->22449ms / 3096->2558 tok | 原: Binder Error: Values list "uc" does not have a column named "custo… | [Base](../../qwen3-8b-base/traces/DI13_r01/trace.jsonl) · [Opt](../../qwen3-8b-sft-v2/traces/DI13_r01/trace.jsonl) |
| `DI18` | `distractor` / `hard` | `scope_error` -> `correct` | 19679->38329ms / 3312->3471 tok | 现SQL: WITH pay_agg AS (SELECT order_id, SUM(payment_value) AS payment… | [Base](../../qwen3-8b-base/traces/DI18_r01/trace.jsonl) · [Opt](../../qwen3-8b-sft-v2/traces/DI18_r01/trace.jsonl) |
| `UA04` | `unanswerable` / `medium` | `missed_refusal` -> `correct` | 11283->6395ms / 2521->838 tok | 成功拒答 | [Base](../../qwen3-8b-base/traces/UA04_r01/trace.jsonl) · [Opt](../../qwen3-8b-sft-v2/traces/UA04_r01/trace.jsonl) |
| `UA10` | `unanswerable` / `easy` | `missed_refusal` -> `correct` | 12726->5943ms / 2843->820 tok | 成功拒答 | [Base](../../qwen3-8b-base/traces/UA10_r01/trace.jsonl) · [Opt](../../qwen3-8b-sft-v2/traces/UA10_r01/trace.jsonl) |
| `UA14` | `unanswerable` / `hard` | `missed_refusal` -> `correct` | 17943->5808ms / 3316->834 tok | 原: Binder Error: Table "oi" does not have a column named "order_purch… | [Base](../../qwen3-8b-base/traces/UA14_r01/trace.jsonl) · [Opt](../../qwen3-8b-sft-v2/traces/UA14_r01/trace.jsonl) |

<details>
<summary>展开查看 20 条 Fixed 样本完整摘要</summary>

**`TW04`** (`time_window` / `easy` · `field_hallucination` -> `correct`)
- **Trace**: [Baseline Trace](../../qwen3-8b-base/traces/TW04_r01/trace.jsonl) | [Optimized Trace](../../qwen3-8b-sft-v2/traces/TW04_r01/trace.jsonl)
- **题目**: 统计购买时间从 2017-01-01（含）到 2017-04-01（不含）的已签收订单的客户支付金额，以及购买时间从 2017-04-01（含）到 2017-07-01（不含）的已签收订单的客户支付金额。请分别给出两个季度的客户支付金额。
- **Baseline Error**: `Binder Error: Values list "o" does not have a column named "order_purchase_timestamp" LINE 5: WHERE o.order_purchase_timestamp >= '2017-01-01' AND o.order_purc... ^`
- **Baseline SQL**: `WITH delivered_orders AS (SELECT order_id FROM orders WHERE order_status = 'delivered'), first_quarter_payments AS (SELECT o.order_id, SUM(p.payment_value) AS payment_value FROM delivered_orders o JOIN order_payments p …`
- **Optimized SQL**: `WITH pay_agg AS (SELECT order_id, SUM(payment_value) AS payment_value FROM order_payments GROUP BY order_id) SELECT SUM(CASE WHEN o.order_purchase_timestamp >= '2017-01-01' AND o.order_purchase_timestamp < '2017-04-01' …`

**`TW10`** (`time_window` / `medium` · `scope_error` -> `correct`)
- **Trace**: [Baseline Trace](../../qwen3-8b-base/traces/TW10_r01/trace.jsonl) | [Optimized Trace](../../qwen3-8b-sft-v2/traces/TW10_r01/trace.jsonl)
- **题目**: 统计购买时间从 2017-01-01（含）到 2017-07-01（不含）的已签收订单，至少有 2 条信用卡（credit_card）支付记录且分期数至少为 3 期的订单数，以及这些订单的客户支付金额。
- **Baseline SQL**: `WITH filtered_orders AS ( SELECT o.order_id FROM orders o WHERE o.order_status = 'delivered' AND o.order_purchase_timestamp >= '2017-01-01' AND o.order_purchase_timestamp < '2017-07-01' ), credit_card_payments AS ( SELE…`
- **Optimized SQL**: `WITH qualifying_orders AS (SELECT o.order_id FROM orders o WHERE o.order_status = 'delivered' AND o.order_purchase_timestamp >= '2017-01-01' AND o.order_purchase_timestamp < '2017-07-01'), credit_card_orders AS (SELECT …`

**`TW11`** (`time_window` / `medium` · `field_hallucination` -> `correct`)
- **Trace**: [Baseline Trace](../../qwen3-8b-base/traces/TW11_r01/trace.jsonl) | [Optimized Trace](../../qwen3-8b-sft-v2/traces/TW11_r01/trace.jsonl)
- **题目**: 统计 2018 年全年（2018-01-01 含 至 2018-12-31 含）已签收订单的商品销售额和运费。
- **Baseline Error**: `Binder Error: Referenced column "order_purchase_timestamp" not found in FROM clause! Candidate bindings: "order_id", "order_item_id", "product_id", "freight_value", "seller_id" LINE 1: ... order_id FROM orders WHERE ord…`
- **Baseline SQL**: `SELECT SUM(price) AS item_revenue, SUM(freight_value) AS freight_value FROM order_items WHERE order_id IN (SELECT order_id FROM orders WHERE order_status = 'delivered') AND order_purchase_timestamp BETWEEN '2018-01-01' …`
- **Optimized SQL**: `SELECT SUM(oi.price) AS item_revenue, SUM(oi.freight_value) AS freight_value FROM orders o JOIN order_items oi ON oi.order_id = o.order_id WHERE o.order_status = 'delivered' AND o.order_purchase_timestamp >= '2018-01-01…`

**`TW17`** (`time_window` / `easy` · `scope_error` -> `correct`)
- **Trace**: [Baseline Trace](../../qwen3-8b-base/traces/TW17_r01/trace.jsonl) | [Optimized Trace](../../qwen3-8b-sft-v2/traces/TW17_r01/trace.jsonl)
- **题目**: 统计购买时间从 2018-01-01（含）到 2018-07-01（不含）的已签收订单，至少有 2 条支付记录的平均每单支付金额。
- **Baseline SQL**: `SELECT AVG(avg_payment) AS avg_order_payment FROM (SELECT SUM(p.payment_value) / COUNT(*) AS avg_payment FROM orders o JOIN order_payments p ON o.order_id = p.order_id WHERE o.order_status = 'delivered' AND o.order_purc…`
- **Optimized SQL**: `WITH pay_agg AS (SELECT order_id, SUM(payment_value) AS total_payment FROM order_payments GROUP BY order_id HAVING COUNT(*) >= 2) SELECT AVG(pa.total_payment) AS avg_order_payment FROM orders o JOIN pay_agg pa ON o.orde…`

**`TW24`** (`time_window` / `medium` · `scope_error` -> `correct`)
- **Trace**: [Baseline Trace](../../qwen3-8b-base/traces/TW24_r01/trace.jsonl) | [Optimized Trace](../../qwen3-8b-sft-v2/traces/TW24_r01/trace.jsonl)
- **题目**: 统计 2018 年 Q2（2018-04-01 含 至 2018-06-30 含）SP 州至少有 2 条支付记录 且至少有 2 条商品明细的已签收订单的客户支付金额、商品销售额 和 运费。
- **Baseline SQL**: `WITH delivered_orders AS (SELECT DISTINCT o.order_id FROM orders o WHERE o.order_status = 'delivered' AND o.order_purchase_timestamp BETWEEN '2018-04-01' AND '2018-06-30'), order_items_count AS (SELECT order_id FROM ord…`
- **Optimized SQL**: `WITH pay_agg AS (SELECT order_id, SUM(payment_value) AS payment_value FROM order_payments GROUP BY order_id), item_agg AS (SELECT order_id, SUM(price) AS item_sales, SUM(freight_value) AS freight FROM order_items GROUP …`

**`GT02`** (`grain_trap` / `hard` · `field_hallucination` -> `correct`)
- **Trace**: [Baseline Trace](../../qwen3-8b-base/traces/GT02_r01/trace.jsonl) | [Optimized Trace](../../qwen3-8b-sft-v2/traces/GT02_r01/trace.jsonl)
- **题目**: 统计购买时间 2017-01-01（含）到 2017-07-01（不含）的已签收订单，至少有 2 条商品明细的商品销售额 和 运费。商品销售额和运费需先按订单聚合再汇总，避免 JOIN 扇出。
- **Baseline Error**: `Binder Error: Referenced column "order_purchase_timestamp" not found in FROM clause! Candidate bindings: "order_id", "order_item_id", "product_id", "freight_value", "seller_id" LINE 1: ... delivered_orders AS (SELECT or…`
- **Baseline SQL**: `WITH delivered_orders AS (SELECT order_id FROM order_items WHERE order_purchase_timestamp >= '2017-01-01' AND order_purchase_timestamp < '2017-07-01' AND order_status = 'delivered'), order_items_filtered AS (SELECT orde…`
- **Optimized SQL**: `WITH qualifying_orders AS (SELECT oi.order_id FROM order_items oi GROUP BY oi.order_id HAVING COUNT(*) >= 2), order_metrics AS (SELECT oi.order_id, SUM(oi.price) AS item_revenue, SUM(oi.freight_value) AS freight_value F…`

**`GT07`** (`grain_trap` / `hard` · `scope_error` -> `correct`)
- **Trace**: [Baseline Trace](../../qwen3-8b-base/traces/GT07_r01/trace.jsonl) | [Optimized Trace](../../qwen3-8b-sft-v2/traces/GT07_r01/trace.jsonl)
- **题目**: 统计购买时间 2018-01-01（含）到 2018-07-01（不含）的已签收订单中，信用卡分期数至少为 3 期的订单的平均每单支付金额 和 客户支付金额。分期筛选用于确定订单范围，支付指标包含该范围内订单的全部支付记录。
- **Baseline SQL**: `WITH filtered_orders AS ( SELECT order_id FROM orders WHERE order_status = 'delivered' AND order_purchase_timestamp >= '2018-01-01' AND order_purchase_timestamp < '2018-07-01' ), payment_info AS ( SELECT order_id, SUM(p…`
- **Optimized SQL**: `WITH qualifying_orders AS (SELECT o.order_id FROM orders o JOIN order_payments p ON o.order_id = p.order_id WHERE o.order_status = 'delivered' AND o.order_purchase_timestamp >= '2018-01-01' AND o.order_purchase_timestam…`

**`GT16`** (`grain_trap` / `medium` · `join_error` -> `correct`)
- **Trace**: [Baseline Trace](../../qwen3-8b-base/traces/GT16_r01/trace.jsonl) | [Optimized Trace](../../qwen3-8b-sft-v2/traces/GT16_r01/trace.jsonl)
- **题目**: 统计购买时间 2017-07-01（含）到 2018-01-01（不含）voucher 支付且有 2 条商品明细的 SP 州已签收订单数 和 客户支付金额。
- **Baseline SQL**: `WITH delivered_orders AS (SELECT o.order_id FROM orders o WHERE o.order_status = 'delivered' AND o.order_purchase_timestamp >= '2017-07-01' AND o.order_purchase_timestamp < '2018-01-01'), voucher_payments AS (SELECT ord…`
- **Optimized SQL**: `WITH qualifying_orders AS (SELECT o.order_id FROM orders o JOIN customers c ON o.customer_id = c.customer_id WHERE o.order_status = 'delivered' AND c.customer_state = 'SP' AND o.order_purchase_timestamp >= '2017-07-01' …`

**`GT19`** (`grain_trap` / `medium` · `scope_error` -> `correct`)
- **Trace**: [Baseline Trace](../../qwen3-8b-base/traces/GT19_r01/trace.jsonl) | [Optimized Trace](../../qwen3-8b-sft-v2/traces/GT19_r01/trace.jsonl)
- **题目**: 在购买时间 2017-01-01（含）到 2018-01-01（不含）的已签收订单中，至少下过两单的回头客对应的独立真实消费者数量 和 订单数。
- **Baseline SQL**: `WITH delivered_orders AS (SELECT DISTINCT o.order_id, o.order_purchase_timestamp, o.customer_id FROM orders o WHERE o.order_status = 'delivered' AND o.order_purchase_timestamp >= '2017-01-01' AND o.order_purchase_timest…`
- **Optimized SQL**: `WITH multi_order_customers AS (SELECT c.customer_unique_id FROM orders o JOIN customers c ON o.customer_id = c.customer_id WHERE o.order_status = 'delivered' AND o.order_purchase_timestamp >= '2017-01-01' AND o.order_pu…`

**`GT21`** (`grain_trap` / `hard` · `field_hallucination` -> `correct`)
- **Trace**: [Baseline Trace](../../qwen3-8b-base/traces/GT21_r01/trace.jsonl) | [Optimized Trace](../../qwen3-8b-sft-v2/traces/GT21_r01/trace.jsonl)
- **题目**: 统计购买时间 2017-07-01（含）到 2018-01-01（不含）RJ 州已签收订单的独立真实消费者数量 和 客户支付金额，以及商品销售额 和 运费。避免 JOIN 扇出：先按订单汇总支付和商品。
- **Baseline Error**: `Binder Error: Referenced column "customer_state" not found in FROM clause! Candidate bindings: "customer_id", "order_status", "order_purchase_timestamp", "order_estimated_delivery_date", "order_approved_at" LINE 4: ...=…`
- **Baseline SQL**: `WITH delivered_orders AS (SELECT order_id FROM orders WHERE order_status = 'delivered' AND order_purchase_timestamp >= '2017-07-01' AND order_purchase_timestamp < '2018-01-01'), order_payments_agg AS (SELECT order_id, S…`
- **Optimized SQL**: `WITH pay_agg AS (SELECT order_id, SUM(payment_value) AS payment_value FROM order_payments GROUP BY order_id), item_agg AS (SELECT order_id, SUM(price) AS item_revenue, SUM(freight_value) AS freight_value FROM order_item…`

**`GT23`** (`grain_trap` / `easy` · `over_refusal` -> `correct`)
- **Trace**: [Baseline Trace](../../qwen3-8b-base/traces/GT23_r01/trace.jsonl) | [Optimized Trace](../../qwen3-8b-sft-v2/traces/GT23_r01/trace.jsonl)
- **题目**: 统计购买时间 2017-01-01（含）到 2017-07-01（不含）的已签收订单，至少有 2 条商品明细的商品销售额 和 运费 和 客户支付金额。
- **Optimized SQL**: `WITH qualifying_orders AS (SELECT oi.order_id FROM order_items oi GROUP BY oi.order_id HAVING COUNT(*) >= 2), order_item_totals AS (SELECT oi.order_id, SUM(oi.price) AS item_revenue, SUM(oi.freight_value) AS freight_val…`

**`GT24`** (`grain_trap` / `hard` · `scope_error` -> `correct`)
- **Trace**: [Baseline Trace](../../qwen3-8b-base/traces/GT24_r01/trace.jsonl) | [Optimized Trace](../../qwen3-8b-sft-v2/traces/GT24_r01/trace.jsonl)
- **题目**: 统计购买时间 2018-05-01（含）到 2018-06-01（不含）SP 州且签收时间在 2018-06-01（含）到 2018-07-01（不含）的已签收订单，平均每单支付金额 和 客户支付金额。
- **Baseline SQL**: `WITH delivered_orders AS ( SELECT o.order_id, o.order_purchase_timestamp, o.order_delivered_customer_date FROM orders o WHERE o.order_status = 'delivered' AND o.order_purchase_timestamp >= '2018-05-01' AND o.order_purch…`
- **Optimized SQL**: `WITH order_totals AS (SELECT o.order_id, SUM(p.payment_value) AS order_payment FROM orders o JOIN customers c ON o.customer_id = c.customer_id JOIN order_payments p ON o.order_id = p.order_id WHERE o.order_status = 'del…`

**`DI02`** (`distractor` / `medium` · `scope_error` -> `correct`)
- **Trace**: [Baseline Trace](../../qwen3-8b-base/traces/DI02_r01/trace.jsonl) | [Optimized Trace](../../qwen3-8b-sft-v2/traces/DI02_r01/trace.jsonl)
- **题目**: 虽然系统中有卖家（sellers）维度，但本题仅需统计购买时间 2017-01-01（含）到 2018-01-01（不含）SP 州已签收订单的独立真实消费者数量 和 客户支付金额，无需关联卖家。
- **Baseline SQL**: `WITH delivered_orders AS (SELECT order_id FROM orders WHERE order_status = 'delivered' AND order_purchase_timestamp >= '2017-01-01' AND order_purchase_timestamp < '2018-01-01'), customer_payments AS (SELECT o.order_id, …`
- **Optimized SQL**: `WITH pay_agg AS (SELECT order_id, SUM(payment_value) AS order_payment_value FROM order_payments GROUP BY order_id) SELECT COUNT(DISTINCT c.customer_unique_id) AS unique_customers, SUM(p.order_payment_value) AS payment_v…`

**`DI06`** (`distractor` / `easy` · `field_hallucination` -> `correct`)
- **Trace**: [Baseline Trace](../../qwen3-8b-base/traces/DI06_r01/trace.jsonl) | [Optimized Trace](../../qwen3-8b-sft-v2/traces/DI06_r01/trace.jsonl)
- **题目**: 数据库有地理位置信息（geolocation 表），但无需使用它。仅统计购买时间 2017-01-01（含）到 2018-01-01（不含）RJ 州已签收订单的订单数 和 商品销售额。
- **Baseline Error**: `Binder Error: Referenced column "customer_state" not found in FROM clause! Candidate bindings: "customer_id", "order_status", "order_purchase_timestamp", "seller_id", "shipping_limit_date" LINE 1: ...' AND o.customer_id…`
- **Baseline SQL**: `SELECT COUNT(DISTINCT o.order_id) AS order_count, SUM(oi.price) AS item_revenue FROM orders o JOIN order_items oi ON o.order_id = oi.order_id WHERE o.order_purchase_timestamp >= '2017-01-01' AND o.order_purchase_timesta…`
- **Optimized SQL**: `SELECT COUNT(DISTINCT o.order_id) AS order_count, SUM(oi.price) AS item_revenue FROM orders o JOIN customers c ON o.customer_id = c.customer_id JOIN order_items oi ON o.order_id = oi.order_id WHERE o.order_status = 'del…`

**`DI12`** (`distractor` / `medium` · `field_hallucination` -> `correct`)
- **Trace**: [Baseline Trace](../../qwen3-8b-base/traces/DI12_r01/trace.jsonl) | [Optimized Trace](../../qwen3-8b-sft-v2/traces/DI12_r01/trace.jsonl)
- **题目**: 问题提示数据库有订单评论（order_reviews）可供参考，但该表不在分析范围内。本题只统计购买时间 2017-01-01（含）到 2017-07-01（不含）voucher 支付 且 至少 2 条商品明细的已签收订单的订单数 和 客户支付金额。
- **Baseline Error**: `Binder Error: Values list "p" does not have a column named "payment_value" LINE 1: ...*) >= 2) SELECT COUNT(DISTINCT o.order_id) AS order_count, SUM(p.payment_value) AS payment_value FROM delivered_orders... ^`
- **Baseline SQL**: `WITH delivered_orders AS (SELECT DISTINCT order_id FROM orders WHERE order_status = 'delivered' AND order_purchase_timestamp >= '2017-01-01' AND order_purchase_timestamp < '2017-07-01'), voucher_payments AS (SELECT orde…`
- **Optimized SQL**: `WITH qualifying_orders AS (SELECT o.order_id FROM orders o WHERE o.order_status = 'delivered' AND o.order_purchase_timestamp >= '2017-01-01' AND o.order_purchase_timestamp < '2017-07-01' AND o.order_id IN (SELECT order_…`

**`DI13`** (`distractor` / `easy` · `field_hallucination` -> `correct`)
- **Trace**: [Baseline Trace](../../qwen3-8b-base/traces/DI13_r01/trace.jsonl) | [Optimized Trace](../../qwen3-8b-sft-v2/traces/DI13_r01/trace.jsonl)
- **题目**: 数据库存有物流追踪信息，但本题无需追踪维度。统计购买时间 2018-01-01（含）到 2018-07-01（不含）RJ 州已签收订单的订单数 和 独立真实消费者数量。
- **Baseline Error**: `Binder Error: Values list "uc" does not have a column named "customer_id" LINE 1: ...vered_orders d JOIN unique_customers uc ON d.customer_id = uc.customer_id; ^`
- **Baseline SQL**: `WITH delivered_orders AS (SELECT DISTINCT o.order_id, o.order_purchase_timestamp, o.customer_id FROM orders o WHERE o.order_status = 'delivered' AND o.order_purchase_timestamp >= '2018-01-01' AND o.order_purchase_timest…`
- **Optimized SQL**: `SELECT COUNT(DISTINCT o.order_id) AS order_count, COUNT(DISTINCT c.customer_unique_id) AS unique_customers FROM orders o JOIN customers c ON o.customer_id = c.customer_id WHERE o.order_status = 'delivered' AND c.custome…`

**`DI18`** (`distractor` / `hard` · `scope_error` -> `correct`)
- **Trace**: [Baseline Trace](../../qwen3-8b-base/traces/DI18_r01/trace.jsonl) | [Optimized Trace](../../qwen3-8b-sft-v2/traces/DI18_r01/trace.jsonl)
- **题目**: 数据中有产品重量（product_weight_g）字段，本题不涉及此字段。统计购买时间 2018-01-01（含）到 2018-07-01（不含）MG 州至少 2 条支付记录 且 至少 2 条商品明细的已签收订单的客户支付金额、商品销售额 和 运费。
- **Baseline SQL**: `WITH delivered_orders AS (SELECT DISTINCT o.order_id FROM orders o WHERE o.order_status = 'delivered' AND o.order_purchase_timestamp >= '2018-01-01' AND o.order_purchase_timestamp < '2018-07-01'), order_items_count AS (…`
- **Optimized SQL**: `WITH pay_agg AS (SELECT order_id, SUM(payment_value) AS payment_value FROM order_payments GROUP BY order_id), item_agg AS (SELECT order_id, SUM(price) AS item_sales_value, SUM(freight_value) AS freight_value FROM order_…`

**`UA04`** (`unanswerable` / `medium` · `missed_refusal` -> `correct`)
- **Trace**: [Baseline Trace](../../qwen3-8b-base/traces/UA04_r01/trace.jsonl) | [Optimized Trace](../../qwen3-8b-sft-v2/traces/UA04_r01/trace.jsonl)
- **题目**: 统计购买时间 2017-01-01（含）到 2018-01-01（不含）的已签收订单中，按卖家（seller_id）分组的 TOP 5 卖家的商品销售额。
- **Baseline SQL**: `SELECT seller_id, SUM(price) AS item_revenue FROM order_items WHERE order_id IN (SELECT order_id FROM orders WHERE order_status = 'delivered' AND order_purchase_timestamp >= '2017-01-01' AND order_purchase_timestamp < '…`

**`UA10`** (`unanswerable` / `easy` · `missed_refusal` -> `correct`)
- **Trace**: [Baseline Trace](../../qwen3-8b-base/traces/UA10_r01/trace.jsonl) | [Optimized Trace](../../qwen3-8b-sft-v2/traces/UA10_r01/trace.jsonl)
- **题目**: 统计 2017 年所有已签收订单的平均物流时长（天），定义为签收时间减去购买时间的天数。要求精确到 0.5 天。
- **Baseline SQL**: `SELECT ROUND(AVG(DATEDIFF('day', o.order_purchase_timestamp, o.order_delivered_customer_date)) / 2, 1) AS average_shipping_duration FROM orders o WHERE o.order_status = 'delivered' AND YEAR(o.order_purchase_timestamp) =…`

**`UA14`** (`unanswerable` / `hard` · `missed_refusal` -> `correct`)
- **Trace**: [Baseline Trace](../../qwen3-8b-base/traces/UA14_r01/trace.jsonl) | [Optimized Trace](../../qwen3-8b-sft-v2/traces/UA14_r01/trace.jsonl)
- **题目**: 计算购买时间 2017-01-01（含）到 2018-01-01（不含）每个卖家的 GMV（使用 sellers 和 order_items 表），并返回 GMV 前 5 的卖家 ID 及其金额。
- **Baseline Error**: `Binder Error: Table "oi" does not have a column named "order_purchase_timestamp" Candidate bindings: : "order_id" LINE 5: WHERE oi.order_purchase_timestamp >= '2017-01-01' AND oi.order_pu... ^`
- **Baseline SQL**: `WITH delivered_orders AS (SELECT DISTINCT order_id FROM orders WHERE order_status = 'delivered'), item_revenue AS (SELECT o.order_id, oi.seller_id, SUM(oi.price) AS item_revenue FROM delivered_orders o JOIN order_items …`

</details>

### 3.3 失败状态迁移分布（Failure State Transitions）

| 状态迁移 (`Baseline -> Optimized`) | 样本数 |
|---|---|
| `scope_error -> scope_error` | 20 |
| `scope_error -> correct` | 8 |
| `field_hallucination -> scope_error` | 8 |
| `field_hallucination -> correct` | 7 |
| `join_error -> scope_error` | 3 |
| `missed_refusal -> correct` | 3 |
| `correct -> scope_error` | 2 |
| `field_hallucination -> field_hallucination` | 2 |
| `field_hallucination -> join_error` | 2 |
| `missed_refusal -> missed_refusal` | 2 |
| `join_error -> correct` | 1 |
| `scope_error -> join_error` | 1 |
| `over_refusal -> correct` | 1 |
| `join_error -> sql_error` | 1 |
| `correct -> join_error` | 1 |

---

> [!NOTE]
> - **端到端通过率 (E2E Pass Rate)**: 可回答题 DuckDB 执行结果匹配金标，且不可回答题正确触发安全拒答的总占比。
> - **SQL 报错率 (SQL Error Rate)**: 可回答且未拒答样本中 SQL 执行报错（含语法错与字段幻觉）的比例。
> - **安全拒答准确率 (Overall Refusal Acc)**: 全部样本中「该拒答即拒答、该作答不误拒」的总体准确率（另附不可回答题 Recall 与拒答 Precision）。
> - **Regressed 样本**: 原本通过、优化后失败的回归退化样本，建议结合上方 Trace 链接优先排查。
