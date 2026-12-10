"""Read-only DuckDB connection helpers for the Olist V0 database."""

from __future__ import annotations

from contextlib import contextmanager
from pathlib import Path
from typing import Iterator, Optional

import duckdb


PROJECT_DIR = Path(__file__).resolve().parents[1]
DEFAULT_DATA_DIR = PROJECT_DIR / "datasets" / "olistbr"
DEFAULT_DATABASE_PATH = DEFAULT_DATA_DIR / "ecommerce.duckdb"
METRIC_CONTRACT_PATH = PROJECT_DIR / "knowledge" / "metric_definitions.md"

ALLOWED_TABLES = frozenset(
    {
        "customers",
        "orders",
        "order_items",
        "order_payments",
        "products",
        "category_translation",
    }
)

TABLE_DESCRIPTIONS = {
    "orders": "One row per order: status and purchase/delivery timestamps.",
    "customers": "Order customer records, true consumer identity and customer state.",
    "order_items": "Item rows per order, product, price and freight.",
    "order_payments": "Payment records per order, value, payment type and installments.",
    "products": "Product identifiers and product category.",
    "category_translation": "Product category name translations.",
}


def available_table_catalog(database_path: Optional[Path] = None) -> list[dict[str, str]]:
    """Only advertise existing, allowed physical tables; never model-invent names."""
    with read_only_connection(database_path) as connection:
        existing = {row[0] for row in connection.execute(
            "SELECT table_name FROM information_schema.tables "
            "WHERE table_schema = 'main' AND table_type = 'BASE TABLE'"
        ).fetchall()}
    tables = sorted(existing & ALLOWED_TABLES)
    if not tables:
        raise ValueError("Database has no allowed business tables")
    return [{"table": name, "description": TABLE_DESCRIPTIONS[name]} for name in tables]


def resolve_database_path(database_path: Optional[Path] = None) -> Path:
    path = Path(database_path or DEFAULT_DATABASE_PATH).resolve()
    if not path.is_file():
        raise FileNotFoundError(f"DuckDB database not found: {path}")
    return path


@contextmanager
def read_only_connection(
    database_path: Optional[Path] = None,
) -> Iterator[duckdb.DuckDBPyConnection]:
    connection = duckdb.connect(
        str(resolve_database_path(database_path)),
        read_only=True,
        config={"enable_external_access": False},
    )
    try:
        yield connection
    finally:
        connection.close()


def validate_table_name(table_name: str) -> str:
    if not isinstance(table_name, str):
        raise ValueError("table_name must be a string")
    normalized = table_name.strip().lower()
    if normalized not in ALLOWED_TABLES:
        raise ValueError(
            f"table {table_name!r} is not allowed; expected one of "
            + ", ".join(sorted(ALLOWED_TABLES))
        )
    return normalized


def table_columns(table_name: str, database_path: Optional[Path] = None) -> list[str]:
    table = validate_table_name(table_name)
    with read_only_connection(database_path) as connection:
        return [
            row[0]
            for row in connection.execute(
                """
                SELECT column_name
                FROM information_schema.columns
                WHERE table_schema = 'main' AND table_name = ?
                ORDER BY ordinal_position
                """,
                [table],
            ).fetchall()
        ]
