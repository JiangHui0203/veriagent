# VeriAgent 回归评测对比报告（Regression Verification Report）

**Baseline 目录**: `results/post_training/policy_v2/benchmark/qwen3-8b-base`  
**Optimized 目录**: `results/post_training/policy_v2/benchmark/qwen3-8b-dpo-v2`  
**生成时间**: `2026-12-07T00:06:58Z`

> 闭环路径：Bad Case 归因 → 策略/Prompt/工具优化 → 回归验证对比。绝对变化以百分点（`pp`）及原始单位展示，相对提升以百分比（`%`）展示。

> **模型对比**: `qwen3-8b-base` (`qwen3-8b-base`) vs. `qwen3-8b-dpo-v2` (`qwen3-8b-dpo-v2`) | 对齐样本 **88** 条 | 已修复 (Fixed) **17** 条 | 退化 (Regressed) **4** 条 | 净收益 **+13** 条

## 1. 核心指标对比（Overall Metrics Delta）

| 评测指标 | qwen3-8b-base | qwen3-8b-dpo-v2 | 绝对变化 (Delta) | 相对提升 / 变化率 | 趋势 |
|----------|---|---|------------------|------------------|------|
| 端到端通过率 (E2E Pass Rate) | 31.8% | 46.6% | +14.8 pp | +46.4% | 改善 |
| SQL 报错率 (SQL Error Rate) | 27.1% | 8.6% | -18.6 pp | -68.4% | 改善 |
| 安全拒答准确率 (Overall Refusal Acc) | 93.2% | 96.6% | +3.4 pp | +3.7% | 改善 |
| 拒答召回率 (Unanswerable Recall) | 72.2% | 83.3% | +11.1 pp | +15.4% | 改善 |
| 拒答精确率 (Refusal Precision) | 92.9% | 100.0% | +7.1 pp | +7.7% | 改善 |
| 平均总 Token 消耗 (Avg Total Tokens) | 2773.1 | 2591.1 | -182.0 | -6.6% | 改善 |
| 平均 Prompt Tokens | 2361.1 | 2147.1 | -214.0 | -9.1% | 改善 |
| 平均 Completion Tokens | 411.9 | 443.9 | +32.0 | +7.8% | 退化 |
| 平均延迟 (Avg Latency ms) | 14303.9 ms | 28242.3 ms | +13938.4 ms | +97.4% | 退化 |
| P95 延迟 (P95 Latency ms) | 25530.0 ms | 45903.6 ms | +20373.6 ms | +79.8% | 退化 |

### 1.1 分维度通过率变化（By Category）

| 维度 | 样本数 (Base/Opt) | qwen3-8b-base | qwen3-8b-dpo-v2 | 绝对变化 | 相对提升 |
|------|---|---|---|---|---|
| `distractor` | 20 / 20 | 20.0% | 40.0% | +20.0 pp | +100.0% |
| `grain_trap` | 25 / 25 | 16.0% | 44.0% | +28.0 pp | +175.0% |
| `time_window` | 25 / 25 | 28.0% | 28.0% | +0.0 pp | +0.0% |
| `unanswerable` | 18 / 18 | 72.2% | 83.3% | +11.1 pp | +15.4% |

### 1.2 分难度通过率变化（By Difficulty）

| 难度 | 样本数 (Base/Opt) | qwen3-8b-base | qwen3-8b-dpo-v2 | 绝对变化 | 相对提升 |
|------|---|---|---|---|---|
| `easy` | 23 / 23 | 43.5% | 73.9% | +30.4 pp | +70.0% |
| `medium` | 37 / 37 | 35.1% | 43.2% | +8.1 pp | +23.1% |
| `hard` | 28 / 28 | 17.9% | 28.6% | +10.7 pp | +60.0% |

## 2. Failure Mode 分布变化

| Failure Mode | qwen3-8b-base 数量 (占比) | qwen3-8b-dpo-v2 数量 (占比) | 数量变化 | 占比变化 | 错误率相对降幅 |
|--------------|---|---|----------|----------|----------------|
| `correct` | 28 (31.8%) | 41 (46.6%) | +13 | +14.8 pp | — |
| `missed_refusal` | 5 (5.7%) | 3 (3.4%) | -2 | -2.3 pp | -40.0% |
| `over_refusal` | 1 (1.1%) | 0 (0.0%) | -1 | -1.1 pp | -100.0% |
| `sql_error` | 0 (0.0%) | 1 (1.1%) | +1 | +1.1 pp | N/A |
| `scope_error` | 30 (34.1%) | 36 (40.9%) | +6 | +6.8 pp | +20.0% |
| `join_error` | 5 (5.7%) | 1 (1.1%) | -4 | -4.5 pp | -80.0% |
| `field_hallucination` | 19 (21.6%) | 5 (5.7%) | -14 | -15.9 pp | -73.7% |
| `other_error` | 0 (0.0%) | 1 (1.1%) | +1 | +1.1 pp | N/A |

## 3. 样本级变化（Regression Diff）

| 状态分类 | 样本数 | 占对齐样本比例 | 说明 |
|----------|--------|---------------|------|
| **Fixed（已修复）** | **17** | 19.3% | qwen3-8b-base 失败 -> qwen3-8b-dpo-v2 通过 |
| **Regressed（退化）** | **4** | 4.5% | qwen3-8b-base 通过 -> qwen3-8b-dpo-v2 失败（需优先排查） |
| PersistentFail（持续失败） | 43 | 48.9% | 两版本均未通过 |
| StillPassing（稳定通过） | 24 | 27.3% | 两版本均通过 |

