"""Offline CI tests for the 6 hard post-training admission gates, DatasetManifest, and unified PostTrainingRunner."""

from __future__ import annotations

import json
from pathlib import Path

import duckdb
import pytest

from veriagent.core.contamination import MultiBenchmarkContaminationGuard
from veriagent.governance import ExperimentRegistry
from veriagent.post_training import (
    AdmissionGateError,
    PostTrainingRunner,
    TrainingSpec,
    admit_dataset,
)


def _make_mini_db(db_path: Path) -> Path:
    con = duckdb.connect(str(db_path))
    try:
        con.execute("""
            CREATE TABLE orders (order_id VARCHAR, amount DOUBLE, status VARCHAR);
            INSERT INTO orders VALUES ('o1', 100.0, 'delivered'), ('o2', 200.0, 'delivered');
        """)
    finally:
        con.close()
    return db_path


def _make_guard() -> MultiBenchmarkContaminationGuard:
    guard = MultiBenchmarkContaminationGuard(threshold=0.65)
    guard.register_suite(
        "protected_eval",
        [
            {
                "task_id": "EVAL01",
                "question": "统计2017年已签收订单的客户支付总额和独立客户数",
                "is_answerable": True,
                "gold_sql": "SELECT COUNT(DISTINCT customer_id) AS uc, SUM(payment_value) AS pv FROM orders",
            }
        ],
    )
    return guard


def _sft_row(question: str, sql: str, reason: str = "valid") -> dict:
    human = json.dumps(
        {
            "question": question,
            "output_schema": {"sql": "DuckDB read-only SQL", "reason": "short rationale"},
        },
        ensure_ascii=False,
    )
    gpt = json.dumps({"sql": sql, "reason": reason}, ensure_ascii=False)
    return {
        "conversations": [
            {"from": "system", "value": "Return JSON only."},
            {"from": "human", "value": human},
            {"from": "gpt", "value": gpt},
        ]
    }


def _dpo_row(question: str, chosen_sql: str, rejected_sql: str, *, negative_source: str = "onpolicy") -> dict:
    human = json.dumps(
        {
            "question": question,
            "output_schema": {"sql": "DuckDB read-only SQL", "reason": "short rationale"},
        },
        ensure_ascii=False,
    )
    return {
        "conversations": [
            {"from": "system", "value": "Return JSON only."},
            {"from": "human", "value": human},
        ],
        "chosen": {"from": "gpt", "value": json.dumps({"sql": chosen_sql, "reason": "good"}, ensure_ascii=False)},
        "rejected": {"from": "gpt", "value": json.dumps({"sql": rejected_sql, "reason": "bad"}, ensure_ascii=False)},
        "negative_source": negative_source,
    }


def test_clean_sft_dataset_passes_all_6_gates_with_duckdb_replay(tmp_path: Path):
    db = _make_mini_db(tmp_path / "mini.duckdb")
    ds = tmp_path / "sft_train.json"
    rows = [
        _sft_row("Compute total delivered amount across synthetic orders A", "SELECT SUM(amount) AS total_amount FROM orders WHERE status = 'delivered'"),
        _sft_row("Count distinct synthetic order identifiers for delivered rows B", "SELECT COUNT(DISTINCT order_id) AS cnt FROM orders WHERE status = 'delivered'"),
    ]
    ds.write_text(json.dumps(rows, ensure_ascii=False), encoding="utf-8")
    manifest_out = tmp_path / "manifest.json"

    manifest, report = admit_dataset(
        ds,
        dataset_kind="train_sft",
        version="sft_clean_v1",
        database_path=db,
        contamination_guard=_make_guard(),
        filter_stats={"sft_by_source": {"teacher": 2}},
        manifest_output_path=manifest_out,
    )
    assert report.admitted is True
    assert report.failed_gates == []
    assert len(report.gates) == 6
    assert manifest_out.is_file()
    assert manifest.dataset_kind == "train_sft"
    assert manifest.record_counts["total"] == 2
    g3 = next(g for g in report.gates if g.gate_id == "G3_EXECUTION_SEMANTIC_VERIFICATION")
    assert g3.metrics["duckdb_replays_checked"] == 2


