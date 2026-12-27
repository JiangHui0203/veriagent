"""Phase 2 tests: VerificationPipeline (L1-L4), ConsensusRouter, DISTINCT pre-agg, AnswerVerifier, probes timeout."""

from __future__ import annotations

from pathlib import Path

import duckdb
import pytest

from veriagent.data_agent.harness.audit_receipt import build_receipt
from veriagent.data_agent.harness.database import EvidenceDB
from veriagent.data_agent.harness.probes import count_probes
from veriagent.data_agent.runner.answer_validation import (
    check_prose_numeric_grounding,
    verify_answer_values,
    verify_structured_answer,
)
from veriagent.data_agent.verification import (
    ConsensusRouter,
    GREEN,
    RED,
    VerificationPipeline,
    YELLOW,
    run_l2_structural_checks,
    run_l3_contract_checks,
)


@pytest.fixture()
def ecom_db(tmp_path: Path) -> EvidenceDB:
    db_path = tmp_path / "ecom.duckdb"
    con = duckdb.connect(str(db_path))
    con.execute("CREATE TABLE orders (order_id VARCHAR, order_status VARCHAR, order_purchase_timestamp TIMESTAMP)")
    con.execute("CREATE TABLE order_items (order_id VARCHAR, price DOUBLE)")
    con.execute("CREATE TABLE order_payments (order_id VARCHAR, payment_value DOUBLE)")
    con.execute("INSERT INTO orders VALUES ('o1', 'delivered', TIMESTAMP '2018-01-15 10:00:00')")
    con.execute("INSERT INTO order_items VALUES ('o1', 10.0), ('o1', 20.0)")
    con.execute("INSERT INTO order_payments VALUES ('o1', 15.0), ('o1', 15.0)")
    con.close()
    return EvidenceDB(db_path, timeout=2.0)


def test_consensus_router_strict_vs_generic_modes():
    c1 = {
        "sample": 1,
        "status": "verified",
        "sql": "SELECT '2018-01' AS month, 100.001 AS total",
        "result": {"columns": ["month", "total"], "rows": [["2018-01", 100.001]], "truncated": False},
    }
    c2 = {
        "sample": 2,
        "status": "verified",
        "sql": "SELECT '2018-01-01' AS order_month, 100.004 AS revenue",
        "result": {"columns": ["order_month", "revenue"], "rows": [["2018-01-01", 100.004]], "truncated": False},
    }
    strict = ConsensusRouter(mode="strict").decide([c1, c2], threshold=2)
    assert strict["decision"] == YELLOW and strict["votes"] == 1

    generic = ConsensusRouter(mode="generic").decide([c1, c2], threshold=2)
    assert generic["decision"] == GREEN and generic["votes"] == 2

    gap = {"sample": 1, "status": "gap", "sql": None, "gap": {"kind": "outside_coverage"}}
    assert ConsensusRouter(mode="generic").decide([gap], threshold=1)["decision"] == RED


def test_select_distinct_is_recognized_as_preaggregated_in_audit_receipt(ecom_db: EvidenceDB):
    sql = (
        "WITH qual AS (SELECT DISTINCT order_id FROM order_payments), "
        "ic AS (SELECT order_id, SUM(price) AS total FROM order_items GROUP BY order_id) "
        "SELECT SUM(ic.total) AS item_revenue FROM qual JOIN ic ON qual.order_id = ic.order_id"
    )
    res = ecom_db.execute(sql)
    receipt = build_receipt(
        {"sample": 1, "sql": sql, "result": res, "metric_ids": ["item_revenue"], "repairs": 0},
        ecom_db,
        decision=GREEN,
        votes=1,
        total=1,
    )
    shape = receipt["scope"]["join_grain"][0]
    assert shape["inputs"]["qual"]["group_keys"] == ["order_id"]
    assert shape["assessment"] == "全部明细输入已按关联键预聚合"


