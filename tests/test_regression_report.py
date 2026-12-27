from __future__ import annotations

import json
from itertools import combinations
from pathlib import Path

import pytest

from veriagent.evaluation.benchmark_scoring import aggregate_scores
from veriagent.evaluation.regression_report import (
    build_regression_markdown,
    compare_runs,
    resolve_model_pairs,
)
from veriagent.scripts.data_agent.regression_report import main as regression_cli


def _write_jsonl(path: Path, records: list[dict]) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(
        "".join(json.dumps(r, ensure_ascii=False) + "\n" for r in records),
        encoding="utf-8",
    )


def _sample(
    task_id: str,
    *,
    model: str = "qwen2.5-72b",
    repeat: int = 1,
    category: str = "time_window",
    difficulty: str = "medium",
    is_answerable: bool = True,
    e2e_pass: bool = True,
    failure_mode: str = "correct",
    exec_ok: bool | None = True,
    exec_error: str | None = None,
    refusal_triggered: bool = False,
    sql: str | None = "SELECT 1",
    prompt_tokens: int = 800,
    completion_tokens: int = 200,
    latency_ms: float = 1200.0,
) -> dict:
    return {
        "task_id": task_id,
        "run_id": f"{task_id}_r{repeat:02d}",
        "model": model,
        "category": category,
        "difficulty": difficulty,
        "is_answerable": is_answerable,
        "generated_sql": sql,
        "exec_ok": exec_ok,
        "exec_error": exec_error,
        "refusal_triggered": refusal_triggered,
        "result_matched": e2e_pass if is_answerable else None,
        "e2e_pass": e2e_pass,
        "failure_mode": failure_mode,
        "thinking_text": f"Thought for {task_id}",
        "prompt_tokens": prompt_tokens,
        "completion_tokens": completion_tokens,
        "latency_ms": latency_ms,
    }


