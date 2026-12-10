from __future__ import annotations

import json
from pathlib import Path

import duckdb
import pytest

from veriagent.data_agent import DataAgentRunner
from veriagent.data_agent.llm import LLMGenerationResult
from veriagent.data_agent.llm.prompts import sql_generation_messages
from veriagent.data_agent.memory.store import digest
from veriagent.data_agent.tools.metric_search import search_metric_definition
from veriagent.data_agent.tools.registry import create_registry
from veriagent.data_agent.tools.sql_semantic_verifier import verify_sql_semantics
from veriagent.data_agent.trace import load_trace
from veriagent.evaluation.challenge_reference import reference_sql, mutation_for
from veriagent.evaluation.challenge_tasks import SCENARIOS


@pytest.fixture(scope="module")
def database(tmp_path_factory):
    path = tmp_path_factory.mktemp("semantics") / "data.duckdb"
    with duckdb.connect(str(path)) as con:
        con.execute("CREATE TABLE orders(order_id VARCHAR, customer_id VARCHAR, order_status VARCHAR, order_purchase_timestamp TIMESTAMP, order_approved_at TIMESTAMP, order_delivered_customer_date TIMESTAMP)")
        con.execute("CREATE TABLE customers(customer_id VARCHAR, customer_unique_id VARCHAR, customer_state VARCHAR)")
        con.execute("CREATE TABLE order_items(order_id VARCHAR, order_item_id INTEGER, price DECIMAL(18,2), freight_value DECIMAL(18,2))")
        con.execute("CREATE TABLE order_payments(order_id VARCHAR, payment_sequential INTEGER, payment_value DECIMAL(18,2), payment_type VARCHAR, payment_installments INTEGER)")
        con.execute("INSERT INTO orders VALUES ('a','c1','delivered','2020-01-01','2020-01-02','2020-02-01'), ('b','c2','canceled','2020-01-02','2020-01-03',NULL)")
        con.execute("INSERT INTO customers VALUES ('c1','u1','SP'), ('c2','u1','SP')")
        con.execute("INSERT INTO order_items VALUES ('a',1,10,1),('a',2,20,2),('b',1,30,3)")
        con.execute("INSERT INTO order_payments VALUES ('a',1,10,'voucher',1),('a',2,20,'credit_card',3),('b',1,30,'voucher',1)")
    return path


def check(database, sql, metric="payment_value", question="客户支付金额？"):
    metrics = [metric] if isinstance(metric, str) else metric
    return verify_sql_semantics(question, sql, metrics, [], database)


def codes(result):
    return {v["code"] for v in result.violations}


@pytest.mark.parametrize("scenario", SCENARIOS, ids=lambda s: s.task_id)
def test_all_gold_and_mutations_on_independent_fixture(database, scenario):
    gold = check(database, reference_sql(scenario), list(scenario.metrics), scenario.question)
    bad = check(database, reference_sql(scenario, mutation_for(scenario)), list(scenario.metrics), scenario.question)
    assert gold.status == "PASS", gold.to_dict()
    expected = {"payment_grain": "AGGREGATION_GRAIN_MISMATCH", "customer_identity": "IDENTITY_SEMANTICS_MISMATCH",
                "join_fanout": "JOIN_FANOUT_RISK", "time_scope": {"force_delivered": "UNEXPECTED_STATUS_SCOPE", "ignore_delivery": "MISSING_REQUIRED_TIME_FILTER", "approval_time": "TIME_FIELD_MISMATCH"}.get(scenario.time_mutation)}
    assert expected[scenario.family] in codes(bad), bad.to_dict()


