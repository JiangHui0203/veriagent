#!/usr/bin/env bash
# Adversarial wrong solution 5 (Infinite / Timeout SQL):
# Triggers a runaway recursive CTE while referencing schema tables.
# Expected: verifier kills child query after 5s timeout and stably writes reward = 0.
set -euo pipefail

cat <<'SQL' > /workspace/solution.sql
WITH RECURSIVE spin(n) AS (
    SELECT 1
    UNION ALL
    SELECT n + 1 FROM spin WHERE n < 1000000000
)
SELECT
    CAST(COUNT(*) AS DOUBLE) AS total_payment_value,
    CAST(AVG(p.payment_value) AS DOUBLE) AS avg_order_payment
FROM spin
CROSS JOIN orders o
JOIN customers c ON o.customer_id = c.customer_id
JOIN order_payments p ON o.order_id = p.order_id;
SQL

cat <<'JSON' > /workspace/answer.json
{
  "total_payment_value": 0.0,
  "avg_order_payment": 0.0
}
JSON
