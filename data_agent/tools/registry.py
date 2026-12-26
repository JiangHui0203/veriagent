"""Minimal local registry for deterministic Olist Data Agent tools."""

from __future__ import annotations

from dataclasses import dataclass
from functools import partial
from pathlib import Path
from typing import Any, Callable, Optional

from ..schemas import ToolResult
from ..db import DEFAULT_DATABASE_PATH
from .cross_checker import cross_check
from .join_checker import check_join_cardinality
from .metric_search import search_metric_definition
from .schema_inspector import inspect_schema
from .sql_executor import execute_sql


@dataclass(frozen=True)
class ToolSpec:
    name: str
    description: str
    argument_schema: dict[str, Any]
    handler: Callable[..., ToolResult]
    version: str = "1.0"
    permission: str = "read_only"
    timeout_seconds: float = 10.0


class ToolRegistry:
    def __init__(self, database_path: Optional[Path] = None) -> None:
        self._tools: dict[str, ToolSpec] = {}
        self.database_path = Path(database_path or DEFAULT_DATABASE_PATH)

    def register(self, spec: ToolSpec) -> None:
        if spec.name in self._tools:
            raise ValueError(f"tool already registered: {spec.name}")
        if spec.permission not in {"read_only", "metadata_only"}:
            raise ValueError(f"Unsupported tool permission (write denied): {spec.permission!r}")
        self._tools[spec.name] = spec

    def get(self, name: str) -> Optional[ToolSpec]:
        return self._tools.get(name)

    def specs(self) -> list[ToolSpec]:
        return list(self._tools.values())

    def list_tools(self) -> list[dict[str, Any]]:
        return [
            {
                "name": spec.name,
                "description": spec.description,
                "argument_schema": spec.argument_schema,
                "version": spec.version,
                "permission": spec.permission,
            }
            for spec in self._tools.values()
        ]

    def call(self, name: str, arguments: dict[str, Any]) -> ToolResult:
        spec = self._tools.get(name)
        if spec is None:
            return ToolResult(
                tool=name,
                ok=False,
                error_type="UNKNOWN_TOOL",
                error=f"tool is not registered: {name}",
                retryable=False,
            )
        if not isinstance(arguments, dict):
            return ToolResult(
                tool=name,
                ok=False,
                error_type="INVALID_ARGUMENT",
                error="tool arguments must be an object",
                retryable=False,
            )
        try:
            result = spec.handler(**arguments)
        except TypeError as error:
            return ToolResult(
                tool=name,
                ok=False,
                error_type="INVALID_ARGUMENT",
                error=str(error),
                retryable=False,
            )
        except Exception as error:
            return ToolResult(
                tool=name,
                ok=False,
                error_type="TOOL_ERROR",
                error=str(error),
                retryable=True,
            )
        if not isinstance(result, ToolResult):
            return ToolResult(
                tool=name,
                ok=False,
                error_type="INVALID_TOOL_RESULT",
                error="registered handler did not return ToolResult",
                retryable=False,
            )
        return result


def create_registry(database_path: Optional[Path] = None) -> ToolRegistry:
    registry = ToolRegistry(database_path)
    registry.register(
        ToolSpec(
            name="search_metric_definition",
            description="Search the frozen Olist V0 metric contract using exact, alias, or simple text matching.",
            argument_schema={
                "type": "object",
                "properties": {"query": {"type": "string"}},
                "required": ["query"],
                "additionalProperties": False,
            },
            handler=search_metric_definition,
        )
    )
    registry.register(
        ToolSpec(
            name="inspect_schema",
            description="Return row count and column names/types for one allowed Olist V0 table.",
            argument_schema={
                "type": "object",
                "properties": {"table_name": {"type": "string"}},
                "required": ["table_name"],
                "additionalProperties": False,
            },
            handler=partial(inspect_schema, database_path=database_path),
        )
    )
    registry.register(
        ToolSpec(
            name="execute_sql",
            description="Execute one read-only SELECT/WITH query and return at most max_rows rows.",
            argument_schema={
                "type": "object",
                "properties": {
                    "sql": {"type": "string"},
                    "max_rows": {"type": "integer", "minimum": 1, "default": 200},
                },
                "required": ["sql"],
                "additionalProperties": False,
            },
            handler=partial(execute_sql, database_path=database_path),
        )
    )
    registry.register(
        ToolSpec(
            name="check_join_cardinality",
            description="Measure pairwise join fanout and flag one-to-many or many-to-many multiplication risk.",
            argument_schema={
                "type": "object",
                "properties": {
                    "left_table": {"type": "string"},
                    "right_table": {"type": "string"},
                    "left_key": {"type": "string"},
                    "right_key": {"type": ["string", "null"]},
                },
                "required": ["left_table", "right_table", "left_key"],
                "additionalProperties": False,
            },
            handler=partial(check_join_cardinality, database_path=database_path),
        )
    )
    registry.register(
        ToolSpec(
            name="cross_check",
            description="Compare two independent, small numeric SQL aggregate results within explicit tolerances.",
            argument_schema={
                "type": "object",
                "properties": {
                    "sql_a": {"type": "string"},
                    "sql_b": {"type": "string"},
                    "absolute_tolerance": {"type": "number", "minimum": 0, "default": 0.01},
                    "relative_tolerance": {"type": "number", "minimum": 0, "default": 0.000001},
                },
                "required": ["sql_a", "sql_b"],
                "additionalProperties": False,
            },
            handler=partial(cross_check, database_path=database_path),
        )
    )
    return registry