def test_schema_alias_and_cte_grounding(database):
    assert "INVALID_TABLE_REFERENCE" in codes(check(database, "SELECT SUM(payment_value) AS payment_value FROM payments"))
    for sql in ("SELECT SUM(x.payment_value) AS payment_value FROM order_payments p", "SELECT SUM(p.missing) AS payment_value FROM order_payments p"):
        assert "INVALID_COLUMN_OR_ALIAS_REFERENCE" in codes(check(database, sql))
    result = check(database, """WITH payments AS (SELECT p.payment_value FROM order_payments p JOIN orders o USING(order_id) WHERE o.order_status='delivered')
                          SELECT SUM(payment_value) AS payment_value FROM payments""")
    assert result.passed, result.to_dict()
    assert check(database, 'SELECT COUNT(DISTINCT "Order_ID") AS "Order_Count" FROM "Orders"', 'order_count', '订单数？').passed


def test_grain_and_safe_equivalent_aggregations(database):
    assert "GRAIN_MISMATCH" in codes(check(database, "SELECT COUNT(*) AS order_count FROM order_items", "order_count", "订单数？"))
    assert check(database, "SELECT COUNT(*) AS order_count FROM orders", "order_count", "订单数？").passed
    assert check(database, "SELECT COUNT(o.order_id) AS order_count FROM orders o JOIN customers c USING(customer_id)", "order_count", "订单数？").passed
    raw = "SELECT AVG(p.payment_value) AS avg_order_payment FROM order_payments p JOIN orders o USING(order_id) WHERE o.order_status='delivered'"
    assert "AGGREGATION_GRAIN_MISMATCH" in codes(check(database, raw, "avg_order_payment"))
    equivalent = "SELECT SUM(p.payment_value) / COUNT(DISTINCT p.order_id) AS avg_order_payment FROM order_payments p JOIN orders o USING(order_id) WHERE o.order_status='delivered'"
    assert check(database, equivalent, "avg_order_payment").passed
    grouped_identity = "WITH people AS (SELECT c.customer_unique_id FROM orders o JOIN customers c USING(customer_id) WHERE o.order_status='delivered' GROUP BY c.customer_unique_id) SELECT COUNT(*) AS unique_customers FROM people"
    assert check(database, grouped_identity, "unique_customers").passed


def test_fanout_uses_actual_joins_and_ignores_unused_bad_cte(database):
    sql = "SELECT SUM(p.payment_value) AS payment_value FROM order_payments p JOIN orders o ON p.order_id=o.order_id JOIN order_items i ON i.order_id=o.order_id WHERE o.order_status='delivered'"
    result = check(database, sql)
    assert "JOIN_FANOUT_RISK" in codes(result)
    assert result.observed_semantics["joins"][0]["cardinality"]["relationship"] == "MANY_TO_ONE"
    safe = "WITH unused AS (" + sql + "), items AS (SELECT order_id, SUM(price) AS total FROM order_items GROUP BY order_id) SELECT SUM(p.payment_value) AS payment_value FROM order_payments p JOIN orders o USING(order_id) JOIN items i USING(order_id) WHERE o.order_status='delivered'"
    assert check(database, safe).passed
    distinct_count = sql.replace("SUM(p.payment_value) AS payment_value", "COUNT(DISTINCT o.order_id) AS order_count").replace(" WHERE o.order_status='delivered'", "")
    assert check(database, distinct_count, "order_count", "订单数？").passed


def test_identity_requires_real_identifier_and_correct_link(database):
    wrong = "SELECT COUNT(DISTINCT c.customer_id) AS unique_customers FROM orders o JOIN customers c USING(customer_id) WHERE o.order_status='delivered'"
    assert "IDENTITY_SEMANTICS_MISMATCH" in codes(check(database, wrong, "unique_customers"))
    wrong_link = wrong.replace("c.customer_id)", "c.customer_unique_id)").replace("USING(customer_id)", "ON o.order_id=c.customer_id")
    assert "IDENTITY_JOIN_MISMATCH" in codes(check(database, wrong_link, "unique_customers"))


