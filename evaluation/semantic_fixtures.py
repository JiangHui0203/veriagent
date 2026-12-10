"""Small legal relational instances, constructed without consulting a verifier."""

from datetime import datetime
from decimal import Decimal
from pathlib import Path

import duckdb


DDL = (
    "CREATE TABLE customers(customer_id VARCHAR PRIMARY KEY, customer_unique_id VARCHAR NOT NULL, customer_state VARCHAR NOT NULL)",
    "CREATE TABLE orders(order_id VARCHAR PRIMARY KEY, customer_id VARCHAR NOT NULL REFERENCES customers(customer_id), order_status VARCHAR NOT NULL, order_purchase_timestamp TIMESTAMP NOT NULL, order_approved_at TIMESTAMP, order_delivered_customer_date TIMESTAMP)",
    "CREATE TABLE order_payments(order_id VARCHAR REFERENCES orders(order_id), payment_sequential INTEGER, payment_value DECIMAL(18,2) NOT NULL, payment_type VARCHAR NOT NULL, payment_installments INTEGER NOT NULL, PRIMARY KEY(order_id,payment_sequential))",
    "CREATE TABLE order_items(order_id VARCHAR REFERENCES orders(order_id), order_item_id INTEGER, price DECIMAL(18,2) NOT NULL, freight_value DECIMAL(18,2) NOT NULL, PRIMARY KEY(order_id,order_item_id))",
)


def fixture_rows(scenario, variant):
    if variant not in range(4):
        raise ValueError("Expected one of four frozen data instances")
    rows = {name: [] for name in ("customers", "orders", "order_payments", "order_items")}

    def add(consumer, **overrides):
        index = len(rows["orders"])
        oid, cid = f"o{index:03}", f"c{index:03}"
        options = dict(state=scenario.state or "SP", status="delivered", purchased="2020-01-10",
                       approved="2020-02-10", delivered="2020-02-10", payments=2,
                       items=2, kind=scenario.payment_type or "voucher", installments=4)
        options.update(overrides)
        if variant == 3:
            options["purchased"] = "2019-12-10"  # Valid rows, empty target cohort.
        rows["customers"].append((cid, consumer, options["state"]))
        dates = [datetime.fromisoformat(options[k]) if options[k] else None
                 for k in ("purchased", "approved", "delivered")]
        rows["orders"].append((oid, cid, options["status"], *dates))
        scale = Decimal(variant + 1)
        for n in range(options["payments"]):
            other = "credit_card" if options["kind"] != "credit_card" else "voucher"
            kind = options["kind"] if n == 0 else other
            # Mixed payments and unequal per-order record counts expose scope and mean errors.
            amount = Decimal((20, 80, 60)[n % 3]) * scale
            rows["order_payments"].append((oid, n + 1, amount, kind, options["installments"] if n == 0 else 1))
        for n in range(options["items"]):
            rows["order_items"].append((oid, n + 1, Decimal(10 + n * 15) * scale, Decimal(n + 1)))

    add("repeat", payments=2)
    add("repeat", payments=3, items=3)
    add("single")
    add("single", purchased="2019-12-15")  # Global repeat != within-cohort repeat.
    controls = [dict(state="RJ"), dict(status="canceled"), dict(payments=1), dict(items=1),
                dict(kind="debit_card"), dict(installments=1), dict(delivered="2020-03-01"),
                dict(delivered=None), dict(purchased="2019-12-31"),
                dict(purchased="2020-02-01"), dict(purchased="2020-01-01"),
                dict(payments=0), dict(items=0)]
    for n, override in enumerate(controls):
        # Paired consumers keep the other repeat-qualification requirement satisfied.
        add(f"control{n}", **override)
        add(f"control{n}", **override)
    if variant == 1:
        add("fanout", payments=3, items=3)
        add("fanout", payments=3, items=3)
    if variant == 2:
        for purchased in ("2020-01-01", "2020-01-31T23:59:59", "2020-02-01"):
            add("boundary" + purchased, purchased=purchased, approved=purchased)
            add("boundary" + purchased, purchased=purchased, approved=purchased)
    return rows


def build_fixture(path: Path, scenario, variant: int):
    if path.exists():
        raise FileExistsError(path)
    path.parent.mkdir(parents=True, exist_ok=True)
    rows = fixture_rows(scenario, variant)
    with duckdb.connect(str(path), config={"enable_external_access": False}) as connection:
        for sql in DDL:
            connection.execute(sql)
        for table, values in rows.items():
            if values:
                parameters = ",".join("?" for _ in values[0])
                connection.executemany(f"INSERT INTO {table} VALUES ({parameters})", values)
    return {table: len(values) for table, values in rows.items()}