def test_l2_structural_checks_catch_three_defect_classes_with_zero_false_positives(ecom_db: EvidenceDB):
    # 1. Multi-detail fanout FAIL vs pre-aggregated PASS
    fanout_sql = (
        "SELECT SUM(i.price) AS item_revenue, SUM(p.payment_value) AS payment_value "
        "FROM orders o JOIN order_items i ON o.order_id = i.order_id "
        "JOIN order_payments p ON o.order_id = p.order_id"
    )
    checks = {
        c.check_id: c
        for c in run_l2_structural_checks(
            fanout_sql, ecom_db, detail_tables=["order_items", "order_payments"]
        )
    }
    assert checks["multi_detail_join_fanout"].status == "FAIL"

    safe_sql = (
        "WITH ic AS (SELECT order_id, SUM(price) AS price FROM order_items GROUP BY order_id), "
        "pc AS (SELECT order_id, SUM(payment_value) AS pv FROM order_payments GROUP BY order_id) "
        "SELECT SUM(ic.price) AS item_revenue, SUM(pc.pv) AS payment_value "
        "FROM orders o JOIN ic ON o.order_id = ic.order_id JOIN pc ON o.order_id = pc.order_id"
    )
    safe_checks = {
        c.check_id: c
        for c in run_l2_structural_checks(
            safe_sql, ecom_db, detail_tables=["order_items", "order_payments"]
        )
    }
    assert all(c.status == "PASS" for c in safe_checks.values())

    # 2. Parent-table HAVING COUNT(*) >= 2 misuse
    bad_parent_sql = "SELECT order_id FROM orders GROUP BY order_id HAVING COUNT(*) >= 2"
    p_checks = {c.check_id: c for c in run_l2_structural_checks(bad_parent_sql, ecom_db)}
    assert p_checks["parent_grain_child_count"].status == "FAIL"

    # 3. Raw AVG(payment_value) for avg_order_payment
    bad_avg_sql = "SELECT AVG(payment_value) AS avg_order_payment FROM order_payments"
    avg_checks = {
        c.check_id: c
        for c in run_l2_structural_checks(bad_avg_sql, ecom_db, metric_ids=["avg_order_payment"])
    }
    assert avg_checks["avg_order_payment_grain"].status == "FAIL"


def test_l3_contract_checks_and_pipeline_downgrade_on_blocking_l2_fail(ecom_db: EvidenceDB):
    l3_open = run_l3_contract_checks({"tables": ["orders"]}, resolved_metrics=None)
    assert l3_open[0].status == "SKIPPED"

    l3_missing = run_l3_contract_checks(
        {
            "tables": ["orders"],
            "time_columns": ["o.order_delivered_customer_date"],
            "conditions": [{"intervals": [{"field": "ts", "upper": "'2018-03-31'", "upper_inclusive": True}]}],
        },
        resolved_metrics=[{"metric_id": "payment_value", "required_tables": ["orders", "order_payments"], "time_field": "order_purchase_timestamp"}],
    )
    by_id = {c.check_id: c for c in l3_missing}
    assert by_id["contract_required_tables:payment_value"].status == "FAIL"
    assert by_id["contract_time_field:payment_value"].status == "WARN"
    assert by_id["inclusive_date_upper_bound"].status == "WARN"

    # Pipeline downgrades unanimous candidate if L2 check fails!
    bad_sql = "SELECT AVG(payment_value) AS avg_order_payment FROM order_payments"
    bad_res = ecom_db.execute(bad_sql)
    cand = {
        "sample": 1,
        "status": "verified",
        "sql": bad_sql,
        "result": bad_res,
        "metric_ids": ["avg_order_payment"],
        "repairs": 0,
        "answer": {"answer": "Average is 15.00"},
    }
    pipeline = VerificationPipeline(ecom_db, mode="generic")
    route, receipt, _, _ = pipeline.finalize_delivery([cand], threshold=1)
    assert route["decision"] == YELLOW
    assert "avg_order_payment_grain" in route["downgraded_by"]
    assert any(c["check_id"] == "avg_order_payment_grain" and c["status"] == "FAIL" for c in receipt["checks"])


