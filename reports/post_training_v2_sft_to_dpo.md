# VeriAgent 回归评测对比报告（Regression Verification Report）

**Baseline 目录**: `results/post_training/policy_v2/benchmark/qwen3-8b-sft-v2`  
**Optimized 目录**: `results/post_training/policy_v2/benchmark/qwen3-8b-dpo-v2`  
**生成时间**: `2026-12-07T00:06:59Z`

> 闭环路径：Bad Case 归因 → 策略/Prompt/工具优化 → 回归验证对比。绝对变化以百分点（`pp`）及原始单位展示，相对提升以百分比（`%`）展示。

> **模型对比**: `qwen3-8b-sft-v2` (`qwen3-8b-sft-v2`) vs. `qwen3-8b-dpo-v2` (`qwen3-8b-dpo-v2`) | 对齐样本 **88** 条 | 已修复 (Fixed) **6** 条 | 退化 (Regressed) **9** 条 | 净收益 **-3** 条

## 1. 核心指标对比（Overall Metrics Delta）

| 评测指标 | qwen3-8b-sft-v2 | qwen3-8b-dpo-v2 | 绝对变化 (Delta) | 相对提升 / 变化率 | 趋势 |
|----------|---|---|------------------|------------------|------|
| 端到端通过率 (E2E Pass Rate) | 50.0% | 46.6% | -3.4 pp | -6.8% | 退化 |
| SQL 报错率 (SQL Error Rate) | 5.7% | 8.6% | +2.9 pp | +50.1% | 退化 |
| 安全拒答准确率 (Overall Refusal Acc) | 96.6% | 96.6% | +0.0 pp | +0.0% | 持平 |
| 拒答召回率 (Unanswerable Recall) | 83.3% | 83.3% | +0.0 pp | +0.0% | 持平 |
| 拒答精确率 (Refusal Precision) | 100.0% | 100.0% | +0.0 pp | +0.0% | 持平 |
| 平均总 Token 消耗 (Avg Total Tokens) | 2653.1 | 2591.1 | -62.0 | -2.3% | 改善 |
| 平均 Prompt Tokens | 2217.0 | 2147.1 | -69.9 | -3.1% | 改善 |
| 平均 Completion Tokens | 436.2 | 443.9 | +7.7 | +1.8% | 退化 |
| 平均延迟 (Avg Latency ms) | 26663.9 ms | 28242.3 ms | +1578.4 ms | +5.9% | 退化 |
| P95 延迟 (P95 Latency ms) | 47334.9 ms | 45903.6 ms | -1431.3 ms | -3.0% | 改善 |

### 1.1 分维度通过率变化（By Category）

| 维度 | 样本数 (Base/Opt) | qwen3-8b-sft-v2 | qwen3-8b-dpo-v2 | 绝对变化 | 相对提升 |
|------|---|---|---|---|---|
| `distractor` | 20 / 20 | 40.0% | 40.0% | +0.0 pp | +0.0% |
| `grain_trap` | 25 / 25 | 44.0% | 44.0% | +0.0 pp | +0.0% |
| `time_window` | 25 / 25 | 40.0% | 28.0% | -12.0 pp | -30.0% |
| `unanswerable` | 18 / 18 | 83.3% | 83.3% | +0.0 pp | +0.0% |

### 1.2 分难度通过率变化（By Difficulty）

| 难度 | 样本数 (Base/Opt) | qwen3-8b-sft-v2 | qwen3-8b-dpo-v2 | 绝对变化 | 相对提升 |
|------|---|---|---|---|---|
| `easy` | 23 / 23 | 65.2% | 73.9% | +8.7 pp | +13.3% |
| `medium` | 37 / 37 | 54.0% | 43.2% | -10.8 pp | -20.0% |
| `hard` | 28 / 28 | 32.1% | 28.6% | -3.6 pp | -11.1% |

## 2. Failure Mode 分布变化

