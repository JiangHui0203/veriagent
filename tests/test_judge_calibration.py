"""Offline tests for decoupled llm_judge, ECE/Brier calibration, 4-state triage, and multi-turn numeric scoring."""

from __future__ import annotations

from pathlib import Path
from typing import Any

import pytest

from veriagent.data_agent.llm.schemas import LLMGenerationResult
from veriagent.data_agent.workspace import WorkspaceManager
from veriagent.evaluation.multi_turn_benchmark import (
    match_turn_numeric_result,
    run_method_on_dialog,
    score_multi_turn_runs,
)
from veriagent.evaluation.multi_turn_tasks import MULTI_TURN_BENCHMARK, MULTI_TURN_GOLD_SQL
from veriagent.llm_judge import (
    ABSTAIN,
    AUTO_FAIL,
    AUTO_PASS,
    ESCALATE_HUMAN,
    GENERIC_DATA_AGENT_RUBRIC_SPEC,
    SECOND_JUDGE,
    EvaluationDecisionEngine,
    LLMJudge,
    PairwiseResult,
    PairwiseRound,
    PointwiseResult,
    RubricScore,
    brier_score,
    build_calibration_report,
    compute_judge_calibration,
    expected_calibration_error,
    validate_calibration_splits,
    validate_human_calibration_records,
)
from veriagent.llm_judge.prompts import pairwise_messages, pointwise_messages


def test_generic_rubric_decouples_prompts_from_olist():
    msgs_generic = pointwise_messages(
        question="Total revenue by region in Q1?",
        generated_sql="SELECT region, SUM(revenue) FROM sales GROUP BY 1",
        exec_status="success",
        exec_error=None,
        exec_result_preview="region=North, revenue=500",
        final_answer_text="North revenue is 500.",
        is_answerable=True,
        rubric_spec=GENERIC_DATA_AGENT_RUBRIC_SPEC,
        include_confidence=True,
    )
    combined = msgs_generic[0]["content"] + msgs_generic[1]["content"]
    assert "Olist" not in combined
    assert "Brazilian" not in combined
    assert '"confidence"' in combined

    pw_generic = pairwise_messages(
        question="Total revenue by region?",
        is_answerable=True,
        response_a={"sql": "SELECT 1", "exec_status": "success"},
        response_b={"sql": "SELECT 2", "exec_status": "success"},
        rubric_spec=GENERIC_DATA_AGENT_RUBRIC_SPEC,
    )
    assert "Olist" not in pw_generic[0]["content"]

    # Legacy default (rubric_spec=None) preserves Olist system message
    msgs_legacy = pointwise_messages(
        question="统计订单数",
        generated_sql="SELECT 1",
        exec_status="success",
        exec_error=None,
        exec_result_preview="order_count=1",
        final_answer_text="1",
        is_answerable=True,
    )
    assert "Olist" in msgs_legacy[0]["content"]


def test_llm_judge_uses_public_generate_text_and_parses_confidence():
    calls = []

    class _PublicTextClient:
        model = "public-judge"

        def generate_text(self, messages, *, max_tokens=None):
            calls.append({"messages": messages, "max_tokens": max_tokens})
            return LLMGenerationResult(
                ok=True,
                raw_text=(
                    "CoT: Clean pre-aggregated SQL.\n"
                    "```json\n"
                    '{"analysis_reasoning": 5, "sql_correctness": 5, "conclusion_quality": 5, '
                    '"confidence": 0.92, "brief_verdict": "Exact match."}\n'
                    "```"
                ),
                prompt_tokens=90,
                completion_tokens=40,
            )

    judge = LLMJudge(
        _PublicTextClient(),
        max_tokens=1024,
        request_interval=0.0,
        rubric_spec=GENERIC_DATA_AGENT_RUBRIC_SPEC,
        include_confidence=True,
    )
    res = judge.pointwise(
        task_id="T1",
        model_judged="candidate",
        question="Compute total sales.",
        generated_sql="SELECT SUM(sales) FROM orders",
        exec_status="success",
        exec_result_preview="sales=100",
        final_answer_text="Total sales is 100.",
    )
    assert len(calls) == 1
    assert calls[0]["max_tokens"] == 1024
    assert res.parse_ok is True
    assert res.confidence == pytest.approx(0.92)
    serialized = res.to_dict()
    assert serialized["confidence"] == pytest.approx(0.92)
    # CoT is stored once at top-level `cot_text`, not duplicated inside `score`.
    assert "cot_reasoning" not in serialized["score"]
    assert "Clean pre-aggregated SQL" in serialized["cot_text"]


