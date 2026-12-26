"""Phase 2 tests: StateMachineTracker, RecoveryManager, LLMClient resilience, AgentRuntime, and Workspace MCP."""

from __future__ import annotations

import asyncio
from pathlib import Path
import urllib.error

import pytest

from veriagent.core import TaskContract, UnifiedTraceWriter, load_trace
from veriagent.data_agent.llm.client import LLMClient, LLMConfig, RequestBudget
from veriagent.data_agent.llm.prompts import prompt_version
from veriagent.data_agent.llm.schemas import LLMGenerationResult
from veriagent.data_agent.runtime import (
    AgentRuntime,
    AgentState,
    InvalidStateTransitionError,
    RecoveryManager,
    StateMachineTracker,
)
from veriagent.data_agent.tools.registry import ToolSpec, create_workspace_registry
from veriagent.data_agent.workspace import WorkspaceManager
from veriagent.mcp_server.client import connect_stdio


def test_state_machine_enforces_transitions_and_traces_events(tmp_path: Path):
    writer = UnifiedTraceWriter(
        output_root=tmp_path,
        run_id="run_sm_01",
        task_id="T_SM",
        model="stub",
        strict_event_types=True,
    )
    sm = StateMachineTracker(trace_writer=writer)
    assert sm.state == AgentState.RECEIVED

    sm.transition(AgentState.PLANNING, trigger="start", reason="begin planning", step=1)
    sm.transition(AgentState.GENERATING, trigger="plan_ready", step=2)
    sm.transition(AgentState.EXECUTING, trigger="sql_ready", step=3)
    sm.transition(AgentState.VERIFYING, trigger="exec_ok", step=4)
    sm.transition(AgentState.FINALIZING, trigger="verified", step=5)
    sm.transition(AgentState.ROUTING, trigger="answer_ready", step=6)
    sm.transition(AgentState.DELIVERED_GREEN, trigger="consensus_green", step=7)
    assert sm.is_terminal
    assert len(sm.history) == 7

    with pytest.raises(InvalidStateTransitionError):
        sm.transition(AgentState.PLANNING, trigger="reopen")

    events = load_trace(writer.trace_path)
    assert len(events) == 7
    assert all(e.event_type == "state_transition" for e in events)
    assert events[-1].data["to_state"] == "DELIVERED_GREEN"


def test_recovery_manager_decisions_and_l2_summary():
    rm = RecoveryManager(max_repairs=2)
    d1 = rm.decide_sql_recovery(attempt=0, diagnostic="Binder Error: Referenced column 'foo' not found")
    assert d1.action == "repair_with_hints" and d1.include_column_hints is True

    d2 = rm.decide_sql_recovery(attempt=1, diagnostic="Parser Error: syntax error near FROM")
    assert d2.action == "repair_sql" and d2.include_column_hints is False

    d3 = rm.decide_sql_recovery(attempt=2, diagnostic="Parser Error: syntax error near FROM")
    assert d3.action == "fail_fast"

    d4 = rm.decide_sql_recovery(attempt=0, diagnostic="timeout", error_type="SQL_TIMEOUT")
    assert d4.action == "fail_fast"

    summary = rm.summarize_l2_failures(
        [
            {"level": "L2_LOGIC", "check_id": "multi_detail_join_fanout", "status": "FAIL", "message": "fanout!"},
            {"level": "L2_LOGIC", "check_id": "duplicate_output_columns", "status": "PASS", "message": "ok"},
        ]
    )
    assert summary is not None and "multi_detail_join_fanout" in summary


def test_llm_client_generate_text_transient_retry_and_cost_estimation():
    calls = 0

    def flaky_transport(url, payload, headers, timeout):
        nonlocal calls
        calls += 1
        if calls == 1:
            raise urllib.error.URLError("API HTTP 503: Service Unavailable")
        return {
            "model": "test-model",
            "choices": [{"message": {"content": "Reasoning...\n```json\n{\"ok\": true}\n```"}}],
            "usage": {"prompt_tokens": 1000, "completion_tokens": 500},
        }

    cfg = LLMConfig(
        base_url="https://api.example.com/v1",
        api_key="sk-secret",
        model="test-model",
        network_retries=2,
        retry_backoff_seconds=0.0,
        pricing_per_1m_prompt=0.5,
        pricing_per_1m_completion=1.5,
    )
    client = LLMClient(cfg, transport=flaky_transport)
    budget = RequestBudget(2)
    res = client.generate_text([{"role": "user", "content": "hi"}], request_budget=budget)
    assert res.ok and calls == 2
    assert res.prompt_tokens == 1000 and res.completion_tokens == 500
    assert client.estimate_cost_usd(1000, 500) == pytest.approx(0.00125)
    assert len(prompt_version([{"role": "user", "content": "hi"}])) == 12

    # HTTP 401 is non-transient and must NOT retry.
    auth_calls = 0

    def auth_fail(url, payload, headers, timeout):
        nonlocal auth_calls
        auth_calls += 1
        raise urllib.error.URLError("API HTTP 401: Unauthorized")

    auth_client = LLMClient(cfg, transport=auth_fail)
    err = auth_client.generate_text([{"role": "user", "content": "hi"}])
    assert not err.ok and auth_calls == 1


