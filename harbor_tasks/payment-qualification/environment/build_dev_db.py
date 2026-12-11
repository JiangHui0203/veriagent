"""Build the deterministic variant-0 DuckDB instance for the Harbor workspace.

Adapted directly from VeriAgent's `evaluation/semantic_fixtures.py` so the
container has zero external dataset dependencies and 100% reproducible rows.
"""

from __future__ import annotations

from datetime import datetime
from decimal import Decimal
from pathlib import Path
import sys

import duckdb

DDL = (
    "CREATE TABLE customers(customer_id VARCHAR PRIMARY KEY, customer_unique_id VARCHAR NOT NULL, customer_state VARCHAR NOT NULL)",
    "CREATE TABLE orders(order_id VARCHAR PRIMARY KEY, customer_id VARCHAR NOT NULL REFERENCES customers(customer_id), order_status VARCHAR NOT NULL, order_purchase_timestamp TIMESTAMP NOT NULL, order_approved_at TIMESTAMP, order_delivered_customer_date TIMESTAMP)",
    "CREATE TABLE order_payments(order_id VARCHAR REFERENCES orders(order_id), payment_sequential INTEGER, payment_value DECIMAL(18,2) NOT NULL, payment_type VARCHAR NOT NULL, payment_installments INTEGER NOT NULL, PRIMARY KEY(order_id, payment_sequential))",
    "CREATE TABLE order_items(order_id VARCHAR REFERENCES orders(order_id), order_item_id INTEGER, price DECIMAL(18,2) NOT NULL, freight_value DECIMAL(18,2) NOT NULL, PRIMARY KEY(order_id, order_item_id))",
)


def build_variant0_rows(state: str = "SP", payment_type: str = "credit_card") -> dict[str, list[tuple]]:
    rows: dict[str, list[tuple]] = {
        name: [] for name in ("customers", "orders", "order_payments", "order_items")
    }

    def add(consumer: str, **overrides) -> None:
        index = len(rows["orders"])
        oid, cid = f"o{index:03}", f"c{index:03}"
        options = dict(
            state=state,
            status="delivered",
            purchased="2020-01-10",
            approved="2020-02-10",
            delivered="2020-02-10",
            payments=2,
            items=2,
            kind=payment_type,
            installments=4,
        )
        options.update(overrides)
        rows["customers"].append((cid, consumer, options["state"]))
        dates = [
            datetime.fromisoformat(options[k]) if options[k] else None
            for k in ("purchased", "approved", "delivered")
        ]
        rows["orders"].append((oid, cid, options["status"], *dates))
        scale = Decimal(1)
        for n in range(options["payments"]):
            other = "voucher" if options["kind"] == "credit_card" else "credit_card"
            kind = options["kind"] if n == 0 else other
            amount = Decimal((20, 80, 60)[n % 3]) * scale
            rows["order_payments"].append(
                (oid, n + 1, amount, kind, options["installments"] if n == 0 else 1)
            )
        for n in range(options["items"]):
            rows["order_items"].append(
                (oid, n + 1, Decimal(10 + n * 15) * scale, Decimal(n + 1))
            )

    add("repeat", payments=2)
    add("repeat", payments=3, items=3)
    add("single")
    add("single", purchased="2019-12-15")
    controls = [
        dict(state="RJ"),
        dict(status="canceled"),
        dict(payments=1),
        dict(items=1),
        dict(kind="debit_card"),
        dict(installments=1),
        dict(delivered="2020-03-01"),
        dict(delivered=None),
        dict(purchased="2019-12-31"),
        dict(purchased="2020-02-01"),
        dict(purchased="2020-01-01"),
        dict(payments=0),
        dict(items=0),
    ]
    for n, override in enumerate(controls):
        add(f"control{n}", **override)
        add(f"control{n}", **override)

    return rows


def main(target: str) -> None:
    db_path = Path(target)
    if db_path.exists():
        db_path.unlink()
    db_path.parent.mkdir(parents=True, exist_ok=True)
    rows = build_variant0_rows()
    with duckdb.connect(str(db_path), config={"enable_external_access": False}) as con:
        for ddl in DDL:
            con.execute(ddl)
        for table, values in rows.items():
            if values:
                placeholders = ",".join("?" for _ in values[0])
                con.executemany(f"INSERT INTO {table} VALUES ({placeholders})", values)
    print(f"Built deterministic dev database at {db_path}")


if __name__ == "__main__":
    main(sys.argv[1] if len(sys.argv) > 1 else "/workspace/dev.duckdb")
