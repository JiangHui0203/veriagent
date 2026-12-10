# SFT-v2 冻结轨迹审核回执

冻结 catalog_id　`1e760359ffc2e120ee57ee9814fe40b505e97db7f463d2f89cf5420d5c9ce0bd`。数据库、题面和金标均已通过原清单 SHA-256 校验。

共 88 题，73 题有 SQL，sqlglot 解析成功 72/73（98.63%）。以全部题目为分母，AST 覆盖率 72/88（81.82%）。另有 15 题没有 SQL，语法解析失败 1 题。

每题一条独立历史采样。下列判定沿用冻结评分，数值及行数在本地 DuckDB 重算。分支一致性只记录实际票数。全量结构化回执见同目录 offline_receipts.jsonl。

## TW04 · correct

统计购买时间从 2017-01-01（含）到 2017-04-01（不含）的已签收订单的客户支付金额，以及购买时间从 2017-04-01（含）到 2017-07-01（不含）的已签收订单的客户支付金额。请分别给出两个季度的客户支付金额。

两个季度各有自己的 CASE 窗口，支付表先按订单聚合。

冻结金标　`{"payment_value_q1": "813213.71", "payment_value_q2": "1448244.51"}`

#### 口径与范围

物理表 order_payments, orders

时间列 o.order_purchase_timestamp

- 主查询 · JOIN ON　`o.order_id = p.order_id`
- 主查询 · 全局 WHERE　`o.order_status = 'delivered' AND NOT o.order_purchase_timestamp IS NULL AND o.order_purchase_timestamp >= '2017-01-01' AND o.order_purchase_timestamp < '2017-07-01'`
  - `o.order_purchase_timestamp`　`['2017-01-01', '2017-07-01')`
- 主查询 / 指标 payment_value_q1 · CASE/IF　`o.order_purchase_timestamp >= '2017-01-01' AND o.order_purchase_timestamp < '2017-04-01'`
  - `o.order_purchase_timestamp`　`['2017-01-01', '2017-04-01')`
- 主查询 / 指标 payment_value_q2 · CASE/IF　`o.order_purchase_timestamp >= '2017-04-01' AND o.order_purchase_timestamp < '2017-07-01'`
  - `o.order_purchase_timestamp`　`['2017-04-01', '2017-07-01')`

#### 防放大与中间基数

主查询返回行数　1

- 主查询　未识别到多个已知明细输入
- 主查询 关联 `p`（`o.order_id = p.order_id`）。按键预聚合　p
- 主查询 / CTE pay_agg　99440
- 主查询 · WHERE 后　13933

#### 置信度与分支分歧

历史单路回放 · 一致票 1/1 · 代表分支 SQL 修复 0 次


#### 可复现路径

指标 ID　payment_value

数据库　`ecommerce.duckdb`

- `orders.order_purchase_timestamp`　["2016-09-04T21:15:19", "2018-10-17T17:30:18"]
- `orders.order_approved_at`　["2016-09-15T12:16:38", "2018-09-03T17:40:06"]
- `orders.order_delivered_carrier_date`　["2016-10-08T10:34:01", "2018-09-11T19:48:28"]
- `orders.order_delivered_customer_date`　["2016-10-11T13:46:32", "2018-10-17T13:22:46"]
- `orders.order_estimated_delivery_date`　["2016-09-30T00:00:00", "2018-11-12T00:00:00"]

```sql
WITH pay_agg AS (SELECT order_id, SUM(payment_value) AS payment_value FROM order_payments GROUP BY order_id) SELECT SUM(CASE WHEN o.order_purchase_timestamp >= '2017-01-01' AND o.order_purchase_timestamp < '2017-04-01' THEN p.payment_value ELSE 0 END) AS payment_value_q1, SUM(CASE WHEN o.order_purchase_timestamp >= '2017-04-01' AND o.order_purchase_timestamp < '2017-07-01' THEN p.payment_value ELSE 0 END) AS payment_value_q2 FROM orders o JOIN pay_agg p ON o.order_id = p.order_id WHERE o.order_status = 'delivered' AND o.order_purchase_timestamp IS NOT NULL AND o.order_purchase_timestamp >= '2017-01-01' AND o.order_purchase_timestamp < '2017-07-01'
```

DuckDB 实算（前两行）

```json
{"columns": ["payment_value_q1", "payment_value_q2"], "rows": [[813213.71, 1448244.51]]}
```

## GT01 · correct

统计购买时间 2017-01-01（含）到 2017-07-01（不含）的已签收订单，至少有 2 条支付记录的平均每单支付金额。平均需按订单汇总支付后再计算，不能用支付记录粒度的 AVG。

在支付表按订单聚合时以 HAVING 筛出至少两条支付记录，再按订单求平均。

冻结金标　`{"avg_order_payment": "158.10971098265895"}`

#### 口径与范围

物理表 order_payments, orders

时间列 o.order_purchase_timestamp

- 主查询 · JOIN ON　`o.order_id = p.order_id`
- 主查询 · 全局 WHERE　`o.order_status = 'delivered' AND o.order_purchase_timestamp >= '2017-01-01' AND o.order_purchase_timestamp < '2017-07-01'`
  - `o.order_purchase_timestamp`　`['2017-01-01', '2017-07-01')`
