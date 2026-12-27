"""Offline tests for Plane 3 governance: Taxonomy, SQL AST-Diff RCA, FixRouter, BadCaseStore, ExperimentRegistry."""

from __future__ import annotations

import json
from pathlib import Path

import pytest

from veriagent.core.contracts import ExperimentRecord
from veriagent.evaluation.regression_report import apply_holm_bonferroni, compare_runs
from veriagent.governance import (
    BadCaseStore,
    ExperimentRegistry,
    FixRouter,
    analyze_sample_failure,
    analyze_trace_file,
    diff_sql_ast,
    summarize_bad_cases,
)


def test_ast_diff_detects_all_major_sql_root_causes():
    # 1. Gold midnight boundary bug -> eval_gold_time_boundary_bug (NEVER train on broken gold!)
    gold_v1 = (
        "SELECT COUNT(DISTINCT order_id) AS order_count FROM orders "
        "WHERE order_status = 'delivered' "
        "AND order_purchase_timestamp >= TIMESTAMP '2017-01-01' "
        "AND order_purchase_timestamp <= TIMESTAMP '2017-12-31'"
    )
    gen_half_open = (
        "SELECT COUNT(DISTINCT order_id) AS order_count FROM orders "
        "WHERE order_status = 'delivered' "
        "AND order_purchase_timestamp >= TIMESTAMP '2017-01-01' "
        "AND order_purchase_timestamp < TIMESTAMP '2018-01-01'"
    )
    r_gold_bug = diff_sql_ast(gen_half_open, gold_v1)
    assert r_gold_bug.is_eval_gold_suspect is True
    assert r_gold_bug.primary_sub_type == "eval_gold_time_boundary_bug"
    plan_bug = FixRouter().route(
        failure_sub_type=r_gold_bug.primary_sub_type,
        origin_stage="evaluation_catalog",
        task_id="TW01",
        ast_diff=r_gold_bug,
    )
    assert plan_bug.fix_target == "evaluation_catalog"

    # 2. JOIN fanout (missing pre-aggregation CTE)
    gold_cte = (
        "WITH p AS (SELECT order_id, SUM(payment_value) AS pv FROM order_payments GROUP BY order_id) "
        "SELECT SUM(p.pv) AS payment_value FROM orders o JOIN p ON o.order_id = p.order_id "
        "WHERE o.order_status = 'delivered'"
    )
    gen_fanout = (
        "SELECT SUM(p.payment_value) AS payment_value "
        "FROM orders o JOIN order_payments p ON o.order_id = p.order_id "
        "JOIN order_items i ON o.order_id = i.order_id "
        "WHERE o.order_status = 'delivered'"
    )
    r_fanout = diff_sql_ast(gen_fanout, gold_cte)
    assert r_fanout.primary_sub_type == "join_fanout"
    assert FixRouter().route(failure_sub_type="join_fanout", origin_stage="sql_generation", task_id="GT08").fix_target == "prompt_or_verifier_policy"

    # 3. Wrong time column
    gold_purchase = "SELECT COUNT(DISTINCT order_id) AS order_count FROM orders WHERE order_purchase_timestamp >= TIMESTAMP '2017-01-01'"
    gen_delivered = "SELECT COUNT(DISTINCT order_id) AS order_count FROM orders WHERE order_delivered_customer_date >= TIMESTAMP '2017-01-01'"
    assert diff_sql_ast(gen_delivered, gold_purchase).primary_sub_type == "wrong_time_column"

    # 4. Missing status filter
    gold_deliv = "SELECT COUNT(DISTINCT order_id) AS order_count FROM orders WHERE order_status = 'delivered'"
    gen_all = "SELECT COUNT(DISTINCT order_id) AS order_count FROM orders"
    assert diff_sql_ast(gen_all, gold_deliv).primary_sub_type == "missing_status_filter"

    # 5. Multi-row grain aggregation error
    r_grain = diff_sql_ast(
        "SELECT order_id, COUNT(DISTINCT order_id) AS order_count FROM orders GROUP BY order_id",
        "SELECT COUNT(DISTINCT order_id) AS order_count FROM orders",
        generated_result={"columns": ["order_id", "order_count"], "rows": [["o1", 1], ["o2", 1]], "returned_rows": 2},
        gold_result={"order_count": "2"},
    )
    assert r_grain.primary_sub_type == "grain_aggregation_error"

    # 6. Output column alias mismatch
    r_cols = diff_sql_ast(
        "SELECT COUNT(DISTINCT order_id) AS order_count FROM orders",
        "SELECT COUNT(DISTINCT order_id) AS order_count_2017 FROM orders",
        generated_result={"columns": ["order_count"], "rows": [[10]], "returned_rows": 1},
        gold_result={"order_count_2017": "10"},
    )
    assert r_cols.primary_sub_type == "output_column_mismatch"


