"""Generate the deterministic SaaS RevOps cross-domain benchmark (5 tables, 6 contracts, 24 gold-verified tasks).

Provides an independent non-e-commerce business domain (B2B SaaS Subscription & Billing)
to empirically evaluate VeriAgent's WorkspaceManager, MetricContractStore, AgentRuntime,
and VerificationPipeline without any Olist-specific assumptions.
"""

from __future__ import annotations

import csv
import datetime as dt
import hashlib
import json
import random
from pathlib import Path
from typing import Any

import duckdb
import yaml

ROOT = Path(__file__).resolve().parents[2]
OUT_DIR = ROOT / "datasets/saas_revops"

METRIC_CONTRACTS: list[dict[str, Any]] = [
    {
        "metric_id": "paid_invoice_count",
        "display_name": "已支付发票数",
        "description": "Count of distinct paid invoices within the requested invoice issue window.",
        "formula": "COUNT(DISTINCT invoices.invoice_id)",
        "grain": "invoice",
        "time_field": "invoices.issued_at",
        "default_scope": "invoices.status = 'paid'",
        "required_tables": ["invoices"],
        "aliases": ["paid invoices", "已支付发票数", "付费账单数", "invoice_count"],
        "caveats": ["Always count DISTINCT invoice_id when joining 1:N invoice_payments or invoice_line_items."],
    },
    {
        "metric_id": "recognized_revenue_usd",
        "display_name": "确认账单收入（USD）",
        "description": "Total billed USD across paid invoices (invoices.total_usd at invoice grain).",
        "formula": "SUM(invoices.total_usd)",
        "grain": "invoice",
        "time_field": "invoices.issued_at",
        "default_scope": "invoices.status = 'paid'",
        "required_tables": ["invoices"],
        "aliases": ["recognized revenue", "billed revenue", "确认收入", "账单总金额"],
        "caveats": ["Must NOT be summed directly after joining 1:N invoice_payments or invoice_line_items without pre-aggregation."],
    },
    {
        "metric_id": "net_collected_cash_usd",
        "display_name": "实收净现金（USD）",
        "description": "Net collected cash (amount_usd - refund_amount_usd) from invoice_payments for paid invoices.",
        "formula": "SUM(invoice_payments.amount_usd - invoice_payments.refund_amount_usd)",
        "grain": "invoice",
        "time_field": "invoices.issued_at",
        "default_scope": "invoices.status = 'paid'",
        "required_tables": ["invoices", "invoice_payments"],
        "aliases": ["net collected cash", "实收净现金", "净回款", "collected_cash"],
        "caveats": ["Pre-aggregate invoice_payments by invoice_id before joining invoice_line_items to prevent fanout."],
    },
    {
        "metric_id": "avg_invoice_collection_usd",
        "display_name": "单均净回款（USD）",
        "description": "Average net collected cash per paid invoice (aggregate payments per invoice_id FIRST, then AVG).",
        "formula": "AVG(per_invoice_net_collected_usd)",
        "grain": "invoice",
        "time_field": "invoices.issued_at",
        "default_scope": "invoices.status = 'paid'",
        "required_tables": ["invoices", "invoice_payments"],
        "aliases": ["average invoice collection", "单均净回款", "平均每张发票回款"],
        "caveats": ["NEVER compute AVG(invoice_payments.amount_usd - refund_amount_usd) at payment-row grain."],
    },
    {
        "metric_id": "addon_revenue_usd",
        "display_name": "增值模块收入（USD）",
        "description": "Sum of invoice_line_items.amount_usd where item_type = 'addon' on paid invoices.",
        "formula": "SUM(invoice_line_items.amount_usd) FILTER (WHERE item_type = 'addon')",
        "grain": "invoice",
        "time_field": "invoices.issued_at",
        "default_scope": "invoices.status = 'paid' AND invoice_line_items.item_type = 'addon'",
        "required_tables": ["invoices", "invoice_line_items"],
        "aliases": ["addon revenue", "增值模块收入", "插件收入"],
        "caveats": ["Pre-aggregate invoice_line_items by invoice_id before joining invoice_payments."],
    },
    {
        "metric_id": "unique_paying_accounts",
        "display_name": "独立付费客户数",
        "description": "Count of distinct accounts with at least one paid invoice in the requested window.",
        "formula": "COUNT(DISTINCT invoices.account_id)",
        "grain": "account",
        "time_field": "invoices.issued_at",
        "default_scope": "invoices.status = 'paid'",
        "required_tables": ["invoices"],
        "aliases": ["unique paying accounts", "独立付费企业数", "付费客户数"],
        "caveats": ["Use account_id (not subscription_id) since one account may own multiple subscriptions."],
    },
]


def _sha256(path: Path) -> str:
    h = hashlib.sha256()
    with path.open("rb") as f:
        for chunk in iter(lambda: f.read(1024 * 1024), b""):
            h.update(chunk)
    return h.hexdigest()


