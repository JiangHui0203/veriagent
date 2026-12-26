"""Phase 1 unit & integration tests for Kernel L0 contracts, caching, contamination, and Studio linkage."""

from __future__ import annotations

import json
from pathlib import Path

import duckdb
from fastapi.testclient import TestClient

from veriagent.api.server import create_app
from veriagent.core import (
    AuditReceiptContract,
    BadCaseRecord,
    DatasetManifest,
    EvaluationRecord,
    ExperimentRecord,
    MetricContract,
    TaskContract,
    UnifiedTraceWriter,
    VerificationCheck,
    VersionStamp,
    canonical_sha256,
    load_trace,
    new_bad_case_id,
    new_dataset_id,
    new_eval_id,
    new_experiment_id,
    new_receipt_id,
    new_run_id,
    new_trace_id,
)
from veriagent.data_agent.conversation import ConversationEngine, ConversationStore
from veriagent.data_agent.llm.schemas import LLMGenerationResult
from veriagent.data_agent.memory.store import digest as legacy_digest
from veriagent.data_agent.tools.metric_search import METRICS
from veriagent.data_agent.workspace import WorkspaceManager, WorkspaceMetricStore
from veriagent.post_training.contamination import build_full_contamination_guard


def test_all_seven_kernel_contracts_roundtrip():
    stamp = VersionStamp(dataset_sha256="abc", metric_contract_sha256="def", model_id="m1")
    task = TaskContract(task_id="TW01", workspace_id="olist", question="count orders", versions=stamp)
    assert TaskContract.from_dict(task.to_dict()) == task

    metric = MetricContract(
        metric_id="order_count",
        display_name="Order Count",
        required_tables=("orders",),
        is_count=True,
        aliases=("订单数",),
    )
    assert MetricContract.from_dict(metric.to_dict()) == metric

    check = VerificationCheck(level="L2_LOGIC", check_id="join_fanout", status="PASS", message="ok")
    receipt = AuditReceiptContract(
        receipt_id=new_receipt_id(),
        task_id="TW01",
        run_id=new_run_id(),
        trace_id=new_trace_id(),
        decision="AUTO_DELIVER",
        votes=3,
        total_samples=3,
        parsed=True,
        checks=(check,),
        versions=stamp,
    )
    assert AuditReceiptContract.from_dict(receipt.to_dict()) == receipt

    ev = EvaluationRecord(
        eval_id=new_eval_id(),
        benchmark_id="olist_extended_v2",
        benchmark_version="2.0",
        catalog_id="cat1",
        task_id="TW01",
        run_id=receipt.run_id,
        trace_id=receipt.trace_id,
        receipt_id=receipt.receipt_id,
        model_id="m1",
        category="time_window",
        difficulty="easy",
        is_answerable=True,
        sql_pass=True,
        e2e_pass=True,
        failure_category="correct",
        versions=stamp,
    )
    assert EvaluationRecord.from_dict(ev.to_dict()) == ev

    bc = BadCaseRecord(
        bad_case_id=new_bad_case_id(),
        task_id="TW06",
        run_id=receipt.run_id,
        trace_id=receipt.trace_id,
        eval_id=ev.eval_id,
        receipt_id=receipt.receipt_id,
        origin_stage="sql_generation",
        detected_stage="evaluation",
        failure_category="model_generation",
        failure_sub_type="scope_leak_global_where",
        direct_cause="delivered leaked into global WHERE",
        evidence_refs=({"event_id": 5},),
    )
    assert BadCaseRecord.from_dict(bc.to_dict()) == bc

    dm = DatasetManifest(
        dataset_id=new_dataset_id("train_sft"),
        dataset_kind="train_sft",
        version="v2",
        split="train",
        source_trace_sha256s=("aaa", "bbb"),
        files={"sft_train.json": "ccc"},
        record_counts={"sft": 970},
        contamination_report={"filtered": 0},
        admission_gates={"passed": True},
    )
    assert DatasetManifest.from_dict(dm.to_dict()) == dm

    exp = ExperimentRecord(
        experiment_id=new_experiment_id(),
        kind="sft",
        parent_baseline_id="base_v2",
        target_bad_case_clusters=("scope_leak_global_where",),
        promotion_decision="PROMOTED",
    )
    assert ExperimentRecord.from_dict(exp.to_dict()) == exp


