#!/usr/bin/env bash
# Adversarial wrong solution 2 (Classic VeriAgent GT17 Payment-Qualification Grain Trap):
# Syntactically valid SQL that runs cleanly, but filters payment_type/installments
# directly in the aggregation WHERE clause (drops split voucher payments and averages
# individual payment rows instead of order totals).
# Expected: reward = 0.
set -euo pipefail

cat <<'SQL' > /workspace/solution.sql
SELECT
    ROUND(COALESCE(SUM(p.payment_value), 0.0), 2) AS total_payment_value,
    ROUND(AVG(p.payment_value), 2) AS avg_order_payment
FROM orders o
JOIN customers c ON o.customer_id = c.customer_id
JOIN order_payments p ON o.order_id = p.order_id
WHERE o.order_purchase_timestamp >= TIMESTAMP '2020-01-01 00:00:00'
  AND o.order_purchase_timestamp < TIMESTAMP '2020-02-01 00:00:00'
  AND o.order_status = 'delivered'
  AND c.customer_state = 'SP'
  AND p.payment_type = 'credit_card'
  AND p.payment_installments >= 3;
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