def test_answer_verifier_derived_counts_null_policy_row_binding_and_prose_scan():
    # Derived count column gets strict 0 tolerance.
    with pytest.raises(ValueError, match="disagrees"):
        verify_answer_values(
            {"key_values": {"order_count_2017": 100.01}},
            {"columns": ["order_count_2017"], "rows": [[100]], "truncated": False},
            [{"metric_id": "order_count_2017"}],
        )

    # allow_null=True supports legitimate NULL aggregates on empty cohorts.
    assert verify_answer_values(
        {"key_values": {"avg_order_payment": None}},
        {"columns": ["avg_order_payment"], "rows": [[None]], "truncated": False},
        [{"metric_id": "avg_order_payment"}],
        allow_null=True,
    ) == {"avg_order_payment": None}

    # Multi-row column & row_key:col verification rejects cross-row/cross-column swaps.
    multi_result = {
        "columns": ["quarter", "orders", "revenue"],
        "rows": [["2017-Q1", 10, 150.0], ["2017-Q2", 20, 450.0]],
        "truncated": False,
    }
    # Legitimate row-keyed binding and column mean pass:
    ok = verify_structured_answer(
        {
            "answer": "2017-Q2 revenue reached 450.00 across 2 quarters (mean 300.00).",
            "key_values": {"row_count": 2, "2017-Q2:revenue": 450.0, "avg_revenue": 300.0},
        },
        multi_result,
        ["quarter", "orders", "revenue"],
        result_shape="table",
    )
    assert ok["key_values"]["avg_revenue"] == 300.0

    # Swapped row_key:col value fails!
    with pytest.raises(ValueError, match="disagrees with cell"):
        verify_structured_answer(
            {"answer": "ok", "key_values": {"row_count": 2, "2017-Q1:revenue": 450.0}},
            multi_result,
            ["quarter", "orders", "revenue"],
            result_shape="table",
        )

    # Prose numeric grounding ignores 2017-Q2 and flags fabricated 9999.99.
    assert check_prose_numeric_grounding("2017-Q2 支付金额 450.00，均值 300.00", multi_result) == []
    assert "9999.99" in check_prose_numeric_grounding("2017-Q2 支付金额暴涨至 9999.99", multi_result)


def test_count_probes_handles_subprocess_timeout_gracefully(ecom_db: EvidenceDB):
    fast = "SELECT 1 FROM orders"
    slow = (
        "WITH RECURSIVE r(n) AS (SELECT 1 UNION ALL SELECT n + 1 FROM r WHERE n < 50000000) "
        "SELECT n FROM r"
    )
    out = count_probes(ecom_db.path, [fast, slow], timeout=0.15)
    assert len(out) == 2
    assert out[0] == {"rows": 1}
    assert "error" in out[1]


def test_l2_fanout_is_scoped_per_cte_and_prose_check_is_l4(ecom_db: EvidenceDB):
    # Unrelated CTE A has SUM, while CTE B joins two detail tables ONLY to DISTINCT-filter order_ids -> NO false positive!
    scoped_safe_sql = (
        "WITH cte_a AS (SELECT order_id, SUM(price) AS total_price FROM order_items GROUP BY order_id), "
        "cte_b AS (SELECT DISTINCT i.order_id FROM order_items i JOIN order_payments p ON i.order_id = p.order_id) "
        "SELECT COUNT(*) AS matched_orders FROM cte_b JOIN cte_a ON cte_b.order_id = cte_a.order_id"
    )
    checks_safe = {
        c.check_id: c
        for c in run_l2_structural_checks(
            scoped_safe_sql, ecom_db, detail_tables=["order_items", "order_payments"]
        )
    }
    assert checks_safe["multi_detail_join_fanout"].status == "PASS"

    # Pre-aggregated CTE (1:1 on join key) joined with ONE ungrouped detail table has zero fanout -> PASS
    sql_one_preagg_one_detail = (
        "WITH qualifying_orders AS ("
        "SELECT oi.order_id FROM order_items oi GROUP BY oi.order_id HAVING COUNT(*) >= 1"
        "), order_totals AS ("
        "SELECT oi.order_id, SUM(oi.price) AS rev FROM order_items oi "
        "JOIN qualifying_orders qo ON oi.order_id = qo.order_id GROUP BY oi.order_id"
        ") SELECT SUM(rev) AS item_revenue FROM order_totals"
    )
    checks_one_preagg = {
        c.check_id: c
        for c in run_l2_structural_checks(
            sql_one_preagg_one_detail, ecom_db, detail_tables=["order_items", "order_payments"]
        )
    }
    assert checks_one_preagg["multi_detail_join_fanout"].status == "PASS"

    # Conversely, if CTE B joins two detail tables WITHOUT deduplication and outer SELECT sums over CTE B -> MUST FAIL!
    downstream_fanout_sql = (
        "WITH cte_b AS (SELECT i.order_id, i.price FROM order_items i JOIN order_payments p ON i.order_id = p.order_id) "
        "SELECT SUM(price) AS inflated_total FROM cte_b"
    )
    checks_bad = {
        c.check_id: c
        for c in run_l2_structural_checks(
            downstream_fanout_sql, ecom_db, detail_tables=["order_items", "order_payments"]
        )
    }
    assert checks_bad["multi_detail_join_fanout"].status == "FAIL"

    # Prose numeric grounding reports L4_DELIVERY level
    vp = VerificationPipeline(ecom_db, mode="generic")
    prose_chk = vp.verify_answer_prose("Total is 30.00.", {"columns": ["total"], "rows": [[30.0]]})
    assert prose_chk.level == "L4_DELIVERY" and prose_chk.status == "PASS"
    prose_skip = vp.verify_answer_prose("", None)
    assert prose_skip.level == "L4_DELIVERY" and prose_skip.status == "SKIPPED"