def test_compare_runs_metrics_failure_modes_and_sample_diff(tmp_path):
    base_dir = tmp_path / "baseline_run"
    opt_dir = tmp_path / "optimized_run"

    # 5 tasks:
    # TW01: StillPassing
    # GT01: Fixed (join_error -> correct)
    # UA01: Fixed (missed_refusal -> correct)
    # DI01: Regressed (correct -> sql_error, Binder Error)
    # TW02: PersistentFail (scope_error -> scope_error)
    base_records = [
        _sample("TW01", category="time_window", difficulty="easy", e2e_pass=True, failure_mode="correct", prompt_tokens=1000, completion_tokens=200, latency_ms=2000.0),
        _sample("GT01", category="grain_trap", difficulty="hard", e2e_pass=False, failure_mode="join_error", sql="SELECT * FROM orders JOIN order_items", prompt_tokens=1000, completion_tokens=200, latency_ms=2000.0),
        _sample("UA01", category="unanswerable", difficulty="medium", is_answerable=False, e2e_pass=False, failure_mode="missed_refusal", refusal_triggered=False, sql="SELECT 0", prompt_tokens=1000, completion_tokens=200, latency_ms=2000.0),
        _sample("DI01", category="distractor", difficulty="hard", e2e_pass=True, failure_mode="correct", sql="SELECT COUNT(*) FROM orders", prompt_tokens=1000, completion_tokens=200, latency_ms=2000.0),
        _sample("TW02", category="time_window", difficulty="medium", e2e_pass=False, failure_mode="scope_error", prompt_tokens=1000, completion_tokens=200, latency_ms=2000.0),
    ]
    opt_records = [
        _sample("TW01", category="time_window", difficulty="easy", e2e_pass=True, failure_mode="correct", prompt_tokens=700, completion_tokens=200, latency_ms=1500.0),
        _sample("GT01", category="grain_trap", difficulty="hard", e2e_pass=True, failure_mode="correct", sql="WITH p AS (...) SELECT ...", prompt_tokens=700, completion_tokens=200, latency_ms=1500.0),
        _sample("UA01", category="unanswerable", difficulty="medium", is_answerable=False, e2e_pass=True, failure_mode="correct", refusal_triggered=True, exec_ok=None, sql=None, prompt_tokens=700, completion_tokens=200, latency_ms=1500.0),
        _sample("DI01", category="distractor", difficulty="hard", e2e_pass=False, failure_mode="sql_error", exec_ok=False, exec_error="Binder Error: column missing", sql="SELECT bad_col FROM orders", prompt_tokens=700, completion_tokens=200, latency_ms=1500.0),
        _sample("TW02", category="time_window", difficulty="medium", e2e_pass=False, failure_mode="scope_error", prompt_tokens=700, completion_tokens=200, latency_ms=1500.0),
    ]

    _write_jsonl(base_dir / "trace.jsonl", base_records)
    _write_jsonl(opt_dir / "trace.jsonl", opt_records)

    # Create a real per-task trace file for regressed DI01 in optimized_run to verify trace linking
    per_task = opt_dir / "traces" / "DI01_r01" / "trace.jsonl"
    per_task.parent.mkdir(parents=True)
    per_task.write_text('{"event": "sql_error"}\n', encoding="utf-8")

    # Optional catalog to enrich question text
    cat_dir = tmp_path / "catalog"
    _write_jsonl(cat_dir / "tasks.jsonl", [{"task_id": "DI01", "question": "干扰字段测试题"}])

    comp = compare_runs(base_dir, opt_dir, catalog_dir=cat_dir)

    assert comp.common_task_count == 5
    # Baseline: 2/5 = 0.4; Optimized: 3/5 = 0.6 -> +0.2 (+50% rel)
    assert comp.baseline_metrics.e2e_pass_rate == 0.4
    assert comp.optimized_metrics.e2e_pass_rate == 0.6
    # Tokens: 1200 -> 900 (-25% rel); Latency: 2000 -> 1500 (-25% rel)
    assert comp.baseline_metrics.avg_total_tokens == 1200.0
    assert comp.optimized_metrics.avg_total_tokens == 900.0
    assert comp.baseline_metrics.avg_latency_ms == 2000.0
    assert comp.optimized_metrics.avg_latency_ms == 1500.0
    # Refusal overall acc: Base had UA01 missed -> 4/5 = 0.8; Opt -> 5/5 = 1.0
    assert comp.baseline_metrics.safe_refusal_accuracy == 0.8
    assert comp.optimized_metrics.safe_refusal_accuracy == 1.0

    e2e_delta = next(d for d in comp.metric_deltas if d.key == "e2e_pass_rate")
    assert e2e_delta.abs_delta == 0.2
    assert e2e_delta.rel_delta == 0.5
    assert e2e_delta.status == "improved"

    tok_delta = next(d for d in comp.metric_deltas if d.key == "avg_total_tokens")
    assert tok_delta.abs_delta == -300.0
    assert tok_delta.rel_delta == -0.25
    assert tok_delta.status == "improved"

    assert [s.task_id for s in comp.fixed] == ["GT01", "UA01"]
    assert [s.task_id for s in comp.regressed] == ["DI01"]
    assert [s.task_id for s in comp.persistent_fail] == ["TW02"]
    assert [s.task_id for s in comp.still_passing] == ["TW01"]
    assert comp.net_fix_gain == 1
    assert comp.regressed[0].question == "干扰字段测试题"

    out_md = opt_dir / "regression_report.md"
    md = build_regression_markdown([comp], out_md, baseline_root=base_dir, optimized_root=opt_dir)
    assert out_md.exists()
    assert "40.0%" in md and "60.0%" in md and "+20.0 pp" in md and "+50.0%" in md
    assert "GT01" in md and "UA01" in md and "DI01" in md
    assert "traces/DI01_r01/trace.jsonl" in md
    assert "../baseline_run/trace.jsonl#L4" in md
    assert "Pass@k" not in md
    assert "sampling_at_k" not in comp.to_dict()["baseline_metrics"]


def test_cli_multi_model_benchmark_roots(tmp_path):
    base_root = tmp_path / "bm_base"
    opt_root = tmp_path / "bm_opt"

    for model in ("qwen", "deepseek"):
        _write_jsonl(
            base_root / model / "trace.jsonl",
            [
                _sample("TW01", model=model, e2e_pass=False, failure_mode="scope_error"),
                _sample("TW02", model=model, e2e_pass=True, failure_mode="correct"),
            ],
        )
        _write_jsonl(
            opt_root / model / "trace.jsonl",
            [
                _sample("TW01", model=model, e2e_pass=True, failure_mode="correct"),
                _sample("TW02", model=model, e2e_pass=True, failure_mode="correct"),
            ],
        )

    pairs = resolve_model_pairs(base_root, opt_root)
    assert [p[0] for p in pairs] == ["deepseek", "qwen"]

    out_md = tmp_path / "multi_regression.md"
    rc = regression_cli([str(base_root), str(opt_root), "--output", str(out_md)])
    assert rc == 0
    assert out_md.exists()
    assert (tmp_path / "regression_summary.json").exists()
    text = out_md.read_text(encoding="utf-8")
    assert "多模型汇总概览" in text
    assert "`deepseek`" in text and "`qwen`" in text
    comparisons = json.loads((tmp_path / "regression_summary.json").read_text())["comparisons"]
    assert [c["mcnemar"]["p_value"] for c in comparisons] == [1.0, 1.0]