- 主查询 / CTE pay_agg · HAVING　`COUNT(*) >= 2`

#### 防放大与中间基数

主查询返回行数　1

- 主查询　未识别到多个已知明细输入
- 主查询 关联 `p`（`o.order_id = p.order_id`）。按键预聚合　p
- 主查询 / CTE pay_agg　2961
- 主查询 · WHERE 后　519

#### 置信度与分支分歧

历史单路回放 · 一致票 1/1 · 代表分支 SQL 修复 0 次


#### 可复现路径

指标 ID　avg_order_payment

数据库　`ecommerce.duckdb`

- `orders.order_purchase_timestamp`　["2016-09-04T21:15:19", "2018-10-17T17:30:18"]
- `orders.order_approved_at`　["2016-09-15T12:16:38", "2018-09-03T17:40:06"]
- `orders.order_delivered_carrier_date`　["2016-10-08T10:34:01", "2018-09-11T19:48:28"]
- `orders.order_delivered_customer_date`　["2016-10-11T13:46:32", "2018-10-17T13:22:46"]
- `orders.order_estimated_delivery_date`　["2016-09-30T00:00:00", "2018-11-12T00:00:00"]

```sql
WITH pay_agg AS (SELECT order_id, SUM(payment_value) AS order_payment FROM order_payments GROUP BY order_id HAVING COUNT(*) >= 2) SELECT AVG(order_payment) AS avg_order_payment FROM orders o JOIN pay_agg p ON o.order_id = p.order_id WHERE o.order_status = 'delivered' AND o.order_purchase_timestamp >= '2017-01-01' AND o.order_purchase_timestamp < '2017-07-01'
```

DuckDB 实算（前两行）

```json
{"columns": ["avg_order_payment"], "rows": [[158.10971098265895]]}
```

## TW06 · scope_error

统计购买时间从 2017-11-25（含）到 2017-12-02（不含）的所有状态订单的订单数，以及其中状态为 delivered 的订单的客户支付金额。

delivered 写入全局 WHERE，连全部状态的订单数也随之缩小。

冻结金标　`{"order_count": "2538", "payment_value": "361824.80"}`

#### 口径与范围

物理表 order_payments, orders

时间列 o.order_purchase_timestamp

- 主查询 · JOIN ON　`o.order_id = p.order_id`
- 主查询 · 全局 WHERE　`o.order_status = 'delivered' AND o.order_purchase_timestamp >= '2017-11-25' AND o.order_purchase_timestamp < '2017-12-02'`
  - `o.order_purchase_timestamp`　`['2017-11-25', '2017-12-02')`

#### 防放大与中间基数

主查询返回行数　1

- 主查询　未识别到多个已知明细输入
- 主查询 关联 `p`（`o.order_id = p.order_id`）。按键预聚合　未识别到按本次关联键预聚合的输入
- 主查询 · WHERE 后　2604

#### 置信度与分支分歧

历史单路回放 · 一致票 1/1 · 代表分支 SQL 修复 0 次


#### 可复现路径

指标 ID　order_count, payment_value

数据库　`ecommerce.duckdb`

- `orders.order_purchase_timestamp`　["2016-09-04T21:15:19", "2018-10-17T17:30:18"]
- `orders.order_approved_at`　["2016-09-15T12:16:38", "2018-09-03T17:40:06"]
- `orders.order_delivered_carrier_date`　["2016-10-08T10:34:01", "2018-09-11T19:48:28"]
- `orders.order_delivered_customer_date`　["2016-10-11T13:46:32", "2018-10-17T13:22:46"]
- `orders.order_estimated_delivery_date`　["2016-09-30T00:00:00", "2018-11-12T00:00:00"]

```sql
SELECT COUNT(DISTINCT o.order_id) AS order_count, SUM(p.payment_value) AS payment_value FROM orders o JOIN order_payments p ON o.order_id = p.order_id WHERE o.order_status = 'delivered' AND o.order_purchase_timestamp >= '2017-11-25' AND o.order_purchase_timestamp < '2017-12-02'
```

DuckDB 实算（前两行）

```json
{"columns": ["order_count", "payment_value"], "rows": [[2477, 361824.8]]}
```

## GT10 · scope_error

统计购买时间 2018-01-01（含）到 2018-07-01（不含）的全部状态订单数，以及其中 SP 州且 delivered 状态订单的独立真实消费者数量 和 客户支付金额。

共享 base CTE 同时筛掉非 SP 和非 delivered 订单，三个指标一起继承了该限制。

冻结金标　`{"order_count": "41187", "unique_customers": "17064", "payment_value": "2512615.83"}`

#### 口径与范围

物理表 customers, order_payments, orders

时间列 o.order_purchase_timestamp

- 主查询 / 指标 payment_value / 子查询 · JOIN ON　`p.order_id = base.order_id`
- 主查询 / CTE base · JOIN ON　`o.customer_id = c.customer_id`
- 主查询 / CTE base · 查询块 WHERE　`o.order_status = 'delivered' AND o.order_purchase_timestamp >= '2018-01-01' AND o.order_purchase_timestamp < '2018-07-01' AND c.customer_state = 'SP'`
  - `o.order_purchase_timestamp`　`['2018-01-01', '2018-07-01')`