def test_hashing_and_olist_metric_is_count_preserve_historical_digest():
    # Historical digest(METRICS) MUST remain unchanged!
    assert canonical_sha256(METRICS) == legacy_digest(METRICS)

    store = WorkspaceMetricStore.for_olist()
    by_id = {m["metric_id"]: m for m in store.list_metrics()}
    assert by_id["order_count"]["is_count"] is True
    assert by_id["unique_customers"]["is_count"] is True
    assert by_id["payment_value"]["is_count"] is False

    lookup_count = store.lookup("order_count")
    assert lookup_count.ok and lookup_count.result["is_count"] is True
    lookup_pay = store.lookup("payment_value")
    assert lookup_pay.ok and lookup_pay.result["is_count"] is False

    contracts = {c.metric_id: c for c in store.as_contracts()}
    assert contracts["order_count"].is_count is True
    assert len(contracts["order_count"].machine_rules) > 0


def test_olist_profile_caching_avoids_repeated_full_scans(tmp_path: Path, monkeypatch):
    from veriagent.data_agent.workspace import manager as ws_manager

    db_path = tmp_path / "olist_stub.duckdb"
    con = duckdb.connect(str(db_path))
    con.execute("CREATE TABLE orders (order_id VARCHAR, order_purchase_timestamp TIMESTAMP)")
    con.execute("INSERT INTO orders VALUES ('o1', TIMESTAMP '2017-01-05 10:00:00')")
    con.close()

    calls = 0
    real_profile = ws_manager.profile_database

    def counted_profile(*args, **kwargs):
        nonlocal calls
        calls += 1
        return real_profile(*args, **kwargs)

    monkeypatch.setattr(ws_manager, "profile_database", counted_profile)

    mgr = WorkspaceManager(root_dir=tmp_path / "ws", olist_database_path=db_path)
    ws = mgr.get("olist")
    p1 = ws.load_profile()
    p2 = ws.load_profile()
    assert calls == 1
    assert p1 == p2
    assert (tmp_path / "ws" / "_olist_profile.json").is_file()

    # Refresh bypasses cache cleanly.
    ws.load_profile(refresh=True)
    assert calls == 2


def test_unified_trace_writer_records_lineage_and_fires_hook(tmp_path: Path):
    seen = []
    writer = UnifiedTraceWriter(
        output_root=tmp_path,
        run_id="run_test_01",
        task_id="T1",
        model="fake-model",
        trace_id="trc_abc123",
        workspace_id="ws1",
        conversation_id="conv_1",
        turn_id="turn_001",
        on_event=seen.append,
        strict_event_types=True,
    )
    writer.emit(event_type="run_started", step=0, status="info", summary="start", data={"a": 1})
    writer.emit(event_type="receipt_issued", step=1, status="success", summary="issued", data={"receipt_id": "rcp_1"})
    summary_path = writer.finalize(status="AUTO_DELIVER", final_answer={"answer": "42"}, receipt_id="rcp_1")

    events = load_trace(writer.trace_path)
    assert len(events) == 2 and len(seen) == 2
    assert all(e.trace_id == "trc_abc123" for e in events)
    summary = json.loads(summary_path.read_text(encoding="utf-8"))
    assert summary["trace_id"] == "trc_abc123"
    assert summary["receipt_id"] == "rcp_1"
    assert summary["workspace_id"] == "ws1"
    assert summary["conversation_id"] == "conv_1"


def test_full_contamination_guard_screens_multiple_eval_suites():
    guard = build_full_contamination_guard(include_v0_tasks=False)
    assert "multi_turn_v1" in guard.suite_names
    assert "challenge_test" in guard.suite_names
    assert "memory_suites" in guard.suite_names

    # Catches a multi-turn task question.
    assert guard.rejects("统计 2017 年各季度已签收订单的客户支付金额")
    # Catches an extended benchmark task ID.
    assert guard.rejects("completely new question", task_id="TW15")
    # Allows a completely unrelated domain prompt.
    assert not guard.rejects("统计火星基地传感器每日温度标准差")
    stats = guard.statistics()
    assert stats["filtered"] == 2
    assert stats["checked"] == 3
    assert len(stats["checked_suites"]) >= 4


