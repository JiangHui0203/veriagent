import json

import pytest
from sqlglot import parse_one

from veriagent.data_agent import DataAgentRunner
from veriagent.data_agent.runner.tool_calling import _verified_rag_answer
from veriagent.data_agent.db import METRIC_CONTRACT_PATH
from veriagent.data_agent.demo import build_fixture, scripted_client
from veriagent.data_agent.tools.metric_search import METRICS, search_metric_definition, search_metric_knowledge
from veriagent.data_agent.tools.registry import create_registry
from veriagent.data_agent.trace import load_trace
from veriagent.evaluation.benchmark_scoring import rag_metrics, recall_at_k, score_rag
from veriagent.evaluation.extended_tasks import EXTENDED_TASKS
from veriagent.evaluation.rag_reference import gold_metrics


def test_corpus_and_frozen_catalog_labels():
    docs = json.loads(METRIC_CONTRACT_PATH.with_name("metric_knowledge.json").read_text())
    ids = {doc["metric_id"] for doc in docs}
    assert len(ids) == len(docs) >= 50
    assert set(METRICS) < ids
    for doc in docs:
        assert all(doc[key] for key in ("name", "calculation", "synonyms", "confusion_notes"))
        hit = search_metric_knowledge(doc["metric_id"], top_k=1)["hits"][0]
        assert hit["metric_id"] == doc["metric_id"]
        assert hit["supported_in_v0"] == (doc["metric_id"] in METRICS)
    for task in EXTENDED_TASKS:
        reference = {"task_id": task.task_id, "is_answerable": task.is_answerable}
        if task.is_answerable:
            reference["gold_result"] = dict.fromkeys(parse_one(task.gold_sql, dialect="duckdb").named_selects)
        labels = gold_metrics(reference)
        assert labels and set(labels) <= ids
    # A returned reference definition does not create an executable V0 contract.
    assert not search_metric_definition("净推荐值").ok


def test_local_hybrid_search():
    hits = search_metric_knowledge("每单支付中位数")
    assert hits["retrieved_metric_ids"][0] == "median_order_payment"
    assert "avg_order_payment" in hits["retrieved_metric_ids"]
    assert search_metric_knowledge("每单支付中位数", 2)["hits"] == hits["hits"][:2]
    assert search_metric_knowledge("review_score", 1)["retrieved_metric_ids"] == ["mean_review_score"]
    assert search_metric_knowledge("%%%%")["hits"] == []
    for query, k in [(" ", 5), ("运费", 0), ("支付", True)]:
        with pytest.raises(ValueError):
            search_metric_knowledge(query, k)


def test_verify_fenced_numeric_conclusions():
    result = {"rows": [["12.34"]], "columns": ["payment_value"], "truncated": False}
    content = '查询完成。\n```json\n{"key_values":{"payment_value":12.34}}\n```'
    status, answer = _verified_rag_answer(content, result)
    assert status == "SUCCESS" and answer["key_values"] == {"payment_value": 12.34}
    assert _verified_rag_answer(content.replace("12.34", "99"), result)[0] == "FAILED"


def test_recall_failure_attribution_and_denominators():
    gold = ["a", "b"]
    initial = ["other", "a"]
    assert recall_at_k(gold, initial, 1) == 0
    assert recall_at_k(gold, initial + ["a"], 3) == 0.5
    missed = score_rag(gold, initial, [], False)
    recovered = score_rag(gold, initial, [["b"]], False)
    passed = score_rag(gold, ["b", "a"], [], True)
    assert missed["rag_attribution"] == "retrieval_failure"
    assert recovered["rag_attribution"] == "generation_failure"
    assert recovered["recall_at_5"] == 0.5
    assert passed["rag_attribution"] is None
    assert score_rag(gold, [], [], False, "LLM_API_ERROR")["rag_attribution"] == "infrastructure_failure"
    stats = rag_metrics([dict(missed, e2e_pass=False), dict(recovered, e2e_pass=False),
                         dict(passed, e2e_pass=True), {"e2e_pass": False}])
    assert stats["recall_at_5"] == 0.6667
    assert stats["rag_failed_count"] == 2
    assert stats["retrieval_failure_share"] == stats["generation_failure_share"] == 0.5
    assert rag_metrics([{"e2e_pass": True}])["recall_at_5"] is None


def test_minimal_rag_supplies_retrieved_definitions(tmp_path):
    calls = []
    client = scripted_client([
        {"analysis": "Count orders", "metrics": ["order_count"], "needed_tables": ["orders"]},
        {"sql": "SELECT count(DISTINCT order_id) AS order_count FROM orders", "reason": "Count orders"},
        {"answer": "4", "key_values": {"order_count": 4}, "limitations": []},
    ], calls=calls)
    runner = DataAgentRunner(llm_client=client, tool_registry=create_registry(build_fixture(tmp_path / "fixture.db")),
                             trace_root=tmp_path, enable_rag=True)
    result = runner.run(run_id="rag", task_id="orders", question="订单数？")
    assert result.status == "SUCCESS"
    evidence = json.loads(calls[0]["messages"][-1]["content"])["retrieved_metric_definitions"]
    event = next(e for e in load_trace(result.trace_path) if e.event_type == "metric_knowledge_retrieved")
    assert [d["metric_id"] for d in evidence] == event.data["retrieved_metric_ids"]