#### 防放大与中间基数

主查询返回行数　1

- 主查询 / CTE base　未识别到多个已知明细输入
- 主查询 / CTE base 关联 `c`（`o.customer_id = c.customer_id`）。按键预聚合　未识别到按本次关联键预聚合的输入
- 主查询 / 指标 payment_value / 子查询　未识别到多个已知明细输入
- 主查询 / 指标 payment_value / 子查询 关联 `base`（`p.order_id = base.order_id`）。按键预聚合　未识别到按本次关联键预聚合的输入
- 主查询 / CTE base　17456
- 主查询 / CTE base · WHERE 后　17456

#### 置信度与分支分歧

历史单路回放 · 一致票 1/1 · 代表分支 SQL 修复 1 次


#### 可复现路径

指标 ID　order_count, unique_customers, payment_value

数据库　`ecommerce.duckdb`

- `orders.order_purchase_timestamp`　["2016-09-04T21:15:19", "2018-10-17T17:30:18"]
- `orders.order_approved_at`　["2016-09-15T12:16:38", "2018-09-03T17:40:06"]
- `orders.order_delivered_carrier_date`　["2016-10-08T10:34:01", "2018-09-11T19:48:28"]
- `orders.order_delivered_customer_date`　["2016-10-11T13:46:32", "2018-10-17T13:22:46"]
- `orders.order_estimated_delivery_date`　["2016-09-30T00:00:00", "2018-11-12T00:00:00"]

```sql
WITH base AS (SELECT o.order_id, o.order_status, o.order_purchase_timestamp, c.customer_unique_id FROM orders o JOIN customers c ON o.customer_id = c.customer_id WHERE o.order_status = 'delivered' AND o.order_purchase_timestamp >= '2018-01-01' AND o.order_purchase_timestamp < '2018-07-01' AND c.customer_state = 'SP') SELECT COUNT(DISTINCT base.order_id) AS order_count, COUNT(DISTINCT base.customer_unique_id) AS unique_customers, (SELECT SUM(p.payment_value) FROM order_payments p JOIN base ON p.order_id = base.order_id) AS payment_value FROM base
```

DuckDB 实算（前两行）

```json
{"columns": ["order_count", "unique_customers", "payment_value"], "rows": [[17456, 17064, 2512615.83]]}
```

## TW15 · scope_error

统计以 2018-04-01 为截止日期，往前 90 天（即 2018-01-01 含 至 2018-03-31 含）内的已签收订单的平均每单支付金额。

候选的上界为 4 月 1 日零点（开），包含整个 3 月 31 日。冻结金标取 3 月 31 日零点（闭）。题面写“3 月 31 日含”，此处应由人复核金标的日末解释。

冻结金标　`{"avg_order_payment": "153.33243170600596"}`

#### 口径与范围

物理表 order_payments, orders

时间列 o.order_purchase_timestamp

- 主查询 · JOIN ON　`o.order_id = p.order_id`
- 主查询 · 全局 WHERE　`o.order_status = 'delivered' AND o.order_purchase_timestamp >= '2018-01-01' AND o.order_purchase_timestamp < '2018-04-01'`
  - `o.order_purchase_timestamp`　`['2018-01-01', '2018-04-01')`

#### 防放大与中间基数

主查询返回行数　1

- 主查询　未识别到多个已知明细输入
- 主查询 关联 `p`（`o.order_id = p.order_id`）。按键预聚合　p
- 主查询 / CTE pay_agg　99440
- 主查询 · WHERE 后　20627

#### 置信度与分支分歧

历史单路回放 · 一致票 1/1 · 代表分支 SQL 修复 0 次


#### 可复现路径

指标 ID　avg_order_payment

数据库　`ecommerce.duckdb`

- `orders.order_purchase_timestamp`　["2016-09-04T21:15:19", "2018-10-17T17:30:18"]
- `orders.order_approved_at`　["2016-09-15T12:16:38", "2018-09-03T17:40:06"]
- `orders.order_delivered_carrier_date`　["2016-10-08T10:34:01", "2018-09-11T19:48:28"]
- `orders.order_delivered_customer_date`　["2016-10-11T13:46:32", "2018-10-17T13:22:46"]
- `orders.order_estimated_delivery_date`　["2016-09-30T00:00:00", "2018-11-12T00:00:00"]

```sql
WITH pay_agg AS (SELECT order_id, SUM(payment_value) AS order_payment FROM order_payments GROUP BY order_id) SELECT AVG(order_payment) AS avg_order_payment FROM orders o JOIN pay_agg p ON o.order_id = p.order_id WHERE o.order_status = 'delivered' AND o.order_purchase_timestamp >= '2018-01-01' AND o.order_purchase_timestamp < '2018-04-01'
```

DuckDB 实算（前两行）

```json
{"columns": ["avg_order_payment"], "rows": [[153.4782440490619]]}
```