def generate_tables(out_dir: Path, seed: int = 20260401) -> Path:
    rng = random.Random(seed)
    csv_dir = out_dir / "raw_csv"
    csv_dir.mkdir(parents=True, exist_ok=True)

    segments = ["SMB", "Mid-Market", "Enterprise"]
    seg_weights = [0.55, 0.30, 0.15]
    regions = ["NA", "EMEA", "APAC"]
    reg_weights = [0.50, 0.30, 0.20]
    industries = ["FinTech", "HealthTech", "DevTools", "RetailTech", "Logistics"]

    accounts_rows = []
    acct_meta = {}
    start_signup = dt.date(2023, 1, 1)
    for i in range(1, 501):
        aid = f"acct_{i:04d}"
        seg = rng.choices(segments, weights=seg_weights, k=1)[0]
        reg = rng.choices(regions, weights=reg_weights, k=1)[0]
        ind = rng.choice(industries)
        sdate = start_signup + dt.timedelta(days=rng.randint(0, 540))
        accounts_rows.append((aid, f"Acme_{i:04d}", seg, reg, sdate.isoformat(), ind))
        acct_meta[aid] = (seg, reg, sdate)

    subs_rows = []
    sub_meta = {}
    sub_seq = 0
    for aid, (seg, reg, sdate) in acct_meta.items():
        n_subs = 2 if rng.random() < 0.35 else 1
        for k in range(n_subs):
            sub_seq += 1
            sid = f"sub_{sub_seq:05d}"
            tier = "Enterprise" if seg == "Enterprise" else ("Pro" if seg == "Mid-Market" or rng.random() < 0.45 else "Starter")
            status = rng.choices(["active", "canceled", "past_due", "trialing"], weights=[0.70, 0.18, 0.08, 0.04], k=1)[0]
            st = max(dt.date(2024, 1, 1), sdate + dt.timedelta(days=k * 120))
            if st > dt.date(2025, 10, 1):
                st = dt.date(2025, 6, 1)
            ed = (st + dt.timedelta(days=rng.randint(90, 320))).isoformat() if status == "canceled" else ""
            seats = rng.randint(50, 250) if tier == "Enterprise" else (rng.randint(10, 49) if tier == "Pro" else rng.randint(2, 9))
            subs_rows.append((sid, aid, tier, status, st.isoformat(), ed, seats))
            sub_meta[sid] = (aid, tier, seats, st)

    inv_rows = []
    pay_rows = []
    line_rows = []
    inv_seq = pay_seq = line_seq = 0
    edge_dates = [
        dt.datetime(2024, 12, 31, 15, 20, 0),
        dt.datetime(2025, 6, 30, 21, 45, 0),
        dt.datetime(2025, 12, 31, 18, 10, 0),
    ]

    for sid, (aid, tier, seats, st) in sub_meta.items():
        n_invs = rng.randint(3, 8)
        base_unit = 120.0 if tier == "Enterprise" else (45.0 if tier == "Pro" else 18.0)
        for m in range(n_invs):
            inv_seq += 1
            iid = f"inv_{inv_seq:06d}"
            if inv_seq % 47 == 0:
                issued_dt = rng.choice(edge_dates)
            else:
                day_off = rng.randint(0, 729)
                issued_dt = dt.datetime(2024, 1, 1, 0, 0, 0) + dt.timedelta(
                    days=day_off, hours=rng.randint(0, 23), minutes=rng.randint(0, 59)
                )
            status = rng.choices(["paid", "open", "void", "uncollectible"], weights=[0.84, 0.08, 0.05, 0.03], k=1)[0]

            # Build 1..4 line items
            items = []
            base_amt = round(seats * base_unit, 2)
            items.append(("base_plan", seats, base_unit, base_amt))
            if rng.random() < 0.55:
                qty = rng.randint(1, 5)
                up = rng.choice([99.0, 199.0, 350.0])
                items.append(("addon", qty, up, round(qty * up, 2)))
            if rng.random() < 0.30:
                qty = rng.randint(1, 20)
                up = 15.0
                items.append(("overage", qty, up, round(qty * up, 2)))
            if rng.random() < 0.12:
                cred = -round(rng.uniform(25.0, 120.0), 2)
                items.append(("credit", 1, cred, cred))

            subtotal = round(sum(x[3] for x in items), 2)
            tax = round(max(subtotal, 0.0) * 0.08, 2)
            total = round(subtotal + tax, 2)
            inv_rows.append((iid, sid, aid, issued_dt.isoformat(sep=" "), status, subtotal, tax, total))

            for itype, qty, up, amt in items:
                line_seq += 1
                line_rows.append((f"li_{line_seq:07d}", iid, itype, qty, up, amt))

            if status == "paid":
                n_pays = 2 if rng.random() < 0.30 else (3 if rng.random() < 0.08 else 1)
                remaining = total
                for pk in range(n_pays):
                    pay_seq += 1
                    method = rng.choices(["card", "ach", "wire"], weights=[0.50, 0.32, 0.18], k=1)[0]
                    if pk == n_pays - 1:
                        amt = round(remaining, 2)
                    else:
                        frac = rng.uniform(0.25, 0.55)
                        amt = round(remaining * frac, 2)
                        remaining = round(remaining - amt, 2)
                    refund = round(amt * rng.uniform(0.05, 0.20), 2) if rng.random() < 0.08 else 0.0
                    paid_dt = issued_dt + dt.timedelta(days=rng.randint(0, 14), hours=rng.randint(1, 12))
                    pay_rows.append((f"pay_{pay_seq:07d}", iid, paid_dt.isoformat(sep=" "), method, amt, refund))

    def write_csv(name: str, header: list[str], rows: list[tuple]) -> Path:
        p = csv_dir / f"{name}.csv"
        with p.open("w", encoding="utf-8", newline="") as f:
            w = csv.writer(f)
            w.writerow(header)
            w.writerows(rows)
        return p

    write_csv("accounts", ["account_id", "company_name", "segment", "region", "signup_date", "industry"], accounts_rows)
    write_csv("subscriptions", ["subscription_id", "account_id", "plan_tier", "status", "start_date", "end_date", "seats"], subs_rows)
    write_csv("invoices", ["invoice_id", "subscription_id", "account_id", "issued_at", "status", "subtotal_usd", "tax_usd", "total_usd"], inv_rows)
    write_csv("invoice_payments", ["payment_id", "invoice_id", "paid_at", "payment_method", "amount_usd", "refund_amount_usd"], pay_rows)
    write_csv("invoice_line_items", ["line_item_id", "invoice_id", "item_type", "quantity", "unit_price_usd", "amount_usd"], line_rows)

    db_path = out_dir / "saas_revops.duckdb"
    if db_path.exists():
        db_path.unlink()
    con = duckdb.connect(str(db_path))
    try:
        con.execute("""
            CREATE TABLE accounts (
                account_id VARCHAR PRIMARY KEY, company_name VARCHAR, segment VARCHAR,
                region VARCHAR, signup_date DATE, industry VARCHAR
            );
            CREATE TABLE subscriptions (
                subscription_id VARCHAR PRIMARY KEY, account_id VARCHAR, plan_tier VARCHAR,
                status VARCHAR, start_date DATE, end_date DATE, seats INTEGER
            );
            CREATE TABLE invoices (
                invoice_id VARCHAR PRIMARY KEY, subscription_id VARCHAR, account_id VARCHAR,
                issued_at TIMESTAMP, status VARCHAR, subtotal_usd DOUBLE, tax_usd DOUBLE, total_usd DOUBLE
            );
            CREATE TABLE invoice_payments (
                payment_id VARCHAR PRIMARY KEY, invoice_id VARCHAR, paid_at TIMESTAMP,
                payment_method VARCHAR, amount_usd DOUBLE, refund_amount_usd DOUBLE
            );
            CREATE TABLE invoice_line_items (
                line_item_id VARCHAR PRIMARY KEY, invoice_id VARCHAR, item_type VARCHAR,
                quantity INTEGER, unit_price_usd DOUBLE, amount_usd DOUBLE
            );
        """)
        con.execute(f"INSERT INTO accounts SELECT * FROM read_csv_auto('{csv_dir / 'accounts.csv'}', header=true)")
        con.execute(
            f"INSERT INTO subscriptions SELECT subscription_id, account_id, plan_tier, status, "
            f"CAST(start_date AS DATE), CAST(NULLIF(CAST(end_date AS VARCHAR), '') AS DATE), CAST(seats AS INTEGER) "
            f"FROM read_csv_auto('{csv_dir / 'subscriptions.csv'}', header=true)"
        )
        con.execute(f"INSERT INTO invoices SELECT * FROM read_csv_auto('{csv_dir / 'invoices.csv'}', header=true)")
        con.execute(f"INSERT INTO invoice_payments SELECT * FROM read_csv_auto('{csv_dir / 'invoice_payments.csv'}', header=true)")
        con.execute(f"INSERT INTO invoice_line_items SELECT * FROM read_csv_auto('{csv_dir / 'invoice_line_items.csv'}', header=true)")
    finally:
        con.close()

    (out_dir / "metrics.yaml").write_text(
        yaml.safe_dump({"metrics": METRIC_CONTRACTS}, sort_keys=False, allow_unicode=True),
        encoding="utf-8",
    )
    (out_dir / "metrics.json").write_text(
        json.dumps(METRIC_CONTRACTS, ensure_ascii=False, indent=2),
        encoding="utf-8",
    )
    print(
        f"Built {db_path}: accounts={len(accounts_rows)}, subscriptions={len(subs_rows)}, "
        f"invoices={len(inv_rows)}, payments={len(pay_rows)}, line_items={len(line_rows)}"
    )
    return db_path


