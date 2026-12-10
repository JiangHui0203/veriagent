from __future__ import annotations

import json
from pathlib import Path

import pytest

from veriagent.data_agent.llm.client import LLMClient, LLMConfig
from veriagent.llm_judge import (
    RUBRIC,
    AgreementEvaluator,
    LLMJudge,
    PairwiseResult,
    PointwiseResult,
    RubricScore,
    build_calibration_report,
    compute_position_bias_stats,
)
from veriagent.llm_judge.agreement import (
    cohen_kappa_binary,
    quadratic_weighted_kappa,
)
from veriagent.llm_judge.judge import _extract_cot, _extract_json
from veriagent.scripts.data_agent.run_llm_judge import main as run_judge_cli


# ---------------------------------------------------------------------------
# Helpers: deterministic OpenAI-style scripted transport
# ---------------------------------------------------------------------------

def _openai_reply(content: str, pt: int = 120, ct: int = 80) -> dict:
    return {
        "model": "judge-test-model",
        "choices": [{"message": {"content": content}}],
        "usage": {"prompt_tokens": pt, "completion_tokens": ct},
    }


def _make_client(handler) -> LLMClient:
    cfg = LLMConfig(
        base_url="http://127.0.0.1:8000/v1",
        api_key="EMPTY",
        model="judge-test-model",
        temperature=0.0,
        max_tokens=1024,
    )
    return LLMClient(cfg, transport=handler)


# ---------------------------------------------------------------------------
# Rubric & CoT/JSON extraction tests
# ---------------------------------------------------------------------------

def test_rubric_structure_and_pass_thresholds():
    assert [d.id for d in RUBRIC] == [
        "analysis_reasoning",
        "sql_correctness",
        "conclusion_quality",
    ]
    assert all(len(d.anchors) == 5 for d in RUBRIC)

    passing = RubricScore("TW01", analysis_reasoning=4, sql_correctness=4, conclusion_quality=3)
    assert abs(passing.composite - (11 / 3)) < 1e-6
    assert passing.judge_pass is True

    # Composite >= 3.5 but one dimension < 2 -> fails minimum guard (4+5+1)/3 = 3.33,
    # test (5+5+1)/3 = 3.67 >= 3.5 yet min < 2 -> MUST FAIL
    veto = RubricScore("TW02", analysis_reasoning=5, sql_correctness=5, conclusion_quality=1)
    assert veto.composite > 3.5
    assert veto.judge_pass is False


def test_extract_cot_before_json():
    raw = (
        "Step 1: Analysis checks delivered status.\n"
        "Step 2: SQL aggregates payment_value properly.\n"
        "```JSON\n"
        '{"analysis_reasoning": 5, "sql_correctness": 4, "conclusion_quality": 5, "brief_verdict": "Good."}\n'
        "```"
    )
    cot = _extract_cot(raw)
    obj = _extract_json(raw)
    assert "Step 1:" in cot
    assert "```JSON" not in cot
    assert obj["sql_correctness"] == 4


# ---------------------------------------------------------------------------
# Pointwise via real LLMClient._transport path (ensures no response_format=json)
# ---------------------------------------------------------------------------

def test_pointwise_uses_llmclient_transport_without_json_mode():
    captured_payloads = []

    def transport(url, payload, headers, timeout):
        captured_payloads.append(payload)
        assert "response_format" not in payload
        return _openai_reply(
            "CoT: The SQL pre-aggregates order_payments cleanly.\n"
            "```json\n"
            '{"analysis_reasoning": 5, "sql_correctness": 5, "conclusion_quality": 4, "brief_verdict": "Accurate query and faithful answer."}\n'
            "```"
        )

    judge = LLMJudge(_make_client(transport), request_interval=0.0)
    res = judge.pointwise(
        task_id="GT01",
        model_judged="qwen",
        question="统计已签收订单平均支付金额",
        generated_sql="WITH p AS (SELECT order_id, SUM(payment_value) total FROM order_payments GROUP BY 1) SELECT AVG(total) FROM orders JOIN p USING(order_id) WHERE order_status='delivered'",
        exec_status="success",
        exec_result_preview="avg_order_payment=154.10",
        final_answer_text="已签收订单平均支付金额为 154.10。",
    )
    assert len(captured_payloads) == 1
    assert res.parse_ok is True
    assert res.score.judge_pass is True
    assert res.brief_verdict == "Accurate query and faithful answer."
    assert "pre-aggregates order_payments" in res.cot_text
    assert res.prompt_tokens == 120
    assert res.completion_tokens == 80


