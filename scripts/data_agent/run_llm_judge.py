#!/usr/bin/env python3
"""CLI entry point for the VeriAgent LLM-as-Judge & Calibration module.

Modes:
  1. pointwise  – Score one model's trace JSONL on 3 rubric dimensions (1-5).
  2. pairwise   – Compare two models' trace JSONLs with automatic A/B position
                  swap, position-bias stats, and calibrated winner output.
  3. agreement  – Score (or load existing pointwise JSONL) and compute Cohen's
                  Kappa, Exact Match, and Binary Agreement against DuckDB gold
                  results (`e2e_pass`) or a human Gold Set, writing a Markdown
                  calibration report.

Examples:
    # Pointwise + Rule Agreement Calibration
    python -m veriagent.scripts.data_agent.run_llm_judge \\
        --mode agreement \\
        --trace-jsonl results/benchmark_xxx/qwen2.5-72b-instruct/trace.jsonl \\
        --catalog results/extended_catalog_xxx \\
        --judge-model gpt-4o \\
        --model-config configs/benchmark_models.yaml \\
        --with-gold \\
        --output-dir results/judge_agreement_xxx

    # Pairwise with Position-Bias Detection & Mitigation
    python -m veriagent.scripts.data_agent.run_llm_judge \\
        --mode pairwise \\
        --trace-a results/benchmark_xxx/qwen2.5-72b-instruct/trace.jsonl \\
        --trace-b results/benchmark_xxx/deepseek-chat/trace.jsonl \\
        --catalog results/extended_catalog_xxx \\
        --judge-model gpt-4o \\
        --model-config configs/benchmark_models.yaml \\
        --output-dir results/judge_pairwise_xxx
"""

from __future__ import annotations

import argparse
import json
import os
import sys
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Optional

ROOT = Path(__file__).resolve().parents[2]
if __package__ in {None, ""}:
    sys.path.insert(0, str(ROOT.parent))

from veriagent.data_agent.llm.client import LLMClient, LLMConfig
from veriagent.evaluation.benchmark_report import TraceWriter, load_trace
from veriagent.evaluation.extended_catalog import load_extended_references
from veriagent.llm_judge.agreement import AgreementEvaluator, load_gold_set
from veriagent.llm_judge.calibration import compute_judge_calibration
from veriagent.llm_judge.judge import (
    LLMJudge,
    PointwiseResult,
    _format_exec_result,
    compute_position_bias_stats,
)
from veriagent.llm_judge.report import build_calibration_report
from veriagent.llm_judge.rubric import (
    GENERIC_DATA_AGENT_RUBRIC_SPEC,
    OLIST_RUBRIC_SPEC,
    RubricScore,
)
from veriagent.scripts.data_agent.benchmark_runner import (
    load_model_configs,
    model_config_to_llm_config,
)


# ---------------------------------------------------------------------------
# Helpers: trace & catalog enrichment
# ---------------------------------------------------------------------------

def _load_catalog_questions(catalog_dir: Optional[Path]) -> dict[str, dict]:
    if not catalog_dir:
        return {}
    tasks_path = Path(catalog_dir) / "tasks.jsonl"
    if not tasks_path.exists():
        return {}
    out: dict[str, dict] = {}
    for rec in load_trace(tasks_path):
        tid = rec.get("task_id")
        if tid:
            out[tid] = rec
    return out


def _extract_final_answer_from_run_summary(
    trace_jsonl_path: Optional[Path],
    run_id: str,
) -> Optional[str]:
    if not trace_jsonl_path or not run_id:
        return None
    summary_path = trace_jsonl_path.parent / "traces" / run_id / "run_summary.json"
    if not summary_path.exists():
        return None
    try:
        summary = json.loads(summary_path.read_text(encoding="utf-8"))
    except (OSError, json.JSONDecodeError):
        return None
    fa = summary.get("final_answer")
    if isinstance(fa, dict):
        return fa.get("answer") or fa.get("answer_text") or fa.get("error")
    if isinstance(fa, str):
        return fa
    return None