def test_each_hard_admission_gate_rejects_defective_data(tmp_path: Path):
    db = _make_mini_db(tmp_path / "mini.duckdb")
    guard = _make_guard()

    # G1: schema mismatch (missing `reason` key)
    p1 = tmp_path / "g1.json"
    bad_sft = _sft_row("Unique question G1", "SELECT COUNT(*) FROM orders")
    bad_sft["conversations"][-1]["value"] = json.dumps({"sql": "SELECT COUNT(*) FROM orders"})
    p1.write_text(json.dumps([bad_sft]), encoding="utf-8")
    _, r1 = admit_dataset(p1, dataset_kind="train_sft", contamination_guard=guard)
    assert not r1.admitted and "G1_SCHEMA_INTEGRITY" in r1.failed_gates

    # G2: contamination against protected eval question
    p2 = tmp_path / "g2.json"
    p2.write_text(
        json.dumps([_sft_row("统计2017年已签收订单的客户支付总额和独立客户数", "SELECT COUNT(*) FROM orders")]),
        encoding="utf-8",
    )
    _, r2 = admit_dataset(p2, dataset_kind="train_sft", contamination_guard=guard)
    assert not r2.admitted and "G2_CONTAMINATION_ISOLATION" in r2.failed_gates

    # G3: unsafe/forbidden SQL (read_text or DROP TABLE) & execution failure
    p3 = tmp_path / "g3.json"
    p3.write_text(
        json.dumps([_sft_row("Unique question G3", "SELECT * FROM read_text('/etc/passwd')")]),
        encoding="utf-8",
    )
    _, r3 = admit_dataset(p3, dataset_kind="train_sft", database_path=db, contamination_guard=guard)
    assert not r3.admitted and "G3_EXECUTION_SEMANTIC_VERIFICATION" in r3.failed_gates

    # G4: excessive duplicates (> 5%)
    p4 = tmp_path / "g4.json"
    dup_row = _sft_row("Unique question G4", "SELECT SUM(amount) FROM orders")
    p4.write_text(json.dumps([dup_row, dup_row]), encoding="utf-8")
    _, r4 = admit_dataset(p4, dataset_kind="train_sft", contamination_guard=guard, max_duplicate_ratio=0.05)
    assert not r4.admitted and "G4_DUPLICATE_AND_BALANCE" in r4.failed_gates

    # G5: truncation over cutoff
    p5 = tmp_path / "g5.json"
    p5.write_text(json.dumps([_sft_row("Unique question G5", "SELECT SUM(amount) FROM orders")]), encoding="utf-8")
    _, r5 = admit_dataset(
        p5,
        dataset_kind="train_sft",
        contamination_guard=guard,
        lengths_report={"sft": {"count": 1, "max": 5100, "over_cutoff": 1}},
    )
    assert not r5.admitted and "G5_LENGTH_AND_TRUNCATION" in r5.failed_gates

    # G6: DPO off-policy dominance (only 10% on-policy -> rejected!)
    p6 = tmp_path / "g6.json"
    dpo_rows = [
        _dpo_row(f"Unique DPO question {i}", f"SELECT SUM(amount) + {i} FROM orders", f"SELECT AVG(amount) + {i} FROM orders", negative_source=("onpolicy" if i == 0 else "base"))
        for i in range(10)
    ]
    p6.write_text(json.dumps(dpo_rows, ensure_ascii=False), encoding="utf-8")
    _, r6 = admit_dataset(p6, dataset_kind="train_dpo", database_path=db, contamination_guard=guard, min_on_policy_ratio=0.50)
    assert not r6.admitted and r6.failed_gates == ["G6_ONPOLICY_PROVENANCE_AND_PREFERENCE_QUALITY"]


def test_post_training_runner_blocks_offpolicy_dpo_and_plans_clean_run(tmp_path: Path):
    db = _make_mini_db(tmp_path / "mini.duckdb")
    guard = _make_guard()
    ds_dir = tmp_path / "train_ds"
    ds_dir.mkdir()
    dpo_rows = [
        _dpo_row(f"Clean DPO query {i}", f"SELECT SUM(amount) + {i} FROM orders", f"SELECT COUNT(*) + {i} FROM orders", negative_source=("onpolicy" if i < 1 else "base"))
        for i in range(4)
    ]
    (ds_dir / "dpo_train.json").write_text(json.dumps(dpo_rows), encoding="utf-8")

    reg = ExperimentRegistry(tmp_path / "exp_reg.jsonl")
    spec = TrainingSpec(
        experiment_id="dpo_blocked_test",
        kind="dpo",
        parent_baseline_id="sft_v2",
        profile="a100",
        dataset_dir=str(ds_dir),
        database_path=str(db),
        output_dir=str(tmp_path / "out"),
        min_on_policy_ratio=0.50,
    )
    runner = PostTrainingRunner(spec, registry=reg)
    plan = runner.plan_commands()
    assert [step["stage"] for step in plan] == ["admit", "train_dpo", "eval", "gate"]

    with pytest.raises(AdmissionGateError) as exc_info:
        runner.run_admission(contamination_guard=guard)
    assert "G6_ONPOLICY_PROVENANCE_AND_PREFERENCE_QUALITY" in exc_info.value.report.failed_gates

    # ExperimentRegistry automatically records REJECTED before any GPU job runs
    rec = reg.get("dpo_blocked_test")
    assert rec is not None and rec.promotion_decision == "REJECTED"