def test_trace_analyzer_routes_infra_rag_refusal_and_sql_failures(tmp_path: Path):
    # 1. Passing sample returns None
    assert analyze_sample_failure({"task_id": "T0", "e2e_pass": True}) is None

    # 2. LLM context overflow -> llm_api_error -> runtime_engineering (even if unanswerable!)
    bc_api = analyze_sample_failure({
        "task_id": "UA17",
        "run_id": "UA17_r01",
        "e2e_pass": False,
        "failure_mode": "missed_refusal",
        "agent_error_type": "LLM_API_ERROR",
        "agent_error": "API HTTP 400: max_tokens too large",
    })
    assert bc_api is not None
    assert bc_api.failure_sub_type == "llm_api_error"
    assert bc_api.fix_target == "runtime_engineering"

    # 3. RAG miss -> rag_metric_miss -> metric_contract_or_rag
    bc_rag = analyze_sample_failure({
        "task_id": "TW09",
        "e2e_pass": False,
        "failure_mode": "scope_error",
        "rag_attribution": "retrieval_failure",
        "gold_metric_ids": ["freight_value"],
        "retrieved_metric_ids": ["payment_value"],
    })
    assert bc_rag is not None
    assert bc_rag.failure_sub_type == "rag_metric_miss"
    assert bc_rag.fix_target == "metric_contract_or_rag"

    # 4. Field vs table hallucination
    bc_col = analyze_sample_failure({
        "task_id": "DI09",
        "e2e_pass": False,
        "failure_mode": "field_hallucination",
        "exec_error": 'Binder Error: Table "o" does not have a column named "customer_state"',
    })
    assert bc_col is not None and bc_col.failure_sub_type == "field_hallucination"

    bc_tbl = analyze_sample_failure({
        "task_id": "DI10",
        "e2e_pass": False,
        "failure_mode": "field_hallucination",
        "exec_error": "Catalog Error: Table with name order_refunds does not exist!",
    })
    assert bc_tbl is not None and bc_tbl.failure_sub_type == "table_hallucination"

    # 5. Persistent BadCaseStore upsert, query, status transition, and Markdown export
    store = BadCaseStore(tmp_path / "bad_cases.jsonl")
    assert store.upsert_many([bc_api, bc_rag, bc_col, bc_tbl]) == 4
    assert len(store.query(fix_target="runtime_engineering")) == 1
    updated = store.update_status(bc_api.bad_case_id, "FIXED", linked_experiment_id="exp_001")
    assert updated.resolution_status == "FIXED"
    assert updated.linked_experiment_id == "exp_001"
    md_path = tmp_path / "bad_cases.md"
    md = store.export_markdown_report(md_path)
    assert md_path.is_file() and "llm_api_error" in md and "rag_metric_miss" in md


def test_experiment_registry_promotion_and_rejection_gates(tmp_path: Path):
    base_dir = tmp_path / "base"
    good_dir = tmp_path / "good"
    bad_dir = tmp_path / "bad"
    for d in (base_dir, good_dir, bad_dir):
        d.mkdir()

    def _row(tid: str, ok: bool, model: str) -> str:
        return json.dumps({
            "task_id": tid,
            "run_id": f"{tid}_r01",
            "model": model,
            "category": "time_window",
            "difficulty": "medium",
            "is_answerable": True,
            "e2e_pass": ok,
            "failure_mode": "correct" if ok else "scope_error",
            "exec_ok": True,
            "refusal_triggered": False,
            "prompt_tokens": 100,
            "completion_tokens": 50,
            "latency_ms": 100.0,
        })

    # Base: 2/10 pass; Good: 10/10 pass (8 fixed, 0 regressed, p=0.0078); Bad: 1/10 pass (0 fixed, 1 regressed)
    (base_dir / "trace.jsonl").write_text("\n".join(_row(f"T{i}", i < 2, "base") for i in range(10)) + "\n", encoding="utf-8")
    (good_dir / "trace.jsonl").write_text("\n".join(_row(f"T{i}", True, "good") for i in range(10)) + "\n", encoding="utf-8")
    (bad_dir / "trace.jsonl").write_text("\n".join(_row(f"T{i}", i < 1, "bad") for i in range(10)) + "\n", encoding="utf-8")

    reg = ExperimentRegistry(tmp_path / "experiments.jsonl")
    reg.register(ExperimentRecord(experiment_id="exp_good", kind="sft", parent_baseline_id="base", eval_benchmark_id="v2"))
    reg.register(ExperimentRecord(experiment_id="exp_bad", kind="dpo", parent_baseline_id="base", eval_benchmark_id="v2"))

    comp_good = compare_runs(base_dir, good_dir)
    comp_bad = compare_runs(base_dir, bad_dir)
    apply_holm_bonferroni([comp_good, comp_bad])

    dec_good = reg.decide_promotion("exp_good", comp_good, max_regressed=0, min_net_gain=1, require_holm_significant=True)
    assert dec_good.promotion_decision == "PROMOTED"
    assert dec_good.regression_summary["gate_passed"] is True

    dec_bad = reg.decide_promotion("exp_bad", comp_bad, max_regressed=0, min_net_gain=1)
    assert dec_bad.promotion_decision == "REJECTED"
    assert dec_bad.regression_summary["gate_passed"] is False
    assert len(reg.list_all(decision="PROMOTED")) == 1
    assert len(reg.list_all(decision="REJECTED")) == 1