def create_workspace_registry(workspace: Any, *, enable_rag: bool = False) -> ToolRegistry:
    """Create a read-only ToolRegistry scoped to any Workspace (Olist or custom uploaded DB)."""
    from ..db import ALLOWED_TABLES, list_physical_tables

    db_path = Path(workspace.database_path)
    allowed = ALLOWED_TABLES if workspace.is_olist() else None
    metric_store = workspace.metric_store()
    reg = ToolRegistry(db_path)

    def _inspect(table_name: Optional[str] = None) -> ToolResult:
        if table_name is not None:
            return inspect_schema(table_name, db_path, allowed_tables=allowed)
        names = sorted(ALLOWED_TABLES) if allowed is not None else list_physical_tables(db_path)
        tables = []
        for name in names:
            res = inspect_schema(name, db_path, allowed_tables=allowed)
            if not res.ok:
                return res
            tables.append(res.result)
        return ToolResult(tool="inspect_schema", ok=True, result={"tables": tables})

    def _profile() -> ToolResult:
        return ToolResult(tool="get_workspace_profile", ok=True, result=workspace.load_profile())

    def _coverage() -> ToolResult:
        return ToolResult(
            tool="get_time_coverage",
            ok=True,
            result=workspace.load_profile().get("temporal_coverage", {}),
        )

    reg.register(
        ToolSpec(
            name="inspect_schema",
            description="Return row count and column names/types for one or all tables in the workspace.",
            argument_schema={
                "type": "object",
                "properties": {"table_name": {"type": ["string", "null"]}},
                "additionalProperties": False,
            },
            handler=_inspect,
            permission="metadata_only",
        )
    )
    reg.register(
        ToolSpec(
            name="get_workspace_profile",
            description="Return profiled schema, enum samples, temporal coverage, PKs, and inferred relationships.",
            argument_schema={"type": "object", "properties": {}, "additionalProperties": False},
            handler=_profile,
            permission="metadata_only",
        )
    )
    reg.register(
        ToolSpec(
            name="get_time_coverage",
            description="Return min/max date/timestamp coverage for all temporal columns in the workspace.",
            argument_schema={"type": "object", "properties": {}, "additionalProperties": False},
            handler=_coverage,
            permission="metadata_only",
        )
    )
    reg.register(
        ToolSpec(
            name="lookup_metric",
            description="Look up a metric contract registered in the active workspace.",
            argument_schema={
                "type": "object",
                "properties": {"metric_id": {"type": "string"}},
                "required": ["metric_id"],
                "additionalProperties": False,
            },
            handler=lambda metric_id: metric_store.lookup(metric_id),
            permission="metadata_only",
        )
    )
    reg.register(
        ToolSpec(
            name="check_join_cardinality",
            description="Inspect pairwise join cardinality (1:1, 1:N, N:1, M:N) and fan-out risk.",
            argument_schema={
                "type": "object",
                "properties": {
                    "left_table": {"type": "string"},
                    "right_table": {"type": "string"},
                    "left_key": {"type": "string"},
                    "right_key": {"type": ["string", "null"]},
                },
                "required": ["left_table", "right_table", "left_key"],
                "additionalProperties": False,
            },
            handler=partial(check_join_cardinality, database_path=db_path, allowed_tables=allowed),
            permission="read_only",
        )
    )
    reg.register(
        ToolSpec(
            name="execute_readonly_sql",
            description="Execute one read-only SELECT/WITH query and return up to max_rows rows.",
            argument_schema={
                "type": "object",
                "properties": {
                    "sql": {"type": "string"},
                    "max_rows": {"type": "integer", "minimum": 1, "default": 200},
                },
                "required": ["sql"],
                "additionalProperties": False,
            },
            handler=partial(execute_sql, database_path=db_path),
            permission="read_only",
        )
    )
    if enable_rag:
        reg.register(
            ToolSpec(
                name="search_workspace_metrics",
                description="Search metric definitions registered in the active workspace.",
                argument_schema={
                    "type": "object",
                    "properties": {
                        "query": {"type": "string"},
                        "top_k": {"type": "integer", "minimum": 1, "default": 5},
                    },
                    "required": ["query"],
                    "additionalProperties": False,
                },
                handler=lambda query, top_k=5: ToolResult(
                    tool="search_workspace_metrics",
                    ok=True,
                    result=metric_store.search_knowledge(query, top_k=top_k),
                ),
                permission="metadata_only",
            )
        )
    return reg


registry = create_registry()
