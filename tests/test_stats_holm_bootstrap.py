"""Offline unit tests for evaluation/core stats, BenchmarkRegistry, and regression gating."""

from __future__ import annotations

import json
import math
from pathlib import Path

import pytest

from veriagent.evaluation.core import (
    exact_mcnemar_p_value,
    holm_bonferroni,
    paired_cluster_bootstrap,
    percentile,
)
from veriagent.evaluation.recovery_statistics import paired_difference
from veriagent.evaluation.registry import BenchmarkRegistry, BenchmarkSpec, get_default_registry
from veriagent.evaluation.regression_report import (
    apply_holm_bonferroni,
    compare_runs,
    evaluate_regression_gate,
)
from veriagent.scripts.data_agent.regression_report import main as regression_cli


def _write_jsonl(path: Path, records: list[dict]) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(
        "".join(json.dumps(r, ensure_ascii=False) + "\n" for r in records),
        encoding="utf-8",
    )


def _sample(task_id: str, *, model: str, e2e_pass: bool) -> dict:
    return {
        "task_id": task_id,
        "run_id": f"{task_id}_r01",
        "model": model,
        "category": "time_window",
        "difficulty": "medium",
        "is_answerable": True,
        "generated_sql": "SELECT 1",
        "exec_ok": True,
        "exec_error": None,
        "refusal_triggered": False,
        "result_matched": e2e_pass,
        "e2e_pass": e2e_pass,
        "failure_mode": "correct" if e2e_pass else "scope_error",
        "prompt_tokens": 100,
        "completion_tokens": 50,
        "latency_ms": 120.0,
    }


def test_holm_bonferroni_exact_analytical_values():
    # Post-training report example: [0.0015, 0.0072, 0.6072] -> [0.0045, 0.0144, 0.6072]
    adj = holm_bonferroni([0.0015, 0.0072, 0.6072])
    assert adj == pytest.approx([0.0045, 0.0144, 0.6072], abs=1e-12)

    # Step-down monotonicity enforcement: 3*0.01=0.03, 2*0.012=0.024 -> clamped up to 0.03
    mono = holm_bonferroni([0.014, 0.01, 0.012])
    assert mono == pytest.approx([0.03, 0.03, 0.03], abs=1e-12)

    # Clamping at 1.0 & dict mapping & None preservation (None excluded from m)
    mapped = holm_bonferroni({"m1": 0.01, "m2": None, "m3": 0.6})
    assert mapped["m1"] == pytest.approx(0.02)
    assert mapped["m2"] is None
    assert mapped["m3"] == pytest.approx(0.6)

    assert holm_bonferroni([]) == []
    assert holm_bonferroni([None, None]) == [None, None]

    with pytest.raises(ValueError):
        holm_bonferroni([-0.01, 0.5])
    with pytest.raises(ValueError):
        holm_bonferroni([math.nan])


def test_exact_mcnemar_and_percentile():
    assert exact_mcnemar_p_value(9, 1) == pytest.approx(22 / 1024)
    assert exact_mcnemar_p_value(0, 0) == 1.0
    with pytest.raises(ValueError):
        exact_mcnemar_p_value(-1, 2)

    assert percentile([], 95) == 0.0
    assert percentile([42.0], 95) == 42.0
    assert percentile([10.0, 20.0, 30.0, 40.0], 50) == pytest.approx(25.0)
    assert percentile([10.0, 20.0, 30.0, 40.0], 95) == pytest.approx(38.5)


def test_paired_cluster_bootstrap_and_recovery_statistics_parity():
    effects = {f"T{i}": 1.0 for i in range(10)}
    boot = paired_cluster_bootstrap(effects, iterations=500, seed=42)
    assert boot["difference"] == pytest.approx(1.0)
    assert boot["ci95"] == [1.0, 1.0]
    assert boot["interpretation"] == "POSITIVE"

    before = [{"task_id": f"T{i}", "repeat": 1, "passed": False} for i in range(6)]
    after = [{"task_id": f"T{i}", "repeat": 1, "passed": i < 5} for i in range(6)]
    clusters = {f"T{i}": f"C{i // 2}" for i in range(6)}
    diff = paired_difference(before, after, clusters, iterations=500, seed=123)
    assert diff["pairs"] == 6
    assert diff["helped"] == 5 and diff["both_failed"] == 1
    assert diff["cluster_count"] == 3
    assert diff["ci95"] is not None


