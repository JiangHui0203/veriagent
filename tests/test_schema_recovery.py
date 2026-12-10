import json
from pathlib import Path

import duckdb
import pytest

from veriagent.data_agent.demo import build_fixture, run_demo, scripted_client
from veriagent.data_agent.db import available_table_catalog
from veriagent.data_agent.llm.client import LLMClient, LLMConfig, RequestBudget
from veriagent.data_agent.llm.schemas import TableSelection
from veriagent.data_agent.runner.minimal_runner import DataAgentRunner
from veriagent.data_agent.tools.registry import create_registry
from veriagent.data_agent.tools.metric_search import METRICS
from veriagent.data_agent.memory.store import digest
from veriagent.data_agent.trace import load_trace


@pytest.fixture(scope="module")
def database(tmp_path_factory):
    return build_fixture(tmp_path_factory.mktemp("recovery") / "fixture.duckdb")


ANALYSIS = {"analysis": "Count all orders.", "metrics": ["order_count"], "needed_tables": ["payments"]}
REPAIR = {"needed_tables": ["orders", "order_items"], "reason": "Keep the item condition."}
SQL = {"sql": "SELECT COUNT(DISTINCT order_id) AS order_count FROM orders WHERE order_id IN (SELECT order_id FROM order_items GROUP BY order_id HAVING COUNT(*) >= 2)", "reason": "At least two items."}
ANSWER = {"answer": "One order.", "key_values": {"order_count": 1}, "limitations": []}
QUESTION = "所有状态中至少有两条商品明细的订单数？"


def run(database, output, replies, policy="diagnostic_repair", *, orchestration="python", **kwargs):
    calls = []
    result = DataAgentRunner(llm_client=scripted_client(replies, calls=calls),
        tool_registry=create_registry(database), trace_root=output, recovery_policy=policy,
        max_model_requests=kwargs.pop("max_model_requests", 7), orchestration=orchestration).run(
            run_id="run", task_id="test", question=QUESTION, **kwargs)
    return result, load_trace(result.trace_path), calls


@pytest.mark.parametrize("policy", ["generic_retry", "diagnostic_repair"])
@pytest.mark.parametrize("orchestration", ["python", "langgraph"])
def test_recovers_once_preserves_filter_tables_and_trace(database, tmp_path, policy, orchestration):
    if orchestration == "langgraph":
        pytest.importorskip("langgraph.graph")
    result, events, calls = run(database, tmp_path, [ANALYSIS, REPAIR, SQL, ANSWER], policy,
                                orchestration=orchestration)
    assert result.status == "SUCCESS"
    assert result.final_answer["key_values"] == {"order_count": 1}
    assert len(calls) == 4
    payload = json.loads(calls[2]["messages"][-1]["content"])
    assert {s["table"] for s in payload["relevant_schemas"]} == {"orders", "order_items"}
    assert len([e for e in events if e.event_type == "recovery_decision"]) == 1
    assert len([e for e in events if e.event_type in {"run_finished", "run_failed"}]) == 1
    assert [e.event_id for e in events] == list(range(1, len(events) + 1))
    decision = next(e.data for e in events if e.event_type == "recovery_decision")
    assert decision["failure_origin_stage"] == "analysis"
    assert decision["detected_at_stage"] == "schema_inspection"
    initial = json.loads(calls[0]["messages"][-1]["content"])
    assert {t["table"] for t in initial["available_tables"]} == {"orders", "customers", "order_items", "order_payments", "products", "category_translation"}


def test_policies_only_change_diagnostic_payload(database, tmp_path):
    payloads = []
    for policy in ("generic_retry", "diagnostic_repair"):
        _, _, calls = run(database, tmp_path / policy, [ANALYSIS, REPAIR, SQL, ANSWER], policy)
        payloads.append(json.loads(calls[1]["messages"][-1]["content"]))
    diagnostic = payloads[1].pop("schema_diagnostic")
    assert diagnostic["invalid_tables"] == ["payments"]
    assert payloads[0] == payloads[1]


@pytest.mark.parametrize("reply,error", [
    ("invalid json", "JSON_PARSE_ERROR"),
    ({"needed_tables": ["payments"], "reason": "same"}, "INVALID_TABLE"),
    ({"needed_tables": [], "reason": "change metric", "metrics": ["payment_value"]}, "JSON_SCHEMA_ERROR"),
])
def test_repair_failure_stops_without_hidden_requests(database, tmp_path, reply, error):
    result, events, calls = run(database, tmp_path, [ANALYSIS, reply])
    assert result.status == "FAILED" and len(calls) == 2
    assert events[-1].data["error_type"] == error
    assert not any(e.event_type == "sql_generated" for e in events)


def test_off_and_exhausted_budget_issue_no_recovery_http(database, tmp_path):
    for policy, limit, error in (("off", 7, "INVALID_TABLE"), ("diagnostic_repair", 1, "MODEL_REQUEST_BUDGET_EXHAUSTED")):
        result, events, calls = run(database, tmp_path / policy, [ANALYSIS], policy, max_model_requests=limit)
        assert result.status == "FAILED" and len(calls) == 1
        assert events[-1].data["error_type"] == error


