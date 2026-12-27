#!/usr/bin/env python3
"""Curate and 6-gate admit RPO-v5 (548 on-policy RCA hard pairs + 360 multi-stage SFT-v2 replay)."""

from __future__ import annotations

import argparse
from collections import Counter
import json
from pathlib import Path
import random
import shutil
import sys
from typing import Any

ROOT = Path(__file__).resolve().parents[2]
if str(ROOT.parent) not in sys.path:
    sys.path.insert(0, str(ROOT.parent))

from veriagent.data_agent.db import DEFAULT_DATABASE_PATH
from veriagent.governance.experiment_registry import ExperimentRegistry
from veriagent.post_training.admission import admit_dataset
from veriagent.post_training.contamination import build_full_contamination_guard
from veriagent.post_training.runner import PostTrainingRunner, TrainingSpec


def _infer_stage(row: dict[str, Any]) -> tuple[str, bool]:
    convs = row.get("conversations") or []
    human = convs[-2]["value"] if len(convs) >= 2 else ""
    gpt = convs[-1]["value"] if convs else ""
    if "available_metrics" in human:
        # Check if refusal / unsupported analysis
        try:
            obj = json.loads(gpt)
            needed = obj.get("needed_tables")
            metrics = obj.get("metrics") or []
            is_unans = (
                (isinstance(needed, list) and len(needed) == 0)
                or any(m not in {"order_count", "payment_value", "avg_order_payment", "item_revenue", "freight_value", "unique_customers"} for m in metrics)
            )
        except Exception:
            is_unans = False
        return "analysis", is_unans
    if "relevant_schemas" in human:
        return "sql_generation", False
    if "sql_result" in human:
        return "final_answer", False
    return "other", False