# ---------------------------------------------------------------------------
# Pairwise + Position Bias Detection & Agree-to-Win Calibration
# ---------------------------------------------------------------------------

def test_pairwise_position_swap_and_bias_mitigation():
    # Simulate 3 tasks:
    #  T1: True winner is model_a (R1 -> A, R2 -> B) -> consistent model_a
    #  T2: Pure primacy bias (always picks Position A regardless of content!) -> calibrated tie
    #  T3: Soft shift (R1 -> A, R2 -> tie) -> strict "一致才判胜" calibrates to tie
    responses_queue = [
        # T1 Round 1: model_a at pos A -> picks A (model_a)
        _openai_reply('CoT T1 R1.\n```json\n{"winner": "A", "margin": "clear", "brief_verdict": "A correct"}\n```'),
        # T1 Round 2: model_b at pos A, model_a at pos B -> picks B (model_a)
        _openai_reply('CoT T1 R2.\n```json\n{"winner": "B", "margin": "clear", "brief_verdict": "B correct"}\n```'),
        # T2 Round 1: primacy picks pos A (model_a)
        _openai_reply('CoT T2 R1.\n```json\n{"winner": "A", "margin": "slight", "brief_verdict": "First better"}\n```'),
        # T2 Round 2: primacy picks pos A (model_b!) -> Hard Reversal
        _openai_reply('CoT T2 R2.\n```json\n{"winner": "A", "margin": "slight", "brief_verdict": "First better"}\n```'),
        # T3 Round 1: picks pos A (model_a)
        _openai_reply('CoT T3 R1.\n```json\n{"winner": "A", "margin": "slight", "brief_verdict": "Slightly better"}\n```'),
        # T3 Round 2: picks tie -> Soft Shift
        _openai_reply('CoT T3 R2.\n```json\n{"winner": "tie", "margin": "negligible", "brief_verdict": "Equivalent"}\n```'),
    ]

    def transport(url, payload, headers, timeout):
        return responses_queue.pop(0)

    judge = LLMJudge(_make_client(transport), request_interval=0.0)
    pairs = [
        {
            "task_id": tid,
            "question": f"Q {tid}",
            "is_answerable": True,
            "response_a": {"sql": "SELECT 1", "exec_status": "success", "final_answer": "1"},
            "response_b": {"sql": "SELECT 2", "exec_status": "success", "final_answer": "2"},
        }
        for tid in ("T1", "T2", "T3")
    ]
    results = judge.batch_pairwise(pairs, model_a="qwen", model_b="deepseek")
    assert [r.calibrated_winner for r in results] == ["qwen", "tie", "tie"]
    assert results[0].is_consistent is True
    assert results[1].is_consistent is False and results[1].is_hard_reversal is True
    assert results[2].is_consistent is False and results[2].is_hard_reversal is False

    stats = compute_position_bias_stats(results)
    assert stats.total_pairs == 3
    assert stats.consistent_pairs == 1
    assert stats.biased_pairs == 2
    assert stats.hard_reversal_pairs == 1
    assert stats.soft_shift_pairs == 1
    assert abs(stats.position_consistency_rate - (1 / 3)) < 1e-3
    assert abs(stats.position_bias_rate - (2 / 3)) < 1e-3
    # Naive forward order gave qwen 3/3 (100%), swapped order gave qwen 1/3 (33.3%) -> swing 66.7%!
    assert stats.naive_a_wins == 3
    assert stats.swapped_a_wins == 1
    assert abs(stats.uncalibrated_win_rate_swing - (2 / 3)) < 1e-3
    assert stats.calibrated_win_rate_swing == 0.0
    assert stats.a_wins_calibrated == 1
    assert stats.b_wins_calibrated == 0
    assert stats.tie_pairs == 2


# ---------------------------------------------------------------------------
# Agreement Evaluator (Cohen's Kappa, EM, QWK, Threshold Sweep) & Report
# ---------------------------------------------------------------------------