def test_analyze_question_enforces_finalize_delivery_downgrade_and_escalation_checks(tmp_path: Path):
    from veriagent.data_agent.harness.generic_runtime import analyze_question
    from veriagent.data_agent.llm.schemas import LLMGenerationResult
    from veriagent.data_agent.workspace import WorkspaceManager

    mgr = WorkspaceManager(root_dir=tmp_path / "ws")
    orders = tmp_path / "orders.csv"
    items = tmp_path / "items.csv"
    payments = tmp_path / "payments.csv"
    orders.write_text("order_id,status\no1,delivered\n", encoding="utf-8")
    items.write_text("order_id,price\no1,10\no1,20\n", encoding="utf-8")
    payments.write_text("order_id,paid\no1,15\no1,15\n", encoding="utf-8")
    ws, _ = mgr.create_from_files("ecom_gate", [orders, items, payments])

    class _SeqClient:
        model = "seq-stub"

        def __init__(self, payloads):
            self._payloads = list(payloads)

        def generate_json(self, messages, schema=None, max_attempts=1, **kwargs):
            item = self._payloads.pop(0)
            return LLMGenerationResult(
                ok=True,
                data=schema.from_dict(item).to_dict() if schema else item,
                prompt_tokens=10,
                completion_tokens=10,
            )

    fanout_sql = (
        "SELECT SUM(i.price) AS total_price, SUM(p.paid) AS total_paid "
        "FROM orders o JOIN items i ON o.order_id = i.order_id "
        "JOIN payments p ON o.order_id = p.order_id"
    )
    safe_sql = (
        "WITH ic AS (SELECT order_id, SUM(price) AS price FROM items GROUP BY order_id), "
        "pc AS (SELECT order_id, SUM(paid) AS paid FROM payments GROUP BY order_id) "
        "SELECT SUM(ic.price) AS total_price, SUM(pc.paid) AS total_paid "
        "FROM orders o JOIN ic ON o.order_id = ic.order_id JOIN pc ON o.order_id = pc.order_id"
    )
    primary_client = _SeqClient([
        {
            "status": "answerable",
            "analysis": "sum price and paid",
            "needed_tables": ["orders", "items", "payments"],
            "result_shape": "scalar",
            "target_columns": ["total_price", "total_paid"],
            "metric_ids": [],
            "refusal_reason": "",
        },
        {"sql": fanout_sql, "reason": "naive join"},
        {"answer": "Total price 60, paid 60.", "key_values": {"total_price": 60, "total_paid": 60}, "limitations": []},
    ])
    expert_client = _SeqClient([
        {
            "status": "answerable",
            "analysis": "pre-aggregate before join",
            "needed_tables": ["orders", "items", "payments"],
            "result_shape": "scalar",
            "target_columns": ["total_price", "total_paid"],
            "metric_ids": [],
            "refusal_reason": "",
        },
        {"sql": safe_sql, "reason": "safe CTEs"},
        {"answer": "Total price 30, paid 30.", "key_values": {"total_price": 30, "total_paid": 30}, "limitations": []},
    ])

    # Primary naive fanout is downgraded GREEN -> YELLOW by VerificationPipeline.finalize_delivery(),
    # triggers escalation, and escalation receipt becomes the final delivered receipt across
    # return payload, run_summary.json, and trace.jsonl while preserving primary_receipt_id!
    trace_root = tmp_path / "traces"
    out = analyze_question(
        ws,
        primary_client,
        "Total price and paid?",
        n_samples=1,
        threshold=1,
        escalate_client=expert_client,
        enable_l2_repair=False,
        trace_root=trace_root,
    )
    assert out["route"]["decision"] == YELLOW
    assert "multi_detail_join_fanout" in out["route"].get("downgraded_by", [])
    assert out["primary_receipt"]["confidence"]["decision"] == YELLOW
    assert out["primary_receipt_id"] == out["primary_receipt"]["receipt_id"]
    assert any(
        c["check_id"] == "answer_prose_grounding" and c["level"] == "L4_DELIVERY"
        for c in out["primary_receipt"]["checks"]
    )
    assert out["delivery"] == {"source": "escalation", "decision": GREEN}
    esc = out["escalation"]
    assert esc["receipt_id"] and esc["receipt"]["receipt_id"] == esc["receipt_id"]
    assert out["escalation_receipt_id"] == esc["receipt_id"]
    assert out["final_receipt_id"] == esc["receipt_id"]
    assert out["receipt_id"] == out["final_receipt_id"]
    assert out["receipt_id"] != out["primary_receipt_id"]
    assert out["receipt"]["receipt_id"] == esc["receipt_id"]
    assert out["receipt"]["confidence"]["decision"] == GREEN
    assert any(
        c["check_id"] == "answer_prose_grounding" and c["level"] == "L4_DELIVERY"
        for c in out["receipt"]["checks"]
    )
    assert out["answer"]["key_values"] == {"total_price": 30.0, "total_paid": 30.0}

    # Verify persisted run_summary.json and trace.jsonl point to the escalation final_receipt_id
    import json
    from veriagent.core.trace import load_trace

    summary = json.loads(Path(out["summary_path"]).read_text(encoding="utf-8"))
    assert summary["status"] == GREEN
    assert summary["receipt_id"] == out["final_receipt_id"]
    events = load_trace(Path(out["trace_path"]))
    esc_start = [e for e in events if e.event_type == "escalation_started"]
    esc_done = [e for e in events if e.event_type == "escalation_completed"]
    rcp_ev = [e for e in events if e.event_type == "receipt_issued"]
    assert len(esc_start) == 1 and esc_start[0].data["primary_receipt_id"] == out["primary_receipt_id"]
    assert len(esc_done) == 1 and esc_done[0].data["escalation_receipt_id"] == out["escalation_receipt_id"]
    assert len(rcp_ev) == 1
    assert rcp_ev[0].data["receipt_id"] == out["final_receipt_id"]
    assert rcp_ev[0].data["final_receipt_id"] == out["final_receipt_id"]
    assert rcp_ev[0].data["primary_receipt_id"] == out["primary_receipt_id"]
    assert rcp_ev[0].data["escalation_receipt_id"] == out["escalation_receipt_id"]
    assert rcp_ev[0].data["source"] == "escalation"
    assert rcp_ev[0].data["decision"] == GREEN