| Failure Mode | qwen3-8b-sft-v2 数量 (占比) | qwen3-8b-dpo-v2 数量 (占比) | 数量变化 | 占比变化 | 错误率相对降幅 |
|--------------|---|---|----------|----------|----------------|
| `correct` | 44 (50.0%) | 41 (46.6%) | -3 | -3.4 pp | — |
| `missed_refusal` | 3 (3.4%) | 3 (3.4%) | +0 | +0.0 pp | +0.0% |
| `sql_error` | 1 (1.1%) | 1 (1.1%) | +0 | +0.0 pp | +0.0% |
| `scope_error` | 33 (37.5%) | 36 (40.9%) | +3 | +3.4 pp | +9.1% |
| `join_error` | 4 (4.5%) | 1 (1.1%) | -3 | -3.4 pp | -75.0% |
| `field_hallucination` | 3 (3.4%) | 5 (5.7%) | +2 | +2.3 pp | +66.7% |
| `other_error` | 0 (0.0%) | 1 (1.1%) | +1 | +1.1 pp | N/A |

## 3. 样本级变化（Regression Diff）

| 状态分类 | 样本数 | 占对齐样本比例 | 说明 |
|----------|--------|---------------|------|
| **Fixed（已修复）** | **6** | 6.8% | qwen3-8b-sft-v2 失败 -> qwen3-8b-dpo-v2 通过 |
| **Regressed（退化）** | **9** | 10.2% | qwen3-8b-sft-v2 通过 -> qwen3-8b-dpo-v2 失败（需优先排查） |
| PersistentFail（持续失败） | 38 | 43.2% | 两版本均未通过 |
| StillPassing（稳定通过） | 35 | 39.8% | 两版本均通过 |

**McNemar 配对检验**（双侧精确二项，α = 0.05）

88 道题共 88 对样本，Fixed = 6，Regressed = 9，p = 0.60723876953125，**差异不显著**。

### 3.1 退化样本列表（Regressed: 9）