_REPO_ROOT = Path(__file__).resolve().parents[1]
_SFT_V2_TRACE = _REPO_ROOT / "results/post_training/policy_v2/benchmark/qwen3-8b-sft-v2/trace.jsonl"
_CAT_V1 = _REPO_ROOT / "results/extended_catalog_v1"


@pytest.mark.skipif(
    not (_SFT_V2_TRACE.is_file() and (_CAT_V1 / "references.json").is_file()),
    reason="Requires local historical policy_v2 traces and extended_catalog_v1",
)
def test_historical_sft_v2_ast_diff_rca_and_dpo_v2_rejection(tmp_path: Path):
    bcs = analyze_trace_file(_SFT_V2_TRACE, catalog_dir=_CAT_V1, eval_id="sft_v2_hist")
    assert len(bcs) == 44
    summary = summarize_bad_cases(bcs)
    # AST-Diff decomposes SFT-v2's 44 failures into multiple actionable clusters & spots v1 midnight bugs
    assert len(summary["eval_gold_suspect_tasks"]) >= 5
    assert summary["by_sub_type"].get("join_fanout", 0) >= 4
    ua17 = next(bc for bc in bcs if bc.task_id == "UA17")
    # UA17 is unanswerable and generated a 200-row SQL before hitting final-answer API error -> earliest root cause is missed_refusal
    assert ua17.failure_sub_type == "missed_refusal"
    assert ua17.fix_target == "prompt_or_verifier_policy"

    # Regression gate rejects real DPO-v2 against SFT-v2
    reg = ExperimentRegistry(tmp_path / "hist_exps.jsonl")
    reg.register(ExperimentRecord(experiment_id="dpo_v2", kind="dpo", parent_baseline_id="qwen3-8b-sft-v2"))
    comp_dpo = compare_runs(
        _REPO_ROOT / "results/post_training/policy_v2/benchmark/qwen3-8b-sft-v2",
        _REPO_ROOT / "results/post_training/policy_v2/benchmark/qwen3-8b-dpo-v2",
        catalog_dir=_CAT_V1,
    )
    verdict = reg.decide_promotion("dpo_v2", comp_dpo, max_regressed=0, min_net_gain=1)
    assert verdict.promotion_decision == "REJECTED"
    assert verdict.regression_summary["net_fix_gain"] < 0


_RCA_GOLD = _REPO_ROOT / "datasets/rca_benchmark/rca_gold_v1.jsonl"


@pytest.mark.skipif(not _RCA_GOLD.is_file(), reason="Requires audited RCA gold benchmark")
def test_ast_diff_rca_meets_accuracy_gate_on_dev_and_heldout_test():
    rows = [json.loads(line) for line in _RCA_GOLD.read_text(encoding="utf-8").splitlines() if line.strip()]
    assert len(rows) == 50
    for split, min_sub_acc in (("dev", 0.90), ("test", 0.90)):
        subset = [r for r in rows if r["split"] == split]
        assert len(subset) >= 15
        cat_ok = sub_ok = fix_ok = 0
        for r in subset:
            sample = {
                "task_id": r["task_id"],
                "run_id": f"{r['task_id']}_r01",
                "model": r["model"],
                "category": r["category"],
                "is_answerable": r["is_answerable"],
                "e2e_pass": False,
                "failure_mode": r["failure_mode"],
                "agent_status": r["agent_status"],
                "agent_error_type": r["agent_error_type"],
                "refusal_triggered": r["refusal_triggered"],
                "exec_ok": r["exec_ok"],
                "exec_error": r["exec_error"],
                "generated_sql": r["generated_sql"],
                "exec_result": r["exec_result"],
            }
            ref = {
                "is_answerable": r["is_answerable"],
                "gold_sql": r["gold_sql"],
                "gold_result": r["gold_result"],
                "category": r["category"],
            }
            bc = analyze_sample_failure(sample, reference=ref)
            assert bc is not None
            cat_ok += bc.failure_category == r["gold_category"]
            sub_ok += bc.failure_sub_type == r["gold_sub_type"]
            fix_ok += bc.fix_target == r["gold_fix_target"]
        assert cat_ok / len(subset) >= 0.95
        assert sub_ok / len(subset) >= min_sub_acc
        assert fix_ok / len(subset) >= 0.95
