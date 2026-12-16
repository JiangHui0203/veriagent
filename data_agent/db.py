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


def list_physical_tables(database_path: Optional[Path] = None) -> list[str]:
    """Return all physical base tables in the main schema of the DuckDB database."""
    with read_only_connection(database_path) as connection:
        return sorted(
            row[0]
            for row in connection.execute(
                "SELECT table_name FROM information_schema.tables "
                "WHERE table_schema = 'main' AND table_type = 'BASE TABLE'"
            ).fetchall()
        )


def available_table_catalog(
    database_path: Optional[Path] = None,
    *,
    allowed_tables: Optional[frozenset[str] | set[str]] = ALLOWED_TABLES,
) -> list[dict[str, str]]:
    """Advertise existing physical tables (restricted to allowed_tables when provided)."""
    existing = set(list_physical_tables(database_path))
    if allowed_tables is None:
        tables = sorted(existing)
    else:
        tables = sorted(existing & set(allowed_tables))
    if not tables:
        raise ValueError("Database has no allowed business tables")
    return [{"table": name, "description": TABLE_DESCRIPTIONS.get(name, "")} for name in tables]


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


def validate_table_name(
    table_name: str,
    *,
    allowed_tables: Optional[frozenset[str] | set[str]] = ALLOWED_TABLES,
    database_path: Optional[Path] = None,
) -> str:
    if not isinstance(table_name, str):
        raise ValueError("table_name must be a string")
    normalized = table_name.strip().lower()
    if not normalized:
        raise ValueError("table_name must be a non-empty string")
    if allowed_tables is not None:
        if normalized not in allowed_tables:
            raise ValueError(
                f"table {table_name!r} is not allowed; expected one of "
                + ", ".join(sorted(allowed_tables))
            )
        return normalized
    physical = {t.lower(): t for t in list_physical_tables(database_path)}
    if normalized not in physical:
        raise ValueError(
            f"table {table_name!r} does not exist; available tables: "
            + ", ".join(sorted(physical.values()))
        )
    return physical[normalized]


def table_columns(
    table_name: str,
    database_path: Optional[Path] = None,
    *,
    allowed_tables: Optional[frozenset[str] | set[str]] = ALLOWED_TABLES,
) -> list[str]:
    table = validate_table_name(table_name, allowed_tables=allowed_tables, database_path=database_path)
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