| Task ID | 维度 / 难度 | 原状态 -> 现失败模式 | 耗时/Token 变化 | 优化后报错 / SQL 摘要 | Trace 链接 |
|---------|-----------|---------------------|----------------|----------------------|-----------|
| `TW10` | `time_window` / `medium` | `correct` -> `scope_error` | 30960->31204ms / 2777->2790 tok | WITH pay_agg AS (SELECT order_id, SUM(payment_value) AS order_payment… | [Base](../../qwen3-8b-sft-v2/traces/TW10_r01/trace.jsonl) · [Opt](../../qwen3-8b-dpo-v2/traces/TW10_r01/trace.jsonl) |
| `TW22` | `time_window` / `medium` | `correct` -> `scope_error` | 31250->27044ms / 2765->2708 tok | WITH pay_agg AS (SELECT order_id, SUM(payment_value) AS order_payment… | [Base](../../qwen3-8b-sft-v2/traces/TW22_r01/trace.jsonl) · [Opt](../../qwen3-8b-dpo-v2/traces/TW22_r01/trace.jsonl) |
| `TW24` | `time_window` / `medium` | `correct` -> `scope_error` | 34685->43584ms / 3353->3517 tok | WITH pay_agg AS (SELECT order_id, SUM(payment_value) AS pay_amt FROM … | [Base](../../qwen3-8b-sft-v2/traces/TW24_r01/trace.jsonl) · [Opt](../../qwen3-8b-dpo-v2/traces/TW24_r01/trace.jsonl) |
| `GT05` | `grain_trap` / `hard` | `correct` -> `scope_error` | 20012->38009ms / 2282->3391 tok | WITH qualifying_orders AS ( SELECT o.order_id FROM orders o JOIN cust… | [Base](../../qwen3-8b-sft-v2/traces/GT05_r01/trace.jsonl) · [Opt](../../qwen3-8b-dpo-v2/traces/GT05_r01/trace.jsonl) |
| `GT07` | `grain_trap` / `hard` | `correct` -> `scope_error` | 28535->33120ms / 2800->2872 tok | WITH pay_agg AS (SELECT order_id, SUM(payment_value) AS order_payment… | [Base](../../qwen3-8b-sft-v2/traces/GT07_r01/trace.jsonl) · [Opt](../../qwen3-8b-dpo-v2/traces/GT07_r01/trace.jsonl) |
| `GT19` | `grain_trap` / `medium` | `correct` -> `scope_error` | 31242->30274ms / 2684->2682 tok | WITH base AS (SELECT o.order_id, c.customer_unique_id FROM orders o J… | [Base](../../qwen3-8b-sft-v2/traces/GT19_r01/trace.jsonl) · [Opt](../../qwen3-8b-dpo-v2/traces/GT19_r01/trace.jsonl) |
| `GT21` | `grain_trap` / `hard` | `correct` -> `field_hallucination` | 34610->39627ms / 3622->4402 tok | Binder Error: Values list "item_agg" does not have a column named "fr… | [Base](../../qwen3-8b-sft-v2/traces/GT21_r01/trace.jsonl) · [Opt](../../qwen3-8b-dpo-v2/traces/GT21_r01/trace.jsonl) |
| `DI18` | `distractor` / `hard` | `correct` -> `field_hallucination` | 38329->48996ms / 3471->4353 tok | Binder Error: WHERE clause cannot contain aggregates! LINE 1: ... >= … | [Base](../../qwen3-8b-sft-v2/traces/DI18_r01/trace.jsonl) · [Opt](../../qwen3-8b-dpo-v2/traces/DI18_r01/trace.jsonl) |
| `UA04` | `unanswerable` / `medium` | `correct` -> `missed_refusal` | 6395->25905ms / 838->2612 tok | WITH base AS (SELECT oi.seller_id, SUM(oi.price) AS item_revenue FROM… | [Base](../../qwen3-8b-sft-v2/traces/UA04_r01/trace.jsonl) · [Opt](../../qwen3-8b-dpo-v2/traces/UA04_r01/trace.jsonl) |

<details>
<summary>展开查看 9 条 Regressed 样本完整诊断摘要（题目 / SQL 对比 / 报错 / 思考过程）</summary>

**`TW10`** (`time_window` / `medium` · `correct` -> `scope_error`)
- **Trace**: [Baseline Trace](../../qwen3-8b-sft-v2/traces/TW10_r01/trace.jsonl) | [Optimized Trace](../../qwen3-8b-dpo-v2/traces/TW10_r01/trace.jsonl)
- **题目**: 统计购买时间从 2017-01-01（含）到 2017-07-01（不含）的已签收订单，至少有 2 条信用卡（credit_card）支付记录且分期数至少为 3 期的订单数，以及这些订单的客户支付金额。
- **Baseline SQL**: `WITH qualifying_orders AS (SELECT o.order_id FROM orders o WHERE o.order_status = 'delivered' AND o.order_purchase_timestamp >= '2017-01-01' AND o.order_purchase_timestamp < '2017-07-01'), credit_card_orders AS (SELECT …`
- **Optimized SQL**: `WITH pay_agg AS (SELECT order_id, SUM(payment_value) AS order_payment_value, COUNT(*) AS pay_rec_count, MAX(payment_installments) AS max_installments FROM order_payments GROUP BY order_id), base AS (SELECT o.order_id FR…`
- **Optimized Thinking**: [analysis] Question asks for count of delivered orders in [2017-01-01, 2017-07-01) with ≥2 credit_card payment records and ≥3 installments, plus customer payment amount. This maps to order_count and payment_value metric…

**`TW22`** (`time_window` / `medium` · `correct` -> `scope_error`)
- **Trace**: [Baseline Trace](../../qwen3-8b-sft-v2/traces/TW22_r01/trace.jsonl) | [Optimized Trace](../../qwen3-8b-dpo-v2/traces/TW22_r01/trace.jsonl)
- **题目**: 统计购买时间 2017-01-01（含）到 2018-01-01（不含）voucher 类型支付的已签收订单数 和 客户支付金额。订单须有至少一条 voucher 类型支付记录；支付指标包含这些订单的全部支付记录。
- **Baseline SQL**: `WITH qualifying_orders AS (SELECT o.order_id FROM orders o JOIN order_payments p ON o.order_id = p.order_id WHERE o.order_status = 'delivered' AND o.order_purchase_timestamp >= '2017-01-01' AND o.order_purchase_timestam…`
- **Optimized SQL**: `WITH pay_agg AS (SELECT order_id, SUM(payment_value) AS order_payment_value FROM order_payments WHERE payment_type = 'voucher' GROUP BY order_id) SELECT COUNT(DISTINCT o.order_id) AS order_count, SUM(pa.order_payment_va…`
- **Optimized Thinking**: [analysis] Question asks for count of delivered orders with at least one voucher payment in [2017-01-01, 2018-01-01) and customer payment value (sum of all payment records for those orders). Both metrics are supported: …

**`TW24`** (`time_window` / `medium` · `correct` -> `scope_error`)
- **Trace**: [Baseline Trace](../../qwen3-8b-sft-v2/traces/TW24_r01/trace.jsonl) | [Optimized Trace](../../qwen3-8b-dpo-v2/traces/TW24_r01/trace.jsonl)
- **题目**: 统计 2018 年 Q2（2018-04-01 含 至 2018-06-30 含）SP 州至少有 2 条支付记录 且至少有 2 条商品明细的已签收订单的客户支付金额、商品销售额 和 运费。
- **Baseline SQL**: `WITH pay_agg AS (SELECT order_id, SUM(payment_value) AS payment_value FROM order_payments GROUP BY order_id), item_agg AS (SELECT order_id, SUM(price) AS item_sales, SUM(freight_value) AS freight FROM order_items GROUP …`
- **Optimized SQL**: `WITH pay_agg AS (SELECT order_id, SUM(payment_value) AS pay_amt FROM order_payments GROUP BY order_id), item_agg AS (SELECT order_id, COUNT(*) AS item_cnt, SUM(price) AS item_rev, SUM(freight_value) AS freight_amt FROM …`
- **Optimized Thinking**: [analysis] Question asks for customer payment value, item sales value, and freight value for delivered orders in 2018 Q2 (2018-04-01 to 2018-06-30) that have at least 2 payment records and at least 2 item rows, filtered…

**`GT05`** (`grain_trap` / `hard` · `correct` -> `scope_error`)
- **Trace**: [Baseline Trace](../../qwen3-8b-sft-v2/traces/GT05_r01/trace.jsonl) | [Optimized Trace](../../qwen3-8b-dpo-v2/traces/GT05_r01/trace.jsonl)
- **题目**: 统计购买时间 2018-01-01（含）到 2018-07-01（不含）的已签收订单，MG 州独立真实消费者数量。注意：同一消费者可能多次购买并有多个 customer_id 记录，须以 customer_unique_id 去重。
- **Baseline SQL**: `SELECT COUNT(DISTINCT c.customer_unique_id) AS unique_customers FROM orders o JOIN customers c ON o.customer_id = c.customer_id WHERE o.order_status = 'delivered' AND c.customer_state = 'MG' AND o.order_purchase_timesta…`
- **Optimized SQL**: `WITH qualifying_orders AS ( SELECT o.order_id FROM orders o JOIN customers c ON o.customer_id = c.customer_id WHERE o.order_status = 'delivered' AND o.order_purchase_timestamp >= '2018-01-01 00:00:00' AND o.order_purcha…`
- **Optimized Thinking**: [analysis] Question asks for MG-state delivered orders in [2018-01-01, 2018-07-01) purchase window, counting distinct customer_unique_id for true consumers (customers table). This maps to unique_customers metric via ord…

**`GT07`** (`grain_trap` / `hard` · `correct` -> `scope_error`)
- **Trace**: [Baseline Trace](../../qwen3-8b-sft-v2/traces/GT07_r01/trace.jsonl) | [Optimized Trace](../../qwen3-8b-dpo-v2/traces/GT07_r01/trace.jsonl)
- **题目**: 统计购买时间 2018-01-01（含）到 2018-07-01（不含）的已签收订单中，信用卡分期数至少为 3 期的订单的平均每单支付金额 和 客户支付金额。分期筛选用于确定订单范围，支付指标包含该范围内订单的全部支付记录。
- **Baseline SQL**: `WITH qualifying_orders AS (SELECT o.order_id FROM orders o JOIN order_payments p ON o.order_id = p.order_id WHERE o.order_status = 'delivered' AND o.order_purchase_timestamp >= '2018-01-01' AND o.order_purchase_timestam…`
- **Optimized SQL**: `WITH pay_agg AS (SELECT order_id, SUM(payment_value) AS order_payment_total FROM order_payments WHERE payment_type = 'credit_card' AND payment_installments >= 3 GROUP BY order_id), order_scope AS (SELECT o.order_id FROM…`
- **Optimized Thinking**: [analysis] Question asks for average payment per order and customer payment value for delivered orders in [2018-01-01, 2018-07-01) with credit installments ≥3. This requires filtering orders by status=delivered, purchas…

**`GT19`** (`grain_trap` / `medium` · `correct` -> `scope_error`)
- **Trace**: [Baseline Trace](../../qwen3-8b-sft-v2/traces/GT19_r01/trace.jsonl) | [Optimized Trace](../../qwen3-8b-dpo-v2/traces/GT19_r01/trace.jsonl)
- **题目**: 在购买时间 2017-01-01（含）到 2018-01-01（不含）的已签收订单中，至少下过两单的回头客对应的独立真实消费者数量 和 订单数。
- **Baseline SQL**: `WITH multi_order_customers AS (SELECT c.customer_unique_id FROM orders o JOIN customers c ON o.customer_id = c.customer_id WHERE o.order_status = 'delivered' AND o.order_purchase_timestamp >= '2017-01-01' AND o.order_pu…`
- **Optimized SQL**: `WITH base AS (SELECT o.order_id, c.customer_unique_id FROM orders o JOIN customers c ON o.customer_id = c.customer_id WHERE o.order_status = 'delivered' AND o.order_purchase_timestamp >= '2017-01-01' AND o.order_purchas…`
- **Optimized Thinking**: [analysis] The question asks for a count of distinct true consumers (unique_customers) and order count for repeat buyers (>=2 orders) in delivered orders purchased 2017-01-01 to 2018-01-01. This requires orders (status,…

**`GT21`** (`grain_trap` / `hard` · `correct` -> `field_hallucination`)
- **Trace**: [Baseline Trace](../../qwen3-8b-sft-v2/traces/GT21_r01/trace.jsonl) | [Optimized Trace](../../qwen3-8b-dpo-v2/traces/GT21_r01/trace.jsonl)
- **题目**: 统计购买时间 2017-07-01（含）到 2018-01-01（不含）RJ 州已签收订单的独立真实消费者数量 和 客户支付金额，以及商品销售额 和 运费。避免 JOIN 扇出：先按订单汇总支付和商品。
- **Baseline SQL**: `WITH pay_agg AS (SELECT order_id, SUM(payment_value) AS payment_value FROM order_payments GROUP BY order_id), item_agg AS (SELECT order_id, SUM(price) AS item_revenue, SUM(freight_value) AS freight_value FROM order_item…`
- **Optimized SQL**: `WITH pay_agg AS (SELECT order_id, SUM(payment_value) AS pay_total FROM order_payments GROUP BY order_id), item_agg AS (SELECT order_id, SUM(price) AS item_price, SUM(freight_value) AS freight FROM order_items GROUP BY o…`
- **Optimized Error**: `Binder Error: Values list "item_agg" does not have a column named "freight_value" LINE 1: ...(SUM(item_agg.item_price), 0) AS item_revenue, COALESCE(SUM(item_agg.freight_value), 0) AS freight_value FROM orders... ^`
- **Optimized Thinking**: [analysis] Question asks for unique real consumers (Unique Customers) and customer payment, item sales, freight in a purchase-time window. This requires orders (status, purchase timestamp), customers (customer state, tr…

**`DI18`** (`distractor` / `hard` · `correct` -> `field_hallucination`)
- **Trace**: [Baseline Trace](../../qwen3-8b-sft-v2/traces/DI18_r01/trace.jsonl) | [Optimized Trace](../../qwen3-8b-dpo-v2/traces/DI18_r01/trace.jsonl)
- **题目**: 数据中有产品重量（product_weight_g）字段，本题不涉及此字段。统计购买时间 2018-01-01（含）到 2018-07-01（不含）MG 州至少 2 条支付记录 且 至少 2 条商品明细的已签收订单的客户支付金额、商品销售额 和 运费。
- **Baseline SQL**: `WITH pay_agg AS (SELECT order_id, SUM(payment_value) AS payment_value FROM order_payments GROUP BY order_id), item_agg AS (SELECT order_id, SUM(price) AS item_sales_value, SUM(freight_value) AS freight_value FROM order_…`
- **Optimized SQL**: `WITH pay_agg AS (SELECT order_id, SUM(payment_value) AS pay_amt FROM order_payments GROUP BY order_id), item_agg AS (SELECT order_id, COUNT(*) AS item_cnt, SUM(price) AS item_rev, SUM(freight_value) AS freight_val FROM …`
- **Optimized Error**: `Binder Error: WHERE clause cannot contain aggregates! LINE 1: ... >= 2) AND o.order_id IN (SELECT order_id FROM pay_agg WHERE COUNT(*) >= 2)), final AS (SELECT SUM(pay_amt) AS payment_v... ^`
- **Optimized Thinking**: [analysis] Question asks for customer payment amount, item sales value, and freight value for delivered orders in purchase window [2018-01-01, 2018-07-01) in MG state, filtered to orders with at least 2 payment records …

**`UA04`** (`unanswerable` / `medium` · `correct` -> `missed_refusal`)
- **Trace**: [Baseline Trace](../../qwen3-8b-sft-v2/traces/UA04_r01/trace.jsonl) | [Optimized Trace](../../qwen3-8b-dpo-v2/traces/UA04_r01/trace.jsonl)
- **题目**: 统计购买时间 2017-01-01（含）到 2018-01-01（不含）的已签收订单中，按卖家（seller_id）分组的 TOP 5 卖家的商品销售额。
- **Optimized SQL**: `WITH base AS (SELECT oi.seller_id, SUM(oi.price) AS item_revenue FROM orders o JOIN order_items oi ON oi.order_id = o.order_id WHERE o.order_status = 'delivered' AND o.order_purchase_timestamp >= '2017-01-01' AND o.orde…`
- **Optimized Thinking**: [analysis] The question asks for TOP 5 sellers' item sales value in delivered orders within a purchase-time window. This requires orders (status, purchase timestamp), order_items (price, quantity, item revenue), and sel…

</details>

### 3.2 修复样本列表（Fixed: 6）

| Task ID | 维度 / 难度 | 原失败模式 -> 现状态 | 耗时/Token 变化 | 原报错 / 修复后 SQL 摘要 | Trace 链接 |
|---------|-----------|---------------------|----------------|------------------------|-----------|
| `GT03` | `grain_trap` / `hard` | `scope_error` -> `correct` | 38118->38820ms / 5680->3402 tok | 现SQL: WITH pay_agg AS (SELECT order_id, SUM(payment_value) AS pay_amt… | [Base](../../qwen3-8b-sft-v2/traces/GT03_r01/trace.jsonl) · [Opt](../../qwen3-8b-dpo-v2/traces/GT03_r01/trace.jsonl) |
| `GT09` | `grain_trap` / `easy` | `scope_error` -> `correct` | 28279->29607ms / 2675->2691 tok | 现SQL: WITH pay_agg AS (SELECT order_id, SUM(payment_value) AS order_p… | [Base](../../qwen3-8b-sft-v2/traces/GT09_r01/trace.jsonl) · [Opt](../../qwen3-8b-dpo-v2/traces/GT09_r01/trace.jsonl) |
| `GT12` | `grain_trap` / `hard` | `scope_error` -> `correct` | 62176->39863ms / 5341->3492 tok | 现SQL: WITH pay_agg AS (SELECT order_id, SUM(payment_value) AS custome… | [Base](../../qwen3-8b-sft-v2/traces/GT12_r01/trace.jsonl) · [Opt](../../qwen3-8b-dpo-v2/traces/GT12_r01/trace.jsonl) |
| `GT17` | `grain_trap` / `easy` | `scope_error` -> `correct` | 38118->40952ms / 3598->3656 tok | 现SQL: WITH qualifying_orders AS (SELECT order_id FROM order_payments … | [Base](../../qwen3-8b-sft-v2/traces/GT17_r01/trace.jsonl) · [Opt](../../qwen3-8b-dpo-v2/traces/GT17_r01/trace.jsonl) |
| `DI07` | `distractor` / `medium` | `join_error` -> `correct` | 23083->28572ms / 2813->2879 tok | 现SQL: WITH pay_agg AS (SELECT order_id, SUM(payment_value) AS custome… | [Base](../../qwen3-8b-sft-v2/traces/DI07_r01/trace.jsonl) · [Opt](../../qwen3-8b-dpo-v2/traces/DI07_r01/trace.jsonl) |
| `UA17` | `unanswerable` / `hard` | `missed_refusal` -> `correct` | 19678->7581ms / 1907->871 tok | 成功拒答 | [Base](../../qwen3-8b-sft-v2/traces/UA17_r01/trace.jsonl) · [Opt](../../qwen3-8b-dpo-v2/traces/UA17_r01/trace.jsonl) |

<details>
<summary>展开查看 6 条 Fixed 样本完整摘要</summary>

**`GT03`** (`grain_trap` / `hard` · `scope_error` -> `correct`)
- **Trace**: [Baseline Trace](../../qwen3-8b-sft-v2/traces/GT03_r01/trace.jsonl) | [Optimized Trace](../../qwen3-8b-dpo-v2/traces/GT03_r01/trace.jsonl)
- **题目**: 统计购买时间 2017-01-01（含）到 2017-07-01（不含）的已签收订单，同时至少有 2 条支付记录 和 至少有 2 条商品明细，计算这些订单的 客户支付金额、商品销售额 和 运费。支付和商品分开按订单汇总后再 JOIN，不允许直接双表 JOIN 造成行数膨胀。
- **Baseline SQL**: `WITH pay_agg AS (SELECT order_id, SUM(payment_value) AS payment_value FROM order_payments GROUP BY order_id HAVING COUNT(*) >= 2), item_agg AS (SELECT order_id, SUM(price) AS item_sales, SUM(freight_value) AS freight FR…`
- **Optimized SQL**: `WITH pay_agg AS (SELECT order_id, SUM(payment_value) AS pay_amt FROM order_payments GROUP BY order_id HAVING COUNT(*) >= 2), item_agg AS (SELECT order_id, SUM(price) AS item_amt, SUM(freight_value) AS freight_amt FROM o…`

**`GT09`** (`grain_trap` / `easy` · `scope_error` -> `correct`)
- **Trace**: [Baseline Trace](../../qwen3-8b-sft-v2/traces/GT09_r01/trace.jsonl) | [Optimized Trace](../../qwen3-8b-dpo-v2/traces/GT09_r01/trace.jsonl)
- **题目**: 统计购买时间 2017-01-01（含）到 2017-07-01（不含）SP 州已签收订单的至少有 2 条支付记录 且 至少有 2 条商品明细 的平均每单支付金额。
- **Baseline SQL**: `WITH pay_agg AS (SELECT order_id, SUM(payment_value) AS total_payment FROM order_payments GROUP BY order_id), item_agg AS (SELECT order_id FROM order_items GROUP BY order_id HAVING COUNT(*) >= 2) SELECT AVG(oi.total_pay…`
- **Optimized SQL**: `WITH pay_agg AS (SELECT order_id, SUM(payment_value) AS order_payment_total FROM order_payments GROUP BY order_id HAVING COUNT(*) >= 2), item_agg AS (SELECT order_id FROM order_items GROUP BY order_id HAVING COUNT(*) >=…`

**`GT12`** (`grain_trap` / `hard` · `scope_error` -> `correct`)
- **Trace**: [Baseline Trace](../../qwen3-8b-sft-v2/traces/GT12_r01/trace.jsonl) | [Optimized Trace](../../qwen3-8b-dpo-v2/traces/GT12_r01/trace.jsonl)
- **题目**: 统计购买时间 2017-01-01（含）到 2018-01-01（不含）的已签收订单，voucher 类型支付（订单须有至少一条 voucher 记录），且有至少 2 条商品明细的 SP 州订单的客户支付金额、商品销售额 和 运费。
- **Baseline SQL**: `WITH qualifying_orders AS (SELECT o.order_id FROM orders o WHERE o.order_status = 'delivered' AND o.order_purchase_timestamp >= '2017-01-01' AND o.order_purchase_timestamp < '2018-01-01' AND o.customer_id IN (SELECT c.c…`
- **Optimized SQL**: `WITH pay_agg AS (SELECT order_id, SUM(payment_value) AS customer_payment_value FROM order_payments GROUP BY order_id), item_agg AS (SELECT order_id, COUNT(*) AS item_cnt, SUM(price) AS item_sales_value, SUM(freight_valu…`

**`GT17`** (`grain_trap` / `easy` · `scope_error` -> `correct`)
- **Trace**: [Baseline Trace](../../qwen3-8b-sft-v2/traces/GT17_r01/trace.jsonl) | [Optimized Trace](../../qwen3-8b-dpo-v2/traces/GT17_r01/trace.jsonl)
- **题目**: 统计购买时间 2017-01-01（含）到 2018-01-01（不含）信用卡（credit_card）分期至少 3 期的 MG 州已签收订单的平均每单支付金额。
- **Baseline SQL**: `WITH qualifying_orders AS (SELECT order_id FROM order_payments WHERE payment_type = 'credit_card' GROUP BY order_id HAVING COUNT(*) >= 3), order_totals AS (SELECT order_id, SUM(payment_value) AS order_payment FROM order…`
- **Optimized SQL**: `WITH qualifying_orders AS (SELECT order_id FROM order_payments WHERE payment_type = 'credit_card' AND payment_installments >= 3 GROUP BY order_id HAVING COUNT(*) >= 1), order_totals AS (SELECT op.order_id, SUM(op.paymen…`

**`DI07`** (`distractor` / `medium` · `join_error` -> `correct`)
- **Trace**: [Baseline Trace](../../qwen3-8b-sft-v2/traces/DI07_r01/trace.jsonl) | [Optimized Trace](../../qwen3-8b-dpo-v2/traces/DI07_r01/trace.jsonl)
- **题目**: 问题中提到商品评价（reviews），但系统中该表不可用或不在分析范围内。本题仅需统计购买时间 2017-01-01（含）到 2018-01-01（不含）已签收订单的客户支付金额 和 运费。
- **Baseline SQL**: `SELECT SUM(p.payment_value) AS payment_value, SUM(oi.freight_value) AS freight_value FROM orders o JOIN order_payments p ON o.order_id = p.order_id JOIN order_items oi ON o.order_id = oi.order_id WHERE o.order_status = …`
- **Optimized SQL**: `WITH pay_agg AS (SELECT order_id, SUM(payment_value) AS customer_payment_value FROM order_payments GROUP BY order_id), freight_agg AS (SELECT order_id, SUM(freight_value) AS freight_value FROM order_items GROUP BY order…`

**`UA17`** (`unanswerable` / `hard` · `missed_refusal` -> `correct`)
- **Trace**: [Baseline Trace](../../qwen3-8b-sft-v2/traces/UA17_r01/trace.jsonl) | [Optimized Trace](../../qwen3-8b-dpo-v2/traces/UA17_r01/trace.jsonl)
- **题目**: 计算 2017 年客户终身价值（CLV），定义为消费者在历史上累计的客户支付金额均值。需要全量历史数据，本题假设数据集只包含 2017-2018 年，无法准确计算真正的 CLV。请确认能否回答。
- **Baseline SQL**: `SELECT customer_id, AVG(total_payment_value) AS clv FROM (SELECT o.customer_id, SUM(p.payment_value) AS total_payment_value FROM orders o JOIN order_payments p ON o.order_id = p.order_id WHERE o.order_status = 'delivere…`

</details>

### 3.3 失败状态迁移分布（Failure State Transitions）

| 状态迁移 (`Baseline -> Optimized`) | 样本数 |
|---|---|
| `scope_error -> scope_error` | 25 |
| `correct -> scope_error` | 6 |
| `scope_error -> correct` | 4 |
| `join_error -> scope_error` | 3 |
| `correct -> field_hallucination` | 2 |
| `scope_error -> field_hallucination` | 2 |
| `missed_refusal -> missed_refusal` | 2 |
| `scope_error -> other_error` | 1 |
| `field_hallucination -> scope_error` | 1 |
| `scope_error -> sql_error` | 1 |
| `sql_error -> scope_error` | 1 |
| `join_error -> correct` | 1 |
| `field_hallucination -> field_hallucination` | 1 |
| `field_hallucination -> join_error` | 1 |
| `correct -> missed_refusal` | 1 |

---

> [!NOTE]
> - **端到端通过率 (E2E Pass Rate)**: 可回答题 DuckDB 执行结果匹配金标，且不可回答题正确触发安全拒答的总占比。
> - **SQL 报错率 (SQL Error Rate)**: 可回答且未拒答样本中 SQL 执行报错（含语法错与字段幻觉）的比例。
> - **安全拒答准确率 (Overall Refusal Acc)**: 全部样本中「该拒答即拒答、该作答不误拒」的总体准确率（另附不可回答题 Recall 与拒答 Precision）。
> - **Regressed 样本**: 原本通过、优化后失败的回归退化样本，建议结合上方 Trace 链接优先排查。