def _enrich_samples(
    samples: list[dict],
    *,
    trace_path: Optional[Path],
    catalog_tasks: dict[str, dict],
) -> list[dict]:
    enriched: list[dict] = []
    for s in samples:
        item = dict(s)
        tid = item.get("task_id", "")
        if not item.get("question") and tid in catalog_tasks:
            item["question"] = catalog_tasks[tid].get("question", "")
        if "is_answerable" not in item and tid in catalog_tasks:
            item["is_answerable"] = catalog_tasks[tid].get("is_answerable", True)
        if not (item.get("final_answer_text") or item.get("agent_final_answer")):
            fa = _extract_final_answer_from_run_summary(trace_path, item.get("run_id", ""))
            if fa:
                item["final_answer_text"] = fa
            elif item.get("refusal_triggered"):
                item["final_answer_text"] = "(Agent triggered safe refusal)"
        enriched.append(item)
    return enriched


def _infer_model_name(samples: list[dict], trace_path: Optional[Path], fallback: str) -> str:
    for s in samples:
        if s.get("model"):
            return str(s["model"])
    if trace_path and trace_path.parent.name not in {"", "."}:
        return trace_path.parent.name
    return fallback


def _build_judge_client(
    model_config_path: Optional[Path],
    judge_model_name: Optional[str],
) -> LLMClient:
    if model_config_path and Path(model_config_path).exists() and judge_model_name:
        try:
            cfgs = load_model_configs(Path(model_config_path), [judge_model_name])
            return LLMClient(model_config_to_llm_config(cfgs[0]))
        except ValueError:
            pass
    if os.environ.get("LLM_MODEL"):
        overrides = {"model": judge_model_name} if judge_model_name else {}
        return LLMClient(LLMConfig.from_env(**overrides))
    if model_config_path and Path(model_config_path).exists():
        cfgs = load_model_configs(Path(model_config_path), [judge_model_name] if judge_model_name else None)
        return LLMClient(model_config_to_llm_config(cfgs[0]))
    raise ValueError(
        "Could not resolve judge model config. Pass --model-config and --judge-model "
        "or set LLM_MODEL / LLM_BASE_URL / LLM_API_KEY env vars."
    )


def _load_saved_pointwise(path: Path) -> list[PointwiseResult]:
    records = load_trace(path)
    out: list[PointwiseResult] = []
    for rec in records:
        sc = rec.get("score", {})
        rs = RubricScore(
            task_id=rec.get("task_id", sc.get("task_id", "")),
            analysis_reasoning=int(sc.get("analysis_reasoning", 0)),
            sql_correctness=int(sc.get("sql_correctness", 0)),
            conclusion_quality=int(sc.get("conclusion_quality", 0)),
            composite=float(sc.get("composite", 0.0)),
            judge_pass=bool(sc.get("judge_pass", False)),
            cot_reasoning=str(sc.get("cot_reasoning", rec.get("cot_text", ""))),
        )
        out.append(
            PointwiseResult(
                task_id=rec.get("task_id", rs.task_id),
                model_judged=rec.get("model_judged", "unknown"),
                judge_model=rec.get("judge_model", "unknown"),
                score=rs,
                cot_text=rec.get("cot_text", ""),
                raw_response=rec.get("raw_response", ""),
                brief_verdict=rec.get("brief_verdict", ""),
                prompt_tokens=int(rec.get("prompt_tokens", 0)),
                completion_tokens=int(rec.get("completion_tokens", 0)),
                latency_ms=float(rec.get("latency_ms", 0.0)),
                parse_ok=bool(rec.get("parse_ok", True)),
                parse_error=rec.get("parse_error"),
            )
        )
    return out


def _sample_to_pairwise_response(sample: dict) -> dict[str, Any]:
    exec_ok = sample.get("exec_ok")
    exec_status = "success" if exec_ok is True else ("error" if exec_ok is False else "not_attempted")
    return {
        "sql": sample.get("generated_sql"),
        "exec_status": exec_status,
        "exec_error": sample.get("exec_error"),
        "exec_result_preview": _format_exec_result(sample.get("exec_result")),
        "final_answer": (
            sample.get("final_answer_text")
            or sample.get("agent_final_answer")
            or ("(Agent triggered safe refusal)" if sample.get("refusal_triggered") else None)
        ),
    }


