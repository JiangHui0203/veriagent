"""Read-only Olist tools exposed over the Model Context Protocol."""

from pathlib import Path
from typing import Any

from mcp.server.fastmcp import FastMCP
from mcp.types import ToolAnnotations
from pydantic_core import to_jsonable_python

from ..data_agent.db import ALLOWED_TABLES
from ..data_agent.schemas import ToolResult
from ..data_agent.tools.metric_search import METRICS, search_metric_definition, search_metric_knowledge
from ..data_agent.tools.schema_inspector import inspect_schema as inspect_table
from ..data_agent.tools.sql_executor import execute_sql


def _payload(outcome: ToolResult) -> dict[str, Any]:
    if not outcome.ok:
        # FastMCP maps exceptions to isError tool responses on the wire.
        raise ValueError(f"{outcome.error_type}: {outcome.error}")
    return outcome.result


def create_server(database_path: Path | None = None, *, enable_rag: bool = False) -> FastMCP:
    server = FastMCP("VeriAgent Olist V0")
    readonly = ToolAnnotations(readOnlyHint=True)
    if enable_rag:
        server.add_tool(search_metric_knowledge, annotations=readonly)

    @server.tool(annotations=readonly)
    def inspect_schema(table_name: str | None = None) -> dict[str, Any]:
        """Return names, column types and row counts for one or all six V0 tables."""
        if table_name is not None:
            return _payload(inspect_table(table_name, database_path))
        return {"tables": [_payload(inspect_table(name, database_path)) for name in sorted(ALLOWED_TABLES)]}

    @server.tool(annotations=readonly)
    def get_time_coverage() -> dict[str, Any]:
        """Return the earliest and latest orders.order_purchase_timestamp (null if empty)."""
        result = _payload(execute_sql(
            "SELECT MIN(order_purchase_timestamp), MAX(order_purchase_timestamp) FROM orders",
            database_path=database_path,
        ))
        earliest, latest = result["rows"][0]
        return to_jsonable_python({"orders_purchase_min": earliest, "orders_purchase_max": latest})

    @server.tool(annotations=readonly, description="Look up a frozen metric contract by ID. Available IDs: "
                 + ", ".join(sorted(METRICS)))
    def lookup_metric(metric_id: str) -> dict[str, Any]:
        """Return the frozen V0 contract and calculation rules for an exact metric ID."""
        contract = _payload(search_metric_definition(metric_id))
        if contract["metric_id"] != metric_id.strip():
            raise ValueError(f"METRIC_NOT_FOUND: Unknown V0 metric ID {metric_id!r}")
        return contract

    @server.tool(annotations=readonly)
    def execute_readonly_sql(sql: str) -> dict[str, Any]:
        """Run one SELECT or WITH query and return columns, up to 200 rows and truncation status."""
        result = _payload(execute_sql(sql, database_path=database_path))
        return to_jsonable_python(result, bytes_mode="base64", inf_nan_mode="strings")

    return server