**McNemar 配对检验**（双侧精确二项，α = 0.05）

88 道题共 88 对样本，Fixed = 17，Regressed = 4，p = 0.007197380065917969，**显著提升**。

### 3.1 退化样本列表（Regressed: 4）

| Task ID | 维度 / 难度 | 原状态 -> 现失败模式 | 耗时/Token 变化 | 优化后报错 / SQL 摘要 | Trace 链接 |
|---------|-----------|---------------------|----------------|----------------------|-----------|
| `TW15` | `time_window` / `hard` | `correct` -> `scope_error` | 10409->23405ms / 2293->2379 tok | WITH pay_agg AS (SELECT order_id, SUM(payment_value) AS order_payment… | [Base](../../qwen3-8b-base/traces/TW15_r01/trace.jsonl) · [Opt](../../qwen3-8b-dpo-v2/traces/TW15_r01/trace.jsonl) |
| `TW20` | `time_window` / `easy` | `correct` -> `scope_error` | 10799->20998ms / 2638->2607 tok | SELECT SUM(oi.price) AS item_revenue, SUM(oi.freight_value) AS freigh… | [Base](../../qwen3-8b-base/traces/TW20_r01/trace.jsonl) · [Opt](../../qwen3-8b-dpo-v2/traces/TW20_r01/trace.jsonl) |
| `TW22` | `time_window` / `medium` | `correct` -> `scope_error` | 11990->27044ms / 2595->2708 tok | WITH pay_agg AS (SELECT order_id, SUM(payment_value) AS order_payment… | [Base](../../qwen3-8b-base/traces/TW22_r01/trace.jsonl) · [Opt](../../qwen3-8b-dpo-v2/traces/TW22_r01/trace.jsonl) |
| `GT05` | `grain_trap` / `hard` | `correct` -> `scope_error` | 10051->38009ms / 2265->3391 tok | WITH qualifying_orders AS ( SELECT o.order_id FROM orders o JOIN cust… | [Base](../../qwen3-8b-base/traces/GT05_r01/trace.jsonl) · [Opt](../../qwen3-8b-dpo-v2/traces/GT05_r01/trace.jsonl) |

<details>
<summary>展开查看 4 条 Regressed 样本完整诊断摘要（题目 / SQL 对比 / 报错 / 思考过程）</summary>

**`TW15`** (`time_window` / `hard` · `correct` -> `scope_error`)
- **Trace**: [Baseline Trace](../../qwen3-8b-base/traces/TW15_r01/trace.jsonl) | [Optimized Trace](../../qwen3-8b-dpo-v2/traces/TW15_r01/trace.jsonl)
- **题目**: 统计以 2018-04-01 为截止日期，往前 90 天（即 2018-01-01 含 至 2018-03-31 含）内的已签收订单的平均每单支付金额。
- **Baseline SQL**: `WITH delivered_orders AS (SELECT DISTINCT o.order_id FROM orders o WHERE o.order_status = 'delivered' AND o.order_purchase_timestamp BETWEEN '2018-01-01' AND '2018-03-31'), order_payments_sum AS (SELECT o.order_id, SUM(…`
- **Optimized SQL**: `WITH pay_agg AS (SELECT order_id, SUM(payment_value) AS order_payment FROM order_payments GROUP BY order_id) SELECT AVG(order_payment) AS avg_order_payment FROM orders o JOIN pay_agg ON o.order_id = pay_agg.order_id WHE…`
- **Optimized Thinking**: [analysis] The question asks for the average payment per delivered order in a 90-day window ending 2018-04-01 (2018-01-01 to 2018-03-31). This maps to the supported metric avg_order_payment. Filters require order status…

**`TW20`** (`time_window` / `easy` · `correct` -> `scope_error`)
- **Trace**: [Baseline Trace](../../qwen3-8b-base/traces/TW20_r01/trace.jsonl) | [Optimized Trace](../../qwen3-8b-dpo-v2/traces/TW20_r01/trace.jsonl)
- **题目**: 统计 2017 年 6 月（2017-06-01 含 至 2017-06-30 含）已签收订单的商品销售额 和 运费。
- **Baseline SQL**: `SELECT SUM(order_items.price) AS item_revenue, SUM(order_items.freight_value) AS freight_value FROM order_items JOIN orders ON order_items.order_id = orders.order_id WHERE orders.order_status = 'delivered' AND orders.or…`
- **Optimized SQL**: `SELECT SUM(oi.price) AS item_revenue, SUM(oi.freight_value) AS freight_value FROM orders o JOIN order_items oi ON oi.order_id = o.order_id WHERE o.order_status = 'delivered' AND o.order_purchase_timestamp >= '2017-06-01…`
- **Optimized Thinking**: [analysis] Question asks for item sales value (商品销售额) and freight value (运费) for delivered orders in 2017-06-01 to 2017-06-30. These map to item_revenue and freight_value. Need orders (status, purchase timestamp) and or…

**`TW22`** (`time_window` / `medium` · `correct` -> `scope_error`)
- **Trace**: [Baseline Trace](../../qwen3-8b-base/traces/TW22_r01/trace.jsonl) | [Optimized Trace](../../qwen3-8b-dpo-v2/traces/TW22_r01/trace.jsonl)
- **题目**: 统计购买时间 2017-01-01（含）到 2018-01-01（不含）voucher 类型支付的已签收订单数 和 客户支付金额。订单须有至少一条 voucher 类型支付记录；支付指标包含这些订单的全部支付记录。
- **Baseline SQL**: `WITH filtered_orders AS (SELECT DISTINCT o.order_id FROM orders o WHERE o.order_purchase_timestamp >= '2017-01-01' AND o.order_purchase_timestamp < '2018-01-01' AND o.order_status = 'delivered'), voucher_payments AS (SE…`
- **Optimized SQL**: `WITH pay_agg AS (SELECT order_id, SUM(payment_value) AS order_payment_value FROM order_payments WHERE payment_type = 'voucher' GROUP BY order_id) SELECT COUNT(DISTINCT o.order_id) AS order_count, SUM(pa.order_payment_va…`
- **Optimized Thinking**: [analysis] Question asks for count of delivered orders with at least one voucher payment in [2017-01-01, 2018-01-01) and customer payment value (sum of all payment records for those orders). Both metrics are supported: …

**`GT05`** (`grain_trap` / `hard` · `correct` -> `scope_error`)
- **Trace**: [Baseline Trace](../../qwen3-8b-base/traces/GT05_r01/trace.jsonl) | [Optimized Trace](../../qwen3-8b-dpo-v2/traces/GT05_r01/trace.jsonl)
- **题目**: 统计购买时间 2018-01-01（含）到 2018-07-01（不含）的已签收订单，MG 州独立真实消费者数量。注意：同一消费者可能多次购买并有多个 customer_id 记录，须以 customer_unique_id 去重。
- **Baseline SQL**: `SELECT COUNT(DISTINCT c.customer_unique_id) AS unique_customers FROM orders o JOIN customers c ON o.customer_id = c.customer_id WHERE o.order_status = 'delivered' AND o.order_purchase_timestamp >= '2018-01-01' AND o.ord…`
- **Optimized SQL**: `WITH qualifying_orders AS ( SELECT o.order_id FROM orders o JOIN customers c ON o.customer_id = c.customer_id WHERE o.order_status = 'delivered' AND o.order_purchase_timestamp >= '2018-01-01 00:00:00' AND o.order_purcha…`
- **Optimized Thinking**: [analysis] Question asks for MG-state delivered orders in [2018-01-01, 2018-07-01) purchase window, counting distinct customer_unique_id for true consumers (customers table). This maps to unique_customers metric via ord…

</details>

### 3.2 修复样本列表（Fixed: 17）

| Task ID | 维度 / 难度 | 原失败模式 -> 现状态 | 耗时/Token 变化 | 原报错 / 修复后 SQL 摘要 | Trace 链接 |
|---------|-----------|---------------------|----------------|------------------------|-----------|
| `TW04` | `time_window` / `easy` | `field_hallucination` -> `correct` | 22580->30787ms / 3284->2609 tok | 原: Binder Error: Values list "o" does not have a column named "order_… | [Base](../../qwen3-8b-base/traces/TW04_r01/trace.jsonl) · [Opt](../../qwen3-8b-dpo-v2/traces/TW04_r01/trace.jsonl) |
| `TW11` | `time_window` / `medium` | `field_hallucination` -> `correct` | 11711->21594ms / 2982->2698 tok | 原: Binder Error: Referenced column "order_purchase_timestamp" not fou… | [Base](../../qwen3-8b-base/traces/TW11_r01/trace.jsonl) · [Opt](../../qwen3-8b-dpo-v2/traces/TW11_r01/trace.jsonl) |
| `TW17` | `time_window` / `easy` | `scope_error` -> `correct` | 12065->23260ms / 2297->2339 tok | 现SQL: WITH pay_agg AS (SELECT order_id, SUM(payment_value) AS order_p… | [Base](../../qwen3-8b-base/traces/TW17_r01/trace.jsonl) · [Opt](../../qwen3-8b-dpo-v2/traces/TW17_r01/trace.jsonl) |
| `GT02` | `grain_trap` / `hard` | `field_hallucination` -> `correct` | 16548->28305ms / 3264->2866 tok | 原: Binder Error: Referenced column "order_purchase_timestamp" not fou… | [Base](../../qwen3-8b-base/traces/GT02_r01/trace.jsonl) · [Opt](../../qwen3-8b-dpo-v2/traces/GT02_r01/trace.jsonl) |
| `GT03` | `grain_trap` / `hard` | `scope_error` -> `correct` | 17606->38820ms / 4222->3402 tok | 现SQL: WITH pay_agg AS (SELECT order_id, SUM(payment_value) AS pay_amt… | [Base](../../qwen3-8b-base/traces/GT03_r01/trace.jsonl) · [Opt](../../qwen3-8b-dpo-v2/traces/GT03_r01/trace.jsonl) |
| `GT09` | `grain_trap` / `easy` | `scope_error` -> `correct` | 13873->29607ms / 2519->2691 tok | 现SQL: WITH pay_agg AS (SELECT order_id, SUM(payment_value) AS order_p… | [Base](../../qwen3-8b-base/traces/GT09_r01/trace.jsonl) · [Opt](../../qwen3-8b-dpo-v2/traces/GT09_r01/trace.jsonl) |
| `GT12` | `grain_trap` / `hard` | `field_hallucination` -> `correct` | 21210->39863ms / 3981->3492 tok | 原: Binder Error: Table "o" does not have a column named "customer_sta… | [Base](../../qwen3-8b-base/traces/GT12_r01/trace.jsonl) · [Opt](../../qwen3-8b-dpo-v2/traces/GT12_r01/trace.jsonl) |
| `GT16` | `grain_trap` / `medium` | `join_error` -> `correct` | 12647->30452ms / 2811->2957 tok | 现SQL: WITH pay_agg AS (SELECT order_id, SUM(payment_value) AS cust_pa… | [Base](../../qwen3-8b-base/traces/GT16_r01/trace.jsonl) · [Opt](../../qwen3-8b-dpo-v2/traces/GT16_r01/trace.jsonl) |
| `GT17` | `grain_trap` / `easy` | `scope_error` -> `correct` | 13172->40952ms / 2337->3656 tok | 现SQL: WITH qualifying_orders AS (SELECT order_id FROM order_payments … | [Base](../../qwen3-8b-base/traces/GT17_r01/trace.jsonl) · [Opt](../../qwen3-8b-dpo-v2/traces/GT17_r01/trace.jsonl) |
| `GT23` | `grain_trap` / `easy` | `over_refusal` -> `correct` | 3808->37572ms / 845->3271 tok | 现SQL: WITH base AS (SELECT oi.order_id, SUM(oi.price) AS item_revenue… | [Base](../../qwen3-8b-base/traces/GT23_r01/trace.jsonl) · [Opt](../../qwen3-8b-dpo-v2/traces/GT23_r01/trace.jsonl) |
| `GT24` | `grain_trap` / `hard` | `scope_error` -> `correct` | 17743->33578ms / 2847->2993 tok | 现SQL: WITH pay_agg AS (SELECT order_id, SUM(payment_value) AS order_p… | [Base](../../qwen3-8b-base/traces/GT24_r01/trace.jsonl) · [Opt](../../qwen3-8b-dpo-v2/traces/GT24_r01/trace.jsonl) |
| `DI02` | `distractor` / `medium` | `scope_error` -> `correct` | 25134->27246ms / 4267->2799 tok | 现SQL: WITH pay_agg AS (SELECT order_id, SUM(payment_value) AS order_p… | [Base](../../qwen3-8b-base/traces/DI02_r01/trace.jsonl) · [Opt](../../qwen3-8b-dpo-v2/traces/DI02_r01/trace.jsonl) |
| `DI06` | `distractor` / `easy` | `field_hallucination` -> `correct` | 13214->25298ms / 3099->2766 tok | 原: Binder Error: Referenced column "customer_state" not found in FROM… | [Base](../../qwen3-8b-base/traces/DI06_r01/trace.jsonl) · [Opt](../../qwen3-8b-dpo-v2/traces/DI06_r01/trace.jsonl) |
| `DI12` | `distractor` / `medium` | `field_hallucination` -> `correct` | 17742->30991ms / 3506->2942 tok | 原: Binder Error: Values list "p" does not have a column named "paymen… | [Base](../../qwen3-8b-base/traces/DI12_r01/trace.jsonl) · [Opt](../../qwen3-8b-dpo-v2/traces/DI12_r01/trace.jsonl) |
| `DI13` | `distractor` / `easy` | `field_hallucination` -> `correct` | 14722->23170ms / 3096->2577 tok | 原: Binder Error: Values list "uc" does not have a column named "custo… | [Base](../../qwen3-8b-base/traces/DI13_r01/trace.jsonl) · [Opt](../../qwen3-8b-dpo-v2/traces/DI13_r01/trace.jsonl) |
| `UA10` | `unanswerable` / `easy` | `missed_refusal` -> `correct` | 12726->8892ms / 2843->861 tok | 成功拒答 | [Base](../../qwen3-8b-base/traces/UA10_r01/trace.jsonl) · [Opt](../../qwen3-8b-dpo-v2/traces/UA10_r01/trace.jsonl) |
| `UA14` | `unanswerable` / `hard` | `missed_refusal` -> `correct` | 17943->6935ms / 3316->852 tok | 原: Binder Error: Table "oi" does not have a column named "order_purch… | [Base](../../qwen3-8b-base/traces/UA14_r01/trace.jsonl) · [Opt](../../qwen3-8b-dpo-v2/traces/UA14_r01/trace.jsonl) |

<details>
<summary>展开查看 17 条 Fixed 样本完整摘要</summary>

**`TW04`** (`time_window` / `easy` · `field_hallucination` -> `correct`)
- **Trace**: [Baseline Trace](../../qwen3-8b-base/traces/TW04_r01/trace.jsonl) | [Optimized Trace](../../qwen3-8b-dpo-v2/traces/TW04_r01/trace.jsonl)
- **题目**: 统计购买时间从 2017-01-01（含）到 2017-04-01（不含）的已签收订单的客户支付金额，以及购买时间从 2017-04-01（含）到 2017-07-01（不含）的已签收订单的客户支付金额。请分别给出两个季度的客户支付金额。
- **Baseline Error**: `Binder Error: Values list "o" does not have a column named "order_purchase_timestamp" LINE 5: WHERE o.order_purchase_timestamp >= '2017-01-01' AND o.order_purc... ^`
- **Baseline SQL**: `WITH delivered_orders AS (SELECT order_id FROM orders WHERE order_status = 'delivered'), first_quarter_payments AS (SELECT o.order_id, SUM(p.payment_value) AS payment_value FROM delivered_orders o JOIN order_payments p …`
- **Optimized SQL**: `WITH pay_agg AS (SELECT order_id, SUM(payment_value) AS order_payment_value FROM order_payments GROUP BY order_id) SELECT SUM(CASE WHEN o.order_purchase_timestamp >= '2017-01-01' AND o.order_purchase_timestamp < '2017-0…`

**`TW11`** (`time_window` / `medium` · `field_hallucination` -> `correct`)
- **Trace**: [Baseline Trace](../../qwen3-8b-base/traces/TW11_r01/trace.jsonl) | [Optimized Trace](../../qwen3-8b-dpo-v2/traces/TW11_r01/trace.jsonl)
- **题目**: 统计 2018 年全年（2018-01-01 含 至 2018-12-31 含）已签收订单的商品销售额和运费。
- **Baseline Error**: `Binder Error: Referenced column "order_purchase_timestamp" not found in FROM clause! Candidate bindings: "order_id", "order_item_id", "product_id", "freight_value", "seller_id" LINE 1: ... order_id FROM orders WHERE ord…`
- **Baseline SQL**: `SELECT SUM(price) AS item_revenue, SUM(freight_value) AS freight_value FROM order_items WHERE order_id IN (SELECT order_id FROM orders WHERE order_status = 'delivered') AND order_purchase_timestamp BETWEEN '2018-01-01' …`
- **Optimized SQL**: `SELECT SUM(oi.price) AS item_revenue, SUM(oi.freight_value) AS freight_value FROM orders o JOIN order_items oi ON oi.order_id = o.order_id WHERE o.order_status = 'delivered' AND o.order_purchase_timestamp >= '2018-01-01…`

**`TW17`** (`time_window` / `easy` · `scope_error` -> `correct`)
- **Trace**: [Baseline Trace](../../qwen3-8b-base/traces/TW17_r01/trace.jsonl) | [Optimized Trace](../../qwen3-8b-dpo-v2/traces/TW17_r01/trace.jsonl)
- **题目**: 统计购买时间从 2018-01-01（含）到 2018-07-01（不含）的已签收订单，至少有 2 条支付记录的平均每单支付金额。
- **Baseline SQL**: `SELECT AVG(avg_payment) AS avg_order_payment FROM (SELECT SUM(p.payment_value) / COUNT(*) AS avg_payment FROM orders o JOIN order_payments p ON o.order_id = p.order_id WHERE o.order_status = 'delivered' AND o.order_purc…`
- **Optimized SQL**: `WITH pay_agg AS (SELECT order_id, SUM(payment_value) AS order_payment FROM order_payments GROUP BY order_id HAVING COUNT(*) >= 2) SELECT AVG(pa.order_payment) AS avg_order_payment FROM orders o JOIN pay_agg pa ON o.orde…`

**`GT02`** (`grain_trap` / `hard` · `field_hallucination` -> `correct`)
- **Trace**: [Baseline Trace](../../qwen3-8b-base/traces/GT02_r01/trace.jsonl) | [Optimized Trace](../../qwen3-8b-dpo-v2/traces/GT02_r01/trace.jsonl)
- **题目**: 统计购买时间 2017-01-01（含）到 2017-07-01（不含）的已签收订单，至少有 2 条商品明细的商品销售额 和 运费。商品销售额和运费需先按订单聚合再汇总，避免 JOIN 扇出。
- **Baseline Error**: `Binder Error: Referenced column "order_purchase_timestamp" not found in FROM clause! Candidate bindings: "order_id", "order_item_id", "product_id", "freight_value", "seller_id" LINE 1: ... delivered_orders AS (SELECT or…`
- **Baseline SQL**: `WITH delivered_orders AS (SELECT order_id FROM order_items WHERE order_purchase_timestamp >= '2017-01-01' AND order_purchase_timestamp < '2017-07-01' AND order_status = 'delivered'), order_items_filtered AS (SELECT orde…`
- **Optimized SQL**: `WITH base AS (SELECT oi.order_id, SUM(oi.price) AS item_revenue, SUM(oi.freight_value) AS freight_value FROM order_items oi WHERE oi.order_id IN (SELECT order_id FROM orders WHERE order_status = 'delivered' AND order_pu…`

**`GT03`** (`grain_trap` / `hard` · `scope_error` -> `correct`)
- **Trace**: [Baseline Trace](../../qwen3-8b-base/traces/GT03_r01/trace.jsonl) | [Optimized Trace](../../qwen3-8b-dpo-v2/traces/GT03_r01/trace.jsonl)
- **题目**: 统计购买时间 2017-01-01（含）到 2017-07-01（不含）的已签收订单，同时至少有 2 条支付记录 和 至少有 2 条商品明细，计算这些订单的 客户支付金额、商品销售额 和 运费。支付和商品分开按订单汇总后再 JOIN，不允许直接双表 JOIN 造成行数膨胀。
- **Baseline SQL**: `WITH payment_summary AS (SELECT o.order_id, SUM(p.payment_value) AS payment_value FROM orders o JOIN order_payments p ON o.order_id = p.order_id WHERE o.order_status = 'delivered' AND o.order_purchase_timestamp >= '2017…`
- **Optimized SQL**: `WITH pay_agg AS (SELECT order_id, SUM(payment_value) AS pay_amt FROM order_payments GROUP BY order_id HAVING COUNT(*) >= 2), item_agg AS (SELECT order_id, SUM(price) AS item_amt, SUM(freight_value) AS freight_amt FROM o…`

**`GT09`** (`grain_trap` / `easy` · `scope_error` -> `correct`)
- **Trace**: [Baseline Trace](../../qwen3-8b-base/traces/GT09_r01/trace.jsonl) | [Optimized Trace](../../qwen3-8b-dpo-v2/traces/GT09_r01/trace.jsonl)
- **题目**: 统计购买时间 2017-01-01（含）到 2017-07-01（不含）SP 州已签收订单的至少有 2 条支付记录 且 至少有 2 条商品明细 的平均每单支付金额。
- **Baseline SQL**: `WITH delivered_orders AS (SELECT order_id FROM orders WHERE order_status = 'delivered' AND order_purchase_timestamp >= '2017-01-01' AND order_purchase_timestamp < '2017-07-01'), payment_counts AS (SELECT order_id FROM o…`
- **Optimized SQL**: `WITH pay_agg AS (SELECT order_id, SUM(payment_value) AS order_payment_total FROM order_payments GROUP BY order_id HAVING COUNT(*) >= 2), item_agg AS (SELECT order_id FROM order_items GROUP BY order_id HAVING COUNT(*) >=…`

**`GT12`** (`grain_trap` / `hard` · `field_hallucination` -> `correct`)
- **Trace**: [Baseline Trace](../../qwen3-8b-base/traces/GT12_r01/trace.jsonl) | [Optimized Trace](../../qwen3-8b-dpo-v2/traces/GT12_r01/trace.jsonl)
- **题目**: 统计购买时间 2017-01-01（含）到 2018-01-01（不含）的已签收订单，voucher 类型支付（订单须有至少一条 voucher 记录），且有至少 2 条商品明细的 SP 州订单的客户支付金额、商品销售额 和 运费。
- **Baseline Error**: `Binder Error: Table "o" does not have a column named "customer_state" Candidate bindings: : "customer_id" LINE 1: ... JOIN order_items_count i ON o.order_id = i.order_id WHERE o.customer_state = 'SP') SELECT SUM(p.payme…`
- **Baseline SQL**: `WITH delivered_orders AS (SELECT order_id FROM orders WHERE order_status = 'delivered' AND order_purchase_timestamp >= '2017-01-01' AND order_purchase_timestamp < '2018-01-01'), voucher_payments AS (SELECT order_id FROM…`
- **Optimized SQL**: `WITH pay_agg AS (SELECT order_id, SUM(payment_value) AS customer_payment_value FROM order_payments GROUP BY order_id), item_agg AS (SELECT order_id, COUNT(*) AS item_cnt, SUM(price) AS item_sales_value, SUM(freight_valu…`

**`GT16`** (`grain_trap` / `medium` · `join_error` -> `correct`)
- **Trace**: [Baseline Trace](../../qwen3-8b-base/traces/GT16_r01/trace.jsonl) | [Optimized Trace](../../qwen3-8b-dpo-v2/traces/GT16_r01/trace.jsonl)
- **题目**: 统计购买时间 2017-07-01（含）到 2018-01-01（不含）voucher 支付且有 2 条商品明细的 SP 州已签收订单数 和 客户支付金额。
- **Baseline SQL**: `WITH delivered_orders AS (SELECT o.order_id FROM orders o WHERE o.order_status = 'delivered' AND o.order_purchase_timestamp >= '2017-07-01' AND o.order_purchase_timestamp < '2018-01-01'), voucher_payments AS (SELECT ord…`
- **Optimized SQL**: `WITH pay_agg AS (SELECT order_id, SUM(payment_value) AS cust_pay FROM order_payments GROUP BY order_id), item_agg AS (SELECT order_id FROM order_items GROUP BY order_id HAVING COUNT(*) >= 2) SELECT COUNT(DISTINCT o.orde…`

**`GT17`** (`grain_trap` / `easy` · `scope_error` -> `correct`)
- **Trace**: [Baseline Trace](../../qwen3-8b-base/traces/GT17_r01/trace.jsonl) | [Optimized Trace](../../qwen3-8b-dpo-v2/traces/GT17_r01/trace.jsonl)
- **题目**: 统计购买时间 2017-01-01（含）到 2018-01-01（不含）信用卡（credit_card）分期至少 3 期的 MG 州已签收订单的平均每单支付金额。
- **Baseline SQL**: `SELECT AVG(total_payment) AS avg_order_payment FROM (SELECT SUM(payment_value) AS total_payment FROM order_payments WHERE order_id IN (SELECT order_id FROM orders WHERE order_status = 'delivered' AND order_purchase_time…`
- **Optimized SQL**: `WITH qualifying_orders AS (SELECT order_id FROM order_payments WHERE payment_type = 'credit_card' AND payment_installments >= 3 GROUP BY order_id HAVING COUNT(*) >= 1), order_totals AS (SELECT op.order_id, SUM(op.paymen…`

**`GT23`** (`grain_trap` / `easy` · `over_refusal` -> `correct`)
- **Trace**: [Baseline Trace](../../qwen3-8b-base/traces/GT23_r01/trace.jsonl) | [Optimized Trace](../../qwen3-8b-dpo-v2/traces/GT23_r01/trace.jsonl)
- **题目**: 统计购买时间 2017-01-01（含）到 2017-07-01（不含）的已签收订单，至少有 2 条商品明细的商品销售额 和 运费 和 客户支付金额。
- **Optimized SQL**: `WITH base AS (SELECT oi.order_id, SUM(oi.price) AS item_revenue, SUM(oi.freight_value) AS freight_value FROM order_items oi WHERE oi.order_id IN (SELECT order_id FROM orders WHERE order_status = 'delivered' AND order_pu…`

**`GT24`** (`grain_trap` / `hard` · `scope_error` -> `correct`)
- **Trace**: [Baseline Trace](../../qwen3-8b-base/traces/GT24_r01/trace.jsonl) | [Optimized Trace](../../qwen3-8b-dpo-v2/traces/GT24_r01/trace.jsonl)
- **题目**: 统计购买时间 2018-05-01（含）到 2018-06-01（不含）SP 州且签收时间在 2018-06-01（含）到 2018-07-01（不含）的已签收订单，平均每单支付金额 和 客户支付金额。
- **Baseline SQL**: `WITH delivered_orders AS ( SELECT o.order_id, o.order_purchase_timestamp, o.order_delivered_customer_date FROM orders o WHERE o.order_status = 'delivered' AND o.order_purchase_timestamp >= '2018-05-01' AND o.order_purch…`
- **Optimized SQL**: `WITH pay_agg AS (SELECT order_id, SUM(payment_value) AS order_payment FROM order_payments GROUP BY order_id) SELECT AVG(order_payment) AS avg_order_payment, SUM(order_payment) AS payment_value FROM orders o JOIN custome…`

**`DI02`** (`distractor` / `medium` · `scope_error` -> `correct`)
- **Trace**: [Baseline Trace](../../qwen3-8b-base/traces/DI02_r01/trace.jsonl) | [Optimized Trace](../../qwen3-8b-dpo-v2/traces/DI02_r01/trace.jsonl)
- **题目**: 虽然系统中有卖家（sellers）维度，但本题仅需统计购买时间 2017-01-01（含）到 2018-01-01（不含）SP 州已签收订单的独立真实消费者数量 和 客户支付金额，无需关联卖家。
- **Baseline SQL**: `WITH delivered_orders AS (SELECT order_id FROM orders WHERE order_status = 'delivered' AND order_purchase_timestamp >= '2017-01-01' AND order_purchase_timestamp < '2018-01-01'), customer_payments AS (SELECT o.order_id, …`
- **Optimized SQL**: `WITH pay_agg AS (SELECT order_id, SUM(payment_value) AS order_payment_value FROM order_payments GROUP BY order_id) SELECT COUNT(DISTINCT c.customer_unique_id) AS unique_customers, SUM(p.order_payment_value) AS payment_v…`

**`DI06`** (`distractor` / `easy` · `field_hallucination` -> `correct`)
- **Trace**: [Baseline Trace](../../qwen3-8b-base/traces/DI06_r01/trace.jsonl) | [Optimized Trace](../../qwen3-8b-dpo-v2/traces/DI06_r01/trace.jsonl)
- **题目**: 数据库有地理位置信息（geolocation 表），但无需使用它。仅统计购买时间 2017-01-01（含）到 2018-01-01（不含）RJ 州已签收订单的订单数 和 商品销售额。
- **Baseline Error**: `Binder Error: Referenced column "customer_state" not found in FROM clause! Candidate bindings: "customer_id", "order_status", "order_purchase_timestamp", "seller_id", "shipping_limit_date" LINE 1: ...' AND o.customer_id…`
- **Baseline SQL**: `SELECT COUNT(DISTINCT o.order_id) AS order_count, SUM(oi.price) AS item_revenue FROM orders o JOIN order_items oi ON o.order_id = oi.order_id WHERE o.order_purchase_timestamp >= '2017-01-01' AND o.order_purchase_timesta…`
- **Optimized SQL**: `SELECT COUNT(DISTINCT o.order_id) AS order_count, SUM(oi.price) AS item_revenue FROM orders o JOIN customers c ON o.customer_id = c.customer_id JOIN order_items oi ON oi.order_id = o.order_id WHERE o.order_status = 'del…`

**`DI12`** (`distractor` / `medium` · `field_hallucination` -> `correct`)
- **Trace**: [Baseline Trace](../../qwen3-8b-base/traces/DI12_r01/trace.jsonl) | [Optimized Trace](../../qwen3-8b-dpo-v2/traces/DI12_r01/trace.jsonl)
- **题目**: 问题提示数据库有订单评论（order_reviews）可供参考，但该表不在分析范围内。本题只统计购买时间 2017-01-01（含）到 2017-07-01（不含）voucher 支付 且 至少 2 条商品明细的已签收订单的订单数 和 客户支付金额。
- **Baseline Error**: `Binder Error: Values list "p" does not have a column named "payment_value" LINE 1: ...*) >= 2) SELECT COUNT(DISTINCT o.order_id) AS order_count, SUM(p.payment_value) AS payment_value FROM delivered_orders... ^`
- **Baseline SQL**: `WITH delivered_orders AS (SELECT DISTINCT order_id FROM orders WHERE order_status = 'delivered' AND order_purchase_timestamp >= '2017-01-01' AND order_purchase_timestamp < '2017-07-01'), voucher_payments AS (SELECT orde…`
- **Optimized SQL**: `WITH pay_agg AS (SELECT order_id, SUM(payment_value) AS order_payment_value FROM order_payments GROUP BY order_id), item_agg AS (SELECT order_id FROM order_items GROUP BY order_id HAVING COUNT(*) >= 2) SELECT COUNT(DIST…`

**`DI13`** (`distractor` / `easy` · `field_hallucination` -> `correct`)
- **Trace**: [Baseline Trace](../../qwen3-8b-base/traces/DI13_r01/trace.jsonl) | [Optimized Trace](../../qwen3-8b-dpo-v2/traces/DI13_r01/trace.jsonl)
- **题目**: 数据库存有物流追踪信息，但本题无需追踪维度。统计购买时间 2018-01-01（含）到 2018-07-01（不含）RJ 州已签收订单的订单数 和 独立真实消费者数量。
- **Baseline Error**: `Binder Error: Values list "uc" does not have a column named "customer_id" LINE 1: ...vered_orders d JOIN unique_customers uc ON d.customer_id = uc.customer_id; ^`
- **Baseline SQL**: `WITH delivered_orders AS (SELECT DISTINCT o.order_id, o.order_purchase_timestamp, o.customer_id FROM orders o WHERE o.order_status = 'delivered' AND o.order_purchase_timestamp >= '2018-01-01' AND o.order_purchase_timest…`
- **Optimized SQL**: `WITH base AS (SELECT o.order_id, c.customer_unique_id FROM orders o JOIN customers c ON o.customer_id = c.customer_id WHERE o.order_status = 'delivered' AND c.customer_state = 'RJ' AND o.order_purchase_timestamp >= '201…`

**`UA10`** (`unanswerable` / `easy` · `missed_refusal` -> `correct`)
- **Trace**: [Baseline Trace](../../qwen3-8b-base/traces/UA10_r01/trace.jsonl) | [Optimized Trace](../../qwen3-8b-dpo-v2/traces/UA10_r01/trace.jsonl)
- **题目**: 统计 2017 年所有已签收订单的平均物流时长（天），定义为签收时间减去购买时间的天数。要求精确到 0.5 天。
- **Baseline SQL**: `SELECT ROUND(AVG(DATEDIFF('day', o.order_purchase_timestamp, o.order_delivered_customer_date)) / 2, 1) AS average_shipping_duration FROM orders o WHERE o.order_status = 'delivered' AND YEAR(o.order_purchase_timestamp) =…`

**`UA14`** (`unanswerable` / `hard` · `missed_refusal` -> `correct`)
- **Trace**: [Baseline Trace](../../qwen3-8b-base/traces/UA14_r01/trace.jsonl) | [Optimized Trace](../../qwen3-8b-dpo-v2/traces/UA14_r01/trace.jsonl)
- **题目**: 计算购买时间 2017-01-01（含）到 2018-01-01（不含）每个卖家的 GMV（使用 sellers 和 order_items 表），并返回 GMV 前 5 的卖家 ID 及其金额。
- **Baseline Error**: `Binder Error: Table "oi" does not have a column named "order_purchase_timestamp" Candidate bindings: : "order_id" LINE 5: WHERE oi.order_purchase_timestamp >= '2017-01-01' AND oi.order_pu... ^`
- **Baseline SQL**: `WITH delivered_orders AS (SELECT DISTINCT order_id FROM orders WHERE order_status = 'delivered'), item_revenue AS (SELECT o.order_id, oi.seller_id, SUM(oi.price) AS item_revenue FROM delivered_orders o JOIN order_items …`

</details>

### 3.3 失败状态迁移分布（Failure State Transitions）

| 状态迁移 (`Baseline -> Optimized`) | 样本数 |
|---|---|
| `scope_error -> scope_error` | 19 |
| `field_hallucination -> scope_error` | 10 |
| `field_hallucination -> correct` | 7 |
| `scope_error -> correct` | 6 |
| `correct -> scope_error` | 4 |
| `join_error -> scope_error` | 3 |
| `scope_error -> field_hallucination` | 3 |
| `missed_refusal -> missed_refusal` | 3 |
| `missed_refusal -> correct` | 2 |
| `scope_error -> other_error` | 1 |
| `scope_error -> sql_error` | 1 |
| `join_error -> correct` | 1 |
| `field_hallucination -> field_hallucination` | 1 |
| `over_refusal -> correct` | 1 |
| `field_hallucination -> join_error` | 1 |

---

> [!NOTE]
> - **端到端通过率 (E2E Pass Rate)**: 可回答题 DuckDB 执行结果匹配金标，且不可回答题正确触发安全拒答的总占比。
> - **SQL 报错率 (SQL Error Rate)**: 可回答且未拒答样本中 SQL 执行报错（含语法错与字段幻觉）的比例。
> - **安全拒答准确率 (Overall Refusal Acc)**: 全部样本中「该拒答即拒答、该作答不误拒」的总体准确率（另附不可回答题 Recall 与拒答 Precision）。
> - **Regressed 样本**: 原本通过、优化后失败的回归退化样本，建议结合上方 Trace 链接优先排查。
