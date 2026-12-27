#!/usr/bin/env python3
"""Dual-GPU on-policy rollout harvester + DuckDB truth verifier + 6-gate admission for RPO-v4."""

from __future__ import annotations

import argparse
from collections import Counter
from concurrent.futures import ThreadPoolExecutor, as_completed
import json
from pathlib import Path
import sys
import time
from typing import Any
import urllib.request

ROOT = Path(__file__).resolve().parents[2]
if str(ROOT.parent) not in sys.path:
    sys.path.insert(0, str(ROOT.parent))

from veriagent.data_agent.db import DEFAULT_DATABASE_PATH
from veriagent.data_agent.harness.database import EvidenceDB
from veriagent.evaluation.benchmark_scoring import score_sample
from veriagent.governance.experiment_registry import ExperimentRegistry
from veriagent.post_training.contamination import build_full_contamination_guard
from veriagent.post_training.runner import PostTrainingRunner, TrainingSpec


def _call_vllm(base_url: str, model: str, messages: list[dict[str, str]], n: int, temperature: float) -> list[str]:
    payload = json.dumps(
        {
            "model": model,
            "messages": messages,
            "n": n,
            "temperature": temperature,
            "max_tokens": 1024,
        }
    ).encode("utf-8")
    req = urllib.request.Request(
        f"{base_url.rstrip('/')}/chat/completions",
        data=payload,
        headers={"Content-Type": "application/json", "Authorization": "Bearer EMPTY"},
        method="POST",
    )
    with urllib.request.urlopen(req, timeout=180) as resp:
        data = json.loads(resp.read().decode("utf-8"))
    return [str(ch["message"]["content"] or "").strip() for ch in data.get("choices", [])]


def _parse_sql_json(raw: str) -> tuple[bool, str | None]:
    text = raw.strip()
    if text.startswith("```"):
        lines = text.splitlines()
        if len(lines) >= 3:
            text = "\n".join(lines[1:-1]).strip()
    try:
        obj = json.loads(text)
    except Exception:
        return False, None
    if not isinstance(obj, dict) or not isinstance(obj.get("sql"), str) or not obj["sql"].strip():
        return False, None
    return True, obj["sql"].strip()