def test_evaluate_and_gate_enforces_admission_provenance_lock(tmp_path: Path):
    """Promotion is blocked unless pre-training admission passed and DatasetManifest + SHA-256 remain intact."""
    db = _make_mini_db(tmp_path / "mini.duckdb")
    guard = _make_guard()

    # Build strong candidate regression dirs (+8 fixed, 0 regressed)
    base_dir = tmp_path / "eval_base"
    cand_dir = tmp_path / "eval_cand"
    base_dir.mkdir()
    cand_dir.mkdir()

    def _eval_row(tid: str, ok: bool, model: str) -> str:
        return json.dumps(
            {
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
            }
        )

    (base_dir / "trace.jsonl").write_text(
        "\n".join(_eval_row(f"T{i}", i < 2, "base") for i in range(10)) + "\n", encoding="utf-8"
    )
    (cand_dir / "trace.jsonl").write_text(
        "\n".join(_eval_row(f"T{i}", True, "cand") for i in range(10)) + "\n", encoding="utf-8"
    )

    ds_dir = tmp_path / "sft_ds"
    ds_dir.mkdir()
    clean_rows = [
        _sft_row(
            "Compute total delivered amount across synthetic orders P1",
            "SELECT SUM(amount) AS total_amount FROM orders WHERE status = 'delivered'",
        ),
        _sft_row(
            "Count distinct synthetic order identifiers for delivered rows P2",
            "SELECT COUNT(DISTINCT order_id) AS cnt FROM orders WHERE status = 'delivered'",
        ),
    ]
    ds_file = ds_dir / "sft_train.json"
    ds_file.write_text(json.dumps(clean_rows, ensure_ascii=False), encoding="utf-8")

    reg = ExperimentRegistry(tmp_path / "exp_reg.jsonl")

    # 1) Skipped run_admission(): even with +8/0 regression improvement -> REJECTED
    spec_skip = TrainingSpec(
        experiment_id="exp_skip_admission",
        kind="sft",
        parent_baseline_id="base",
        dataset_dir=str(ds_dir),
        database_path=str(db),
        output_dir=str(tmp_path / "out_skip"),
    )
    rec_skip = PostTrainingRunner(spec_skip, registry=reg).evaluate_and_gate(base_dir, cand_dir)
    assert rec_skip.promotion_decision == "REJECTED"
    assert rec_skip.regression_summary["provenance_verified"] is False
    assert any("not registered" in v for v in rec_skip.regression_summary["provenance_violations"])

    # 2) Failed run_admission() (e.g. off-policy DPO): cannot be promoted later even if eval improves
    dpo_dir = tmp_path / "dpo_bad_ds"
    dpo_dir.mkdir()
    bad_dpo = [
        _dpo_row(f"Off-policy query {i}", f"SELECT SUM(amount) + {i} FROM orders", f"SELECT COUNT(*) + {i} FROM orders", negative_source="base")
        for i in range(4)
    ]
    (dpo_dir / "dpo_train.json").write_text(json.dumps(bad_dpo), encoding="utf-8")
    spec_bad_dpo = TrainingSpec(
        experiment_id="exp_failed_dpo",
        kind="dpo",
        parent_baseline_id="base",
        dataset_dir=str(dpo_dir),
        database_path=str(db),
        output_dir=str(tmp_path / "out_bad_dpo"),
        min_on_policy_ratio=0.50,
    )
    runner_bad_dpo = PostTrainingRunner(spec_bad_dpo, registry=reg)
    with pytest.raises(AdmissionGateError):
        runner_bad_dpo.run_admission(contamination_guard=guard)
    rec_bad_dpo = runner_bad_dpo.evaluate_and_gate(base_dir, cand_dir)
    assert rec_bad_dpo.promotion_decision == "REJECTED"
    assert rec_bad_dpo.regression_summary["provenance_verified"] is False
    assert any("previously REJECTED" in v for v in rec_bad_dpo.regression_summary["provenance_violations"])

    # 3) Clean run_admission() followed by dataset tampering on disk -> REJECTED
    tamper_dir = tmp_path / "sft_tamper_ds"
    tamper_dir.mkdir()
    tamper_file = tamper_dir / "sft_train.json"
    tamper_file.write_text(json.dumps(clean_rows, ensure_ascii=False), encoding="utf-8")
    spec_tamper = TrainingSpec(
        experiment_id="exp_tampered_sft",
        kind="sft",
        parent_baseline_id="base",
        dataset_dir=str(tamper_dir),
        database_path=str(db),
        output_dir=str(tmp_path / "out_tamper"),
    )
    runner_tamper = PostTrainingRunner(spec_tamper, registry=reg)
    runner_tamper.run_admission(contamination_guard=guard)
    # Tamper dataset file after admission
    tamper_file.write_text(json.dumps(clean_rows + [_sft_row("Injected row", "SELECT 1")], ensure_ascii=False), encoding="utf-8")
    rec_tamper = runner_tamper.evaluate_and_gate(base_dir, cand_dir)
    assert rec_tamper.promotion_decision == "REJECTED"
    assert rec_tamper.regression_summary["provenance_verified"] is False
    assert any("modified after admission" in v for v in rec_tamper.regression_summary["provenance_violations"])

    # 4) Clean run_admission() + intact manifest + passing regression -> PROMOTED!
    spec_ok = TrainingSpec(
        experiment_id="exp_verified_sft",
        kind="sft",
        parent_baseline_id="base",
        dataset_dir=str(ds_dir),
        database_path=str(db),
        output_dir=str(tmp_path / "out_ok"),
    )
    runner_ok = PostTrainingRunner(spec_ok, registry=reg)
    manifest_ok, report_ok = runner_ok.run_admission(contamination_guard=guard)
    assert report_ok.admitted is True
    rec_ok = runner_ok.evaluate_and_gate(base_dir, cand_dir)
    assert rec_ok.promotion_decision == "PROMOTED"
    assert rec_ok.regression_summary["provenance_verified"] is True
    assert rec_ok.regression_summary["provenance"]["manifest_dataset_id"] == manifest_ok.dataset_id
    assert rec_ok.dataset_id == manifest_ok.dataset_id