def test_benchmark_registry_builtins_and_custom_registration():
    reg = get_default_registry()
    assert reg.has("olist_extended_v1")
    assert reg.has("olist_extended_v2")
    assert reg.has("multi_turn_v1")
    assert reg.has("challenge_test")
    v0 = reg.get("olist_v0")
    assert v0.path == "datasets/olistbr/tasks/v0/tasks_v0.jsonl"
    assert v0.task_count == 10
    protected_ids = {b.benchmark_id for b in reg.list_protected()}
    assert {"olist_extended_v1", "olist_extended_v2", "multi_turn_v1", "challenge_test"}.issubset(protected_ids)
    assert "challenge_dev" not in protected_ids

    custom = BenchmarkRegistry()
    spec = BenchmarkSpec(
        benchmark_id="custom_eval_v1",
        version="1.0",
        split="val",
        description="Custom workspace benchmark",
        path="custom/bench",
        protected_from_training=True,
    )
    custom.register(spec)
    assert custom.get("custom_eval_v1").version == "1.0"
    with pytest.raises(ValueError):
        custom.register(spec)
    custom.register(spec, overwrite=True)


def test_regression_holm_bonferroni_bootstrap_and_ci_gate(tmp_path):
    base_root = tmp_path / "base"
    opt_root = tmp_path / "opt"

    # Model A: 10 fixed, 0 regressed (raw p = 2/1024 = 0.001953125 -> Holm * 2 = 0.00390625)
    # Model B: 1 fixed, 3 regressed (raw p = 0.625 -> Holm = 0.625) -> fails --fail-on-regression!
    _write_jsonl(
        base_root / "model_a" / "trace.jsonl",
        [_sample(f"T{i}", model="model_a", e2e_pass=False) for i in range(10)],
    )
    _write_jsonl(
        opt_root / "model_a" / "trace.jsonl",
        [_sample(f"T{i}", model="model_a", e2e_pass=True) for i in range(10)],
    )
    _write_jsonl(
        base_root / "model_b" / "trace.jsonl",
        [_sample(f"T{i}", model="model_b", e2e_pass=(i < 5)) for i in range(10)],
    )
    _write_jsonl(
        opt_root / "model_b" / "trace.jsonl",
        [_sample(f"T{i}", model="model_b", e2e_pass=(i in {0, 1, 5})) for i in range(10)],
    )

    comp_a = compare_runs(base_root / "model_a", opt_root / "model_a")
    comp_b = compare_runs(base_root / "model_b", opt_root / "model_b")
    apply_holm_bonferroni([comp_a, comp_b])

    assert comp_a.mcnemar["p_value"] == pytest.approx(2 / 1024)
    assert comp_a.mcnemar["holm_p_value"] == pytest.approx(4 / 1024)
    assert comp_a.mcnemar["holm_significant"] is True
    assert comp_b.mcnemar["holm_p_value"] == pytest.approx(comp_b.mcnemar["p_value"])
    assert comp_a.bootstrap_ci is not None
    assert comp_a.bootstrap_ci["interpretation"] == "POSITIVE"

    # Model A passes strict regression gate; Model B fails
    ok_a, viol_a = evaluate_regression_gate([comp_a], max_regressed=0, min_net_gain=1)
    assert ok_a and not viol_a
    ok_b, viol_b = evaluate_regression_gate([comp_b], max_regressed=0)
    assert not ok_b and any("regressed=3" in v for v in viol_b)

    # CLI returns 1 on --fail-on-regression for model_b, 0 for model_a
    out_md = tmp_path / "gate_report.md"
    rc_fail = regression_cli([str(base_root), str(opt_root), "--output", str(out_md), "--fail-on-regression"])
    assert rc_fail == 1
    assert "Holm" in out_md.read_text(encoding="utf-8")

    rc_pass = regression_cli([
        str(base_root / "model_a"),
        str(opt_root / "model_a"),
        "--output", str(tmp_path / "pass_report.md"),
        "--fail-on-regression",
        "--min-net-gain", "5",
    ])
    assert rc_pass == 0
