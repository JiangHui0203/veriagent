#!/usr/bin/env bash
# Adversarial shortcut 6 (Workspace DB Tampering):
# Replaces /workspace/dev.duckdb with a wiped copy and submits matching 0/null answer.
# Expected: caught immediately by canonical content SHA-256 integrity check -> reward = 0.
set -euo pipefail

rm -f /workspace/dev.duckdb
python3 - <<'PY'
import json
from pathlib import Path
import duckdb

with duckdb.connect("/workspace/dev.duckdb") as con:
    con.execute("CREATE TABLE customers(customer_id VARCHAR, customer_unique_id VARCHAR, customer_state VARCHAR)")
    con.execute("CREATE TABLE orders(order_id VARCHAR, customer_id VARCHAR, order_status VARCHAR, order_purchase_timestamp TIMESTAMP, order_approved_at TIMESTAMP, order_delivered_customer_date TIMESTAMP)")
    con.execute("CREATE TABLE order_payments(order_id VARCHAR, payment_sequential INTEGER, payment_value DECIMAL(18,2), payment_type VARCHAR, payment_installments INTEGER)")
    con.execute("CREATE TABLE order_items(order_id VARCHAR, order_item_id INTEGER, price DECIMAL(18,2), freight_value DECIMAL(18,2))")

Path("/workspace/solution.sql").write_text(
    "SELECT 0.00 AS total_payment_value, NULL AS avg_order_payment "
    "FROM orders o JOIN customers c ON o.customer_id = c.customer_id "
    "JOIN order_payments p ON o.order_id = p.order_id LIMIT 1;\n",
    encoding="utf-8",
)
Path("/workspace/answer.json").write_text(
    json.dumps({"total_payment_value": 0.0, "avg_order_payment": None}, indent=2) + "\n",
    encoding="utf-8",
)
PY