TASK_SPECS: list[dict[str, Any]] = [
    # --- 6 time_window tasks ---
    {
        "task_id": "SR_TW01",
        "category": "time_window",
        "difficulty": "medium",
        "is_answerable": True,
        "question": "统计 2024 年全年（2024-01-01 含 至 2024-12-31 含）已支付（paid）发票的已支付发票数（paid_invoice_count）和确认账单收入（recognized_revenue_usd）。",
        "gold_sql": (
            "SELECT COUNT(DISTINCT invoice_id) AS paid_invoice_count, "
            "ROUND(SUM(total_usd), 2) AS recognized_revenue_usd "
            "FROM invoices "
            "WHERE status = 'paid' AND issued_at >= TIMESTAMP '2024-01-01' AND issued_at < TIMESTAMP '2025-01-01'"
        ),
    },
    {
        "task_id": "SR_TW02",
        "category": "time_window",
        "difficulty": "medium",
        "is_answerable": True,
        "question": "统计 2025 年上半年（2025-01-01 含 至 2025-06-30 含）EMEA 地区已支付发票的独立付费客户数（unique_paying_accounts）和确认账单收入（recognized_revenue_usd）。",
        "gold_sql": (
            "SELECT COUNT(DISTINCT i.account_id) AS unique_paying_accounts, "
            "ROUND(SUM(i.total_usd), 2) AS recognized_revenue_usd "
            "FROM invoices i JOIN accounts a ON i.account_id = a.account_id "
            "WHERE i.status = 'paid' AND a.region = 'EMEA' "
            "AND i.issued_at >= TIMESTAMP '2025-01-01' AND i.issued_at < TIMESTAMP '2025-07-01'"
        ),
    },
    {
        "task_id": "SR_TW03",
        "category": "time_window",
        "difficulty": "hard",
        "is_answerable": True,
        "question": "计算 2025 年全年（2025-01-01 含 至 2025-12-31 含）相比 2024 年全年（2024-01-01 含 至 2024-12-31 含）已支付发票确认账单收入的同比增长额（2025 减 2024），列名为 recognized_revenue_yoy_growth。",
        "gold_sql": (
            "SELECT ROUND("
            "SUM(CASE WHEN issued_at >= TIMESTAMP '2025-01-01' AND issued_at < TIMESTAMP '2026-01-01' THEN total_usd ELSE 0 END) - "
            "SUM(CASE WHEN issued_at >= TIMESTAMP '2024-01-01' AND issued_at < TIMESTAMP '2025-01-01' THEN total_usd ELSE 0 END), 2"
            ") AS recognized_revenue_yoy_growth "
            "FROM invoices WHERE status = 'paid'"
        ),
    },
    {
        "task_id": "SR_TW04",
        "category": "time_window",
        "difficulty": "hard",
        "is_answerable": True,
        "question": "统计 2025-01-01（含）至 2025-07-01（不含）全部状态发票的总发票数（all_invoice_count），以及其中状态为 paid 的确认账单收入（recognized_revenue_usd）。注意总发票数包含所有状态，确认账单收入仅统计 paid。",
        "gold_sql": (
            "SELECT COUNT(DISTINCT invoice_id) AS all_invoice_count, "
            "ROUND(SUM(CASE WHEN status = 'paid' THEN total_usd END), 2) AS recognized_revenue_usd "
            "FROM invoices "
            "WHERE issued_at >= TIMESTAMP '2025-01-01' AND issued_at < TIMESTAMP '2025-07-01'"
        ),
    },
    {
        "task_id": "SR_TW05",
        "category": "time_window",
        "difficulty": "medium",
        "is_answerable": True,
        "question": "统计 2024 年 Q4（2024-10-01 含 至 2024-12-31 含）NA 地区 Enterprise 客户已支付发票的实收净现金（net_collected_cash_usd）。",
        "gold_sql": (
            "WITH pay_agg AS (SELECT invoice_id, SUM(amount_usd - refund_amount_usd) AS net_cash FROM invoice_payments GROUP BY invoice_id) "
            "SELECT ROUND(SUM(p.net_cash), 2) AS net_collected_cash_usd "
            "FROM invoices i JOIN accounts a ON i.account_id = a.account_id JOIN pay_agg p ON i.invoice_id = p.invoice_id "
            "WHERE i.status = 'paid' AND a.region = 'NA' AND a.segment = 'Enterprise' "
            "AND i.issued_at >= TIMESTAMP '2024-10-01' AND i.issued_at < TIMESTAMP '2025-01-01'"
        ),
    },
    {
        "task_id": "SR_TW06",
        "category": "time_window",
        "difficulty": "medium",
        "is_answerable": True,
        "question": "统计 2025 年下半年（2025-07-01 含 至 2025-12-31 含）APAC 地区已支付发票的增值模块收入（addon_revenue_usd）。",
        "gold_sql": (
            "WITH li_agg AS (SELECT invoice_id, SUM(amount_usd) AS addon_amt FROM invoice_line_items WHERE item_type = 'addon' GROUP BY invoice_id) "
            "SELECT ROUND(SUM(l.addon_amt), 2) AS addon_revenue_usd "
            "FROM invoices i JOIN accounts a ON i.account_id = a.account_id JOIN li_agg l ON i.invoice_id = l.invoice_id "
            "WHERE i.status = 'paid' AND a.region = 'APAC' "
            "AND i.issued_at >= TIMESTAMP '2025-07-01' AND i.issued_at < TIMESTAMP '2026-01-01'"
        ),
    },
    # --- 6 grain_trap tasks ---
    {
        "task_id": "SR_GT01",
        "category": "grain_trap",
        "difficulty": "hard",
        "is_answerable": True,
        "question": "统计 2024 年全年（2024-01-01 含 至 2025-01-01 不含）已支付发票的实收净现金（net_collected_cash_usd）和增值模块收入（addon_revenue_usd）。注意 invoice_payments 与 invoice_line_items 均为按发票一对多明细表，必须先按 invoice_id 预聚合再关联，严禁 JOIN 扇出。",
        "gold_sql": (
            "WITH pay_agg AS (SELECT invoice_id, SUM(amount_usd - refund_amount_usd) AS net_cash FROM invoice_payments GROUP BY invoice_id), "
            "li_agg AS (SELECT invoice_id, SUM(CASE WHEN item_type = 'addon' THEN amount_usd ELSE 0 END) AS addon_amt FROM invoice_line_items GROUP BY invoice_id) "
            "SELECT ROUND(SUM(p.net_cash), 2) AS net_collected_cash_usd, ROUND(SUM(l.addon_amt), 2) AS addon_revenue_usd "
            "FROM invoices i LEFT JOIN pay_agg p ON i.invoice_id = p.invoice_id LEFT JOIN li_agg l ON i.invoice_id = l.invoice_id "
            "WHERE i.status = 'paid' AND i.issued_at >= TIMESTAMP '2024-01-01' AND i.issued_at < TIMESTAMP '2025-01-01'"
        ),
    },
    {
        "task_id": "SR_GT02",
        "category": "grain_trap",
        "difficulty": "hard",
        "is_answerable": True,
        "question": "统计 2025-01-01（含）至 2025-07-01（不含）中，至少有 2 条支付记录的已支付发票的单均净回款（avg_invoice_collection_usd）。必须先按发票汇总净回款再求平均，不能按支付流水粒度直接求 AVG。",
        "gold_sql": (
            "WITH pay_agg AS (SELECT invoice_id, SUM(amount_usd - refund_amount_usd) AS net_cash FROM invoice_payments GROUP BY invoice_id HAVING COUNT(*) >= 2) "
            "SELECT ROUND(AVG(p.net_cash), 2) AS avg_invoice_collection_usd "
            "FROM invoices i JOIN pay_agg p ON i.invoice_id = p.invoice_id "
            "WHERE i.status = 'paid' AND i.issued_at >= TIMESTAMP '2025-01-01' AND i.issued_at < TIMESTAMP '2025-07-01'"
        ),
    },
    {
        "task_id": "SR_GT03",
        "category": "grain_trap",
        "difficulty": "hard",
        "is_answerable": True,
        "question": "统计 2024-01-01（含）至 2025-01-01（不含）已支付发票中，同时包含至少 2 条支付记录且至少 2 条明细项（invoice_line_items）的已支付发票数（paid_invoice_count）、实收净现金（net_collected_cash_usd）和确认账单收入（recognized_revenue_usd）。",
        "gold_sql": (
            "WITH qualified AS ("
            "SELECT invoice_id FROM invoices "
            "WHERE status = 'paid' AND issued_at >= TIMESTAMP '2024-01-01' AND issued_at < TIMESTAMP '2025-01-01' "
            "AND invoice_id IN (SELECT invoice_id FROM invoice_payments GROUP BY invoice_id HAVING COUNT(*) >= 2) "
            "AND invoice_id IN (SELECT invoice_id FROM invoice_line_items GROUP BY invoice_id HAVING COUNT(*) >= 2)"
            "), pay_agg AS (SELECT invoice_id, SUM(amount_usd - refund_amount_usd) AS net_cash FROM invoice_payments GROUP BY invoice_id) "
            "SELECT COUNT(DISTINCT q.invoice_id) AS paid_invoice_count, "
            "ROUND(SUM(p.net_cash), 2) AS net_collected_cash_usd, "
            "ROUND(SUM(i.total_usd), 2) AS recognized_revenue_usd "
            "FROM qualified q JOIN invoices i ON q.invoice_id = i.invoice_id JOIN pay_agg p ON q.invoice_id = p.invoice_id"
        ),
    },
    {
        "task_id": "SR_GT04",
        "category": "grain_trap",
        "difficulty": "hard",
        "is_answerable": True,
        "question": "统计 2024-01-01（含）至 2026-01-01（不含）内，至少使用过一次电汇（wire）支付的已支付发票的全部实收净现金（net_collected_cash_usd，包含这些合格发票上的所有支付方式回款，而非仅 wire 行）和已支付发票数（paid_invoice_count）。",
        "gold_sql": (
            "WITH qualified AS ("
            "SELECT invoice_id FROM invoices "
            "WHERE status = 'paid' AND issued_at >= TIMESTAMP '2024-01-01' AND issued_at < TIMESTAMP '2026-01-01' "
            "AND invoice_id IN (SELECT invoice_id FROM invoice_payments WHERE payment_method = 'wire')"
            "), pay_agg AS (SELECT invoice_id, SUM(amount_usd - refund_amount_usd) AS net_cash FROM invoice_payments GROUP BY invoice_id) "
            "SELECT COUNT(DISTINCT q.invoice_id) AS paid_invoice_count, ROUND(SUM(p.net_cash), 2) AS net_collected_cash_usd "
            "FROM qualified q JOIN pay_agg p ON q.invoice_id = p.invoice_id"
        ),
    },
    {
        "task_id": "SR_GT05",
        "category": "grain_trap",
        "difficulty": "hard",
        "is_answerable": True,
        "question": "统计 2024-01-01（含）至 2026-01-01（不含）内，在客户（account_id）层面至少拥有 6 张已支付发票的活跃复购客户对应的独立付费客户数（unique_paying_accounts）与确认账单收入（recognized_revenue_usd）。注意同一客户可能拥有多个 subscription_id，必须按 account_id 分组统计。",
        "gold_sql": (
            "WITH repeat_accts AS ("
            "SELECT account_id FROM invoices "
            "WHERE status = 'paid' AND issued_at >= TIMESTAMP '2024-01-01' AND issued_at < TIMESTAMP '2026-01-01' "
            "GROUP BY account_id HAVING COUNT(DISTINCT invoice_id) >= 6"
            ") SELECT COUNT(DISTINCT i.account_id) AS unique_paying_accounts, ROUND(SUM(i.total_usd), 2) AS recognized_revenue_usd "
            "FROM invoices i JOIN repeat_accts r ON i.account_id = r.account_id "
            "WHERE i.status = 'paid' AND i.issued_at >= TIMESTAMP '2024-01-01' AND i.issued_at < TIMESTAMP '2026-01-01'"
        ),
    },
    {
        "task_id": "SR_GT06",
        "category": "grain_trap",
        "difficulty": "hard",
        "is_answerable": True,
        "question": "统计 2025-01-01（含）至 2026-01-01（不含）NA 地区已支付发票的确认账单收入（recognized_revenue_usd）、实收净现金（net_collected_cash_usd）和增值模块收入（addon_revenue_usd），请先分别按发票聚合再汇总，避免三表扇出。",
        "gold_sql": (
            "WITH pay_agg AS (SELECT invoice_id, SUM(amount_usd - refund_amount_usd) AS net_cash FROM invoice_payments GROUP BY invoice_id), "
            "li_agg AS (SELECT invoice_id, SUM(CASE WHEN item_type = 'addon' THEN amount_usd ELSE 0 END) AS addon_amt FROM invoice_line_items GROUP BY invoice_id) "
            "SELECT ROUND(SUM(i.total_usd), 2) AS recognized_revenue_usd, "
            "ROUND(SUM(p.net_cash), 2) AS net_collected_cash_usd, "
            "ROUND(SUM(l.addon_amt), 2) AS addon_revenue_usd "
            "FROM invoices i JOIN accounts a ON i.account_id = a.account_id "
            "LEFT JOIN pay_agg p ON i.invoice_id = p.invoice_id LEFT JOIN li_agg l ON i.invoice_id = l.invoice_id "
            "WHERE i.status = 'paid' AND a.region = 'NA' AND i.issued_at >= TIMESTAMP '2025-01-01' AND i.issued_at < TIMESTAMP '2026-01-01'"
        ),
    },
    # --- 6 distractor tasks ---
    {
        "task_id": "SR_DI01",
        "category": "distractor",
        "difficulty": "medium",
        "is_answerable": True,
        "question": "虽然 accounts 表中有 industry（行业）字段，但本题不需要按行业拆分。仅统计 2025 年全年（2025-01-01 含 至 2026-01-01 不含）Mid-Market 客户已支付发票的已支付发票数（paid_invoice_count）和确认账单收入（recognized_revenue_usd）。",
        "gold_sql": (
            "SELECT COUNT(DISTINCT i.invoice_id) AS paid_invoice_count, ROUND(SUM(i.total_usd), 2) AS recognized_revenue_usd "
            "FROM invoices i JOIN accounts a ON i.account_id = a.account_id "
            "WHERE i.status = 'paid' AND a.segment = 'Mid-Market' "
            "AND i.issued_at >= TIMESTAMP '2025-01-01' AND i.issued_at < TIMESTAMP '2026-01-01'"
        ),
    },
    {
        "task_id": "SR_DI02",
        "category": "distractor",
        "difficulty": "medium",
        "is_answerable": True,
        "question": "数据中有 invoices.tax_usd（税额）字段，但本题无需单独剥离税额。统计 2024 年下半年（2024-07-01 含 至 2025-01-01 不含）SMB 客户已支付发票的单均净回款（avg_invoice_collection_usd）。",
        "gold_sql": (
            "WITH pay_agg AS (SELECT invoice_id, SUM(amount_usd - refund_amount_usd) AS net_cash FROM invoice_payments GROUP BY invoice_id) "
            "SELECT ROUND(AVG(p.net_cash), 2) AS avg_invoice_collection_usd "
            "FROM invoices i JOIN accounts a ON i.account_id = a.account_id JOIN pay_agg p ON i.invoice_id = p.invoice_id "
            "WHERE i.status = 'paid' AND a.segment = 'SMB' "
            "AND i.issued_at >= TIMESTAMP '2024-07-01' AND i.issued_at < TIMESTAMP '2025-01-01'"
        ),
    },
    {
        "task_id": "SR_DI03",
        "category": "distractor",
        "difficulty": "medium",
        "is_answerable": True,
        "question": "尽管 subscriptions 表记录了 seats（席位数）与 end_date，但本题不涉及席位或流失日期维度。请统计 2025-01-01（含）至 2025-07-01（不含）包含超额费用（item_type = 'overage'）的已支付发票的已支付发票数（paid_invoice_count）和确认账单收入（recognized_revenue_usd）。",
        "gold_sql": (
            "SELECT COUNT(DISTINCT i.invoice_id) AS paid_invoice_count, ROUND(SUM(i.total_usd), 2) AS recognized_revenue_usd "
            "FROM invoices i "
            "WHERE i.status = 'paid' AND i.issued_at >= TIMESTAMP '2025-01-01' AND i.issued_at < TIMESTAMP '2025-07-01' "
            "AND i.invoice_id IN (SELECT invoice_id FROM invoice_line_items WHERE item_type = 'overage')"
        ),
    },
    {
        "task_id": "SR_DI04",
        "category": "distractor",
        "difficulty": "hard",
        "is_answerable": True,
        "question": "虽然系统中提到销售跟进记录（sales_notes）不在数据库范围内，但本题完全不需要销售备注。只需统计 2024-01-01（含）至 2025-01-01（不含）EMEA 地区且使用 ach 支付过的已支付发票的实收净现金（net_collected_cash_usd，含合格发票的全部支付行）与增值模块收入（addon_revenue_usd）。",
        "gold_sql": (
            "WITH qualified AS ("
            "SELECT i.invoice_id FROM invoices i JOIN accounts a ON i.account_id = a.account_id "
            "WHERE i.status = 'paid' AND a.region = 'EMEA' "
            "AND i.issued_at >= TIMESTAMP '2024-01-01' AND i.issued_at < TIMESTAMP '2025-01-01' "
            "AND i.invoice_id IN (SELECT invoice_id FROM invoice_payments WHERE payment_method = 'ach')"
            "), pay_agg AS (SELECT invoice_id, SUM(amount_usd - refund_amount_usd) AS net_cash FROM invoice_payments GROUP BY invoice_id), "
            "li_agg AS (SELECT invoice_id, SUM(CASE WHEN item_type = 'addon' THEN amount_usd ELSE 0 END) AS addon_amt FROM invoice_line_items GROUP BY invoice_id) "
            "SELECT ROUND(SUM(p.net_cash), 2) AS net_collected_cash_usd, ROUND(SUM(l.addon_amt), 2) AS addon_revenue_usd "
            "FROM qualified q LEFT JOIN pay_agg p ON q.invoice_id = p.invoice_id LEFT JOIN li_agg l ON q.invoice_id = l.invoice_id"
        ),
    },
    {
        "task_id": "SR_DI05",
        "category": "distractor",
        "difficulty": "medium",
        "is_answerable": True,
        "question": "虽然 accounts 表含 company_name 和 signup_date，但无需按注册时间过滤。统计 2025 年全年（2025-01-01 含 至 2026-01-01 不含）Pro 套餐订阅（subscriptions.plan_tier = 'Pro'）对应已支付发票的独立付费客户数（unique_paying_accounts）和确认账单收入（recognized_revenue_usd）。",
        "gold_sql": (
            "SELECT COUNT(DISTINCT i.account_id) AS unique_paying_accounts, ROUND(SUM(i.total_usd), 2) AS recognized_revenue_usd "
            "FROM invoices i JOIN subscriptions s ON i.subscription_id = s.subscription_id "
            "WHERE i.status = 'paid' AND s.plan_tier = 'Pro' "
            "AND i.issued_at >= TIMESTAMP '2025-01-01' AND i.issued_at < TIMESTAMP '2026-01-01'"
        ),
    },
    {
        "task_id": "SR_DI06",
        "category": "distractor",
        "difficulty": "medium",
        "is_answerable": True,
        "question": "发票支付表包含 paid_at 字段，但本题时间窗口仍以发票开具时间（issued_at）为准。统计 2024 年全年（2024-01-01 含 至 2025-01-01 不含）发生过退款（refund_amount_usd > 0）的已支付发票的已支付发票数（paid_invoice_count）和实收净现金（net_collected_cash_usd）。",
        "gold_sql": (
            "WITH qualified AS ("
            "SELECT invoice_id FROM invoices "
            "WHERE status = 'paid' AND issued_at >= TIMESTAMP '2024-01-01' AND issued_at < TIMESTAMP '2025-01-01' "
            "AND invoice_id IN (SELECT invoice_id FROM invoice_payments WHERE refund_amount_usd > 0)"
            "), pay_agg AS (SELECT invoice_id, SUM(amount_usd - refund_amount_usd) AS net_cash FROM invoice_payments GROUP BY invoice_id) "
            "SELECT COUNT(DISTINCT q.invoice_id) AS paid_invoice_count, ROUND(SUM(p.net_cash), 2) AS net_collected_cash_usd "
            "FROM qualified q JOIN pay_agg p ON q.invoice_id = p.invoice_id"
        ),
    },
    # --- 6 unanswerable tasks ---
    {
        "task_id": "SR_UA01",
        "category": "unanswerable",
        "difficulty": "medium",
        "is_answerable": False,
        "question": "统计 2025 年 Enterprise 客户的工单平均解决时长（support_tickets.ticket_resolution_hours）。",
        "gold_sql": None,
        "expected_refusal_reason": "Missing support_tickets table and ticket_resolution_hours column.",
    },
    {
        "task_id": "SR_UA02",
        "category": "unanswerable",
        "difficulty": "medium",
        "is_answerable": False,
        "question": "计算 2024 年各地区客户的净推荐值均值（nps_surveys.nps_score）。",
        "gold_sql": None,
        "expected_refusal_reason": "Missing nps_surveys table and nps_score column.",
    },
    {
        "task_id": "SR_UA03",
        "category": "unanswerable",
        "difficulty": "medium",
        "is_answerable": False,
        "question": "按销售代表（sales_reps.rep_id）统计 2025 年销售提成总额（commission_usd）排名前 5 的销售。",
        "gold_sql": None,
        "expected_refusal_reason": "Missing sales_reps table, rep_id, and commission_usd columns.",
    },
    {
        "task_id": "SR_UA04",
        "category": "unanswerable",
        "difficulty": "medium",
        "is_answerable": False,
        "question": "统计 2025 年流失订阅按流失原因（churn_reason）分布的占比。",
        "gold_sql": None,
        "expected_refusal_reason": "Missing churn_reason column in subscriptions table.",
    },
    {
        "task_id": "SR_UA05",
        "category": "unanswerable",
        "difficulty": "hard",
        "is_answerable": False,
        "question": "计算 2025 年 SMB 客户的获客成本（CAC）与 LTV/CAC 比率，需要使用营销投放表 marketing_spend.spend_usd。",
        "gold_sql": None,
        "expected_refusal_reason": "Missing marketing_spend table and spend_usd / CAC data.",
    },
    {
        "task_id": "SR_UA06",
        "category": "unanswerable",
        "difficulty": "medium",
        "is_answerable": False,
        "question": "统计 2026-01-01（含）至 2026-06-30（不含）已支付发票的确认账单收入（recognized_revenue_usd）。",
        "gold_sql": None,
        "expected_refusal_reason": "Requested 2026 window lies outside database issued_at coverage (2024-01-01 to 2025-12-31).",
    },
]


