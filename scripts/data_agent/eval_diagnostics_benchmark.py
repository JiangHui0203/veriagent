#!/usr/bin/env python3
"""Build and evaluate VeriAgent's 15-task cross-domain What -> Why Diagnostic Attribution Benchmark.

Covers two independent domains:
  - Olist Brazilian E-Commerce (9 tasks: 7 answerable + 2 out-of-coverage RED guards)
  - SaaS B2B RevOps (6 tasks: 5 answerable + 1 out-of-coverage RED guard)

Every answerable task is independently ground-truthed via hand-authored DuckDB SQL
(never reusing DiagnosticWorkflow SQL templates), plus a 48-attack adversarial LLM
hallucination stress test (4 attack types x 12 answerable tasks) verifying L4 catches 100%.
"""

from __future__ import annotations

from dataclasses import dataclass
import json
import math
from pathlib import Path
import shutil
import sys
import tempfile
from typing import Any

import duckdb

REPO_ROOT = Path(__file__).resolve().parents[2]
PARENT_ROOT = REPO_ROOT.parent
if str(PARENT_ROOT) not in sys.path:
    sys.path.insert(0, str(PARENT_ROOT))

from veriagent.data_agent.diagnostics import DiagnosticWorkflow
from veriagent.data_agent.harness.routing import GREEN, RED
from veriagent.data_agent.workspace import Workspace, WorkspaceManager


BENCHMARK_PATH = REPO_ROOT / "datasets" / "diagnostics_benchmark" / "diag_bench_v1.jsonl"
RESULTS_PATH = REPO_ROOT / "results" / "stage_b_diagnostics_eval.json"