def test_l3_unfiltered_status_scope_conflict_and_temporal_coverage_guards(ecom_db: EvidenceDB):
    vp = VerificationPipeline(ecom_db, mode="generic")
    q_mixed = "统计 2018 年全部状态订单数，以及其中 delivered 订单的支付金额。"

    # 1. Global WHERE order_status = 'delivered' on an all-status question MUST fail & downgrade GREEN -> YELLOW
    bad_scope_sql = (
        "SELECT COUNT(DISTINCT o.order_id) AS order_count, SUM(p.payment_value) AS payment_value "
        "FROM orders o JOIN order_payments p ON o.order_id = p.order_id "
        "WHERE o.order_status = 'delivered'"
    )
    bad_res = ecom_db.execute(bad_scope_sql)
    cand_bad = {"sample": 1, "status": "verified", "sql": bad_scope_sql, "result": bad_res, "metric_ids": [], "repairs": 0}
    route_bad, _, _, checks_bad = vp.finalize_delivery([cand_bad], threshold=1, question=q_mixed)
    assert route_bad["decision"] == YELLOW
    assert "unfiltered_status_scope_conflict" in route_bad.get("downgraded_by", [])
    assert any(c.check_id == "unfiltered_status_scope_conflict" and c.status == "FAIL" for c in checks_bad)

    # 2. Conditional aggregation (CASE WHEN) preserves unfiltered base -> PASS & GREEN!
    good_case_sql = (
        "WITH p AS (SELECT order_id, SUM(payment_value) AS pv FROM order_payments GROUP BY order_id) "
        "SELECT COUNT(DISTINCT o.order_id) AS order_count, "
        "SUM(CASE WHEN o.order_status = 'delivered' THEN p.pv END) AS payment_value "
        "FROM orders o LEFT JOIN p ON o.order_id = p.order_id"
    )
    good_res = ecom_db.execute(good_case_sql)
    cand_good = {"sample": 1, "status": "verified", "sql": good_case_sql, "result": good_res, "metric_ids": [], "repairs": 0}
    route_good, _, _, checks_good = vp.finalize_delivery([cand_good], threshold=1, question=q_mixed)
    assert route_good["decision"] == GREEN
    assert any(c.check_id == "unfiltered_status_scope_conflict" and c.status == "PASS" for c in checks_good)

    # 3. Unfiltered driving CTE + LEFT JOIN status-filtered CTE -> PASS & GREEN!
    good_left_sql = (
        "WITH all_o AS (SELECT order_id FROM orders), "
        "del_o AS (SELECT order_id FROM orders WHERE order_status = 'delivered') "
        "SELECT COUNT(DISTINCT a.order_id) AS order_count, COUNT(DISTINCT d.order_id) AS delivered_count "
        "FROM all_o a LEFT JOIN del_o d ON a.order_id = d.order_id"
    )
    good_left_res = ecom_db.execute(good_left_sql)
    checks_left = vp.verify_sql_candidate(good_left_sql, good_left_res, question=q_mixed)
    assert any(c.check_id == "unfiltered_status_scope_conflict" and c.status == "PASS" for c in checks_left)

    # 4. Out-of-coverage temporal window returning [[0]] -> FAIL & downgrade GREEN -> YELLOW!
    # ecom_db has one order on 2018-01-15; querying 2014 is provably outside [2018-01-15, 2018-01-15]
    oob_sql = (
        "SELECT COUNT(DISTINCT o.order_id) AS order_count FROM orders o "
        "WHERE o.order_purchase_timestamp >= '2014-01-01' AND o.order_purchase_timestamp < '2015-01-01'"
    )
    oob_res = ecom_db.execute(oob_sql)
    assert oob_res["rows"] == [[0]]
    cand_oob = {"sample": 1, "status": "verified", "sql": oob_sql, "result": oob_res, "metric_ids": [], "repairs": 0}
    route_oob, _, _, checks_oob = vp.finalize_delivery([cand_oob], threshold=1, question="2014 年订单总量？")
    assert route_oob["decision"] == YELLOW
    assert "temporal_interval_out_of_coverage" in route_oob.get("downgraded_by", [])
    assert any(c.check_id == "temporal_interval_out_of_coverage" and c.status == "FAIL" for c in checks_oob)

    # 5. In-coverage zero count (2018-01-01..2018-02-01 with impossible status) MUST NOT false-positive!
    incov_zero_sql = (
        "SELECT COUNT(DISTINCT o.order_id) AS order_count FROM orders o "
        "WHERE o.order_purchase_timestamp >= '2018-01-01' AND o.order_purchase_timestamp < '2018-02-01' "
        "AND o.order_status = 'canceled'"
    )
    incov_res = ecom_db.execute(incov_zero_sql)
    assert incov_res["rows"] == [[0]]
    checks_incov = vp.verify_sql_candidate(incov_zero_sql, incov_res, question="2018 年 1 月取消订单数？")
    assert not any(c.check_id == "temporal_interval_out_of_coverage" for c in checks_incov)