@pytest.mark.parametrize(("fixed", "regressed", "p_value", "conclusion"), [
    (9, 1, 22 / 1024, "显著提升"),
    (1, 9, 22 / 1024, "显著退化"),
    (0, 0, 1.0, "差异不显著"),
    (2, 2, 1.0, "差异不显著"),
    (1, 0, 1.0, "差异不显著"),
    (5, 0, 0.0625, "差异不显著"),
    (6, 0, 0.03125, "显著提升"),
])
def test_exact_mcnemar_in_both_reports(tmp_path, fixed, regressed, p_value, conclusion):
    base, opt = tmp_path / "base", tmp_path / "sft"
    pairs = [(False, True)] * fixed + [(True, False)] * regressed + [(True, True), (False, False)]
    for side, directory in enumerate((base, opt)):
        samples = [_sample(str(i), model=directory.name, e2e_pass=pair[side],
                           failure_mode="correct" if pair[side] else "scope_error")
                   for i, pair in enumerate(pairs)]
        samples.append(_sample(directory.name, model=directory.name))  # Unpaired on each side.
        _write_jsonl(directory / "trace.jsonl", samples)

    assert regression_cli([str(base), str(opt)]) == 0
    summary = json.loads((opt / "regression_summary.json").read_text())
    test = summary["mcnemar"]
    assert (test["fixed"], test["regressed"]) == (summary["fixed_count"], summary["regressed_count"])
    assert (test["fixed"], test["regressed"], test["paired_count"]) == (fixed, regressed, len(pairs))
    assert test["p_value"] == p_value and test["alpha"] == 0.05
    assert test["significant"] is (p_value < 0.05)
    assert test["conclusion"] == conclusion
    report = (opt / "regression_report.md").read_text()
    assert "McNemar" in report and f"p = {p_value}" in report and conclusion in report


def test_no_pairs_in_summary_only_report(tmp_path):
    base, opt = tmp_path / "base", tmp_path / "opt"
    for directory, passed in ((base, 0), (opt, 20)):
        directory.mkdir()
        overall = {"total": 20, "e2e_pass_count": passed, "e2e_pass_rate": passed / 20}
        (directory / "summary.json").write_text(json.dumps({"overall": overall}))
    assert regression_cli([str(base), str(opt)]) == 0
    summary = json.loads((opt / "regression_summary.json").read_text())
    assert summary["mcnemar"]["p_value"] is None and summary["mcnemar"]["significant"] is None
    assert "无配对样本，无法检验" in (opt / "regression_report.md").read_text()


def test_unequal_repeats_pair_only_shared_run_ids(tmp_path):
    base, opt = tmp_path / "base", tmp_path / "opt"
    _write_jsonl(base / "trace.jsonl", [
        _sample("A", repeat=2, e2e_pass=False), _sample("B"), _sample("C", repeat=1),
    ])
    _write_jsonl(opt / "trace.jsonl", [
        _sample("B"), _sample("A", repeat=2), _sample("A", repeat=1), _sample("C", repeat=2),
    ])
    comp = compare_runs(base, opt)
    assert [s.match_key for s in comp.fixed] == ["A_r02"]
    assert comp.common_task_count == 2 and comp.only_in_baseline == ["C_r01"]
    assert comp.only_in_optimized == ["A_r01", "C_r02"]
    assert comp.mcnemar["p_value"] == 1


def test_legacy_repeats_without_run_ids_use_task_order(tmp_path):
    base, opt = tmp_path / "base", tmp_path / "opt"
    for directory, outcomes in ((base, (False, True)), (opt, (True, False))):
        samples = [_sample("A", e2e_pass=passed) for passed in outcomes]
        for sample in samples:
            del sample["run_id"]
        _write_jsonl(directory / "trace.jsonl", samples)
    comp = compare_runs(base, opt)
    assert [s.match_key for s in comp.fixed] == ["A#r01"]
    assert [s.match_key for s in comp.regressed] == ["A#r02"]


def test_duplicate_run_ids_cannot_silently_change_paired_counts(tmp_path, capsys):
    base, opt = tmp_path / "base", tmp_path / "opt"
    _write_jsonl(base / "trace.jsonl", [_sample("A"), _sample("A", e2e_pass=False)])
    _write_jsonl(opt / "trace.jsonl", [_sample("A")])
    assert regression_cli([str(base), str(opt)]) == 2
    assert "duplicate run_id 'A_r01' for task 'A'" in capsys.readouterr().err