def _write_jsonl(path: Path, records: list[dict]) -> None:
    path = Path(path)
    path.parent.mkdir(parents=True, exist_ok=True)
    with TraceWriter(path) as tw:
        for rec in records:
            tw.write(rec)


def _write_json(path: Path, data: Any) -> None:
    path = Path(path)
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps(data, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")


# ---------------------------------------------------------------------------
# Mode runners
# ---------------------------------------------------------------------------

def run_pointwise_or_agreement(
    args: argparse.Namespace,
    *,
    judge: Optional[LLMJudge],
    catalog_tasks: dict[str, dict],
    references: dict[str, dict],
) -> int:
    if not args.trace_jsonl and not args.pointwise_jsonl:
        raise ValueError("--trace-jsonl (or --pointwise-jsonl in agreement mode) is required.")

    trace_path: Optional[Path] = args.trace_jsonl
    raw_samples = load_trace(trace_path) if trace_path else []
    if args.limit and args.limit > 0:
        raw_samples = raw_samples[: args.limit]
    samples = _enrich_samples(raw_samples, trace_path=trace_path, catalog_tasks=catalog_tasks)
    model_judged = args.model_judged or _infer_model_name(samples, trace_path, "unknown-model")

    output_dir: Path = args.output_dir
    output_dir.mkdir(parents=True, exist_ok=True)
    pointwise_path = output_dir / "judge_pointwise_trace.jsonl"

    if args.pointwise_jsonl:
        pw_results = _load_saved_pointwise(args.pointwise_jsonl)
        if args.limit and args.limit > 0:
            pw_results = pw_results[: args.limit]
    else:
        assert judge is not None
        gold_map = references if args.with_gold else None
        pw_results = judge.batch_pointwise(
            samples,
            model_judged=model_judged,
            gold_results=gold_map,
            verbose=args.verbose,
        )
        # Clear existing pointwise file before rewriting for clean run
        if pointwise_path.exists():
            pointwise_path.unlink()
        _write_jsonl(pointwise_path, [r.to_dict() for r in pw_results])

    if args.mode == "pointwise":
        valid = [r for r in pw_results if r.parse_ok]
        summary = {
            "mode": "pointwise",
            "judge_model": judge.judge_model if judge else (pw_results[0].judge_model if pw_results else "unknown"),
            "model_judged": model_judged,
            "total": len(pw_results),
            "parse_ok_count": len(valid),
            "judge_pass_count": sum(1 for r in pw_results if r.score.judge_pass),
            "avg_composite": round(sum(r.score.composite for r in valid) / len(valid), 3) if valid else 0.0,
            "avg_analysis_reasoning": round(sum(r.score.analysis_reasoning for r in valid) / len(valid), 3) if valid else 0.0,
            "avg_sql_correctness": round(sum(r.score.sql_correctness for r in valid) / len(valid), 3) if valid else 0.0,
            "avg_conclusion_quality": round(sum(r.score.conclusion_quality for r in valid) / len(valid), 3) if valid else 0.0,
        }
        _write_json(output_dir / "pointwise_summary.json", summary)
        print(f"[Pointwise] Saved trace to {pointwise_path}")
        print(f"[Pointwise] Avg composite={summary['avg_composite']:.3f}, pass={summary['judge_pass_count']}/{summary['total']}")
        return 0

    # Agreement mode
    gold_pass_map: dict[str, bool] = {}
    human_scores: dict[str, dict] = {}
    if args.gold_set:
        gold_pass_map, human_scores, _ = load_gold_set(args.gold_set)
    elif trace_path:
        gold_pass_map, human_scores, _ = load_gold_set(trace_path)
    else:
        raise ValueError("--mode agreement requires --trace-jsonl or --gold-set for ground-truth labels.")

    trace_by_tid = {s["task_id"]: s for s in samples if "task_id" in s}
    evaluator = AgreementEvaluator()
    ag_report = evaluator.evaluate(
        pw_results,
        gold_pass_map,
        references=references or None,
        trace_samples=trace_by_tid or None,
        human_scores=human_scores or None,
    )

    ag_json_path = output_dir / "agreement_report.json"
    cal_json_path = output_dir / "calibration_ece.json"
    md_path = output_dir / "calibration_report.md"
    cal_summary = compute_judge_calibration(pw_results, gold_pass_map)
    _write_json(ag_json_path, ag_report.to_dict())
    _write_json(cal_json_path, cal_summary)
    judge_name = judge.judge_model if judge else (pw_results[0].judge_model if pw_results else args.judge_model or "")
    build_calibration_report(
        ag_report,
        None,
        md_path,
        judge_model=judge_name,
        model_judged=model_judged,
        calibration_summary=cal_summary,
    )

    print(f"[Agreement] Evaluated={ag_report.evaluated}  "
          f"BinaryAcc={ag_report.binary_agreement:.1%}  "
          f"EM={ag_report.exact_match:.1%}  "
          f"CohenKappa={ag_report.cohen_kappa:.4f} ({ag_report.kappa_interpretation})  "
          f"ECE={cal_summary['ece']:.4f} Brier={cal_summary['brier_score']:.4f}")
    print(f"[Agreement] Report written to: {md_path}")
    return 0


def run_pairwise_mode(
    args: argparse.Namespace,
    *,
    judge: LLMJudge,
    catalog_tasks: dict[str, dict],
    references: dict[str, dict],
) -> int:
    if not args.trace_a or not args.trace_b:
        raise ValueError("--mode pairwise requires --trace-a and --trace-b.")

    samples_a = _enrich_samples(load_trace(args.trace_a), trace_path=args.trace_a, catalog_tasks=catalog_tasks)
    samples_b = _enrich_samples(load_trace(args.trace_b), trace_path=args.trace_b, catalog_tasks=catalog_tasks)

    model_a = args.model_a or _infer_model_name(samples_a, args.trace_a, "model_a")
    model_b = args.model_b or _infer_model_name(samples_b, args.trace_b, "model_b")

    map_a = {s["task_id"]: s for s in samples_a if s.get("task_id")}
    map_b = {s["task_id"]: s for s in samples_b if s.get("task_id")}
    common_ids = [s["task_id"] for s in samples_a if s.get("task_id") in map_b]
    # Deduplicate preserving order
    seen: set[str] = set()
    ordered_ids = []
    for tid in common_ids:
        if tid not in seen:
            seen.add(tid)
            ordered_ids.append(tid)
    if args.limit and args.limit > 0:
        ordered_ids = ordered_ids[: args.limit]
    if not ordered_ids:
        raise ValueError("No overlapping task_ids found between --trace-a and --trace-b.")

    pairs: list[dict] = []
    for tid in ordered_ids:
        sa, sb = map_a[tid], map_b[tid]
        pairs.append({
            "task_id": tid,
            "question": sa.get("question") or sb.get("question") or "",
            "is_answerable": sa.get("is_answerable", sb.get("is_answerable", True)),
            "response_a": _sample_to_pairwise_response(sa),
            "response_b": _sample_to_pairwise_response(sb),
        })

    gold_map = references if args.with_gold else None
    pw_pairs = judge.batch_pairwise(
        pairs,
        model_a=model_a,
        model_b=model_b,
        gold_results=gold_map,
        verbose=args.verbose,
    )
    bias_stats = compute_position_bias_stats(pw_pairs)

    output_dir: Path = args.output_dir
    output_dir.mkdir(parents=True, exist_ok=True)
    trace_out = output_dir / "pairwise_trace.jsonl"
    if trace_out.exists():
        trace_out.unlink()
    _write_jsonl(trace_out, [r.to_dict() for r in pw_pairs])
    _write_json(output_dir / "position_bias_stats.json", bias_stats.to_dict())

    md_path = output_dir / "calibration_report.md"
    build_calibration_report(
        None,
        bias_stats,
        md_path,
        judge_model=judge.judge_model,
        model_a=model_a,
        model_b=model_b,
        pairwise_results=pw_pairs,
    )

    print(
        f"[Pairwise] Pairs={bias_stats.total_pairs}  "
        f"Consistency={bias_stats.position_consistency_rate:.1%}  "
        f"BiasRate={bias_stats.position_bias_rate:.1%}  "
        f"Calibrated({model_a}/{model_b}/tie)="
        f"{bias_stats.a_wins_calibrated}/{bias_stats.b_wins_calibrated}/{bias_stats.tie_pairs}"
    )
    print(f"[Pairwise] Report written to: {md_path}")
    return 0


# ---------------------------------------------------------------------------
# Main
# ---------------------------------------------------------------------------

def main(argv: Optional[list[str]] = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument(
        "--mode",
        choices=["pointwise", "pairwise", "agreement"],
        required=True,
        help="Judge execution mode",
    )
    parser.add_argument("--trace-jsonl", type=Path, default=None, help="Benchmark trace JSONL (pointwise/agreement)")
    parser.add_argument("--pointwise-jsonl", type=Path, default=None, help="Precomputed pointwise JSONL (agreement offline mode)")
    parser.add_argument("--trace-a", type=Path, default=None, help="Model A benchmark trace JSONL (pairwise)")
    parser.add_argument("--trace-b", type=Path, default=None, help="Model B benchmark trace JSONL (pairwise)")
    parser.add_argument("--gold-set", type=Path, default=None, help="Optional Gold Set JSON/JSONL with gold_pass / 1-5 human ratings")
    parser.add_argument("--catalog", type=Path, default=None, help="Extended catalog directory for questions and gold references")
    parser.add_argument(
        "--model-config",
        type=Path,
        default=ROOT / "configs" / "benchmark_models.yaml",
        help="YAML config listing model endpoints",
    )
    parser.add_argument("--judge-model", type=str, default=None, help="Judge model name from YAML config (or env)")
    parser.add_argument("--model-judged", type=str, default=None, help="Logical name of model being judged")
    parser.add_argument("--model-a", type=str, default=None, help="Logical name of Model A (pairwise)")
    parser.add_argument("--model-b", type=str, default=None, help="Logical name of Model B (pairwise)")
    parser.add_argument("--output-dir", type=Path, default=None, help="Output directory")
    parser.add_argument("--with-gold", action="store_true", help="Include gold reference results in judge prompt")
    parser.add_argument(
        "--rubric",
        choices=["olist", "generic"],
        default="olist",
        help="Rubric profile: 'olist' (legacy Olist e-commerce) or 'generic' (domain-agnostic SQL workspace)",
    )
    parser.add_argument(
        "--include-confidence",
        action="store_true",
        help="Request calibrated 0.0-1.0 verdict confidence from Judge for ECE/Brier analysis",
    )
    parser.add_argument("--request-interval", type=float, default=0.3, help="Min seconds between judge API calls")
    parser.add_argument("--max-tokens", type=int, default=2048, help="Max tokens for judge response")
    parser.add_argument("--limit", type=int, default=0, help="Evaluate at most N samples (0 = all)")
    parser.add_argument("--verbose", action="store_true", help="Print per-sample progress")
    args = parser.parse_args(argv)

    stamp = datetime.now(timezone.utc).strftime("%Y%m%dT%H%M%S_%fZ")
    if args.output_dir is None:
        args.output_dir = ROOT / "results" / f"llm_judge_{args.mode}_{stamp}"

    catalog_tasks = _load_catalog_questions(args.catalog)
    references = load_extended_references(args.catalog) if args.catalog else {}

    judge: Optional[LLMJudge] = None
    if not (args.mode == "agreement" and args.pointwise_jsonl is not None):
        client = _build_judge_client(args.model_config, args.judge_model)
        rubric_spec = GENERIC_DATA_AGENT_RUBRIC_SPEC if args.rubric == "generic" else None
        judge = LLMJudge(
            client,
            max_tokens=args.max_tokens,
            request_interval=args.request_interval,
            rubric_spec=rubric_spec,
            include_confidence=args.include_confidence,
        )

    try:
        if args.mode in ("pointwise", "agreement"):
            return run_pointwise_or_agreement(
                args,
                judge=judge,
                catalog_tasks=catalog_tasks,
                references=references,
            )
        assert judge is not None
        return run_pairwise_mode(
            args,
            judge=judge,
            catalog_tasks=catalog_tasks,
            references=references,
        )
    except (ValueError, FileNotFoundError) as exc:
        print(f"[ERROR] {exc}", file=sys.stderr)
        return 2


if __name__ == "__main__":
    raise SystemExit(main())