def test_consensus_router_independent_red_refusal_threshold(ecom_db: EvidenceDB):
    router = ConsensusRouter(mode="strict")

    def _gap(i: int, req: list[str]) -> dict:
        return {"sample": i, "status": "gap", "sql": None, "result": None, "gap": {"kind": "missing_identifier", "requested": req}}

    def _res(i: int, val: int) -> dict:
        return {
            "sample": i,
            "status": "verified",
            "sql": f"SELECT {val} AS order_count",
            "result": {"columns": ["order_count"], "rows": [[val]], "truncated": False},
        }

    def _fail(i: int) -> dict:
        return {"sample": i, "status": "failed", "sql": None, "result": None, "error": "bad json"}

    # 1. 4/5 identical gaps + 1 failed -> YELLOW under legacy None, RED under refusal_threshold=3
    four_gaps = [_gap(1, ["review_score"]), _gap(2, ["review_score"]), _gap(3, ["review_score"]), _gap(4, ["review_score"]), _fail(5)]
    assert router.decide(four_gaps, threshold=5)["decision"] == YELLOW
    r_red = router.decide(four_gaps, threshold=5, refusal_threshold=3)
    assert r_red["decision"] == RED and r_red["votes"] == 4 and r_red["refusal_threshold"] == 3

    # 2. 5/5 split-wording verified gaps (4x order_taxes + 1x GMV, exact UA05 pattern)
    split_gaps = [_gap(1, ["order_taxes"]), _gap(2, ["order_taxes"]), _gap(3, ["order_taxes"]), _gap(4, ["GMV"]), _gap(5, ["order_taxes"])]
    assert router.decide(split_gaps, threshold=5)["decision"] == YELLOW
    r_split = router.decide(split_gaps, threshold=5, refusal_threshold=3)
    assert r_split["decision"] == RED and r_split["votes"] == 5 and r_split["winner"] == 1

    # 3. 3/5 gaps vs 2/5 SQL results -> strict plurality RED; 2/5 vs 2/5 tie -> YELLOW
    three_vs_two = [_gap(1, ["CLV"]), _gap(2, ["CLV"]), _gap(3, ["CLV"]), _res(4, 10), _res(5, 10)]
    assert router.decide(three_vs_two, threshold=4, refusal_threshold=3)["decision"] == RED
    tie = [_gap(1, ["CLV"]), _gap(2, ["CLV"]), _res(3, 10), _res(4, 10), _fail(5)]
    assert router.decide(tie, threshold=2, refusal_threshold=2)["decision"] == YELLOW

    # 4. 4/5 SQL results vs 1/5 gap -> GREEN (refusal_threshold=3 never hijacks answerable majority)
    ans_win = [_res(1, 10), _res(2, 10), _res(3, 10), _res(4, 10), _gap(5, ["foo"])]
    r_green = router.decide(ans_win, threshold=4, refusal_threshold=3)
    assert r_green["decision"] == GREEN and r_green["votes"] == 4

    # 5. VerificationPipeline forwards refusal_threshold into receipt & consensus_triage evidence
    vp = VerificationPipeline(ecom_db, mode="strict")
    route, receipt, _, checks = vp.finalize_delivery(split_gaps, threshold=5, refusal_threshold=3)
    assert route["decision"] == RED
    triage = next(c for c in checks if c.check_id == "consensus_triage")
    assert triage.status == "PASS" and triage.evidence["refusal_threshold"] == 3
    assert receipt["confidence"]["decision"] == RED