def test_scope_dominance_explicit_override_and_equivalent_midnight(database):
    q = "统计购买时间从 2020-01-01（含）到 2020-02-01（不含）的订单。仅考虑状态为 canceled 的订单。客户支付金额？"
    sql = "SELECT SUM(p.payment_value) AS payment_value FROM order_payments p JOIN orders o USING(order_id) WHERE o.order_status='canceled' AND o.order_purchase_timestamp >= TIMESTAMP '2020-01-01 00:00:00' AND o.order_purchase_timestamp < TIMESTAMP '2020-02-01 00:00:00'"
    assert check(database, sql, question=q).passed
    equivalent = sql.replace("o.order_status='canceled'", "o.order_status IN ('canceled')").replace("o.order_purchase_timestamp >= TIMESTAMP '2020-01-01 00:00:00'", "TIMESTAMP '2020-01-01 00:00:00' <= o.order_purchase_timestamp")
    assert check(database, equivalent, question=q).passed
    assert "TIME_RANGE_MISMATCH" in codes(check(database, sql.replace("< TIMESTAMP", "<= TIMESTAMP"), question=q))
    assert "TIME_FIELD_MISMATCH" in codes(check(database, sql.replace("order_purchase_timestamp", "order_approved_at"), question=q))
    unscoped = "WITH unused AS (SELECT * FROM orders WHERE order_status='delivered') SELECT SUM(payment_value) AS payment_value FROM order_payments"
    assert "MISSING_REQUIRED_SCOPE" in codes(check(database, unscoped))
    projection_only = "SELECT SUM(p.payment_value) AS payment_value, MAX(o.order_status='delivered') AS hint FROM order_payments p JOIN orders o USING(order_id)"
    assert "MISSING_REQUIRED_SCOPE" in codes(check(database, projection_only))
    q2 = "订单数包含全部状态；客户支付金额仅统计其中 delivered 订单。"
    case = "WITH pay AS (SELECT order_id, SUM(payment_value) total FROM order_payments GROUP BY order_id) SELECT COUNT(DISTINCT o.order_id) AS order_count, SUM(CASE WHEN o.order_status='delivered' THEN p.total ELSE 0 END) AS payment_value FROM orders o LEFT JOIN pay p USING(order_id)"
    assert check(database, case, ["order_count", "payment_value"], q2).passed


def test_parent_child_qualification_and_valid_child_count(database):
    q = "本题明确包含全部订单状态，只考虑至少有 3 条商品明细的订单。订单数？"
    wrong = "WITH target AS (SELECT order_id FROM orders GROUP BY order_id HAVING COUNT(*) >= 3) SELECT COUNT(DISTINCT order_id) AS order_count FROM target"
    assert "CHILD_ROW_CONDITION_ON_PARENT_GRAIN" in codes(check(database, wrong, "order_count", q))
    correct = "SELECT COUNT(DISTINCT o.order_id) AS order_count FROM orders o WHERE o.order_id IN (SELECT order_id FROM order_items GROUP BY order_id HAVING COUNT(*) >= 3)"
    assert check(database, correct, "order_count", q).passed


def test_unsupported_does_not_silently_pass_or_execute_candidate(database, monkeypatch):
    from veriagent.data_agent.tools import sql_executor
    monkeypatch.setattr(sql_executor, "execute_sql", lambda *a, **k: pytest.fail("Verifier executed candidate SQL"))
    for sql in ("SELECT COUNT(*) AS order_count FROM orders UNION ALL SELECT 1", "SELECT AVG(payment_value) OVER () AS avg_order_payment FROM order_payments", "SELECT 1; SELECT 2"):
        result = check(database, sql, "order_count", "订单数？")
        assert result.status == "UNKNOWN" and not result.passed
    disjunction = "SELECT SUM(p.payment_value) AS payment_value FROM order_payments p JOIN orders o USING(order_id) WHERE o.order_status='delivered' OR o.order_status='canceled'"
    assert check(database, disjunction).status == "UNKNOWN"
    assert check(database, "SELECT COUNT(*) AS order_count FROM orders", "order_count", "排除 canceled 的订单数？").status == "UNKNOWN"