class _StubClient:
    def __init__(self, responses, *, model: str = "stub-model"):
        self.model = model
        self._responses = list(responses)

    def generate_json(self, messages, response_type=None, **kwargs):
        nxt = self._responses.pop(0)
        if isinstance(nxt, Exception):
            raise nxt
        if isinstance(nxt, LLMGenerationResult):
            return nxt
        data = response_type.from_dict(nxt).to_dict() if response_type is not None else nxt
        return LLMGenerationResult(ok=True, data=data, prompt_tokens=10, completion_tokens=5)


def test_studio_multiturn_persists_candidates_traces_and_failed_router_turn(tmp_path: Path):
    ws_dir = tmp_path / "ws"
    mgr = WorkspaceManager(root_dir=ws_dir)
    csv = tmp_path / "sales.csv"
    csv.write_text("order_id,amount\no1,100\no2,200\n", encoding="utf-8")
    ws, _ = mgr.create_from_files("sales_ws", [csv])

    store = ConversationStore(mgr)
    engine = ConversationEngine(mgr, store)
    conv = store.create(ws, title="Trace Test")

    # Turn 1: n_samples=2 -> GREEN with candidates, trace.jsonl, and linked receipt_id/run_id/trace_id.
    one_sample = [
        {
            "status": "answerable",
            "analysis": "sum amount",
            "needed_tables": ["sales"],
            "result_shape": "scalar",
            "target_columns": ["total_amount"],
            "metric_ids": [],
            "refusal_reason": "",
        },
        {"sql": "SELECT SUM(amount) AS total_amount FROM sales", "reason": "sum"},
        {"answer": "300", "key_values": {"total_amount": 300}, "limitations": []},
    ]
    queue = one_sample + one_sample
    client = _StubClient(queue)
    t1 = engine.submit_turn(ws, conv.conversation_id, "总销售额是多少？", lambda _t: client, n_samples=2)

    assert t1.decision == "AUTO_DELIVER"
    assert t1.run_id and t1.trace_id and t1.receipt_id
    assert len(t1.candidates) == 2
    assert t1.route is not None and t1.route["votes"] == 2
    assert t1.receipt["receipt_id"] == t1.receipt_id
    assert t1.receipt["run_id"] == t1.run_id
    assert t1.receipt["trace_id"] == t1.trace_id
    assert len(t1.receipt["candidates_summary"]) == 2
    trace_path = Path(t1.trace["trace_path"])
    assert trace_path.is_file()
    events = load_trace(trace_path)
    assert any(e.event_type == "receipt_issued" for e in events)
    assert any(e.event_type == "turn_completed" for e in events)

    # Turn 2: router failure must persist a failed TurnRecord without corrupting active_context.
    failing_router = _StubClient([RuntimeError("router boom")])
    t2 = engine.submit_turn(ws, conv.conversation_id, "排除退款", lambda _t: failing_router, n_samples=1)
    assert t2.execution_path == "failed"
    assert t2.decision == "FAILED"
    assert t2.trace["failure_category"] == "router_error"
    assert Path(t2.trace["trace_path"]).is_file()
    saved = store.get(ws, conv.conversation_id)
    assert len(saved.turns) == 2
    assert saved.active_context.last_sql == t1.receipt["reproduce"]["sql"]

    # Turn 3: all candidates fail with LLM_API_ERROR -> failure_category is llm_api_error, not sql_execution_error.
    llm_fail_client = _StubClient(
        [
            {
                "intent": "NEW_TASK",
                "referenced_turn_ids": [],
                "standalone_question": "统计订单数",
                "requires_execution": True,
            },
            LLMGenerationResult(ok=False, error_type="LLM_API_ERROR", error="LLM_API_ERROR: API HTTP 503"),
        ]
    )
    t3 = engine.submit_turn(ws, conv.conversation_id, "统计订单数", lambda _t: llm_fail_client, n_samples=1)
    assert t3.trace["failure_category"] == "llm_api_error"

    # Legacy single-turn Studio /analyze endpoint also writes trace.jsonl and returns provenance IDs.
    single_client = _StubClient(list(one_sample))
    app = create_app(workspaces_dir=ws_dir, llm_client_factory=lambda _t: single_client)
    http = TestClient(app)
    resp = http.post("/api/workspaces/sales_ws/analyze", json={"question": "总销售额", "n_samples": 1})
    assert resp.status_code == 200
    body = resp.json()
    assert body["run_id"] and body["trace_id"] and body["receipt_id"]
    assert Path(body["trace_path"]).is_file()