def test_generic_sample_runner_l3_verifier_repair(tmp_path: Path):
    """GenericSampleRunner(enable_verifier_repair=True) repairs L3 status-leak SQL cleanly."""
    from types import SimpleNamespace
    from veriagent.data_agent.harness.generic_runtime import GenericSampleRunner
    from veriagent.data_agent.workspace import Workspace

    db_path = tmp_path / "mini.duckdb"
    con = duckdb.connect(str(db_path))
    con.execute("CREATE TABLE orders (order_id VARCHAR, order_status VARCHAR, order_purchase_timestamp TIMESTAMP)")
    con.execute("CREATE TABLE order_payments (order_id VARCHAR, payment_value DOUBLE)")
    con.execute(
        "INSERT INTO orders VALUES "
        "('o1', 'delivered', TIMESTAMP '2017-05-01 10:00:00'), "
        "('o2', 'canceled', TIMESTAMP '2017-05-02 10:00:00')"
    )
    con.execute("INSERT INTO order_payments VALUES ('o1', 80.0), ('o2', 20.0)")
    con.close()

    ws_root = tmp_path / "ws_mini_l3"
    ws_root.mkdir()
    ws = Workspace(workspace_id="mini_l3", name="mini_l3", database_path=db_path, root_dir=ws_root, mode="open")

    bad_sql = (
        "SELECT COUNT(DISTINCT o.order_id) AS all_orders, SUM(p.payment_value) AS del_pay "
        "FROM orders o LEFT JOIN order_payments p ON o.order_id = p.order_id "
        "WHERE o.order_status = 'delivered'"
    )
    good_sql = (
        "SELECT COUNT(DISTINCT o.order_id) AS all_orders, "
        "SUM(CASE WHEN o.order_status = 'delivered' THEN p.payment_value END) AS del_pay "
        "FROM orders o LEFT JOIN order_payments p ON o.order_id = p.order_id"
    )
    replies = [
        {
            "status": "answerable",
            "analysis": "mixed scope",
            "needed_tables": ["orders", "order_payments"],
            "result_shape": "scalar",
            "target_columns": ["all_orders", "del_pay"],
            "metric_ids": [],
        },
        {"sql": bad_sql, "reason": "draft"},
        {"sql": good_sql, "reason": "fixed with conditional aggregation"},
        {"answer": "2 total orders, 80.0 delivered payment", "key_values": {"all_orders": 2, "del_pay": 80.0}},
    ]
    seen = []

    class StubClient:
        model = "stub"

        def generate_json(self, messages, schema, max_attempts=1):
            seen.append(messages[-1]["content"])
            return SimpleNamespace(ok=True, data=replies.pop(0), prompt_tokens=10, completion_tokens=10, error=None)

    runner = GenericSampleRunner(ws, StubClient(), enable_verifier_repair=True)
    cand = runner.sample("统计全部状态订单数以及 delivered 订单支付金额。", 1)
    assert cand["status"] == "verified"
    assert cand["repairs"] == 1
    assert cand["verifier_repair_triggers"] == 1
    assert "unfiltered_status_scope_conflict" in seen[2]
    assert all(chk["status"] != "FAIL" for chk in cand["verification_checks"])