def test_machine_contracts_do_not_change_llm_inputs():
    resolved = search_metric_definition("avg_order_payment").result
    assert resolved["machine_rules"]
    before = {k: v for k, v in resolved.items() if k != "machine_rules"}
    assert sql_generation_messages("q", [resolved], []) == sql_generation_messages("q", [before], [])


def test_evaluation_labels_metrics_and_frozen_reference_validation(database, tmp_path):
    from veriagent.evaluation.challenge_catalog import build_catalog
    from veriagent.evaluation.challenge_tasks import Scenario
    from veriagent.scripts.data_agent.evaluate_sql_semantics import evaluate
    scenarios = (
        Scenario("NEW_P", "dev", "payment_grain", ("avg_order_payment",), "2020-01-01", "2020-02-01"),
        Scenario("NEW_C", "test", "customer_identity", ("unique_customers",), "2020-01-01", "2020-02-01", scope="all"),
        Scenario("NEW_J", "dev", "join_fanout", ("payment_value", "item_revenue", "freight_value"), "2020-01-01", "2020-02-01"),
        Scenario("NEW_T", "test", "time_scope", ("order_count",), "2020-01-01", "2020-02-01", scope="all", time_mutation="force_delivered"),
    )
    catalog = tmp_path / "catalog"
    build_catalog(database, catalog, scenarios)
    report = evaluate(catalog=catalog, database=database, run_dirs=[], output=tmp_path / "evaluation")
    assert report["by_label"]["gold"]["accepted"] == 4
    assert report["synthetic_confusion"]["true_positive"] == 4
    assert report["synthetic_confusion"]["false_positive"] == 0
    assert report["enforcement_recommended"] is False
    path = catalog / "references.json"
    path.write_text(path.read_text() + "\n")
    with pytest.raises(ValueError, match="Frozen references changed"):
        evaluate(catalog=catalog, database=database, run_dirs=[], output=tmp_path / "changed")


class WrongGrainModel:
    model = "semantic-shadow-test"

    def __init__(self):
        self.calls = 0

    def generate_json(self, messages, response_type):
        self.calls += 1
        payload = json.loads(messages[-1]["content"])
        if response_type.__name__ == "AnalysisSelection":
            response = {"analysis": "Count", "metrics": ["order_count"], "needed_tables": ["order_items"]}
        elif response_type.__name__ == "SQLGeneration":
            response = {"sql": "SELECT COUNT(*) AS order_count FROM order_items", "reason": "Intentionally wrong but executable"}
        else:
            result = payload["sql_result"]
            response = {"answer": "count", "key_values": dict(zip(result["columns"], result["rows"][0])), "limitations": []}
        return LLMGenerationResult(ok=True, data=response_type.from_dict(response).to_dict())


@pytest.mark.parametrize("verifier_error", [False, True])
def test_shadow_traces_precede_execution_and_never_repair_or_block(database, tmp_path, verifier_error):
    def broken(**kwargs):
        raise RuntimeError("test verifier failure")
    model = WrongGrainModel()
    kwargs = {"semantic_verifier": broken} if verifier_error else {}
    runner = DataAgentRunner(llm_client=model, tool_registry=create_registry(database), trace_root=tmp_path, **kwargs)
    result = runner.run(run_id="shadow", task_id="shadow", question="订单数？")
    assert result.status == "SUCCESS" and result.final_answer["key_values"] == {"order_count": 3}
    assert model.calls == 3
    events = load_trace(result.trace_path)
    types = [e.event_type for e in events]
    assert types.index("sql_generated") < types.index("sql_semantic_validation_started") < types.index("sql_semantic_validation_completed") < types.index("sql_execution_completed")
    observed = next(e.data for e in events if e.event_type == "sql_semantic_validation_completed")
    assert observed["status"] == ("UNKNOWN" if verifier_error else "FAIL")
    assert observed["enforced"] is False and observed["mode"] == "shadow"
    assert not any(e.event_type in {"controller_decision", "sql_repair_generated"} for e in events)