class _QueueClient:
    def __init__(self, responses):
        self.model = "queue-stub"
        self._responses = list(responses)
        self.seen_messages = []

    def generate_json(self, messages, schema=None, max_attempts=1, **kwargs):
        self.seen_messages.append(messages)
        item = self._responses.pop(0)
        data = schema.from_dict(item).to_dict() if schema is not None else item
        return LLMGenerationResult(ok=True, data=data, prompt_tokens=20, completion_tokens=10)


def test_agent_runtime_triggers_l2_fanout_repair_automatically(tmp_path: Path):
    mgr = WorkspaceManager(root_dir=tmp_path / "ws")
    orders = tmp_path / "orders.csv"
    items = tmp_path / "items.csv"
    payments = tmp_path / "payments.csv"
    orders.write_text("order_id,status\no1,delivered\n", encoding="utf-8")
    items.write_text("order_id,price\no1,10\no1,20\n", encoding="utf-8")
    payments.write_text("order_id,paid\no1,15\no1,15\n", encoding="utf-8")
    ws, _ = mgr.create_from_files("ecom", [orders, items, payments])

    # Attempt 1 generates naive fanout SQL (multiplies 30 -> 60); L2 repair catches it;
    # Attempt 2 generates pre-aggregated CTE SQL returning accurate 30.
    bad_sql = (
        "SELECT SUM(i.price) AS total_price, SUM(p.paid) AS total_paid "
        "FROM orders o JOIN items i ON o.order_id = i.order_id "
        "JOIN payments p ON o.order_id = p.order_id"
    )
    good_sql = (
        "WITH ic AS (SELECT order_id, SUM(price) AS price FROM items GROUP BY order_id), "
        "pc AS (SELECT order_id, SUM(paid) AS paid FROM payments GROUP BY order_id) "
        "SELECT SUM(ic.price) AS total_price, SUM(pc.paid) AS total_paid "
        "FROM orders o JOIN ic ON o.order_id = ic.order_id JOIN pc ON o.order_id = pc.order_id"
    )
    client = _QueueClient(
        [
            {
                "status": "answerable",
                "analysis": "sum price and paid",
                "needed_tables": ["orders", "items", "payments"],
                "result_shape": "scalar",
                "target_columns": ["total_price", "total_paid"],
                "metric_ids": [],
                "refusal_reason": "",
            },
            {"sql": bad_sql, "reason": "naive join"},
            {"sql": good_sql, "reason": "pre-aggregated CTEs"},
            {"answer": "30 and 30", "key_values": {"total_price": 30, "total_paid": 30}, "limitations": []},
        ]
    )

    runtime = AgentRuntime(workspace_manager=mgr)
    contract = TaskContract(
        task_id="T_L2_REPAIR",
        workspace_id="ecom",
        question="Total price and paid?",
        execution_mode="voting_harness",
        n_samples=1,
    )
    outcome = runtime.execute(contract, client, enable_l2_repair=True)
    assert outcome.decision == "AUTO_DELIVER"
    assert outcome.final_state == "DELIVERED_GREEN"
    assert outcome.answer["key_values"] == {"total_price": 30.0, "total_paid": 30.0}
    assert outcome.receipt is not None and outcome.receipt["confidence"]["repairs"] == 1
    assert outcome.trace_path is not None and outcome.trace_path.is_file()
    assert any("multi_detail_join_fanout" in str(m) for m in client.seen_messages[2])
    # Verify real StateMachineTracker emitted state_transition events into trace.jsonl!
    traced_events = load_trace(outcome.trace_path)
    transitions = [e for e in traced_events if e.event_type == "state_transition"]
    assert len(transitions) >= 5
    assert transitions[0].data["from_state"] == "RECEIVED"
    assert transitions[-1].data["to_state"] == "DELIVERED_GREEN"
    assert any(e.event_type == "verification_completed" for e in traced_events)


def test_workspace_tool_registry_permissions_and_mcp_workspace_cli(tmp_path: Path):
    ws_dir = tmp_path / "ws"
    mgr = WorkspaceManager(root_dir=ws_dir)
    csv = tmp_path / "metrics_data.csv"
    csv.write_text("id,val\n1,42\n2,58\n", encoding="utf-8")
    ws, _ = mgr.create_from_files("mcp_ws", [csv])

    reg = create_workspace_registry(ws, enable_rag=True)
    names = {t["name"] for t in reg.list_tools()}
    assert {"inspect_schema", "get_workspace_profile", "execute_readonly_sql", "search_workspace_metrics"} <= names
    assert all(t["permission"] in {"read_only", "metadata_only"} for t in reg.list_tools())
    with pytest.raises(ValueError, match="write denied"):
        reg.register(
            ToolSpec(
                name="danger",
                description="bad",
                argument_schema={},
                handler=lambda: None,
                permission="read_write",
            )
        )

    async def _exercise_stdio():
        async with connect_stdio(workspace_id="mcp_ws", workspaces_dir=ws_dir, enable_rag=True) as session:
            tool_names = {t.name for t in (await session.list_tools()).tools}
            assert "get_workspace_profile" in tool_names
            assert "execute_readonly_sql" in tool_names
            reply = await session.call_tool("execute_readonly_sql", {"sql": "SELECT SUM(val) AS s FROM metrics_data"})
            assert not reply.isError
            assert reply.structuredContent["rows"] == [[100]]

    asyncio.run(_exercise_stdio())