def _audit_lengths(rows: list[dict[str, Any]], tokenizer_json: Path, cutoff: int = 4096) -> dict[str, Any]:
    from tokenizers import Tokenizer

    tok = Tokenizer.from_file(str(tokenizer_json))

    def tok_len(text: str) -> int:
        return len(tok.encode(text).ids)

    c_lens, r_lens, pair_max = [], [], []
    for r in rows:
        p_txt = "\n".join(m["value"] for m in r["conversations"])
        p_n = tok_len(p_txt) + 32  # chat template overhead margin
        c_n = p_n + tok_len(r["chosen"]["value"])
        r_n = p_n + tok_len(r["rejected"]["value"])
        c_lens.append(c_n)
        r_lens.append(r_n)
        pair_max.append(max(c_n, r_n))

    def summarize(vals: list[int]) -> dict[str, Any]:
        s = sorted(vals)
        n = len(s)
        if not n:
            return {"count": 0, "over_cutoff": 0}
        return {
            "count": n,
            "min": s[0],
            "mean": round(sum(s) / n, 2),
            "p50": s[n // 2],
            "p95": s[min(n - 1, int(n * 0.95))],
            "p99": s[min(n - 1, int(n * 0.99))],
            "max": s[-1],
            "over_cutoff": sum(1 for v in s if v > cutoff),
        }

    return {
        "tokenizer": "Qwen3-8B",
        "cutoff": cutoff,
        "sft": {"count": 0, "over_cutoff": 0},
        "chosen": summarize(c_lens),
        "rejected": summarize(r_lens),
        "pair_max": summarize(pair_max),
    }


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--prompts", type=Path, default=ROOT / "results/post_training/train_v4_hard/prompts.jsonl")
    parser.add_argument("--merge-v3", type=Path, default=ROOT / "results/post_training/train_v3/dpo_train.json")
    parser.add_argument("--endpoints", type=str, default="http://127.0.0.1:18013/v1,http://127.0.0.1:18014/v1")
    parser.add_argument("--model", type=str, default="qwen3-8b-sft-v2")
    parser.add_argument("--n", type=int, default=8)
    parser.add_argument("--temperature", type=float, default=0.8)
    parser.add_argument("--workers", type=int, default=12)
    parser.add_argument("--max-neg-per-prompt", type=int, default=2)
    parser.add_argument("--database", type=Path, default=DEFAULT_DATABASE_PATH)
    parser.add_argument("--out-train-dir", type=Path, default=ROOT / "results/post_training/train_v4")
    parser.add_argument("--out-exp-dir", type=Path, default=ROOT / "results/post_training/rpo_v4")
    parser.add_argument("--experiment-id", type=str, default="qwen3-8b-rpo-v4")
    args = parser.parse_args()

    t0 = time.monotonic()
    endpoints = [u.strip() for u in args.endpoints.split(",") if u.strip()]
    prompts = [json.loads(l) for l in args.prompts.read_text(encoding="utf-8").splitlines() if l.strip()]
    print(f"Rolling out {len(prompts)} hard RCA prompts × n={args.n} across {len(endpoints)} A100 endpoint(s)...", flush=True)

    args.out_exp_dir.mkdir(parents=True, exist_ok=True)
    rollouts_path = args.out_exp_dir / "onpolicy_rollouts.jsonl"

    results_by_tid: dict[str, dict[str, Any]] = {}

    def _run_one(idx: int, item: dict[str, Any]) -> dict[str, Any]:
        ep = endpoints[idx % len(endpoints)]
        completions = _call_vllm(ep, args.model, item["messages"], args.n, args.temperature)
        return {"task_id": item["task_id"], "family": item["family"], "completions": completions}

    done = 0
    with ThreadPoolExecutor(max_workers=args.workers) as pool:
        futs = [pool.submit(_run_one, i, p) for i, p in enumerate(prompts)]
        for fut in as_completed(futs):
            res = fut.result()
            results_by_tid[res["task_id"]] = res
            done += 1
            if done % 40 == 0 or done == len(prompts):
                print(f"  rollouts: {done}/{len(prompts)} ({time.monotonic() - t0:.1f}s)", flush=True)

    with rollouts_path.open("w", encoding="utf-8") as fh:
        for p in prompts:
            fh.write(json.dumps(results_by_tid[p["task_id"]], ensure_ascii=False) + "\n")

    # Deterministic DuckDB verification of every single rollout
    print("Verifying rollouts deterministically in read-only DuckDB...", flush=True)
    db = EvidenceDB(args.database, timeout=5.0)
    rollout_stats = Counter()
    family_neg_stats = Counter()
    new_pairs: list[dict[str, Any]] = []
    tasks_with_neg = 0

    for p in prompts:
        tid = p["task_id"]
        chosen_val = p["chosen_value"]
        gold_result = p["gold_result"]
        completions = results_by_tid[tid]["completions"]
        seen_sqls: set[str] = {p["gold_sql"].strip()}
        sem_negs: list[str] = []
        exec_negs: list[str] = []

        for raw in completions:
            rollout_stats["total_samples"] += 1
            if raw == chosen_val:
                rollout_stats["duplicate_or_matches_chosen"] += 1
                continue
            ok_json, cand_sql = _parse_sql_json(raw)
            if not ok_json or not cand_sql:
                rollout_stats["invalid_json"] += 1
                continue
            if cand_sql in seen_sqls:
                rollout_stats["duplicate_or_matches_chosen"] += 1
                continue
            seen_sqls.add(cand_sql)

            # Re-serialize cleanly as strict JSON matching ShareGPT chosen format
            try:
                parsed_obj = json.loads(raw.strip().strip("`"))
                clean_rejected = json.dumps(parsed_obj, ensure_ascii=False)
            except Exception:
                clean_rejected = json.dumps({"sql": cand_sql, "reason": "candidate rollout"}, ensure_ascii=False)

            try:
                exec_res = db.execute(cand_sql)
                exec_ok = True
                exec_err = None
            except Exception as exc:
                exec_res = None
                exec_ok = False
                exec_err = str(exc)

            sc = score_sample(
                task_id=tid,
                is_answerable=True,
                gold_result=gold_result,
                refusal_triggered=False,
                exec_ok=exec_ok,
                exec_error=exec_err,
                exec_result=exec_res,
                semantic_violations=[],
                agent_status="SUCCESS" if exec_ok else "FAILED",
                require_completion=False,
            )
            if sc["e2e_pass"]:
                rollout_stats["onpolicy_correct"] += 1
            elif exec_ok:
                rollout_stats["onpolicy_semantic_wrong"] += 1
                sem_negs.append(clean_rejected)
            else:
                rollout_stats["onpolicy_exec_error"] += 1
                exec_negs.append(clean_rejected)

        selected_negs = (sem_negs + exec_negs)[: args.max_neg_per_prompt]
        if selected_negs:
            tasks_with_neg += 1
            family_neg_stats[p["family"]] += len(selected_negs)
        convs = [
            {"from": "system" if m["role"] == "system" else "human", "value": m["content"]}
            for m in p["messages"]
        ]
        for neg in selected_negs:
            new_pairs.append(
                {
                    "conversations": convs,
                    "chosen": {"from": "gpt", "value": chosen_val},
                    "rejected": {"from": "gpt", "value": neg},
                    "negative_source": "onpolicy",
                    "task_id": tid,
                    "family": p["family"],
                }
            )

    # Optionally merge existing 100% on-policy pairs from train_v3 (deduplicated)
    merged_pairs = list(new_pairs)
    v3_added = 0
    if args.merge_v3 and args.merge_v3.is_file():
        existing_keys = {
            (r["conversations"][-1]["value"], r["chosen"]["value"], r["rejected"]["value"])
            for r in merged_pairs
        }
        v3_rows = json.loads(args.merge_v3.read_text(encoding="utf-8"))
        for r in v3_rows:
            k = (r["conversations"][-1]["value"], r["chosen"]["value"], r["rejected"]["value"])
            if k not in existing_keys:
                existing_keys.add(k)
                merged_pairs.append(r)
                v3_added += 1

    args.out_train_dir.mkdir(parents=True, exist_ok=True)
    dpo_path = args.out_train_dir / "dpo_train.json"
    dpo_path.write_text(json.dumps(merged_pairs, ensure_ascii=False, indent=2), encoding="utf-8")

    filter_stats = {
        "trace_format": "rca_hard_v4_onpolicy_rollout",
        "export_version": 4,
        "rollout_model": args.model,
        "rollout_n": args.n,
        "rollout_temperature": args.temperature,
        "hard_prompts_rolled_out": len(prompts),
        "hard_tasks_with_onpolicy_negative": tasks_with_neg,
        "new_hard_pairs": len(new_pairs),
        "merged_v3_onpolicy_pairs": v3_added,
        "dpo": len(merged_pairs),
        "dpo_by_negative_source": {"onpolicy": len(merged_pairs)},
        "by_family": dict(family_neg_stats),
        "rollout_stats": dict(rollout_stats),
    }
    (args.out_train_dir / "filter_stats.json").write_text(
        json.dumps(filter_stats, ensure_ascii=False, indent=2), encoding="utf-8"
    )

    tok_json = ROOT / "results/post_training/policy_v2/sft_v2_adapter/tokenizer.json"
    lengths = _audit_lengths(merged_pairs, tok_json, cutoff=4096)
    (args.out_train_dir / "dpo_lengths.json").write_text(
        json.dumps(lengths, ensure_ascii=False, indent=2), encoding="utf-8"
    )

    print("Running 6 Hard Admission Gates via PostTrainingRunner.run_admission()...", flush=True)
    spec = TrainingSpec(
        experiment_id=args.experiment_id,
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
        ),
        require_admission_pass=True,
        min_on_policy_ratio=0.50,
    )
    reg = ExperimentRegistry(args.out_exp_dir / "experiments.jsonl")
    runner = PostTrainingRunner(spec, registry=reg)
    manifest, report = runner.run_admission(contamination_guard=build_full_contamination_guard())
    print(
        json.dumps(
            {
                "elapsed_seconds": round(time.monotonic() - t0, 1),
                "dataset_id": manifest.dataset_id,
                "admitted": report.admitted,
                "total_rows": report.total_rows,
                "failed_gates": report.failed_gates,
                "filter_stats": filter_stats,
                "max_tokens": lengths["pair_max"]["max"],
            },
            indent=2,
            ensure_ascii=False,
        ),
        flush=True,
    )
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