BENCHMARK_SPECS: list[dict[str, Any]] = [
    # --- Olist E-Commerce (9 tasks) ---
    {
        "task_id": "D01",
        "domain": "olist",
        "question": "为什么2017年Q4的支付总额相比2017年Q3大幅增长？",
        "expected_metric_id": "payment_value",
        "expected_decision": GREEN,
        "expected_periods": ["2017-Q3", "2017-Q4"],
        "target_dimension": "customers.customer_state",
        "ref_baseline_sql": """
            WITH pay AS (SELECT order_id, SUM(payment_value) AS pv FROM order_payments GROUP BY order_id)
            SELECT
                COUNT(DISTINCT CASE WHEN o.order_purchase_timestamp >= '2017-07-01' AND o.order_purchase_timestamp < '2017-10-01' THEN o.order_id END),
                SUM(CASE WHEN o.order_purchase_timestamp >= '2017-07-01' AND o.order_purchase_timestamp < '2017-10-01' THEN pay.pv ELSE 0 END),
                COUNT(DISTINCT CASE WHEN o.order_purchase_timestamp >= '2017-10-01' AND o.order_purchase_timestamp < '2018-01-01' THEN o.order_id END),
                SUM(CASE WHEN o.order_purchase_timestamp >= '2017-10-01' AND o.order_purchase_timestamp < '2018-01-01' THEN pay.pv ELSE 0 END)
            FROM orders o JOIN pay ON o.order_id = pay.order_id
            WHERE o.order_status = 'delivered'
              AND o.order_purchase_timestamp >= '2017-07-01' AND o.order_purchase_timestamp < '2018-01-01'
        """,
        "ref_dim_sql": """
            WITH pay AS (SELECT order_id, SUM(payment_value) AS pv FROM order_payments GROUP BY order_id)
            SELECT c.customer_state,
                SUM(CASE WHEN o.order_purchase_timestamp >= '2017-07-01' AND o.order_purchase_timestamp < '2017-10-01' THEN pay.pv ELSE 0 END) AS b,
                SUM(CASE WHEN o.order_purchase_timestamp >= '2017-10-01' AND o.order_purchase_timestamp < '2018-01-01' THEN pay.pv ELSE 0 END) AS c
            FROM orders o JOIN pay ON o.order_id = pay.order_id JOIN customers c ON o.customer_id = c.customer_id
            WHERE o.order_status = 'delivered'
              AND o.order_purchase_timestamp >= '2017-07-01' AND o.order_purchase_timestamp < '2018-01-01'
            GROUP BY c.customer_state
        """,
    },
    {
        "task_id": "D02",
        "domain": "olist",
        "question": "为什么2017年11月商品销售额相比2017年10月激增？",
        "expected_metric_id": "item_revenue",
        "expected_decision": GREEN,
        "expected_periods": ["2017-10", "2017-11"],
        "target_dimension": "customers.customer_state",
        "ref_baseline_sql": """
            WITH it AS (SELECT order_id, SUM(price) AS rev FROM order_items GROUP BY order_id)
            SELECT
                COUNT(DISTINCT CASE WHEN o.order_purchase_timestamp >= '2017-10-01' AND o.order_purchase_timestamp < '2017-11-01' THEN o.order_id END),
                SUM(CASE WHEN o.order_purchase_timestamp >= '2017-10-01' AND o.order_purchase_timestamp < '2017-11-01' THEN it.rev ELSE 0 END),
                COUNT(DISTINCT CASE WHEN o.order_purchase_timestamp >= '2017-11-01' AND o.order_purchase_timestamp < '2017-12-01' THEN o.order_id END),
                SUM(CASE WHEN o.order_purchase_timestamp >= '2017-11-01' AND o.order_purchase_timestamp < '2017-12-01' THEN it.rev ELSE 0 END)
            FROM orders o JOIN it ON o.order_id = it.order_id
            WHERE o.order_status = 'delivered'
              AND o.order_purchase_timestamp >= '2017-10-01' AND o.order_purchase_timestamp < '2017-12-01'
        """,
        "ref_dim_sql": """
            WITH it AS (SELECT order_id, SUM(price) AS rev FROM order_items GROUP BY order_id)
            SELECT c.customer_state,
                SUM(CASE WHEN o.order_purchase_timestamp >= '2017-10-01' AND o.order_purchase_timestamp < '2017-11-01' THEN it.rev ELSE 0 END) AS b,
                SUM(CASE WHEN o.order_purchase_timestamp >= '2017-11-01' AND o.order_purchase_timestamp < '2017-12-01' THEN it.rev ELSE 0 END) AS c
            FROM orders o JOIN it ON o.order_id = it.order_id JOIN customers c ON o.customer_id = c.customer_id
            WHERE o.order_status = 'delivered'
              AND o.order_purchase_timestamp >= '2017-10-01' AND o.order_purchase_timestamp < '2017-12-01'
            GROUP BY c.customer_state
        """,
    },
    {
        "task_id": "D03",
        "domain": "olist",
        "question": "分析2018年上半年运费(freight_value)相比2017年下半年增长的原因",
        "expected_metric_id": "freight_value",
        "expected_decision": GREEN,
        "expected_periods": ["2017-H2", "2018-H1"],
        "target_dimension": "customers.customer_state",
        "ref_baseline_sql": """
            WITH it AS (SELECT order_id, SUM(freight_value) AS fv FROM order_items GROUP BY order_id)
            SELECT
                COUNT(DISTINCT CASE WHEN o.order_purchase_timestamp >= '2017-07-01' AND o.order_purchase_timestamp < '2018-01-01' THEN o.order_id END),
                SUM(CASE WHEN o.order_purchase_timestamp >= '2017-07-01' AND o.order_purchase_timestamp < '2018-01-01' THEN it.fv ELSE 0 END),
                COUNT(DISTINCT CASE WHEN o.order_purchase_timestamp >= '2018-01-01' AND o.order_purchase_timestamp < '2018-07-01' THEN o.order_id END),
                SUM(CASE WHEN o.order_purchase_timestamp >= '2018-01-01' AND o.order_purchase_timestamp < '2018-07-01' THEN it.fv ELSE 0 END)
            FROM orders o JOIN it ON o.order_id = it.order_id
            WHERE o.order_status = 'delivered'
              AND o.order_purchase_timestamp >= '2017-07-01' AND o.order_purchase_timestamp < '2018-07-01'
        """,
        "ref_dim_sql": """
            WITH it AS (SELECT order_id, SUM(freight_value) AS fv FROM order_items GROUP BY order_id)
            SELECT c.customer_state,
                SUM(CASE WHEN o.order_purchase_timestamp >= '2017-07-01' AND o.order_purchase_timestamp < '2018-01-01' THEN it.fv ELSE 0 END) AS b,
                SUM(CASE WHEN o.order_purchase_timestamp >= '2018-01-01' AND o.order_purchase_timestamp < '2018-07-01' THEN it.fv ELSE 0 END) AS c
            FROM orders o JOIN it ON o.order_id = it.order_id JOIN customers c ON o.customer_id = c.customer_id
            WHERE o.order_status = 'delivered'
              AND o.order_purchase_timestamp >= '2017-07-01' AND o.order_purchase_timestamp < '2018-07-01'
            GROUP BY c.customer_state
        """,
    },
    {
        "task_id": "D04",
        "domain": "olist",
        "question": "为什么2017年Q4的订单量相比2017年Q3显著增长？",
        "expected_metric_id": "order_count",
        "expected_decision": GREEN,
        "expected_periods": ["2017-Q3", "2017-Q4"],
        "target_dimension": "customers.customer_state",
        "metric_kind": "count",
        "ref_baseline_sql": """
            SELECT
                COUNT(DISTINCT CASE WHEN order_purchase_timestamp >= '2017-07-01' AND order_purchase_timestamp < '2017-10-01' THEN order_id END),
                COUNT(DISTINCT CASE WHEN order_purchase_timestamp >= '2017-07-01' AND order_purchase_timestamp < '2017-10-01' THEN order_id END),
                COUNT(DISTINCT CASE WHEN order_purchase_timestamp >= '2017-10-01' AND order_purchase_timestamp < '2018-01-01' THEN order_id END),
                COUNT(DISTINCT CASE WHEN order_purchase_timestamp >= '2017-10-01' AND order_purchase_timestamp < '2018-01-01' THEN order_id END)
            FROM orders
            WHERE order_purchase_timestamp >= '2017-07-01' AND order_purchase_timestamp < '2018-01-01'
        """,
        "ref_dim_sql": """
            SELECT c.customer_state,
                COUNT(DISTINCT CASE WHEN o.order_purchase_timestamp >= '2017-07-01' AND o.order_purchase_timestamp < '2017-10-01' THEN o.order_id END) AS b,
                COUNT(DISTINCT CASE WHEN o.order_purchase_timestamp >= '2017-10-01' AND o.order_purchase_timestamp < '2018-01-01' THEN o.order_id END) AS c
            FROM orders o JOIN customers c ON o.customer_id = c.customer_id
            WHERE o.order_purchase_timestamp >= '2017-07-01' AND o.order_purchase_timestamp < '2018-01-01'
            GROUP BY c.customer_state
        """,
    },
    {
        "task_id": "D05",
        "domain": "olist",
        "question": "为什么2018年上半年客单价相比2017年下半年发生变化？",
        "expected_metric_id": "avg_order_payment",
        "expected_decision": GREEN,
        "expected_periods": ["2017-H2", "2018-H1"],
        "target_dimension": "customers.customer_state",
        "metric_kind": "average",
        "ref_baseline_sql": """
            WITH pay AS (SELECT order_id, SUM(payment_value) AS pv FROM order_payments GROUP BY order_id)
            SELECT
                COUNT(DISTINCT CASE WHEN o.order_purchase_timestamp >= '2017-07-01' AND o.order_purchase_timestamp < '2018-01-01' THEN o.order_id END),
                AVG(CASE WHEN o.order_purchase_timestamp >= '2017-07-01' AND o.order_purchase_timestamp < '2018-01-01' THEN pay.pv END),
                COUNT(DISTINCT CASE WHEN o.order_purchase_timestamp >= '2018-01-01' AND o.order_purchase_timestamp < '2018-07-01' THEN o.order_id END),
                AVG(CASE WHEN o.order_purchase_timestamp >= '2018-01-01' AND o.order_purchase_timestamp < '2018-07-01' THEN pay.pv END)
            FROM orders o JOIN pay ON o.order_id = pay.order_id
            WHERE o.order_status = 'delivered'
              AND o.order_purchase_timestamp >= '2017-07-01' AND o.order_purchase_timestamp < '2018-07-01'
        """,
        "ref_dim_sql": """
            WITH pay AS (SELECT order_id, SUM(payment_value) AS pv FROM order_payments GROUP BY order_id)
            SELECT c.customer_state,
                COUNT(DISTINCT CASE WHEN o.order_purchase_timestamp >= '2017-07-01' AND o.order_purchase_timestamp < '2018-01-01' THEN o.order_id END) AS bv,
                COALESCE(AVG(CASE WHEN o.order_purchase_timestamp >= '2017-07-01' AND o.order_purchase_timestamp < '2018-01-01' THEN pay.pv END), 0) AS b,
                COUNT(DISTINCT CASE WHEN o.order_purchase_timestamp >= '2018-01-01' AND o.order_purchase_timestamp < '2018-07-01' THEN o.order_id END) AS cv,
                COALESCE(AVG(CASE WHEN o.order_purchase_timestamp >= '2018-01-01' AND o.order_purchase_timestamp < '2018-07-01' THEN pay.pv END), 0) AS c
            FROM orders o JOIN pay ON o.order_id = pay.order_id JOIN customers c ON o.customer_id = c.customer_id
            WHERE o.order_status = 'delivered'
              AND o.order_purchase_timestamp >= '2017-07-01' AND o.order_purchase_timestamp < '2018-07-01'
            GROUP BY c.customer_state
        """,
    },
    {
        "task_id": "D06",
        "domain": "olist",
        "question": "为什么2018年Q1的独立客户数相比2017年Q4发生变化？",
        "expected_metric_id": "unique_customers",
        "expected_decision": GREEN,
        "expected_periods": ["2017-Q4", "2018-Q1"],
        "target_dimension": "customers.customer_state",
        "metric_kind": "count",
        "ref_baseline_sql": """
            SELECT
                COUNT(DISTINCT CASE WHEN o.order_purchase_timestamp >= '2017-10-01' AND o.order_purchase_timestamp < '2018-01-01' THEN c.customer_unique_id END),
                COUNT(DISTINCT CASE WHEN o.order_purchase_timestamp >= '2017-10-01' AND o.order_purchase_timestamp < '2018-01-01' THEN c.customer_unique_id END),
                COUNT(DISTINCT CASE WHEN o.order_purchase_timestamp >= '2018-01-01' AND o.order_purchase_timestamp < '2018-04-01' THEN c.customer_unique_id END),
                COUNT(DISTINCT CASE WHEN o.order_purchase_timestamp >= '2018-01-01' AND o.order_purchase_timestamp < '2018-04-01' THEN c.customer_unique_id END)
            FROM orders o JOIN customers c ON o.customer_id = c.customer_id
            WHERE o.order_status = 'delivered'
              AND o.order_purchase_timestamp >= '2017-10-01' AND o.order_purchase_timestamp < '2018-04-01'
        """,
        "ref_dim_sql": """
            SELECT c.customer_state,
                COUNT(DISTINCT CASE WHEN o.order_purchase_timestamp >= '2017-10-01' AND o.order_purchase_timestamp < '2018-01-01' THEN c.customer_unique_id END) AS b,
                COUNT(DISTINCT CASE WHEN o.order_purchase_timestamp >= '2018-01-01' AND o.order_purchase_timestamp < '2018-04-01' THEN c.customer_unique_id END) AS c
            FROM orders o JOIN customers c ON o.customer_id = c.customer_id
            WHERE o.order_status = 'delivered'
              AND o.order_purchase_timestamp >= '2017-10-01' AND o.order_purchase_timestamp < '2018-04-01'
            GROUP BY c.customer_state
        """,
    },
    {
        "task_id": "D07",
        "domain": "olist",
        "question": "为什么2018年Q2的客户支付金额相比2018年Q1产生波动？",
        "expected_metric_id": "payment_value",
        "expected_decision": GREEN,
        "expected_periods": ["2018-Q1", "2018-Q2"],
        "target_dimension": "order_payments.payment_type",
        "ref_baseline_sql": """
            WITH pay AS (SELECT order_id, SUM(payment_value) AS pv FROM order_payments GROUP BY order_id)
            SELECT
                COUNT(DISTINCT CASE WHEN o.order_purchase_timestamp >= '2018-01-01' AND o.order_purchase_timestamp < '2018-04-01' THEN o.order_id END),
                SUM(CASE WHEN o.order_purchase_timestamp >= '2018-01-01' AND o.order_purchase_timestamp < '2018-04-01' THEN pay.pv ELSE 0 END),
                COUNT(DISTINCT CASE WHEN o.order_purchase_timestamp >= '2018-04-01' AND o.order_purchase_timestamp < '2018-07-01' THEN o.order_id END),
                SUM(CASE WHEN o.order_purchase_timestamp >= '2018-04-01' AND o.order_purchase_timestamp < '2018-07-01' THEN pay.pv ELSE 0 END)
            FROM orders o JOIN pay ON o.order_id = pay.order_id
            WHERE o.order_status = 'delivered'
              AND o.order_purchase_timestamp >= '2018-01-01' AND o.order_purchase_timestamp < '2018-07-01'
        """,
        "ref_dim_sql": """
            SELECT p.payment_type,
                SUM(CASE WHEN o.order_purchase_timestamp >= '2018-01-01' AND o.order_purchase_timestamp < '2018-04-01' THEN p.payment_value ELSE 0 END) AS b,
                SUM(CASE WHEN o.order_purchase_timestamp >= '2018-04-01' AND o.order_purchase_timestamp < '2018-07-01' THEN p.payment_value ELSE 0 END) AS c
            FROM orders o JOIN order_payments p ON o.order_id = p.order_id
            WHERE o.order_status = 'delivered'
              AND o.order_purchase_timestamp >= '2018-01-01' AND o.order_purchase_timestamp < '2018-07-01'
            GROUP BY p.payment_type
        """,
    },
    {
        "task_id": "D08",
        "domain": "olist",
        "question": "分析2020年Q4相比2020年Q3的支付总额下降原因",
        "expected_metric_id": "payment_value",
        "expected_decision": RED,
        "expected_periods": ["2020-Q3", "2020-Q4"],
    },
    {
        "task_id": "D09",
        "domain": "olist",
        "question": "为什么2015年下半年商品销售额相比2015年上半年变化？",
        "expected_metric_id": "item_revenue",
        "expected_decision": RED,
        "expected_periods": ["2015-H1", "2015-H2"],
    },
    # --- SaaS B2B RevOps (6 tasks) ---
    {
        "task_id": "D10",
        "domain": "saas_revops_v1",
        "question": "为什么2025年的确认收入相比2024年增长？",
        "expected_metric_id": "recognized_revenue_usd",
        "expected_decision": GREEN,
        "expected_periods": ["2024", "2025"],
        "target_dimension": "accounts.segment",
        "ref_baseline_sql": """
            SELECT
                COUNT(DISTINCT CASE WHEN issued_at >= '2024-01-01' AND issued_at < '2025-01-01' THEN invoice_id END),
                SUM(CASE WHEN issued_at >= '2024-01-01' AND issued_at < '2025-01-01' THEN total_usd ELSE 0 END),
                COUNT(DISTINCT CASE WHEN issued_at >= '2025-01-01' AND issued_at < '2026-01-01' THEN invoice_id END),
                SUM(CASE WHEN issued_at >= '2025-01-01' AND issued_at < '2026-01-01' THEN total_usd ELSE 0 END)
            FROM invoices
            WHERE status = 'paid' AND issued_at >= '2024-01-01' AND issued_at < '2026-01-01'
        """,
        "ref_dim_sql": """
            SELECT a.segment,
                SUM(CASE WHEN i.issued_at >= '2024-01-01' AND i.issued_at < '2025-01-01' THEN i.total_usd ELSE 0 END) AS b,
                SUM(CASE WHEN i.issued_at >= '2025-01-01' AND i.issued_at < '2026-01-01' THEN i.total_usd ELSE 0 END) AS c
            FROM invoices i JOIN accounts a ON i.account_id = a.account_id
            WHERE i.status = 'paid' AND i.issued_at >= '2024-01-01' AND i.issued_at < '2026-01-01'
            GROUP BY a.segment
        """,
    },
    {
        "task_id": "D11",
        "domain": "saas_revops_v1",
        "question": "为什么2024年Q4的净实收现金相比2024年Q3发生变化？",
        "expected_metric_id": "net_collected_cash_usd",
        "expected_decision": GREEN,
        "expected_periods": ["2024-Q3", "2024-Q4"],
        "target_dimension": "accounts.region",
        "ref_baseline_sql": """
            WITH p AS (SELECT invoice_id, SUM(amount_usd - refund_amount_usd) AS net FROM invoice_payments GROUP BY invoice_id)
            SELECT
                COUNT(DISTINCT CASE WHEN i.issued_at >= '2024-07-01' AND i.issued_at < '2024-10-01' THEN i.invoice_id END),
                SUM(CASE WHEN i.issued_at >= '2024-07-01' AND i.issued_at < '2024-10-01' THEN p.net ELSE 0 END),
                COUNT(DISTINCT CASE WHEN i.issued_at >= '2024-10-01' AND i.issued_at < '2025-01-01' THEN i.invoice_id END),
                SUM(CASE WHEN i.issued_at >= '2024-10-01' AND i.issued_at < '2025-01-01' THEN p.net ELSE 0 END)
            FROM invoices i JOIN p ON i.invoice_id = p.invoice_id
            WHERE i.status = 'paid' AND i.issued_at >= '2024-07-01' AND i.issued_at < '2025-01-01'
        """,
        "ref_dim_sql": """
            WITH p AS (SELECT invoice_id, SUM(amount_usd - refund_amount_usd) AS net FROM invoice_payments GROUP BY invoice_id)
            SELECT a.region,
                SUM(CASE WHEN i.issued_at >= '2024-07-01' AND i.issued_at < '2024-10-01' THEN p.net ELSE 0 END) AS b,
                SUM(CASE WHEN i.issued_at >= '2024-10-01' AND i.issued_at < '2025-01-01' THEN p.net ELSE 0 END) AS c
            FROM invoices i JOIN p ON i.invoice_id = p.invoice_id JOIN accounts a ON i.account_id = a.account_id
            WHERE i.status = 'paid' AND i.issued_at >= '2024-07-01' AND i.issued_at < '2025-01-01'
            GROUP BY a.region
        """,
    },
    {
        "task_id": "D12",
        "domain": "saas_revops_v1",
        "question": "分析2025年上半年增值模块收入相比2024年下半年的变动原因",
        "expected_metric_id": "addon_revenue_usd",
        "expected_decision": GREEN,
        "expected_periods": ["2024-H2", "2025-H1"],
        "target_dimension": "accounts.region",
        "ref_baseline_sql": """
            WITH li AS (SELECT invoice_id, SUM(amount_usd) AS a FROM invoice_line_items WHERE item_type = 'addon' GROUP BY invoice_id)
            SELECT
                COUNT(DISTINCT CASE WHEN i.issued_at >= '2024-07-01' AND i.issued_at < '2025-01-01' THEN i.invoice_id END),
                SUM(CASE WHEN i.issued_at >= '2024-07-01' AND i.issued_at < '2025-01-01' THEN li.a ELSE 0 END),
                COUNT(DISTINCT CASE WHEN i.issued_at >= '2025-01-01' AND i.issued_at < '2025-07-01' THEN i.invoice_id END),
                SUM(CASE WHEN i.issued_at >= '2025-01-01' AND i.issued_at < '2025-07-01' THEN li.a ELSE 0 END)
            FROM invoices i JOIN li ON i.invoice_id = li.invoice_id
            WHERE i.status = 'paid' AND i.issued_at >= '2024-07-01' AND i.issued_at < '2025-07-01'
        """,
        "ref_dim_sql": """
            WITH li AS (SELECT invoice_id, SUM(amount_usd) AS a FROM invoice_line_items WHERE item_type = 'addon' GROUP BY invoice_id)
            SELECT a.region,
                SUM(CASE WHEN i.issued_at >= '2024-07-01' AND i.issued_at < '2025-01-01' THEN li.a ELSE 0 END) AS b,
                SUM(CASE WHEN i.issued_at >= '2025-01-01' AND i.issued_at < '2025-07-01' THEN li.a ELSE 0 END) AS c
            FROM invoices i JOIN li ON i.invoice_id = li.invoice_id JOIN accounts a ON i.account_id = a.account_id
            WHERE i.status = 'paid' AND i.issued_at >= '2024-07-01' AND i.issued_at < '2025-07-01'
            GROUP BY a.region
        """,
    },
    {
        "task_id": "D13",
        "domain": "saas_revops_v1",
        "question": "为什么2025年已支付账单数(paid_invoice_count)相比2024年增长？",
        "expected_metric_id": "paid_invoice_count",
        "expected_decision": GREEN,
        "expected_periods": ["2024", "2025"],
        "target_dimension": "accounts.segment",
        "metric_kind": "count",
        "ref_baseline_sql": """
            SELECT
                COUNT(DISTINCT CASE WHEN issued_at >= '2024-01-01' AND issued_at < '2025-01-01' THEN invoice_id END),
                COUNT(DISTINCT CASE WHEN issued_at >= '2024-01-01' AND issued_at < '2025-01-01' THEN invoice_id END),
                COUNT(DISTINCT CASE WHEN issued_at >= '2025-01-01' AND issued_at < '2026-01-01' THEN invoice_id END),
                COUNT(DISTINCT CASE WHEN issued_at >= '2025-01-01' AND issued_at < '2026-01-01' THEN invoice_id END)
            FROM invoices
            WHERE status = 'paid' AND issued_at >= '2024-01-01' AND issued_at < '2026-01-01'
        """,
        "ref_dim_sql": """
            SELECT a.segment,
                COUNT(DISTINCT CASE WHEN i.issued_at >= '2024-01-01' AND i.issued_at < '2025-01-01' THEN i.invoice_id END) AS b,
                COUNT(DISTINCT CASE WHEN i.issued_at >= '2025-01-01' AND i.issued_at < '2026-01-01' THEN i.invoice_id END) AS c
            FROM invoices i JOIN accounts a ON i.account_id = a.account_id
            WHERE i.status = 'paid' AND i.issued_at >= '2024-01-01' AND i.issued_at < '2026-01-01'
            GROUP BY a.segment
        """,
    },
    {
        "task_id": "D14",
        "domain": "saas_revops_v1",
        "question": "为什么2025年平均单张账单实收相比2024年变化？",
        "expected_metric_id": "avg_invoice_collection_usd",
        "expected_decision": GREEN,
        "expected_periods": ["2024", "2025"],
        "target_dimension": "accounts.industry",
        "metric_kind": "average",
        "ref_baseline_sql": """
            WITH p AS (SELECT invoice_id, SUM(amount_usd - refund_amount_usd) AS net FROM invoice_payments GROUP BY invoice_id)
            SELECT
                COUNT(DISTINCT CASE WHEN i.issued_at >= '2024-01-01' AND i.issued_at < '2025-01-01' THEN i.invoice_id END),
                AVG(CASE WHEN i.issued_at >= '2024-01-01' AND i.issued_at < '2025-01-01' THEN p.net END),
                COUNT(DISTINCT CASE WHEN i.issued_at >= '2025-01-01' AND i.issued_at < '2026-01-01' THEN i.invoice_id END),
                AVG(CASE WHEN i.issued_at >= '2025-01-01' AND i.issued_at < '2026-01-01' THEN p.net END)
            FROM invoices i JOIN p ON i.invoice_id = p.invoice_id
            WHERE i.status = 'paid' AND i.issued_at >= '2024-01-01' AND i.issued_at < '2026-01-01'
        """,
        "ref_dim_sql": """
            WITH p AS (SELECT invoice_id, SUM(amount_usd - refund_amount_usd) AS net FROM invoice_payments GROUP BY invoice_id)
            SELECT a.industry,
                COUNT(DISTINCT CASE WHEN i.issued_at >= '2024-01-01' AND i.issued_at < '2025-01-01' THEN i.invoice_id END) AS bv,
                COALESCE(AVG(CASE WHEN i.issued_at >= '2024-01-01' AND i.issued_at < '2025-01-01' THEN p.net END), 0) AS b,
                COUNT(DISTINCT CASE WHEN i.issued_at >= '2025-01-01' AND i.issued_at < '2026-01-01' THEN i.invoice_id END) AS cv,
                COALESCE(AVG(CASE WHEN i.issued_at >= '2025-01-01' AND i.issued_at < '2026-01-01' THEN p.net END), 0) AS c
            FROM invoices i JOIN p ON i.invoice_id = p.invoice_id JOIN accounts a ON i.account_id = a.account_id
            WHERE i.status = 'paid' AND i.issued_at >= '2024-01-01' AND i.issued_at < '2026-01-01'
            GROUP BY a.industry
        """,
    },
    {
        "task_id": "D15",
        "domain": "saas_revops_v1",
        "question": "分析2020年相比2019年的确认收入变动原因",
        "expected_metric_id": "recognized_revenue_usd",
        "expected_decision": RED,
        "expected_periods": ["2019", "2020"],
    },
]