def test_brier_ece_and_judge_calibration(tmp_path: Path):
    # Perfect calibration
    assert brier_score([1.0, 0.0, 1.0, 0.0], [True, False, True, False]) == pytest.approx(0.0)
    perf = expected_calibration_error([1.0, 0.0], [True, False], n_bins=5)
    assert perf["ece"] == pytest.approx(0.0)
    assert perf["mce"] == pytest.approx(0.0)

    # Overconfident: predicts 0.95 on 4 samples, only 2 right -> accuracy=0.5, ECE=0.45
    over = expected_calibration_error([0.95, 0.95, 0.95, 0.95], [True, True, False, False], n_bins=10)
    assert over["ece"] == pytest.approx(0.45, abs=1e-4)
    assert over["mce"] == pytest.approx(0.45, abs=1e-4)
    assert over["brier_score"] == pytest.approx(0.5 * (0.05**2) + 0.5 * (0.95**2), abs=1e-4)

    pw = [
        PointwiseResult("T1", "m", "j", RubricScore("T1", 5, 5, 5), "cot", "raw", confidence=0.95),
        PointwiseResult("T2", "m", "j", RubricScore("T2", 4, 4, 4), "cot", "raw", confidence=0.85),
        PointwiseResult("T3", "m", "j", RubricScore("T3", 4, 4, 4), "cot", "raw", confidence=0.85),
        PointwiseResult("T4", "m", "j", RubricScore("T4", 1, 1, 1), "cot", "raw", confidence=0.95),
    ]
    cal = compute_judge_calibration(pw, {"T1": True, "T2": True, "T3": False, "T4": False}, n_bins=5)
    assert cal["count"] == 4
    assert cal["confidence_source"] == "explicit"
    assert cal["accuracy"] == pytest.approx(0.75)

    # Report renders ECE/Brier section when calibration_summary is passed
    md_path = tmp_path / "cal_report.md"
    md = build_calibration_report(None, None, md_path, judge_model="j", calibration_summary=cal)
    assert "ECE" in md and "Brier Score" in md


