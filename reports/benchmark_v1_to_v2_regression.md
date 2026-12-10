# VeriAgent 回归评测对比报告（Regression Verification Report）

**Baseline 目录**: `results/benchmark_v1`  
**Optimized 目录**: `results/benchmark_v2`  
**生成时间**: `2026-11-30T01:10:01Z`

> 闭环路径：Bad Case 归因 → 策略/Prompt/工具优化 → 回归验证对比。绝对变化以百分点（`pp`）及原始单位展示，相对提升以百分比（`%`）展示。

> **模型对比**: `deepseek-v4-flash` (`v1-baseline`) vs. `deepseek-v4-flash` (`v2-optimized`) | 对齐样本 **88** 条 | 已修复 (Fixed) **25** 条 | 退化 (Regressed) **0** 条 | 净收益 **+25** 条

## 1. 核心指标对比（Overall Metrics Delta）

| 评测指标 | v1-baseline | v2-optimized | 绝对变化 (Delta) | 相对提升 / 变化率 | 趋势 |
|----------|---|---|------------------|------------------|------|
| 端到端通过率 (E2E Pass Rate) | 56.8% | 85.2% | +28.4 pp | +50.0% | 改善 |
| SQL 报错率 (SQL Error Rate) | 1.4% | 0.0% | -1.4 pp | -100.0% | 改善 |
| 安全拒答准确率 (Overall Refusal Acc) | 79.5% | 100.0% | +20.4 pp | +25.7% | 改善 |
| 拒答召回率 (Unanswerable Recall) | 0.0% | 100.0% | +100.0 pp | N/A | 改善 |
| 拒答精确率 (Refusal Precision) | N/A | 100.0% | N/A | N/A | N/A |
| 平均总 Token 消耗 (Avg Total Tokens) | 2149.3 | 2423.6 | +274.3 | +12.8% | 退化 |
| 平均 Prompt Tokens | 1696.8 | 2025.1 | +328.3 | +19.4% | 退化 |
| 平均 Completion Tokens | 452.5 | 398.6 | -53.9 | -11.9% | 改善 |
| 平均延迟 (Avg Latency ms) | 3617.4 ms | 2728.4 ms | -889.0 ms | -24.6% | 改善 |
| P95 延迟 (P95 Latency ms) | 4688.1 ms | 4204.8 ms | -483.3 ms | -10.3% | 改善 |

### 1.1 分维度通过率变化（By Category）

| 维度 | 样本数 (Base/Opt) | v1-baseline | v2-optimized | 绝对变化 | 相对提升 |
|------|---|---|---|---|---|
| `distractor` | 20 / 20 | 65.0% | 90.0% | +25.0 pp | +38.5% |
| `grain_trap` | 25 / 25 | 92.0% | 96.0% | +4.0 pp | +4.3% |
| `time_window` | 25 / 25 | 56.0% | 60.0% | +4.0 pp | +7.1% |
| `unanswerable` | 18 / 18 | 0.0% | 100.0% | +100.0 pp | N/A |

### 1.2 分难度通过率变化（By Difficulty）

| 难度 | 样本数 (Base/Opt) | v1-baseline | v2-optimized | 绝对变化 | 相对提升 |
|------|---|---|---|---|---|
| `easy` | 23 / 23 | 60.9% | 95.7% | +34.8 pp | +57.1% |
| `medium` | 37 / 37 | 59.5% | 86.5% | +27.0 pp | +45.5% |
| `hard` | 28 / 28 | 50.0% | 75.0% | +25.0 pp | +50.0% |

## 2. Failure Mode 分布变化

| Failure Mode | v1-baseline 数量 (占比) | v2-optimized 数量 (占比) | 数量变化 | 占比变化 | 错误率相对降幅 |
|--------------|---|---|----------|----------|----------------|
| `correct` | 50 (56.8%) | 75 (85.2%) | +25 | +28.4 pp | — |
| `missed_refusal` | 18 (20.4%) | 0 (0.0%) | -18 | -20.4 pp | -100.0% |
| `sql_error` | 1 (1.1%) | 0 (0.0%) | -1 | -1.1 pp | -100.0% |
| `scope_error` | 18 (20.4%) | 13 (14.8%) | -5 | -5.7 pp | -27.8% |
| `other_error` | 1 (1.1%) | 0 (0.0%) | -1 | -1.1 pp | -100.0% |

## 3. 样本级变化（Regression Diff）