def test_repeats_pair_by_task_and_run_even_when_order_changes(tmp_path):
    base, opt = tmp_path / "base", tmp_path / "opt"
    samples = [dict(_sample(tid), run_id=rid) for tid in ("A", "B") for rid in ("r1", "r2")]
    _write_jsonl(base / "trace.jsonl", [dict(s, e2e_pass=False) if s["run_id"] == "r2" else s
                                        for s in samples])
    _write_jsonl(opt / "trace.jsonl", list(reversed(samples)))
    assert regression_cli([str(base), str(opt)]) == 0
    result = json.loads((opt / "regression_summary.json").read_text())
    assert (result["mcnemar"]["task_count"], result["mcnemar"]["paired_count"]) == (2, 4)
    assert result["fixed_count"] == 2 and result["regressed_count"] == 0
    assert result["baseline_metrics"]["sampling_at_k"]["2"] == {
        "task_count": 2, "pass_at_k": 1.0, "maj_at_k": 0.0,
    }
    report = (opt / "regression_report.md").read_text()
    assert "同题多轮" in report and "Pass@k / Maj@k" in report


def test_sampling_probabilities_match_enumerating_k_subsets():
    for c in range(7):
        outcomes = [True] * c + [False] * (6 - c)
        samples = [_sample("A", repeat=i, e2e_pass=passed) for i, passed in enumerate(outcomes, start=1)]
        metrics = aggregate_scores(samples)["sampling_at_k"]
        for k in range(1, 7):
            hits = [sum(subset) for subset in combinations(outcomes, k)]
            assert metrics[str(k)] == {
                "task_count": 1,
                "pass_at_k": sum(h > 0 for h in hits) / len(hits),
                "maj_at_k": sum(2 * h > k for h in hits) / len(hits),
            }


def test_sampling_macro_averages_over_eligible_tasks():
    samples = [_sample("A", repeat=i, e2e_pass=i <= 2) for i in range(1, 5)]
    samples += [_sample("B", repeat=1), _sample("B", repeat=2), _sample("C", e2e_pass=False)]
    overall = aggregate_scores(samples)
    metrics = overall["sampling_at_k"]
    assert overall["e2e_pass_rate"] == round(4 / 7, 4)
    assert metrics["1"] == {"task_count": 3, "pass_at_k": 0.5, "maj_at_k": 0.5}
    assert metrics["2"]["task_count"] == 2
    assert metrics["2"]["pass_at_k"] == pytest.approx(11 / 12)
    assert metrics["2"]["maj_at_k"] == pytest.approx(7 / 12)
    assert metrics["4"] == {"task_count": 1, "pass_at_k": 1.0, "maj_at_k": 0.0}
    assert "sampling_at_k" not in aggregate_scores([])
    assert "sampling_at_k" not in aggregate_scores([_sample("A", model=m) for m in ("base", "sft")])


def test_compare_runs_rescore_with_catalog_prevents_cross_catalog_phantom_gain(tmp_path):
    """Historical v1 trace vs new v2 trace must be re-scored on the same catalog to prevent fake wins."""
    cat_v2 = tmp_path / "catalog_v2"
    cat_v2.mkdir()
    (cat_v2 / "references.json").write_text(
        json.dumps(
            {
                "TW15": {
                    "task_id": "TW15",
                    "category": "time_window",
                    "difficulty": "medium",
                    "is_answerable": True,
                    "gold_result": {"avg_order_payment": 153.4782},
                }
            }
        ),
        encoding="utf-8",
    )
    base, opt = tmp_path / "base_v1", tmp_path / "opt_v2"
    shared_exec = {"columns": ["avg_order_payment"], "rows": [[153.4782]]}
    # Baseline trace was originally scored against stale v1 gold (so cached e2e_pass=False),
    # while candidate trace was scored against v2 gold (cached e2e_pass=True) with the EXACT same output.
    _write_jsonl(
        base / "trace.jsonl",
        [
            {
                **_sample("TW15", model="sft-v2", e2e_pass=False),
                "exec_ok": True,
                "exec_result": shared_exec,
                "refusal_triggered": False,
            }
        ],
    )
    _write_jsonl(
        opt / "trace.jsonl",
        [
            {
                **_sample("TW15", model="dpo-v3", e2e_pass=True),
                "exec_ok": True,
                "exec_result": shared_exec,
                "refusal_triggered": False,
            }
        ],
    )

    comp_raw = compare_runs(base, opt, catalog_dir=cat_v2, rescore_with_catalog=False)
    assert comp_raw.net_fix_gain == 1  # Stale cached flags create phantom gain

    comp_unified = compare_runs(base, opt, catalog_dir=cat_v2, rescore_with_catalog=True)
    assert comp_unified.net_fix_gain == 0
    assert comp_unified.baseline_metrics.e2e_pass_count == 1
    assert comp_unified.optimized_metrics.e2e_pass_count == 1
    assert comp_unified.fixed == [] and comp_unified.regressed == []