def test_four_state_evaluation_decision_engine():
    engine = EvaluationDecisionEngine()

    high_pass = PointwiseResult("T1", "m", "j", RubricScore("T1", 5, 5, 4), "c", "r", confidence=0.92)
    high_fail = PointwiseResult("T2", "m", "j", RubricScore("T2", 1, 1, 2), "c", "r", confidence=0.90)
    borderline = PointwiseResult("T3", "m", "j", RubricScore("T3", 4, 3, 4), "c", "r", confidence=0.70)
    low_conf = PointwiseResult("T4", "m", "j", RubricScore("T4", 4, 3, 3), "c", "r", confidence=0.45)
    broken = PointwiseResult("T5", "m", "j", RubricScore("T5"), "c", "r", parse_ok=False, parse_error="bad json")

    # 1. Deterministic authoritative oracle + conflict flagging
    d_ok = engine.decide("T1", deterministic_pass=True, pointwise=high_pass)
    assert d_ok.decision == AUTO_PASS and d_ok.conflict_flag is False

    d_conflict = engine.decide("T1", deterministic_pass=False, pointwise=high_pass)
    assert d_conflict.decision == AUTO_FAIL and d_conflict.conflict_flag is True

    audit_engine = EvaluationDecisionEngine(deterministic_authoritative=False)
    d_audit = audit_engine.decide("T1", deterministic_pass=False, pointwise=high_pass)
    assert d_audit.decision == ESCALATE_HUMAN and d_audit.conflict_flag is True

    # 2. Judge-only states
    assert engine.decide("T1", pointwise=high_pass).decision == AUTO_PASS
    assert engine.decide("T2", pointwise=high_fail).decision == AUTO_FAIL
    assert engine.decide("T3", pointwise=borderline).decision == SECOND_JUDGE
    assert engine.decide("T4", pointwise=low_conf).decision == ESCALATE_HUMAN
    assert engine.decide("T5", pointwise=broken).decision == ESCALATE_HUMAN
    assert engine.decide("T6").decision == ABSTAIN

    # 3. Pairwise position inconsistency
    r1 = PairwiseRound("a", "b", "A", "a", "slight", "c", "r")
    r2_rev = PairwiseRound("b", "a", "A", "b", "slight", "c", "r")
    r2_tie = PairwiseRound("b", "a", "tie", "tie", "negligible", "c", "r")
    hard_rev = PairwiseResult("T7", "a", "b", "j", r1, r2_rev, "tie", "negligible", False, is_hard_reversal=True)
    soft_shift = PairwiseResult("T8", "a", "b", "j", r1, r2_tie, "tie", "negligible", False, is_hard_reversal=False)
    assert engine.decide("T7", pointwise=high_pass, pairwise=hard_rev).decision == ESCALATE_HUMAN
    assert engine.decide("T8", pointwise=high_pass, pairwise=soft_shift).decision == SECOND_JUDGE


def test_human_calibration_split_and_schema_validators():
    dev = [{"task_id": "TW01", "annotator_id": "ann1", "gold_pass": True, "overall": 5}]
    val = [{"task_id": "TW02", "annotator_id": "ann1", "gold_pass": False, "overall": 2}]
    res = validate_calibration_splits(dev, val)
    assert res["valid"] is True and res["overlap_count"] == 0

    with pytest.raises(ValueError, match="leakage"):
        validate_calibration_splits(dev, dev)

    assert validate_human_calibration_records(dev + val) == []
    bad_errors = validate_human_calibration_records([
        {"task_id": "TW01", "annotator_id": "ann1", "gold_pass": "yes", "sql_correctness": 6},
    ])
    assert len(bad_errors) == 2