def test_budget_accounts_for_normal_json_repair_and_downstream(database, tmp_path):
    replies = ["bad", ANALYSIS, REPAIR, "bad", SQL, "bad", ANSWER]
    result, events, calls = run(database, tmp_path, replies)
    assert result.status == "SUCCESS" and len(calls) == 7
    assert sum(e.data["attempts"] for e in events if e.event_type == "llm_request_completed") == 7
    assert json.loads(result.summary_path.read_text())["model_requests_used"] == 7
    result, events, calls = run(database, tmp_path / "limited", replies, max_model_requests=3)
    assert result.status == "FAILED" and len(calls) == 3
    assert events[-1].data["error_type"] == "MODEL_REQUEST_BUDGET_EXHAUSTED"


def test_database_and_contract_errors_do_not_trigger_repair(database, tmp_path, monkeypatch):
    result, events, calls = run(tmp_path / "missing.duckdb", tmp_path / "missing", [])
    assert result.status == "FAILED" and not calls
    assert events[-1].data["error_type"] == "SCHEMA_CATALOG_ERROR"
    monkeypatch.setitem(METRICS["order_count"], "required_tables", ["missing_contract_table"])
    result, events, calls = run(database, tmp_path / "contract", [ANALYSIS])
    assert events[-1].data["error_type"] == "METRIC_SCHEMA_CONFIGURATION_ERROR"
    assert len(calls) == 1
    assert not any(e.event_type == "recovery_attempt_started" for e in events)


def test_catalog_excludes_unallowed_tables(tmp_path):
    database = build_fixture(tmp_path / "db.duckdb")
    with duckdb.connect(str(database)) as con:
        con.execute("CREATE TABLE private_data(secret VARCHAR)")
        con.execute("DROP TABLE category_translation")
    names = {item["table"] for item in available_table_catalog(database)}
    assert "private_data" not in names and "category_translation" not in names


@pytest.mark.parametrize("orchestration", ["python", "langgraph"])
def test_safe_stop_and_non_schema_failures_do_not_recover(database, tmp_path, orchestration):
    if orchestration == "langgraph":
        pytest.importorskip("langgraph.graph")
    client = scripted_client([ANALYSIS])
    result = DataAgentRunner(llm_client=client, tool_registry=create_registry(database), trace_root=tmp_path / "gap",
        recovery_policy="diagnostic_repair", orchestration=orchestration).run(
            run_id="gap", task_id="gap", question="净收入是多少？")
    assert result.status == "STOP_WITH_DATA_GAP"
    assert not any(e.event_type == "recovery_decision" for e in load_trace(result.trace_path))
    good = {**ANALYSIS, "needed_tables": ["orders"]}
    result, events, calls = run(database, tmp_path / "sql", [good, {"sql": "DELETE FROM orders", "reason": "bad"}],
                                orchestration=orchestration)
    assert result.status == "FAILED" and len(calls) == 2
    assert not any(e.event_type == "recovery_decision" for e in events)


def test_unknown_usage_and_failed_http_are_counted():
    import urllib.error
    client = scripted_client([urllib.error.URLError("offline")])
    budget = RequestBudget(1)
    result = client.generate_json([], request_budget=budget)
    assert result.attempts == budget.used == result.unreported_usage_requests == 1
    assert result.error_type == "LLM_API_ERROR"


def test_demo_and_overwrite_protection(tmp_path):
    report = run_demo(tmp_path / "demo")
    assert len(report["cases"]) == 5 and not report["real_model_evidence"]
    with pytest.raises(FileExistsError):
        run_demo(tmp_path / "demo")


def test_replay_binds_inputs_and_preserves_prefix_budget(database, tmp_path):
    snapshot = {"analysis": ANALYSIS, "question_sha256": digest(QUESTION),
        "table_catalog_sha256": digest(available_table_catalog(database)), "metric_contract_sha256": digest(METRICS),
        "model": "offline-scripted", "source": {"kind": "injected"},
        "prefix": {"requests": 2, "prompt_tokens": 100, "completion_tokens": 20, "unreported_usage_requests": 0, "elapsed_ms": 10}}
    result, events, calls = run(database, tmp_path / "valid", [REPAIR, SQL, ANSWER], analysis_replay=snapshot)
    assert result.status == "SUCCESS" and len(calls) == 3
    assert json.loads(result.summary_path.read_text())["model_requests_used"] == 5
    assert any(e.event_type == "analysis_replayed" for e in events)
    for key, value in (("question_sha256", "wrong"), ("gold", {"order_count": 1})):
        result, events, calls = run(database, tmp_path / key, [], analysis_replay={**snapshot, key: value})
        assert events[-1].data["error_type"] == "INVALID_REPLAY" and not calls