_REPO_ROOT = Path(__file__).resolve().parents[1]
_TRAIN_V2 = _REPO_ROOT / "results/post_training/train_v2"


@pytest.mark.skipif(
    not ((_TRAIN_V2 / "sft_train.json").is_file() and (_TRAIN_V2 / "dpo_train.json").is_file()),
    reason="Requires local historical train_v2 SFT/DPO datasets",
)
def test_historical_train_v2_sft_admitted_and_dpo_rejected():
    _, sft_rep = admit_dataset(
        _TRAIN_V2 / "sft_train.json",
        dataset_kind="train_sft",
        version="train_v2_sft",
        filter_stats_path=_TRAIN_V2 / "sft_filter_stats.json",
        lengths_path=_TRAIN_V2 / "sft_lengths.json",
    )
    assert sft_rep.admitted is True
    assert sft_rep.total_rows == 970

    _, dpo_rep = admit_dataset(
        _TRAIN_V2 / "dpo_train.json",
        dataset_kind="train_dpo",
        version="train_v2_dpo",
        filter_stats_path=_TRAIN_V2 / "filter_stats.json",
        lengths_path=_TRAIN_V2 / "dpo_lengths.json",
    )
    assert dpo_rep.admitted is False
    assert dpo_rep.failed_gates == ["G6_ONPOLICY_PROVENANCE_AND_PREFERENCE_QUALITY"]
    g5 = next(g for g in dpo_rep.gates if g.gate_id == "G5_LENGTH_AND_TRUNCATION")
    assert g5.metrics["max_tokens"] == 1723
    g6 = next(g for g in dpo_rep.gates if g.gate_id == "G6_ONPOLICY_PROVENANCE_AND_PREFERENCE_QUALITY")
    assert g6.metrics["on_policy_count"] == 14
    assert g6.metrics["total_classified"] == 214