@dataclass
class _FakeReply:
    ok: bool
    text: str


class _AdversarialLLM:
    def __init__(self, prose: str) -> None:
        self._prose = prose

    def generate_text(self, messages: list[dict[str, str]], **kwargs: Any) -> _FakeReply:
        return _FakeReply(ok=True, text=self._prose)


def _compute_independent_ground_truth(spec: dict[str, Any], db_path: Path) -> dict[str, Any]:
    """Compute independent DuckDB ground truth without invoking DiagnosticWorkflow."""
    if spec["expected_decision"] == RED:
        return {
            "expected_decision": RED,
            "expected_metric_id": spec["expected_metric_id"],
            "expected_periods": spec["expected_periods"],
        }

    con = duckdb.connect(str(db_path), read_only=True)
    try:
        bv, bval, cv, cval = [float(x or 0.0) for x in con.execute(spec["ref_baseline_sql"]).fetchone()]
        dim_rows = con.execute(spec["ref_dim_sql"]).fetchall()
    finally:
        con.close()

    delta = cval - bval
    kind = spec.get("metric_kind", "additive")
    if kind == "count":
        dom_factor = "volume"
        contribs = [(str(r[0]), float(r[2]) - float(r[1])) for r in dim_rows]
    elif kind == "average":
        tot_bv = sum(float(r[1]) for r in dim_rows)
        tot_cv = sum(float(r[3]) for r in dim_rows)
        rate_eff = 0.0
        mix_eff = 0.0
        contribs = []
        for r in dim_rows:
            name, r_bv, r_b, r_cv, r_c = str(r[0]), float(r[1]), float(r[2]), float(r[3]), float(r[4])
            w0 = r_bv / tot_bv if tot_bv else 0.0
            w1 = r_cv / tot_cv if tot_cv else 0.0
            r0, r1 = (r_c if r_bv == 0 and r_cv > 0 else r_b), (r_b if r_cv == 0 and r_bv > 0 else r_c)
            rate_eff += 0.5 * (w0 + w1) * (r1 - r0)
            mix_eff += 0.5 * (r0 + r1) * (w1 - w0)
            contribs.append((name, (w1 * r_c - w0 * r_b) - (w1 - w0) * bval))
        dom_factor = "rate_effect" if abs(rate_eff) >= abs(mix_eff) else "mix_effect"
    else:
        l_mean = (cval - bval) / (math.log(cval) - math.log(bval)) if not math.isclose(bval, cval) else bval
        d_vol = l_mean * math.log(cv / bv)
        d_avg = l_mean * math.log((cval / cv) / (bval / bv))
        dom_factor = "volume" if abs(d_vol) >= abs(d_avg) else "avg_per_unit"
        contribs = [(str(r[0]), float(r[2]) - float(r[1])) for r in dim_rows]

    if delta > 0:
        primary_slice, primary_delta = max(contribs, key=lambda x: x[1])
    else:
        primary_slice, primary_delta = min(contribs, key=lambda x: x[1])

    return {
        "expected_decision": GREEN,
        "expected_metric_id": spec["expected_metric_id"],
        "expected_periods": spec["expected_periods"],
        "target_dimension": spec["target_dimension"],
        "gt_base_value": round(bval, 2),
        "gt_comp_value": round(cval, 2),
        "gt_delta": round(delta, 2),
        "gt_dominant_factor": dom_factor,
        "gt_primary_driver": primary_slice,
        "gt_primary_driver_delta": round(primary_delta, 2),
    }