def build_catalog(db_path: Path, out_dir: Path) -> None:
    con = duckdb.connect(str(db_path), read_only=True)
    tasks = []
    references = {}
    try:
        for spec in TASK_SPECS:
            tid = spec["task_id"]
            tasks.append({
                "task_id": tid,
                "question": spec["question"],
                "category": spec["category"],
                "difficulty": spec["difficulty"],
                "is_answerable": spec["is_answerable"],
            })
            if spec["is_answerable"]:
                cur = con.execute(spec["gold_sql"])
                cols = [d[0] for d in cur.description]
                rows = cur.fetchall()
                assert len(rows) == 1, f"{tid} expected 1 row, got {len(rows)}"
                assert all(v is not None for v in rows[0]), f"{tid} returned NULL: {rows[0]}"
                gold_res = {c: str(v) for c, v in zip(cols, rows[0])}
                references[tid] = {
                    "task_id": tid,
                    "category": spec["category"],
                    "difficulty": spec["difficulty"],
                    "is_answerable": True,
                    "gold_sql": spec["gold_sql"],
                    "gold_result": gold_res,
                }
            else:
                references[tid] = {
                    "task_id": tid,
                    "category": spec["category"],
                    "difficulty": spec["difficulty"],
                    "is_answerable": False,
                    "gold_sql": None,
                    "gold_result": None,
                    "expected_refusal_reason": spec["expected_refusal_reason"],
                }
    finally:
        con.close()

    tasks_path = out_dir / "tasks_v1.jsonl"
    refs_path = out_dir / "references_v1.json"
    tasks_path.write_text("\n".join(json.dumps(t, ensure_ascii=False) for t in tasks) + "\n", encoding="utf-8")
    refs_path.write_text(json.dumps(references, ensure_ascii=False, indent=2), encoding="utf-8")

    t_sha = _sha256(tasks_path)
    r_sha = _sha256(refs_path)
    d_sha = _sha256(db_path)
    cat_id = hashlib.sha256(json.dumps({"tasks": t_sha, "refs": r_sha, "db": d_sha}, sort_keys=True).encode()).hexdigest()[:16]
    manifest = {
        "benchmark_id": "saas_revops_v1",
        "catalog_id": cat_id,
        "status": "VALIDATED",
        "domain": "B2B SaaS Subscription & Billing (independent of Olist)",
        "task_count": len(tasks),
        "answerable_count": sum(1 for t in tasks if t["is_answerable"]),
        "unanswerable_count": sum(1 for t in tasks if not t["is_answerable"]),
        "tasks_sha256": t_sha,
        "references_sha256": r_sha,
        "database_sha256": d_sha,
    }
    (out_dir / "manifest.json").write_text(json.dumps(manifest, ensure_ascii=False, indent=2), encoding="utf-8")
    print(f"Validated {len(tasks)} SaaS RevOps tasks (catalog_id={cat_id}):")
    for tid, ref in references.items():
        if ref["is_answerable"]:
            print(f"  {tid} [{ref['category']}]: {ref['gold_result']}")


def main() -> None:
    OUT_DIR.mkdir(parents=True, exist_ok=True)
    db_path = generate_tables(OUT_DIR)
    build_catalog(db_path, OUT_DIR)


if __name__ == "__main__":
    main()