def test_multi_turn_numeric_assertions_and_baseline_telemetry(tmp_path: Path):
    assert len(MULTI_TURN_GOLD_SQL) == 30

    # Format tolerance: '2017-Q1' matches integer quarter 1 when numeric values match
    gold_q = {"columns": ["quarter", "payment_value"], "rows": [[1, 150.0], [2, 200.0]]}
    actual_q = {"columns": ["q_label", "total_pay"], "rows": [["2017-Q2", 200.01], ["2017-Q1", 150.0]]}
    assert match_turn_numeric_result(actual_q, gold_q) is True

    # Wrong number fails deterministically
    wrong_q = {"columns": ["q_label", "total_pay"], "rows": [["2017-Q1", 150.0], ["2017-Q2", 250.0]]}
    assert match_turn_numeric_result(wrong_q, gold_q) is False

    # Swapped categorical state labels fail deterministically
    gold_st = {"columns": ["customer_state", "item_revenue"], "rows": [["SP", 500.0], ["RJ", 200.0]]}
    swapped_st = {"columns": ["state", "rev"], "rows": [["RJ", 500.0], ["SP", 200.0]]}
    assert match_turn_numeric_result(swapped_st, gold_st) is False

    # Score multi-turn run with gold_results gating E2E pass
    mt02 = MULTI_TURN_BENCHMARK[1]  # 3 turns: T1 payment_value, T2 VERIFY, T3 order_count
    gold_map = {
        ("MT02", 1): {"columns": ["payment_value"], "rows": [[1000.0]]},
        ("MT02", 3): {"columns": ["order_count"], "rows": [[42]]},
    }
    bad_num_run = {
        "dialog_id": "MT02",
        "turns": [
            {"intent_route": {"intent": "NEW_TASK"}, "context_diff": {}, "decision": "AUTO_DELIVER", "run_id": "r1", "result": {"columns": ["payment_value"], "rows": [[1000.0]]}, "receipt": {"reproduce": {"sql": "SELECT 1"}}, "trace": {"prompt_tokens": 100, "completion_tokens": 50, "elapsed_ms": 10.0}},
            {"intent_route": {"intent": "VERIFY"}, "context_diff": {"inherited": ["2017年", "已签收订单", "支付金额"]}, "decision": "AUTO_DELIVER", "run_id": None, "execution_path": "evidence_reuse", "receipt": {"reproduce": {"sql": "SELECT 1"}}, "trace": {"prompt_tokens": 50, "completion_tokens": 20, "elapsed_ms": 5.0}},
            # Decision is AUTO_DELIVER, but count is 41 instead of 42 -> MUST fail numeric assertion & E2E!
            {"intent_route": {"intent": "NEW_TASK"}, "context_diff": {"removed": ["2017年", "已签收订单"]}, "decision": "AUTO_DELIVER", "run_id": "r3", "result": {"columns": ["order_count"], "rows": [[41]]}, "receipt": {"reproduce": {"sql": "SELECT 41"}}, "trace": {"prompt_tokens": 100, "completion_tokens": 50, "elapsed_ms": 10.0}},
        ],
    }
    scored = score_multi_turn_runs([mt02], [bad_num_run], gold_results=gold_map)
    assert scored["numeric_checked_turns"] == 2
    assert scored["numeric_passed_turns"] == 1
    assert scored["numeric_accuracy"] == pytest.approx(0.5)
    assert scored["turn_e2e_pass_rate"] == pytest.approx(round(2 / 3, 4))
    assert scored["conversation_all_pass_rate"] == 0.0

    # Baseline A & B record real tokens, latency, and result instead of empty trace {}
    raw = tmp_path / "sales.csv"
    raw.write_text("id,amount\n1,100\n2,200\n", encoding="utf-8")
    manager = WorkspaceManager(root_dir=tmp_path / "ws")
    ws, _ = manager.create_from_files("sales_ws", [raw], name="sales")

    class _FakeClient:
        def generate_json(self, messages, schema, max_attempts=1):
            name = schema.__name__
            if name == "GenericAnalysis":
                data = {
                    "status": "answerable",
                    "analysis": "Sum amount",
                    "needed_tables": ["sales"],
                    "result_shape": "scalar",
                    "target_columns": ["total_amount"],
                    "metric_ids": [],
                    "refusal_reason": "",
                }
            elif name == "SQLGeneration":
                data = {"sql": "SELECT SUM(amount) AS total_amount FROM sales", "reason": "sum"}
            else:
                data = {"answer": "Total is 300.", "key_values": {"total_amount": 300}, "limitations": []}
            return LLMGenerationResult(ok=True, data=schema.from_dict(data).to_dict(), prompt_tokens=80, completion_tokens=30)

    mini_dialog = {
        "dialog_id": "MINI01",
        "turns": [
            {"turn": 1, "question": "统计总金额", "expected_intent": "NEW_TASK", "expected_inherited": [], "expected_added": [], "expected_updated": [], "expected_removed": [], "expected_requires_execution": True, "expected_outcome": "AUTO_DELIVER"},
        ],
    }
    for method in ("baseline_a", "baseline_b"):
        res = run_method_on_dialog(method, ws, manager, mini_dialog, lambda _t: _FakeClient(), n_samples=1)
        turn = res["turns"][0]
        assert turn["trace"]["prompt_tokens"] > 0
        assert turn["trace"]["completion_tokens"] > 0
        assert turn["trace"]["elapsed_ms"] >= 0.0
        assert turn["result"] is not None
        assert turn["result"]["rows"] == [[300]]