def _audit_sft_lengths(rows: list[dict[str, Any]], tokenizer_json: Path, cutoff: int = 4096) -> dict[str, Any]:
    from tokenizers import Tokenizer

    tok = Tokenizer.from_file(str(tokenizer_json))
    lens = []
    for r in rows:
        txt = "\n".join(m["value"] for m in r["conversations"])
        lens.append(len(tok.encode(txt).ids) + 32)
    lens.sort()
    n = len(lens)
    summary = {
        "count": n,
        "min": lens[0] if n else 0,
        "mean": round(sum(lens) / n, 2) if n else 0.0,
        "p50": lens[n // 2] if n else 0,
        "p95": lens[min(n - 1, int(n * 0.95))] if n else 0,
        "p99": lens[min(n - 1, int(n * 0.99))] if n else 0,
        "max": lens[-1] if n else 0,
        "over_cutoff": sum(1 for v in lens if v > cutoff),
    }
    return {"tokenizer": "Qwen3-8B", "cutoff": cutoff, "sft": summary}


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--v4-train-dir", type=Path, default=ROOT / "results/post_training/train_v4")
    parser.add_argument("--v2-sft-file", type=Path, default=ROOT / "results/post_training/train_v2/sft_train.json")
    parser.add_argument("--out-train-dir", type=Path, default=ROOT / "results/post_training/train_v5")
    parser.add_argument("--out-exp-dir", type=Path, default=ROOT / "results/post_training/rpo_v5")
    parser.add_argument("--database", type=Path, default=DEFAULT_DATABASE_PATH)
    parser.add_argument("--seed", type=int, default=20261228)
    args = parser.parse_args()

    rng = random.Random(args.seed)
    args.out_train_dir.mkdir(parents=True, exist_ok=True)
    args.out_exp_dir.mkdir(parents=True, exist_ok=True)

    # 1. Copy verified 548 pure on-policy RCA hard preference pairs from train_v4
    for fname in ("dpo_train.json", "filter_stats.json", "dpo_lengths.json"):
        shutil.copy2(args.v4_train_dir / fname, args.out_train_dir / fname)

    # 2. Build stratified multi-stage SFT-v2 replay set (preserving ALL refusal analysis rows!)
    sft_rows = json.loads(args.v2_sft_file.read_text(encoding="utf-8"))
    buckets: dict[str, list[dict[str, Any]]] = {
        "analysis_unanswerable": [],
        "analysis_answerable": [],
        "sql_generation": [],
        "final_answer": [],
    }
    for r in sft_rows:
        st, is_unans = _infer_stage(r)
        if st == "analysis":
            buckets["analysis_unanswerable" if is_unans else "analysis_answerable"].append(r)
        elif st in buckets:
            buckets[st].append(r)

    for b in buckets.values():
        rng.shuffle(b)

    # Keep ALL unanswerable analysis rows to lock refusal precision/recall + balanced multi-stage anchors
    selected_replay: list[dict[str, Any]] = []
    selected_replay.extend(buckets["analysis_unanswerable"])
    need_ans_analysis = max(0, 120 - len(buckets["analysis_unanswerable"]))
    selected_replay.extend(buckets["analysis_answerable"][:need_ans_analysis])
    selected_replay.extend(buckets["sql_generation"][:140])
    selected_replay.extend(buckets["final_answer"][:100])
    rng.shuffle(selected_replay)

    replay_path = args.out_train_dir / "sft_replay.json"
    replay_path.write_text(json.dumps(selected_replay, ensure_ascii=False, indent=2), encoding="utf-8")

    tok_json = ROOT / "results/post_training/policy_v2/sft_v2_adapter/tokenizer.json"
    sft_lengths = _audit_sft_lengths(selected_replay, tok_json, cutoff=4096)
    sft_lengths_path = args.out_train_dir / "sft_lengths.json"
    sft_lengths_path.write_text(json.dumps(sft_lengths, ensure_ascii=False, indent=2), encoding="utf-8")

    # 3. Admit BOTH datasets through hard gates (7-suite contamination isolation + DuckDB replay!)
    guard = build_full_contamination_guard()
    sft_manifest, sft_report = admit_dataset(
        replay_path,
        dataset_kind="train_sft",
        version="qwen3-8b-rpo-v5-replay",
        database_path=args.database,
        lengths_path=sft_lengths_path,
        contamination_guard=guard,
        manifest_output_path=args.out_exp_dir / "qwen3-8b-rpo-v5_sft_replay_manifest.json",
    )
    if not sft_report.admitted:
        raise RuntimeError(f"SFT replay failed admission gates: {sft_report.failed_gates}")

    spec = TrainingSpec(
        experiment_id="qwen3-8b-rpo-v5",
        kind="dpo",
        parent_baseline_id="qwen3-8b-sft-v2",
        profile="a100",
        dataset_dir=str(args.out_train_dir),
        eval_benchmark_id="olist_extended_v2",
        catalog_path=str(ROOT / "results/extended_catalog_v2"),
        database_path=str(args.database),
        output_dir=str(args.out_exp_dir),
        target_bad_case_clusters=(
            "filter_predicate_mismatch",
            "missing_status_filter",
            "grain_aggregation_error",
            "join_fanout",
            "output_column_mismatch",
            "time_boundary_mismatch",
            "sql_binder_regression_guard",
            "refusal_retention_guard",
        ),
        require_admission_pass=True,
        min_on_policy_ratio=0.50,
    )
    reg = ExperimentRegistry(args.out_exp_dir / "experiments.jsonl")
    runner = PostTrainingRunner(spec, registry=reg)
    dpo_manifest, dpo_report = runner.run_admission(contamination_guard=guard)

    stage_counts = Counter(_infer_stage(r)[0] for r in selected_replay)
    print(
        json.dumps(
            {
                "dpo_dataset_id": dpo_manifest.dataset_id,
                "dpo_admitted": dpo_report.admitted,
                "dpo_rows": dpo_report.total_rows,
                "dpo_failed_gates": dpo_report.failed_gates,
                "sft_replay_dataset_id": sft_manifest.dataset_id,
                "sft_replay_admitted": sft_report.admitted,
                "sft_replay_rows": sft_report.total_rows,
                "sft_replay_unanswerable_analysis": len(buckets["analysis_unanswerable"]),
                "sft_replay_by_stage": dict(stage_counts),
                "sft_replay_max_tokens": sft_lengths["sft"]["max"],
            },
            indent=2,
            ensure_ascii=False,
        )
    )
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