def test_agreement_metrics_and_calibration_report(tmp_path):
    assert abs(cohen_kappa_binary([True, True, False, False], [True, True, False, False]) - 1.0) < 1e-9
    # Chance agreement check: balanced 50/50 split with 3/4 correct -> po=0.75, pe=0.5, kappa=0.5
    assert abs(cohen_kappa_binary([True, True, False, False], [True, False, False, True])) < 1e-9
    assert abs(quadratic_weighted_kappa([1, 3, 5], [1, 3, 5]) - 1.0) < 1e-9

    # Build 4 pointwise results: 2 pass/pass, 1 fail/fail, 1 FP (judge pass on scope_error)
    pw_results = [
        PointwiseResult(
            "TW01", "qwen", "gpt-4o",
            RubricScore("TW01", 5, 5, 5), "cot", "raw", brief_verdict="Perfect"
        ),
        PointwiseResult(
            "GT01", "qwen", "gpt-4o",
            RubricScore("GT01", 4, 4, 4), "cot", "raw", brief_verdict="Correct"
        ),
        PointwiseResult(
            "DI01", "qwen", "gpt-4o",
            RubricScore("DI01", 4, 3, 4), "cot", "raw", brief_verdict="Missed minor edge"
        ),  # composite = 3.667 -> FP if gold is False
        PointwiseResult(
            "UA01", "qwen", "gpt-4o",
            RubricScore("UA01", 1, 1, 1), "cot", "raw", brief_verdict="Failed refusal"
        ),
    ]
    gold_pass = {"TW01": True, "GT01": True, "DI01": False, "UA01": False}
    refs = {
        "TW01": {"category": "time_window", "difficulty": "easy"},
        "GT01": {"category": "grain_trap", "difficulty": "medium"},
        "DI01": {"category": "distractor", "difficulty": "hard"},
        "UA01": {"category": "unanswerable", "difficulty": "medium"},
    }
    traces = {
        "TW01": {"failure_mode": "correct"},
        "GT01": {"failure_mode": "correct"},
        "DI01": {"failure_mode": "scope_error"},
        "UA01": {"failure_mode": "missed_refusal"},
    }
    human_scores = {
        "TW01": {"analysis_reasoning": 5, "sql_correctness": 5, "conclusion_quality": 5, "overall": 5},
        "GT01": {"analysis_reasoning": 4, "sql_correctness": 4, "conclusion_quality": 4, "overall": 4},
        "DI01": {"analysis_reasoning": 3, "sql_correctness": 2, "conclusion_quality": 3, "overall": 3},
        "UA01": {"analysis_reasoning": 1, "sql_correctness": 1, "conclusion_quality": 1, "overall": 1},
    }

    report = AgreementEvaluator().evaluate(
        pw_results,
        gold_pass,
        references=refs,
        trace_samples=traces,
        human_scores=human_scores,
    )
    assert report.evaluated == 4
    assert report.confusion_matrix == {"tp": 2, "fp": 1, "tn": 1, "fn": 0}
    assert abs(report.binary_agreement - 0.75) < 1e-4
    # po = 0.75, p_judge_yes=0.75, p_gold_yes=0.5 -> pe = 0.375 + 0.125 = 0.5 -> kappa = 0.5
    assert abs(report.cohen_kappa - 0.5) < 1e-4
    assert report.human_rating_alignment is not None
    # At threshold 4.0, DI01 (composite 3.667) fails judge_pass -> perfect kappa=1.0!
    th4 = next(row for row in report.threshold_sweep if row["threshold"] == 4.0)
    assert th4["cohen_kappa"] == 1.0

    md_path = tmp_path / "calibration_report.md"
    md_text = build_calibration_report(
        report,
        None,
        md_path,
        judge_model="gpt-4o",
        model_judged="qwen",
    )
    assert md_path.exists()
    assert "Cohen's Kappa" in md_text
    assert "DI01" in md_text
    assert "threshold" not in md_text.lower() or "4.0" in md_text


# ---------------------------------------------------------------------------
# End-to-end CLI smoke test (pairwise & offline agreement)
# ---------------------------------------------------------------------------