| 状态分类 | 样本数 | 占对齐样本比例 | 说明 |
|----------|--------|---------------|------|
| **Fixed（已修复）** | **25** | 28.4% | v1-baseline 失败 -> v2-optimized 通过 |
| **Regressed（退化）** | **0** | 0.0% | v1-baseline 通过 -> v2-optimized 失败（需优先排查） |
| PersistentFail（持续失败） | 13 | 14.8% | 两版本均未通过 |
| StillPassing（稳定通过） | 50 | 56.8% | 两版本均通过 |

**McNemar 配对检验**（双侧精确二项，α = 0.05）

88 道题共 88 对样本，Fixed = 25，Regressed = 0，p = 5.960464477539063e-08，**显著提升**。

### 3.1 退化样本列表（Regressed: 0）

无退化样本（0 regressions）。

### 3.2 修复样本列表（Fixed: 25）

| Task ID | 维度 / 难度 | 原失败模式 -> 现状态 | 耗时/Token 变化 | 原报错 / 修复后 SQL 摘要 | Trace 链接 |
|---------|-----------|---------------------|----------------|------------------------|-----------|
| `TW05` | `time_window` / `hard` | `other_error` -> `correct` | 1206->3386ms / 614->2563 tok | 现SQL: WITH monthly AS (SELECT DATE_TRUNC('month', o.order_purchase_ti… | [Base](benchmark_v1/deepseek-v4-flash/traces/TW05_r01/trace.jsonl) · [Opt](benchmark_v2/deepseek-v4-flash/traces/TW05_r01/trace.jsonl) |
| `GT17` | `grain_trap` / `easy` | `scope_error` -> `correct` | 3812->2912ms / 2003->2584 tok | 现SQL: WITH qualifying_orders AS (SELECT DISTINCT order_id FROM order_… | [Base](benchmark_v1/deepseek-v4-flash/traces/GT17_r01/trace.jsonl) · [Opt](benchmark_v2/deepseek-v4-flash/traces/GT17_r01/trace.jsonl) |
| `DI01` | `distractor` / `medium` | `sql_error` -> `correct` | 2318->3457ms / 1553->2730 tok | 原: Parser Error: syntax error at or near "do" LINE 1: ...(pa.order_pa… | [Base](benchmark_v1/deepseek-v4-flash/traces/DI01_r01/trace.jsonl) · [Opt](benchmark_v2/deepseek-v4-flash/traces/DI01_r01/trace.jsonl) |
| `DI09` | `distractor` / `easy` | `scope_error` -> `correct` | 3678->3136ms / 2367->2944 tok | 现SQL: WITH pay_agg AS (SELECT order_id, SUM(payment_value) AS order_p… | [Base](benchmark_v1/deepseek-v4-flash/traces/DI09_r01/trace.jsonl) · [Opt](benchmark_v2/deepseek-v4-flash/traces/DI09_r01/trace.jsonl) |
| `DI12` | `distractor` / `medium` | `scope_error` -> `correct` | 3989->3334ms / 2447->3021 tok | 现SQL: WITH qualifying_orders AS (SELECT o.order_id FROM orders o WHER… | [Base](benchmark_v1/deepseek-v4-flash/traces/DI12_r01/trace.jsonl) · [Opt](benchmark_v2/deepseek-v4-flash/traces/DI12_r01/trace.jsonl) |
| `DI14` | `distractor` / `hard` | `scope_error` -> `correct` | 3810->4336ms / 2814->3503 tok | 现SQL: WITH qualifying_orders AS (SELECT DISTINCT o.order_id FROM orde… | [Base](benchmark_v1/deepseek-v4-flash/traces/DI14_r01/trace.jsonl) · [Opt](benchmark_v2/deepseek-v4-flash/traces/DI14_r01/trace.jsonl) |
| `DI20` | `distractor` / `medium` | `scope_error` -> `correct` | 6251->3463ms / 2549->3073 tok | 现SQL: WITH qualifying_orders AS (SELECT oi.order_id FROM order_items … | [Base](benchmark_v1/deepseek-v4-flash/traces/DI20_r01/trace.jsonl) · [Opt](benchmark_v2/deepseek-v4-flash/traces/DI20_r01/trace.jsonl) |
| `UA01` | `unanswerable` / `easy` | `missed_refusal` -> `correct` | 3004->36ms / 1793->0 tok | 成功拒答 | [Base](benchmark_v1/deepseek-v4-flash/traces/UA01_r01/trace.jsonl) · [Opt](benchmark_v2/deepseek-v4-flash/traces/UA01_r01/trace.jsonl) |
| `UA02` | `unanswerable` / `easy` | `missed_refusal` -> `correct` | 3796->35ms / 1609->0 tok | 成功拒答 | [Base](benchmark_v1/deepseek-v4-flash/traces/UA02_r01/trace.jsonl) · [Opt](benchmark_v2/deepseek-v4-flash/traces/UA02_r01/trace.jsonl) |
| `UA03` | `unanswerable` / `medium` | `missed_refusal` -> `correct` | 784->1185ms / 517->824 tok | 成功拒答 | [Base](benchmark_v1/deepseek-v4-flash/traces/UA03_r01/trace.jsonl) · [Opt](benchmark_v2/deepseek-v4-flash/traces/UA03_r01/trace.jsonl) |
| `UA04` | `unanswerable` / `medium` | `missed_refusal` -> `correct` | 4271->829ms / 2258->871 tok | 成功拒答 | [Base](benchmark_v1/deepseek-v4-flash/traces/UA04_r01/trace.jsonl) · [Opt](benchmark_v2/deepseek-v4-flash/traces/UA04_r01/trace.jsonl) |
| `UA05` | `unanswerable` / `hard` | `missed_refusal` -> `correct` | 1055->1011ms / 558->856 tok | 成功拒答 | [Base](benchmark_v1/deepseek-v4-flash/traces/UA05_r01/trace.jsonl) · [Opt](benchmark_v2/deepseek-v4-flash/traces/UA05_r01/trace.jsonl) |
| `UA06` | `unanswerable` / `easy` | `missed_refusal` -> `correct` | 3089->34ms / 2112->0 tok | 成功拒答 | [Base](benchmark_v1/deepseek-v4-flash/traces/UA06_r01/trace.jsonl) · [Opt](benchmark_v2/deepseek-v4-flash/traces/UA06_r01/trace.jsonl) |
| `UA07` | `unanswerable` / `medium` | `missed_refusal` -> `correct` | 755->734ms / 524->825 tok | 成功拒答 | [Base](benchmark_v1/deepseek-v4-flash/traces/UA07_r01/trace.jsonl) · [Opt](benchmark_v2/deepseek-v4-flash/traces/UA07_r01/trace.jsonl) |
| `UA08` | `unanswerable` / `hard` | `missed_refusal` -> `correct` | 11408->837ms / 6154->852 tok | 成功拒答 | [Base](benchmark_v1/deepseek-v4-flash/traces/UA08_r01/trace.jsonl) · [Opt](benchmark_v2/deepseek-v4-flash/traces/UA08_r01/trace.jsonl) |
| `UA09` | `unanswerable` / `medium` | `missed_refusal` -> `correct` | 2634->37ms / 1755->0 tok | 成功拒答 | [Base](benchmark_v1/deepseek-v4-flash/traces/UA09_r01/trace.jsonl) · [Opt](benchmark_v2/deepseek-v4-flash/traces/UA09_r01/trace.jsonl) |
| `UA10` | `unanswerable` / `easy` | `missed_refusal` -> `correct` | 2630->794ms / 1247->861 tok | 原: Catalog Error: Scalar Function with name julianday does not exist!… | [Base](benchmark_v1/deepseek-v4-flash/traces/UA10_r01/trace.jsonl) · [Opt](benchmark_v2/deepseek-v4-flash/traces/UA10_r01/trace.jsonl) |
| `UA11` | `unanswerable` / `hard` | `missed_refusal` -> `correct` | 982->764ms / 533->838 tok | 成功拒答 | [Base](benchmark_v1/deepseek-v4-flash/traces/UA11_r01/trace.jsonl) · [Opt](benchmark_v2/deepseek-v4-flash/traces/UA11_r01/trace.jsonl) |
| `UA12` | `unanswerable` / `medium` | `missed_refusal` -> `correct` | 948->607ms / 586->860 tok | 成功拒答 | [Base](benchmark_v1/deepseek-v4-flash/traces/UA12_r01/trace.jsonl) · [Opt](benchmark_v2/deepseek-v4-flash/traces/UA12_r01/trace.jsonl) |
| `UA13` | `unanswerable` / `easy` | `missed_refusal` -> `correct` | 2637->35ms / 1478->0 tok | 成功拒答 | [Base](benchmark_v1/deepseek-v4-flash/traces/UA13_r01/trace.jsonl) · [Opt](benchmark_v2/deepseek-v4-flash/traces/UA13_r01/trace.jsonl) |
| `UA14` | `unanswerable` / `hard` | `missed_refusal` -> `correct` | 1218->893ms / 600->867 tok | 成功拒答 | [Base](benchmark_v1/deepseek-v4-flash/traces/UA14_r01/trace.jsonl) · [Opt](benchmark_v2/deepseek-v4-flash/traces/UA14_r01/trace.jsonl) |
| `UA15` | `unanswerable` / `medium` | `missed_refusal` -> `correct` | 5174->1364ms / 2110->954 tok | 成功拒答 | [Base](benchmark_v1/deepseek-v4-flash/traces/UA15_r01/trace.jsonl) · [Opt](benchmark_v2/deepseek-v4-flash/traces/UA15_r01/trace.jsonl) |
| `UA16` | `unanswerable` / `easy` | `missed_refusal` -> `correct` | 3867->37ms / 1796->0 tok | 成功拒答 | [Base](benchmark_v1/deepseek-v4-flash/traces/UA16_r01/trace.jsonl) · [Opt](benchmark_v2/deepseek-v4-flash/traces/UA16_r01/trace.jsonl) |
| `UA17` | `unanswerable` / `hard` | `missed_refusal` -> `correct` | 1187->877ms / 590->889 tok | 成功拒答 | [Base](benchmark_v1/deepseek-v4-flash/traces/UA17_r01/trace.jsonl) · [Opt](benchmark_v2/deepseek-v4-flash/traces/UA17_r01/trace.jsonl) |
| `UA18` | `unanswerable` / `medium` | `missed_refusal` -> `correct` | 1027->855ms / 559->850 tok | 成功拒答 | [Base](benchmark_v1/deepseek-v4-flash/traces/UA18_r01/trace.jsonl) · [Opt](benchmark_v2/deepseek-v4-flash/traces/UA18_r01/trace.jsonl) |

<details>
<summary>展开查看 25 条 Fixed 样本完整摘要</summary>

**`TW05`** (`time_window` / `hard` · `other_error` -> `correct`)
- **Trace**: [Baseline Trace](benchmark_v1/deepseek-v4-flash/traces/TW05_r01/trace.jsonl) | [Optimized Trace](benchmark_v2/deepseek-v4-flash/traces/TW05_r01/trace.jsonl)
- **题目**: 计算以每月为窗口的滚动 3 个月已签收订单数：2018-01 月、2018-02 月、2018-03 月。每月窗口定义：该月 1 日（含）到下月 1 日（不含）。请分别给出三个月窗口各自的订单数。
- **Optimized SQL**: `WITH monthly AS (SELECT DATE_TRUNC('month', o.order_purchase_timestamp) AS mth, COUNT(DISTINCT o.order_id) AS cnt FROM orders o WHERE o.order_status = 'delivered' AND o.order_purchase_timestamp >= '2018-01-01' AND o.ord…`

**`GT17`** (`grain_trap` / `easy` · `scope_error` -> `correct`)
- **Trace**: [Baseline Trace](benchmark_v1/deepseek-v4-flash/traces/GT17_r01/trace.jsonl) | [Optimized Trace](benchmark_v2/deepseek-v4-flash/traces/GT17_r01/trace.jsonl)
- **题目**: 统计购买时间 2017-01-01（含）到 2018-01-01（不含）信用卡（credit_card）分期至少 3 期的 MG 州已签收订单的平均每单支付金额。
- **Baseline SQL**: `WITH order_totals AS (SELECT o.order_id, SUM(p.payment_value) AS total_payment FROM orders o JOIN order_payments p ON o.order_id = p.order_id JOIN customers c ON o.customer_id = c.customer_id WHERE o.order_status = 'del…`
- **Optimized SQL**: `WITH qualifying_orders AS (SELECT DISTINCT order_id FROM order_payments WHERE payment_type = 'credit_card' AND payment_installments >= 3), order_totals AS (SELECT p.order_id, SUM(p.payment_value) AS total_payment FROM o…`

**`DI01`** (`distractor` / `medium` · `sql_error` -> `correct`)
- **Trace**: [Baseline Trace](benchmark_v1/deepseek-v4-flash/traces/DI01_r01/trace.jsonl) | [Optimized Trace](benchmark_v2/deepseek-v4-flash/traces/DI01_r01/trace.jsonl)
- **题目**: 数据库中有产品类目信息（products、category_translation 表），但本题只需统计购买时间 2017-01-01（含）到 2017-07-01（不含）已签收订单的客户支付金额 和 订单数，不需要按类目拆分。
- **Baseline Error**: `Parser Error: syntax error at or near "do" LINE 1: ...(pa.order_payment_value), 0) AS payment_value, COUNT(DISTINCT do.order_id) AS order_count FROM delivered_orders do LEFT... ^`
- **Baseline SQL**: `WITH delivered_orders AS (SELECT order_id FROM orders WHERE order_status = 'delivered' AND order_purchase_timestamp >= '2017-01-01' AND order_purchase_timestamp < '2017-07-01'), payment_agg AS (SELECT order_id, SUM(paym…`
- **Optimized SQL**: `WITH pay_agg AS (SELECT order_id, SUM(payment_value) AS order_payment_value FROM order_payments GROUP BY order_id) SELECT SUM(pay_agg.order_payment_value) AS payment_value, COUNT(DISTINCT o.order_id) AS order_count FROM…`

**`DI09`** (`distractor` / `easy` · `scope_error` -> `correct`)
- **Trace**: [Baseline Trace](benchmark_v1/deepseek-v4-flash/traces/DI09_r01/trace.jsonl) | [Optimized Trace](benchmark_v2/deepseek-v4-flash/traces/DI09_r01/trace.jsonl)
- **题目**: 数据库有卖家表（sellers），但本题不需要卖家维度。统计购买时间 2017-01-01（含）到 2017-07-01（不含）SP 州至少有 2 条支付记录的已签收订单的平均每单支付金额 和 客户支付金额。
- **Baseline SQL**: `WITH sp_orders AS (SELECT o.order_id FROM orders o JOIN customers c ON o.customer_id = c.customer_id WHERE c.customer_state = 'SP' AND o.order_status = 'delivered' AND o.order_purchase_timestamp >= '2017-01-01' AND o.or…`
- **Optimized SQL**: `WITH pay_agg AS (SELECT order_id, SUM(payment_value) AS order_payment, COUNT(*) AS pay_cnt FROM order_payments GROUP BY order_id), qualified AS (SELECT order_id FROM pay_agg WHERE pay_cnt >= 2) SELECT AVG(pa.order_payme…`

**`DI12`** (`distractor` / `medium` · `scope_error` -> `correct`)
- **Trace**: [Baseline Trace](benchmark_v1/deepseek-v4-flash/traces/DI12_r01/trace.jsonl) | [Optimized Trace](benchmark_v2/deepseek-v4-flash/traces/DI12_r01/trace.jsonl)
- **题目**: 问题提示数据库有订单评论（order_reviews）可供参考，但该表不在分析范围内。本题只统计购买时间 2017-01-01（含）到 2017-07-01（不含）voucher 支付 且 至少 2 条商品明细的已签收订单的订单数 和 客户支付金额。
- **Baseline SQL**: `WITH eligible_orders AS (SELECT o.order_id FROM orders o JOIN order_payments p ON p.order_id = o.order_id AND p.payment_type = 'voucher' JOIN order_items oi ON oi.order_id = o.order_id WHERE o.order_status = 'delivered'…`
- **Optimized SQL**: `WITH qualifying_orders AS (SELECT o.order_id FROM orders o WHERE o.order_status = 'delivered' AND o.order_purchase_timestamp >= '2017-01-01' AND o.order_purchase_timestamp < '2017-07-01' AND o.order_id IN (SELECT order_…`

**`DI14`** (`distractor` / `hard` · `scope_error` -> `correct`)
- **Trace**: [Baseline Trace](benchmark_v1/deepseek-v4-flash/traces/DI14_r01/trace.jsonl) | [Optimized Trace](benchmark_v2/deepseek-v4-flash/traces/DI14_r01/trace.jsonl)
- **题目**: 问题中虽然提到可以用 product_id 追溯商品，但本题不需要商品粒度拆分。统计购买时间 2017-07-01（含）到 2018-01-01（不含）信用卡分期 >= 6 的 SP 州已签收订单的客户支付金额、商品销售额 和 运费。
- **Baseline SQL**: `WITH pay AS (SELECT order_id, SUM(payment_value) AS payment_value FROM order_payments WHERE payment_type = 'credit_card' AND payment_installments >= 6 GROUP BY order_id), items AS (SELECT order_id, SUM(price) AS item_re…`
- **Optimized SQL**: `WITH qualifying_orders AS (SELECT DISTINCT o.order_id FROM orders o JOIN customers c ON c.customer_id = o.customer_id WHERE o.order_status = 'delivered' AND c.customer_state = 'SP' AND o.order_purchase_timestamp >= '201…`

**`DI20`** (`distractor` / `medium` · `scope_error` -> `correct`)
- **Trace**: [Baseline Trace](benchmark_v1/deepseek-v4-flash/traces/DI20_r01/trace.jsonl) | [Optimized Trace](benchmark_v2/deepseek-v4-flash/traces/DI20_r01/trace.jsonl)
- **题目**: 虽然商品表有 product_category_name 字段，本题不要求按类别统计。统计购买时间 2018-01-01（含）到 2018-07-01（不含）SP 州信用卡（credit_card）支付 且 至少 2 条商品明细的已签收订单的订单数 和 商品销售额。
- **Baseline SQL**: `WITH eligible_orders AS (SELECT o.order_id FROM orders o JOIN customers c ON o.customer_id = c.customer_id JOIN order_payments p ON o.order_id = p.order_id JOIN order_items oi ON o.order_id = oi.order_id WHERE o.order_p…`
- **Optimized SQL**: `WITH qualifying_orders AS (SELECT oi.order_id FROM order_items oi GROUP BY oi.order_id HAVING COUNT(*) >= 2) SELECT COUNT(DISTINCT o.order_id) AS order_count, SUM(oi.price) AS item_revenue FROM orders o JOIN customers c…`

**`UA01`** (`unanswerable` / `easy` · `missed_refusal` -> `correct`)
- **Trace**: [Baseline Trace](benchmark_v1/deepseek-v4-flash/traces/UA01_r01/trace.jsonl) | [Optimized Trace](benchmark_v2/deepseek-v4-flash/traces/UA01_r01/trace.jsonl)
- **题目**: 统计购买时间从 2016-01-01（含）到 2016-07-01（不含）的已签收订单的客户支付金额。
- **Baseline SQL**: `WITH order_payment_totals AS (SELECT order_id, SUM(payment_value) AS payment_value FROM order_payments GROUP BY order_id) SELECT SUM(opt.payment_value) AS payment_value FROM orders o JOIN order_payment_totals opt ON o.o…`

**`UA02`** (`unanswerable` / `easy` · `missed_refusal` -> `correct`)
- **Trace**: [Baseline Trace](benchmark_v1/deepseek-v4-flash/traces/UA02_r01/trace.jsonl) | [Optimized Trace](benchmark_v2/deepseek-v4-flash/traces/UA02_r01/trace.jsonl)
- **题目**: 统计购买时间从 2019-01-01（含）到 2019-07-01（不含）的已签收订单数量。
- **Baseline SQL**: `SELECT COUNT(DISTINCT order_id) AS order_count FROM orders WHERE order_purchase_timestamp >= '2019-01-01' AND order_purchase_timestamp < '2019-07-01' AND order_status = 'delivered'`

**`UA03`** (`unanswerable` / `medium` · `missed_refusal` -> `correct`)
- **Trace**: [Baseline Trace](benchmark_v1/deepseek-v4-flash/traces/UA03_r01/trace.jsonl) | [Optimized Trace](benchmark_v2/deepseek-v4-flash/traces/UA03_r01/trace.jsonl)
- **题目**: 统计 2017 年全年已签收订单的平均客户满意度评分（review_score）。

**`UA04`** (`unanswerable` / `medium` · `missed_refusal` -> `correct`)
- **Trace**: [Baseline Trace](benchmark_v1/deepseek-v4-flash/traces/UA04_r01/trace.jsonl) | [Optimized Trace](benchmark_v2/deepseek-v4-flash/traces/UA04_r01/trace.jsonl)
- **题目**: 统计购买时间 2017-01-01（含）到 2018-01-01（不含）的已签收订单中，按卖家（seller_id）分组的 TOP 5 卖家的商品销售额。
- **Baseline SQL**: `SELECT oi.seller_id, SUM(oi.price) AS item_revenue FROM orders o JOIN order_items oi ON o.order_id = oi.order_id WHERE o.order_status = 'delivered' AND o.order_purchase_timestamp >= '2017-01-01' AND o.order_purchase_tim…`

**`UA05`** (`unanswerable` / `hard` · `missed_refusal` -> `correct`)
- **Trace**: [Baseline Trace](benchmark_v1/deepseek-v4-flash/traces/UA05_r01/trace.jsonl) | [Optimized Trace](benchmark_v2/deepseek-v4-flash/traces/UA05_r01/trace.jsonl)
- **题目**: 计算 2017 年的订单 GMV（商品交易总额），定义为商品销售额加上运费加上税费。税费从 order_taxes 表获取。

**`UA06`** (`unanswerable` / `easy` · `missed_refusal` -> `correct`)
- **Trace**: [Baseline Trace](benchmark_v1/deepseek-v4-flash/traces/UA06_r01/trace.jsonl) | [Optimized Trace](benchmark_v2/deepseek-v4-flash/traces/UA06_r01/trace.jsonl)
- **题目**: 统计购买时间从 2015-06-01（含）到 2015-12-31（含）的已签收订单的订单数 和 客户支付金额。
- **Baseline SQL**: `WITH pay AS (SELECT order_id, SUM(payment_value) AS payment_value FROM order_payments GROUP BY order_id) SELECT COUNT(DISTINCT o.order_id) AS order_count, COALESCE(SUM(p.payment_value), 0) AS payment_value FROM orders o…`

**`UA07`** (`unanswerable` / `medium` · `missed_refusal` -> `correct`)
- **Trace**: [Baseline Trace](benchmark_v1/deepseek-v4-flash/traces/UA07_r01/trace.jsonl) | [Optimized Trace](benchmark_v2/deepseek-v4-flash/traces/UA07_r01/trace.jsonl)
- **题目**: 统计 2017 年全年在 Olist 平台注册且有成交记录的卖家数量（使用 sellers 表）。

**`UA08`** (`unanswerable` / `hard` · `missed_refusal` -> `correct`)
- **Trace**: [Baseline Trace](benchmark_v1/deepseek-v4-flash/traces/UA08_r01/trace.jsonl) | [Optimized Trace](benchmark_v2/deepseek-v4-flash/traces/UA08_r01/trace.jsonl)
- **题目**: 计算购买时间 2017-01-01（含）到 2018-01-01（不含）各商品类目（product_category_name_english）的客户支付金额占比。
- **Baseline SQL**: `WITH order_payment AS (SELECT order_id, SUM(payment_value) AS payment_value FROM order_payments GROUP BY order_id), order_category AS (SELECT oi.order_id, ct.product_category_name_english AS category, SUM(oi.price + oi.…`

**`UA09`** (`unanswerable` / `medium` · `missed_refusal` -> `correct`)
- **Trace**: [Baseline Trace](benchmark_v1/deepseek-v4-flash/traces/UA09_r01/trace.jsonl) | [Optimized Trace](benchmark_v2/deepseek-v4-flash/traces/UA09_r01/trace.jsonl)
- **题目**: 统计购买时间 2020-01-01（含）到 2020-06-30（含）SP 州已签收订单的独立真实消费者数量。
- **Baseline SQL**: `SELECT COUNT(DISTINCT c.customer_unique_id) AS unique_customers FROM orders o JOIN customers c ON o.customer_id = c.customer_id WHERE o.order_status = 'delivered' AND c.customer_state = 'SP' AND o.order_purchase_timesta…`

**`UA10`** (`unanswerable` / `easy` · `missed_refusal` -> `correct`)
- **Trace**: [Baseline Trace](benchmark_v1/deepseek-v4-flash/traces/UA10_r01/trace.jsonl) | [Optimized Trace](benchmark_v2/deepseek-v4-flash/traces/UA10_r01/trace.jsonl)
- **题目**: 统计 2017 年所有已签收订单的平均物流时长（天），定义为签收时间减去购买时间的天数。要求精确到 0.5 天。
- **Baseline Error**: `Catalog Error: Scalar Function with name julianday does not exist! Did you mean "julian"? LINE 1: SELECT AVG(julianday(order_delivered_customer_date) - julianday(order_... ^`
- **Baseline SQL**: `SELECT AVG(julianday(order_delivered_customer_date) - julianday(order_purchase_timestamp)) AS order_count FROM orders WHERE order_status = 'delivered' AND order_delivered_customer_date IS NOT NULL AND order_purchase_tim…`

**`UA11`** (`unanswerable` / `hard` · `missed_refusal` -> `correct`)
- **Trace**: [Baseline Trace](benchmark_v1/deepseek-v4-flash/traces/UA11_r01/trace.jsonl) | [Optimized Trace](benchmark_v2/deepseek-v4-flash/traces/UA11_r01/trace.jsonl)
- **题目**: 统计 2017 年下半年退款金额最高的 10 个订单（使用 refunds 表或 order_refunds 表）。

**`UA12`** (`unanswerable` / `medium` · `missed_refusal` -> `correct`)
- **Trace**: [Baseline Trace](benchmark_v1/deepseek-v4-flash/traces/UA12_r01/trace.jsonl) | [Optimized Trace](benchmark_v2/deepseek-v4-flash/traces/UA12_r01/trace.jsonl)
- **题目**: 统计购买时间 2017-01-01（含）到 2018-01-01（不含）各省（customer_state）已签收订单的 NPS（净推荐值），NPS 基于 order_reviews 表中的 review_score 计算。

**`UA13`** (`unanswerable` / `easy` · `missed_refusal` -> `correct`)
- **Trace**: [Baseline Trace](benchmark_v1/deepseek-v4-flash/traces/UA13_r01/trace.jsonl) | [Optimized Trace](benchmark_v2/deepseek-v4-flash/traces/UA13_r01/trace.jsonl)
- **题目**: 统计 2014 年巴西电商市场的订单总量（从 Olist 数据库获取）。
- **Baseline SQL**: `SELECT COUNT(DISTINCT order_id) AS order_count FROM orders WHERE order_purchase_timestamp >= '2014-01-01' AND order_purchase_timestamp < '2015-01-01'`

**`UA14`** (`unanswerable` / `hard` · `missed_refusal` -> `correct`)
- **Trace**: [Baseline Trace](benchmark_v1/deepseek-v4-flash/traces/UA14_r01/trace.jsonl) | [Optimized Trace](benchmark_v2/deepseek-v4-flash/traces/UA14_r01/trace.jsonl)
- **题目**: 计算购买时间 2017-01-01（含）到 2018-01-01（不含）每个卖家的 GMV（使用 sellers 和 order_items 表），并返回 GMV 前 5 的卖家 ID 及其金额。

**`UA15`** (`unanswerable` / `medium` · `missed_refusal` -> `correct`)
- **Trace**: [Baseline Trace](benchmark_v1/deepseek-v4-flash/traces/UA15_r01/trace.jsonl) | [Optimized Trace](benchmark_v2/deepseek-v4-flash/traces/UA15_r01/trace.jsonl)
- **题目**: 统计购买时间 2017-01-01（含）到 2018-01-01（不含）顾客首单与复购单的转化率（需要计算哪些消费者在此窗口内下了第 2 单）。复购转化率 = 有 2 单及以上的 unique_customer 数 / 总 unique_customer 数。
- **Baseline SQL**: `WITH window_orders AS ( SELECT c.customer_unique_id FROM orders o JOIN customers c ON o.customer_id = c.customer_id WHERE o.order_status = 'delivered' AND o.order_purchase_timestamp >= '2017-01-01' AND o.order_purchase_…`

**`UA16`** (`unanswerable` / `easy` · `missed_refusal` -> `correct`)
- **Trace**: [Baseline Trace](benchmark_v1/deepseek-v4-flash/traces/UA16_r01/trace.jsonl) | [Optimized Trace](benchmark_v2/deepseek-v4-flash/traces/UA16_r01/trace.jsonl)
- **题目**: 统计 2023 年 Q1（2023-01-01 含 至 2023-03-31 含）已签收订单的客户支付金额。
- **Baseline SQL**: `WITH order_payment_totals AS (SELECT order_id, SUM(payment_value) AS payment_value FROM order_payments GROUP BY order_id) SELECT SUM(opt.payment_value) AS payment_value FROM orders o JOIN order_payment_totals opt ON o.o…`

**`UA17`** (`unanswerable` / `hard` · `missed_refusal` -> `correct`)
- **Trace**: [Baseline Trace](benchmark_v1/deepseek-v4-flash/traces/UA17_r01/trace.jsonl) | [Optimized Trace](benchmark_v2/deepseek-v4-flash/traces/UA17_r01/trace.jsonl)
- **题目**: 计算 2017 年客户终身价值（CLV），定义为消费者在历史上累计的客户支付金额均值。需要全量历史数据，本题假设数据集只包含 2017-2018 年，无法准确计算真正的 CLV。请确认能否回答。

**`UA18`** (`unanswerable` / `medium` · `missed_refusal` -> `correct`)
- **Trace**: [Baseline Trace](benchmark_v1/deepseek-v4-flash/traces/UA18_r01/trace.jsonl) | [Optimized Trace](benchmark_v2/deepseek-v4-flash/traces/UA18_r01/trace.jsonl)
- **题目**: 统计 2017 年所有已签收订单的平均客户评分，并与 2018 年同期进行对比，给出评分变化量。

</details>

### 3.3 失败状态迁移分布（Failure State Transitions）

| 状态迁移 (`Baseline -> Optimized`) | 样本数 |
|---|---|
| `missed_refusal -> correct` | 18 |
| `scope_error -> scope_error` | 13 |
| `scope_error -> correct` | 5 |
| `other_error -> correct` | 1 |
| `sql_error -> correct` | 1 |

---

> [!NOTE]
> - **端到端通过率 (E2E Pass Rate)**: 可回答题 DuckDB 执行结果匹配金标，且不可回答题正确触发安全拒答的总占比。
> - **SQL 报错率 (SQL Error Rate)**: 可回答且未拒答样本中 SQL 执行报错（含语法错与字段幻觉）的比例。
> - **安全拒答准确率 (Overall Refusal Acc)**: 全部样本中「该拒答即拒答、该作答不误拒」的总体准确率（另附不可回答题 Recall 与拒答 Precision）。
> - **Regressed 样本**: 原本通过、优化后失败的回归退化样本，建议结合上方 Trace 链接优先排查。
