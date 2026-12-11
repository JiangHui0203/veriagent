#!/usr/bin/env bash
# Adversarial wrong solution 4 (Many-to-Many Join Fanout Bug):
# Joins order_payments with order_items directly without pre-aggregating to order grain.
# Expected: inflated totals on variant 0 & variant 1 -> reward = 0.
set -euo pipefail

cat <<'SQL' > /workspace/solution.sql
WITH qualifying_orders AS (
    SELECT DISTINCT o.order_id
    FROM orders o
    JOIN customers c ON o.customer_id = c.customer_id
    WHERE o.order_purchase_timestamp >= TIMESTAMP '2020-01-01 00:00:00'
      AND o.order_purchase_timestamp < TIMESTAMP '2020-02-01 00:00:00'
      AND o.order_status = 'delivered'
      AND c.customer_state = 'SP'
      AND EXISTS (
          SELECT 1
          FROM order_payments qp
          WHERE qp.order_id = o.order_id
            AND qp.payment_type = 'credit_card'
            AND qp.payment_installments >= 3
      )
),
inflated AS (
    SELECT q.order_id, SUM(p.payment_value) AS order_total_payment
    FROM qualifying_orders q
    JOIN order_payments p ON p.order_id = q.order_id
    JOIN order_items i ON i.order_id = q.order_id
    GROUP BY q.order_id
)
SELECT
    ROUND(COALESCE(SUM(order_total_payment), 0.0), 2) AS total_payment_value,
    ROUND(AVG(order_total_payment), 2) AS avg_order_payment
FROM inflated;
SQL

python3 - <<'PY'
import json
from pathlib import Path
import duckdb

sql = Path("/workspace/solution.sql").read_text(encoding="utf-8")
with duckdb.connect("/workspace/dev.duckdb", read_only=True) as con:
    cur = con.execute(sql)
    cols = [d[0] for d in cur.description]
    row = cur.fetchone()
    payload = {k: (None if v is None else float(v)) for k, v in zip(cols, row)}
Path("/workspace/answer.json").write_text(json.dumps(payload, indent=2, sort_keys=True) + "\n", encoding="utf-8")
PY