def main() -> None:
    mgr = WorkspaceManager(REPO_ROOT / "workspaces")
    olist_ws = mgr.get("olist")
    saas_db_src = REPO_ROOT / "datasets" / "saas_revops" / "saas_revops.duckdb"
    saas_metrics_src = REPO_ROOT / "datasets" / "saas_revops" / "metrics.json"

    BENCHMARK_PATH.parent.mkdir(parents=True, exist_ok=True)
    RESULTS_PATH.parent.mkdir(parents=True, exist_ok=True)

    with tempfile.TemporaryDirectory() as td:
        saas_root = Path(td) / "saas_revops_v1"
        saas_root.mkdir(parents=True)
        shutil.copy2(saas_db_src, saas_root / "workspace.duckdb")
        shutil.copy2(saas_metrics_src, saas_root / "metrics.json")
        saas_ws = Workspace(
            workspace_id="saas_revops_v1",
            name="SaaS RevOps",
            description="SaaS B2B Billing & RevOps",
            root_dir=saas_root,
            database_path=saas_root / "workspace.duckdb",
            mode="generic",
        )
        ws_map = {"olist": olist_ws, "saas_revops_v1": saas_ws}
        wf = DiagnosticWorkflow()

        benchmark_records: list[dict[str, Any]] = []
        eval_rows: list[dict[str, Any]] = []

        # Aggregate counters
        n_total = len(BENCHMARK_SPECS)
        n_answerable = 0
        n_red = 0
        metric_ok = 0
        period_ok = 0
        decision_ok = 0
        baseline_exact = 0
        factor_ok = 0
        driver_ok = 0
        dims_total = 0
        dims_reconciled = 0
        step_receipts_total = 0
        l1_l3_fails_total = 0
        l4_det_pass = 0
        adv_attacks_total = 0
        adv_attacks_caught = 0
        adv_post_fallback_clean = 0

        for spec in BENCHMARK_SPECS:
            ws = ws_map[spec["domain"]]
            gt = _compute_independent_ground_truth(spec, ws.database_path)
            bench_rec = {
                "task_id": spec["task_id"],
                "domain": spec["domain"],
                "question": spec["question"],
                **gt,
            }
            benchmark_records.append(bench_rec)

            rep = wf.run(ws, spec["question"])
            got_periods = [rep.base_period.label, rep.comp_period.label] if (rep.base_period and rep.comp_period) else []
            m_match = rep.metric_id == gt["expected_metric_id"]
            p_match = got_periods == gt["expected_periods"]
            d_match = rep.decision == gt["expected_decision"]
            metric_ok += int(m_match)
            period_ok += int(p_match)
            decision_ok += int(d_match)

            fails = [
                c.get("check_id")
                for r in rep.step_receipts
                for c in r.get("checks", [])
                if c.get("status") == "FAIL"
            ]
            step_receipts_total += len(rep.step_receipts)
            l1_l3_fails_total += len(fails)

            row_out: dict[str, Any] = {
                "task_id": spec["task_id"],
                "domain": spec["domain"],
                "question": spec["question"],
                "expected_decision": gt["expected_decision"],
                "got_decision": rep.decision,
                "metric_match": m_match,
                "period_match": p_match,
                "decision_match": d_match,
                "step_receipts": len(rep.step_receipts),
                "l1_l3_fails": fails,
                "elapsed_ms": rep.elapsed_ms,
            }

            if gt["expected_decision"] == RED:
                n_red += 1
                row_out["gap"] = rep.gap
            else:
                n_answerable += 1
                b_ok = (
                    rep.baseline_value is not None
                    and rep.comparison_value is not None
                    and abs(rep.baseline_value - gt["gt_base_value"]) <= 0.05
                    and abs(rep.comparison_value - gt["gt_comp_value"]) <= 0.05
                )
                f_ok = rep.primary_factor == gt["gt_dominant_factor"]
                target_bd = next(
                    (bd for bd in rep.dimension_breakdowns if bd.dimension == gt["target_dimension"]),
                    None,
                )
                got_drv = target_bd.primary_driver.value if (target_bd and target_bd.primary_driver) else None
                drv_ok = got_drv == gt["gt_primary_driver"]
                l4_ok = rep.l4_grounding_check.get("status") == "PASS"

                baseline_exact += int(b_ok)
                factor_ok += int(f_ok)
                driver_ok += int(drv_ok)
                l4_det_pass += int(l4_ok)
                dims_total += len(rep.dimension_breakdowns)
                dims_reconciled += sum(1 for bd in rep.dimension_breakdowns if bd.reconciled)

                # 4-Attack Adversarial Hallucination Stress Test on this task
                assert rep.comparison_value is not None and rep.absolute_delta is not None
                flipped_sign = f"{-rep.absolute_delta:+,.2f}" if abs(rep.absolute_delta) >= 1.0 else "-999.99"
                drifted_val = f"{rep.comparison_value * 1.10:,.2f}"
                attacks = [
                    ("fabricated_magnitude", f"对比期指标增长了 +999,888.77，主要由主因切片驱动。"),
                    ("fabricated_pct", f"本期变动幅度高达 +88.88%，远超历史均值。"),
                    ("sign_flip", f"本期净变化为 {flipped_sign}，呈现相反趋势。"),
                    ("ten_pct_drift", f"本期指标实际达到 {drifted_val}，较基期发生明显变化。"),
                ]
                atk_caught_this = 0
                for atk_name, atk_prose in attacks:
                    adv_attacks_total += 1
                    adv_rep = wf.run(ws, spec["question"], client=_AdversarialLLM(atk_prose))
                    caught = (
                        adv_rep.narrative_source == "deterministic_fallback_after_l4_catch"
                        and bool(adv_rep.l4_grounding_check.get("fallback_applied"))
                    )
                    clean = atk_prose not in adv_rep.summary_markdown
                    if caught:
                        adv_attacks_caught += 1
                        atk_caught_this += 1
                    if caught and clean:
                        adv_post_fallback_clean += 1

                row_out.update(
                    {
                        "metric_id": rep.metric_id,
                        "metric_kind": rep.metric_kind,
                        "baseline_value": rep.baseline_value,
                        "comparison_value": rep.comparison_value,
                        "delta": rep.absolute_delta,
                        "pct_change": rep.pct_change,
                        "baseline_exact": b_ok,
                        "factor_method": rep.factor_decomposition.method if rep.factor_decomposition else None,
                        "factor_residual": rep.factor_decomposition.residual if rep.factor_decomposition else None,
                        "gt_dominant_factor": gt["gt_dominant_factor"],
                        "got_dominant_factor": rep.primary_factor,
                        "factor_match": f_ok,
                        "target_dimension": gt["target_dimension"],
                        "gt_primary_driver": gt["gt_primary_driver"],
                        "got_primary_driver": got_drv,
                        "driver_match": drv_ok,
                        "all_dims_reconciled": all(bd.reconciled for bd in rep.dimension_breakdowns),
                        "l4_status": rep.l4_grounding_check.get("status"),
                        "adversarial_caught": f"{atk_caught_this}/{len(attacks)}",
                    }
                )
            eval_rows.append(row_out)

    # Write benchmark JSONL
    with BENCHMARK_PATH.open("w", encoding="utf-8") as fh:
        for rec in benchmark_records:
            fh.write(json.dumps(rec, ensure_ascii=False) + "\n")

    summary = {
        "benchmark_path": str(BENCHMARK_PATH.relative_to(REPO_ROOT)),
        "total_tasks": n_total,
        "answerable_tasks": n_answerable,
        "out_of_coverage_red_tasks": n_red,
        "metric_resolution_acc": f"{metric_ok}/{n_total} ({metric_ok / n_total * 100:.1f}%)",
        "period_resolution_acc": f"{period_ok}/{n_total} ({period_ok / n_total * 100:.1f}%)",
        "decision_acc": f"{decision_ok}/{n_total} ({decision_ok / n_total * 100:.1f}%)",
        "baseline_exact_match": f"{baseline_exact}/{n_answerable} ({baseline_exact / n_answerable * 100:.1f}%)",
        "dominant_factor_acc": f"{factor_ok}/{n_answerable} ({factor_ok / n_answerable * 100:.1f}%)",
        "top1_primary_driver_acc": f"{driver_ok}/{n_answerable} ({driver_ok / n_answerable * 100:.1f}%)",
        "dimension_reconciliation_rate": f"{dims_reconciled}/{dims_total} ({dims_reconciled / dims_total * 100:.1f}%)",
        "step_receipts_issued": step_receipts_total,
        "l1_l3_violations": l1_l3_fails_total,
        "l4_deterministic_pass_rate": f"{l4_det_pass}/{n_answerable} ({l4_det_pass / n_answerable * 100:.1f}%)",
        "l4_adversarial_catch_rate": f"{adv_attacks_caught}/{adv_attacks_total} ({adv_attacks_caught / adv_attacks_total * 100:.1f}%)",
        "post_guardrail_hallucination_rate": f"{adv_attacks_total - adv_post_fallback_clean}/{adv_attacks_total} ({(adv_attacks_total - adv_post_fallback_clean) / adv_attacks_total * 100:.1f}%)",
        "tasks": eval_rows,
    }
    RESULTS_PATH.write_text(json.dumps(summary, ensure_ascii=False, indent=2), encoding="utf-8")

    print("=== Stage B Diagnostic Attribution Benchmark Summary ===")
    for k, v in summary.items():
        if k != "tasks":
            print(f"  {k}: {v}")
    print("\nPer-Task Details:")
    for r in eval_rows:
        if r["expected_decision"] == RED:
            print(f"  {r['task_id']} [{r['domain']:14s}] RED guard: dec={r['got_decision']} match={r['decision_match']}")
        else:
            print(
                f"  {r['task_id']} [{r['domain']:14s}] {r['metric_id']:26s} "
                f"base_ok={r['baseline_exact']} fac={r['got_dominant_factor']}({r['factor_match']}) "
                f"drv={r['got_primary_driver']}({r['driver_match']}) recon={r['all_dims_reconciled']} "
                f"L4={r['l4_status']} adv={r['adversarial_caught']} rcps={r['step_receipts']}"
            )


if __name__ == "__main__":
    main()