def test_l3_temporal_coverage_catches_date_trunc_extract_year_strftime_with_zero_fp(ecom_db: EvidenceDB):
    """L3 temporal guard catches DATE_TRUNC / EXTRACT / YEAR / STRFTIME out-of-coverage equality without FP."""
    vp = VerificationPipeline(ecom_db, mode="strict")
    oob_queries = [
        "SELECT COUNT(*) AS order_count FROM orders o WHERE DATE_TRUNC('year', o.order_purchase_timestamp) = DATE_TRUNC('year', TIMESTAMP '2014-01-01')",
        "SELECT COUNT(*) AS order_count FROM orders o WHERE DATE_TRUNC('month', o.order_purchase_timestamp) = DATE '2014-03-01'",
        "SELECT COUNT(*) AS order_count FROM orders o WHERE EXTRACT(YEAR FROM o.order_purchase_timestamp) = 2014",
        "SELECT COUNT(*) AS order_count FROM orders o WHERE YEAR(o.order_purchase_timestamp) = 2014",
        "SELECT COUNT(*) AS order_count FROM orders o WHERE DATE_PART('year', o.order_purchase_timestamp) = 2014",
        "SELECT COUNT(*) AS order_count FROM orders o WHERE STRFTIME(o.order_purchase_timestamp, '%Y') = '2014'",
        "SELECT COUNT(*) AS order_count FROM orders o WHERE STRFTIME(o.order_purchase_timestamp, '%Y-%m') = '2014-03'",
    ]
    for q in oob_queries:
        res = ecom_db.execute(q)
        assert res["rows"] == [[0]]
        cand = {"sample": 1, "status": "verified", "sql": q, "result": res, "metric_ids": [], "repairs": 0}
        route, _, _, chks = vp.finalize_delivery([cand], threshold=1, question="2014 年订单总量？")
        assert route["decision"] == YELLOW, f"Expected YELLOW downgrade for: {q}"
        assert "temporal_interval_out_of_coverage" in route.get("downgraded_by", [])
        assert any(c.check_id == "temporal_interval_out_of_coverage" and c.status == "FAIL" for c in chks)

    # Zero-FP: in-coverage DATE_TRUNC('year', ...) = 2018 returning [[0]] due to status filter MUST PASS!
    incov_q = (
        "SELECT COUNT(*) AS order_count FROM orders o "
        "WHERE DATE_TRUNC('year', o.order_purchase_timestamp) = DATE_TRUNC('year', TIMESTAMP '2018-01-01') "
        "AND o.order_status = 'canceled'"
    )
    incov_res = ecom_db.execute(incov_q)
    assert incov_res["rows"] == [[0]]
    chks_in = vp.verify_sql_candidate(incov_q, incov_res, question="2018 年取消订单数？")
    assert not any(c.check_id == "temporal_interval_out_of_coverage" for c in chks_in)

    # Zero-FP: OR branch mixing 2014 and 2018 must NOT trigger conjunctive guard!
    or_q = (
        "SELECT COUNT(*) AS order_count FROM orders o "
        "WHERE (EXTRACT(YEAR FROM o.order_purchase_timestamp) = 2014 "
        "OR EXTRACT(YEAR FROM o.order_purchase_timestamp) = 2018) AND o.order_status = 'canceled'"
    )
    or_res = ecom_db.execute(or_q)
    assert or_res["rows"] == [[0]]
    chks_or = vp.verify_sql_candidate(or_q, or_res, question="2014 或 2018 年取消订单数？")
    assert not any(c.check_id == "temporal_interval_out_of_coverage" for c in chks_or)

    # Zero-FP: scalar subquery in SELECT preserving an unfiltered all-status branch alongside delivered CTE
    scalar_sub_sql = (
        "WITH all_o AS (SELECT COUNT(DISTINCT order_id) AS order_count FROM orders), "
        "del_p AS (SELECT SUM(p.payment_value) AS payment_value FROM orders o "
        "JOIN order_payments p ON o.order_id = p.order_id WHERE o.order_status = 'delivered') "
        "SELECT (SELECT order_count FROM all_o) AS order_count, (SELECT payment_value FROM del_p) AS payment_value"
    )
    sub_res = ecom_db.execute(scalar_sub_sql)
    chks_sub = vp.verify_sql_candidate(
        scalar_sub_sql, sub_res, question="统计全部状态订单数与已签收订单支付金额。"
    )
    assert any(c.check_id == "unfiltered_status_scope_conflict" and c.status == "PASS" for c in chks_sub)
