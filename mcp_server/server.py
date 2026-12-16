"""Read-only VeriAgent tools exposed over the Model Context Protocol."""

from pathlib import Path
from typing import Any

from mcp.server.fastmcp import FastMCP
from mcp.types import ToolAnnotations
from pydantic_core import to_jsonable_python

from ..data_agent.db import ALLOWED_TABLES, list_physical_tables
from ..data_agent.schemas import ToolResult
from ..data_agent.tools.join_checker import check_join_cardinality as run_join_check
from ..data_agent.tools.metric_search import METRICS, search_metric_definition, search_metric_knowledge
from ..data_agent.tools.schema_inspector import inspect_schema as inspect_table
from ..data_agent.tools.sql_executor import execute_sql
from ..data_agent.workspace import Workspace


def _payload(outcome: ToolResult) -> dict[str, Any]:
    if not outcome.ok:
        # FastMCP maps exceptions to isError tool responses on the wire.
        raise ValueError(f"{outcome.error_type}: {outcome.error}")
    return outcome.result


def create_server(
    database_path: Path | None = None,
    *,
    enable_rag: bool = False,
    workspace: Workspace | None = None,
) -> FastMCP:
    if workspace is None:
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

    # Dynamic workspace-scoped MCP server for heterogeneous datasets.
    db_path = workspace.database_path
    allowed = ALLOWED_TABLES if workspace.is_olist() else None
    metric_store = workspace.metric_store()
    server = FastMCP(f"VeriAgent ({workspace.name})")
    readonly = ToolAnnotations(readOnlyHint=True)

    if enable_rag:
        @server.tool(annotations=readonly)
        def search_workspace_metrics(query: str, top_k: int = 5) -> dict[str, Any]:
            """Search metric definitions registered in the active workspace."""
            return to_jsonable_python(metric_store.search_knowledge(query, top_k=top_k))

    @server.tool(annotations=readonly)
    def inspect_schema(table_name: str | None = None) -> dict[str, Any]:
        """Return names, column types and row counts for one or all tables in the active workspace."""
        if table_name is not None:
            return _payload(inspect_table(table_name, db_path, allowed_tables=allowed))
        names = sorted(ALLOWED_TABLES) if allowed is not None else list_physical_tables(db_path)
        return {"tables": [_payload(inspect_table(name, db_path, allowed_tables=allowed)) for name in names]}

    @server.tool(annotations=readonly)
    def get_workspace_profile() -> dict[str, Any]:
        """Return profiled schema, enum samples, temporal coverage, primary keys and inferred relationships."""
        return to_jsonable_python(workspace.load_profile())

    @server.tool(annotations=readonly)
    def get_time_coverage() -> dict[str, Any]:
        """Return min/max date/timestamp coverage for all temporal columns in the active workspace."""
        profile = workspace.load_profile()
        return to_jsonable_python(profile.get("temporal_coverage", {}))

    @server.tool(annotations=readonly)
    def check_join_cardinality(
        left_table: str,
        right_table: str,
        left_key: str,
        right_key: str | None = None,
    ) -> dict[str, Any]:
        """Inspect pairwise join cardinality (1:1, 1:N, N:1, M:N) and fan-out risk between two tables."""
        return to_jsonable_python(
            _payload(run_join_check(left_table, right_table, left_key, right_key, db_path, allowed_tables=allowed))
        )

    @server.tool(annotations=readonly)
    def lookup_metric(metric_id: str) -> dict[str, Any]:
        """Look up a metric contract registered in the active workspace."""
        return to_jsonable_python(_payload(metric_store.lookup(metric_id)))

    @server.tool(annotations=readonly)
    def execute_readonly_sql(sql: str) -> dict[str, Any]:
        """Run one SELECT or WITH query and return columns, up to 200 rows and truncation status."""
        result = _payload(execute_sql(sql, database_path=db_path))
        return to_jsonable_python(result, bytes_mode="base64", inf_nan_mode="strings")

    return server
