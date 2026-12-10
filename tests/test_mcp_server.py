"""Exercise the public MCP tool contract through a real stdio subprocess."""

import duckdb
import pytest

from veriagent.data_agent.demo import build_fixture
from veriagent.mcp_server.client import connect_stdio


pytestmark = pytest.mark.anyio


@pytest.fixture(scope="module")
def anyio_backend():
    return "asyncio"


@pytest.fixture(scope="module")
async def client(tmp_path_factory, anyio_backend):
    database = build_fixture(tmp_path_factory.mktemp("mcp") / "fixture.duckdb")
    async with connect_stdio(database) as session:
        yield session


def payload(response):
    assert not response.isError, response.content
    return response.structuredContent


def assert_error(response, *fragments):
    assert response.isError
    message = response.content[0].text
    for fragment in fragments:
        assert fragment in message


async def test_discovery(client):
    tools = {tool.name: tool for tool in (await client.list_tools()).tools}
    assert set(tools) == {"inspect_schema", "get_time_coverage", "lookup_metric", "execute_readonly_sql"}
    assert all(tool.annotations.readOnlyHint for tool in tools.values())
    assert tools["inspect_schema"].inputSchema.get("required", []) == []
    assert tools["lookup_metric"].inputSchema["required"] == ["metric_id"]
    assert tools["execute_readonly_sql"].inputSchema["required"] == ["sql"]


async def test_schema(client):
    tables = payload(await client.call_tool("inspect_schema"))["tables"]
    assert {item["table"] for item in tables} == {
        "orders", "customers", "order_items", "products", "category_translation", "order_payments",
    }
    orders = payload(await client.call_tool("inspect_schema", {"table_name": "orders"}))
    assert orders in tables
    assert {"name": "order_purchase_timestamp", "type": "TIMESTAMP"} in orders["columns"]


async def test_time_coverage(client):
    assert payload(await client.call_tool("get_time_coverage")) == {
        "orders_purchase_min": "2018-01-02T00:00:00",
        "orders_purchase_max": "2018-02-01T00:00:00",
    }


async def test_metric_contract(client):
    metric = payload(await client.call_tool("lookup_metric", {"metric_id": "order_count"}))
    assert metric["metric_id"] == "order_count"
    assert "use COUNT(DISTINCT order_id)" in metric["critical_rules"]
    assert metric["machine_rules"]
    unknown = await client.call_tool("lookup_metric", {"metric_id": "other_order_count"})
    assert_error(unknown, "METRIC_NOT_FOUND")


async def test_sql_query_and_row_limit(client):
    result = await client.call_tool("execute_readonly_sql", {"sql": "SELECT COUNT(*) AS n FROM orders"})
    assert payload(result) == {"columns": ["n"], "rows": [[4]], "returned_rows": 1, "truncated": False}
    long_result = await client.call_tool("execute_readonly_sql", {"sql": "SELECT * FROM range(201)"})
    bounded = payload(long_result)
    assert bounded["returned_rows"] == len(bounded["rows"]) == 200
    assert bounded["truncated"] is True


@pytest.mark.parametrize("sql", ["DELETE FROM orders", "SELECT 1; DROP TABLE orders"])
async def test_write_rejected(client, sql):
    assert_error(await client.call_tool("execute_readonly_sql", {"sql": sql}), "SQL_NOT_READ_ONLY")
    count = await client.call_tool("execute_readonly_sql", {"sql": "SELECT COUNT(*) FROM orders"})
    assert payload(count)["rows"] == [[4]]


async def test_missing_table(client):
    response = await client.call_tool("execute_readonly_sql", {"sql": "SELECT * FROM missing_table"})
    assert_error(response, "SQL_EXECUTION_ERROR", "missing_table")


async def test_missing_orders_table(tmp_path):
    database = tmp_path / "empty.duckdb"
    duckdb.connect(str(database)).close()
    async with connect_stdio(database) as session:
        schema = await session.call_tool("inspect_schema", {"table_name": "orders"})
        assert_error(schema, "INVALID_TABLE", "orders")
        assert_error(await session.call_tool("get_time_coverage"), "SQL_EXECUTION_ERROR", "orders")