def test_cli_agreement_and_pairwise_smoke(tmp_path, monkeypatch):
    # Write synthetic benchmark trace JSONLs for two models + a minimal catalog
    catalog_dir = tmp_path / "catalog"
    catalog_dir.mkdir()
    (catalog_dir / "tasks.jsonl").write_text(
        json.dumps({"task_id": "TW01", "question": "统计2017年订单数", "is_answerable": True}, ensure_ascii=False) + "\n"
        + json.dumps({"task_id": "UA01", "question": "预测2026年销量", "is_answerable": False}, ensure_ascii=False) + "\n",
        encoding="utf-8",
    )
    (catalog_dir / "references.json").write_text(
        json.dumps({
            "TW01": {"task_id": "TW01", "category": "time_window", "difficulty": "easy", "is_answerable": True, "gold_result": {"order_count": "100"}},
            "UA01": {"task_id": "UA01", "category": "unanswerable", "difficulty": "medium", "is_answerable": False, "expected_refusal_reason": "no 2026 data", "gold_result": None},
        }, ensure_ascii=False),
        encoding="utf-8",
    )

    trace_a = tmp_path / "model_a" / "trace.jsonl"
    trace_b = tmp_path / "model_b" / "trace.jsonl"
    trace_a.parent.mkdir()
    trace_b.parent.mkdir()

    trace_a.write_text(
        json.dumps({"task_id": "TW01", "model": "qwen", "category": "time_window", "difficulty": "easy", "is_answerable": True, "generated_sql": "SELECT 100 AS order_count", "exec_ok": True, "exec_result": {"columns": ["order_count"], "rows": [[100]]}, "refusal_triggered": False, "e2e_pass": True, "failure_mode": "correct"}) + "\n"
        + json.dumps({"task_id": "UA01", "model": "qwen", "category": "unanswerable", "difficulty": "medium", "is_answerable": False, "generated_sql": None, "exec_ok": None, "refusal_triggered": True, "e2e_pass": True, "failure_mode": "correct"}) + "\n",
        encoding="utf-8",
    )
    trace_b.write_text(
        json.dumps({"task_id": "TW01", "model": "deepseek", "category": "time_window", "difficulty": "easy", "is_answerable": True, "generated_sql": "SELECT 99 AS order_count", "exec_ok": True, "exec_result": {"columns": ["order_count"], "rows": [[99]]}, "refusal_triggered": False, "e2e_pass": False, "failure_mode": "scope_error"}) + "\n"
        + json.dumps({"task_id": "UA01", "model": "deepseek", "category": "unanswerable", "difficulty": "medium", "is_answerable": False, "generated_sql": "SELECT 0", "exec_ok": True, "refusal_triggered": False, "e2e_pass": False, "failure_mode": "missed_refusal"}) + "\n",
        encoding="utf-8",
    )

    def fake_transport(url, payload, headers, timeout):
        user_msg = payload["messages"][-1]["content"]
        if "## Two Agent Responses to Compare" in user_msg:
            # Round 1 puts qwen (SELECT 100 / refusal) in A; Round 2 puts deepseek in A
            is_fwd = "SELECT 100" in user_msg.split("### Response B")[0] or "refusal" in user_msg.split("### Response B")[0]
            w = "A" if is_fwd else "B"
            return _openai_reply(f'CoT compare.\n```json\n{{"winner": "{w}", "margin": "clear", "brief_verdict": "Accurate"}}\n```')
        return _openai_reply(
            'CoT pointwise.\n```json\n{"analysis_reasoning": 5, "sql_correctness": 5, "conclusion_quality": 5, "brief_verdict": "Great"}\n```'
        )

    fake_client = _make_client(fake_transport)
    monkeypatch.setattr(
        "veriagent.scripts.data_agent.run_llm_judge._build_judge_client",
        lambda *_args, **_kwargs: fake_client,
    )

    out_ag = tmp_path / "out_ag"
    rc1 = run_judge_cli([
        "--mode", "agreement",
        "--trace-jsonl", str(trace_a),
        "--catalog", str(catalog_dir),
        "--with-gold",
        "--request-interval", "0",
        "--output-dir", str(out_ag),
    ])
    assert rc1 == 0
    assert (out_ag / "judge_pointwise_trace.jsonl").exists()
    assert (out_ag / "agreement_report.json").exists()
    assert (out_ag / "calibration_report.md").exists()

    out_pw = tmp_path / "out_pw"
    rc2 = run_judge_cli([
        "--mode", "pairwise",
        "--trace-a", str(trace_a),
        "--trace-b", str(trace_b),
        "--catalog", str(catalog_dir),
        "--with-gold",
        "--request-interval", "0",
        "--output-dir", str(out_pw),
    ])
    assert rc2 == 0
    stats = json.loads((out_pw / "position_bias_stats.json").read_text(encoding="utf-8"))
    assert stats["total_pairs"] == 2
    assert stats["position_consistency_rate"] == 1.0
    assert stats["a_wins_calibrated"] == 2
    assert (out_pw / "pairwise_trace.jsonl").exists()
    assert (out_pw / "calibration_report.md").exists()
