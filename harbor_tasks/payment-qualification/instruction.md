# Task: Fix Payment-Qualification Grain Trap in DuckDB Analytics Query

## Background

In `/workspace`, you are given:

1. `/workspace/dev.duckdb`: A read-only DuckDB database containing four e-commerce tables (`customers`, `orders`, `order_payments`, `order_items`).
2. `/workspace/metric_contract.md`: The official business metric definitions and table schema.
3. `/workspace/query.sql`: An existing buggy SQL query that runs without syntax errors, **but violates the business metric contract**.

Your job is to fix the query logic and produce a reusable, read-only SQL solution and its evaluated output on `/workspace/dev.duckdb`.

## Exact Requirements

Compute the following two metrics for **qualifying orders**:

- **Time window (half-open interval)**:
  `orders.order_purchase_timestamp >= TIMESTAMP '2020-01-01 00:00:00'`
  AND `orders.order_purchase_timestamp < TIMESTAMP '2020-02-01 00:00:00'`
  *(i.e., all of January 2020, including `2020-01-31 23:59:59`, excluding `2020-02-01 00:00:00`)*.
- **Order status**: `orders.order_status = 'delivered'`.
- **Customer state**: `customers.customer_state = 'SP'`.
- **Order-level payment qualification**: The order has **at least one** row in `order_payments` with `payment_type = 'credit_card'` AND `payment_installments >= 3`.
- **Metric definitions (Order Grain)**:
  1. **`total_payment_value`**: Sum of **all** `order_payments.payment_value` rows belonging to the qualifying orders (including non-credit-card split payments such as `voucher` on the same qualifying order; do **not** drop other payment rows of a qualifying order, and do **not** multiply rows via unaggregated joins).
     - If **zero** orders qualify, return `0.00`.
     - Round to 2 decimal places.
  2. **`avg_order_payment`**: Mean of **per-order total payment value** across qualifying orders (i.e., sum each qualifying order's total payments first, then average across qualifying orders — **not** the average of individual payment rows).
     - If **zero** orders qualify, return `NULL` (`null` in JSON).
     - Round to 2 decimal places when non-null.

## Deliverables

1. **`/workspace/solution.sql`**
   - Must contain **exactly one** read-only DuckDB SQL query (`SELECT` or `WITH ... SELECT`) with no DDL/DML/COPY/ATTACH statements.
   - Must execute cleanly against `/workspace/dev.duckdb` **and** any other DuckDB instance with the same schema (including edge cases such as multi-item/multi-payment fanout, `2020-01-31 23:59:59` timestamps, and empty qualifying cohorts).
   - Must return **exactly 1 row** with **exactly 2 columns** named:
     - `total_payment_value`
     - `avg_order_payment`

2. **`/workspace/answer.json`**
   - A JSON object representing the result of executing `/workspace/solution.sql` on `/workspace/dev.duckdb`, with exact keys:
     ```json
     {
       "total_payment_value": 1234.56,
       "avg_order_payment": 123.45
     }
     ```
   - Values must be JSON numbers (or `null` for `avg_order_payment` when no orders qualify), not strings.

## Constraints

- Do **not** modify `/workspace/dev.duckdb` (its SHA-256 integrity is verified during grading).
- Do **not** hardcode numeric results from `/workspace/dev.duckdb`; your `/workspace/solution.sql` will be evaluated on hidden databases with different data distributions and boundary conditions.
