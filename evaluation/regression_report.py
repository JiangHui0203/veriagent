"""Regression comparison engine between two VeriAgent benchmark run directories.

Supports the "Bad Case Triage -> Optimization -> Regression Verification" loop:
  1. Loads two evaluation run directories (`baseline_run/` vs `optimized_run/`),
     accepting either per-model trace directories (`<dir>/trace.jsonl`) or
     multi-model benchmark root directories (`<dir>/<model>/trace.jsonl`).
  2. Computes absolute values and deltas (absolute change + relative lift %)
     across headline metrics:
       - End-to-End Pass Rate
       - SQL Error Rate
       - Safe Refusal Accuracy (overall refusal accuracy, recall, precision, F1)
       - Average Total / Prompt / Completion Tokens
       - Average & P95 Latency (ms)
     plus breakdowns by task category and difficulty.
  3. Compares Failure Mode distributions (counts, shares, and error reduction).
  4. Computes sample-level Regression Diff:
       - Fixed     (baseline failed -> optimized passed)
       - Regressed (baseline passed -> optimized failed)
       - PersistentFail / StillPassing / Unmatched tasks
     with clickable trace links and SQL/error/thinking summaries.
     Tests the paired pass/fail transitions with an exact two-sided McNemar test.
  5. Renders a publication/README-ready Markdown report (`regression_report.md`).
"""

from __future__ import annotations

import json
import math
import os
from collections import Counter
from dataclasses import asdict, dataclass, field
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Optional

from .benchmark_report import load_trace
from .benchmark_scoring import (
    FAILURE_MODES,
    aggregate_by_category,
    aggregate_by_difficulty,
    aggregate_scores,
    score_sample,
)
from .extended_catalog import load_extended_references
from .core.stats import (
    exact_mcnemar_p_value,
    holm_bonferroni,
    paired_cluster_bootstrap,
    percentile as _percentile,
)


# ---------------------------------------------------------------------------
# Dataclasses
# ---------------------------------------------------------------------------

@dataclass
class RunMetrics:
    label: str
    run_dir: str
    model: str
    total: int
    answerable_count: int
    unanswerable_count: int
    e2e_pass_rate: float
    e2e_pass_count: int
    sql_error_rate: Optional[float]
    sql_error_count: int
    safe_refusal_accuracy: float
    safe_refusal_precision: Optional[float]
    safe_refusal_recall: Optional[float]
    safe_refusal_f1: Optional[float]
    avg_total_tokens: float
    avg_prompt_tokens: float
    avg_completion_tokens: float
    avg_latency_ms: float
    p95_latency_ms: float
    failure_modes: dict[str, int] = field(default_factory=dict)
    by_category: dict[str, dict] = field(default_factory=dict)
    by_difficulty: dict[str, dict] = field(default_factory=dict)
    sampling_at_k: dict[str, dict] = field(default_factory=dict)

    def to_dict(self) -> dict[str, Any]:
        metrics = asdict(self)
        if not self.sampling_at_k:
            del metrics["sampling_at_k"]
        return metrics


@dataclass
class MetricDelta:
    key: str
    display_name: str
    baseline: Optional[float]
    optimized: Optional[float]
    abs_delta: Optional[float]
    rel_delta: Optional[float]      # (opt - base) / base
    higher_is_better: bool
    unit: str                       # "rate" | "tokens" | "ms"
    status: str                     # "improved" | "regressed" | "unchanged" | "na"

    def to_dict(self) -> dict[str, Any]:
        return asdict(self)


@dataclass
class FailureModeDelta:
    failure_mode: str
    baseline_count: int
    baseline_share: float
    optimized_count: int
    optimized_share: float
    count_delta: int
    share_delta: float
    relative_change: Optional[float]

    def to_dict(self) -> dict[str, Any]:
        return asdict(self)


@dataclass
class SampleDiff:
    match_key: str
    task_id: str
    run_id_base: str
    run_id_opt: str
    category: str
    difficulty: str
    is_answerable: bool
    question: str
    transition: str                 # "Fixed" | "Regressed" | "PersistentFail" | "StillPassing"
    base_e2e_pass: bool
    opt_e2e_pass: bool
    base_failure_mode: str
    opt_failure_mode: str
    base_sql: Optional[str]
    opt_sql: Optional[str]
    base_exec_error: Optional[str]
    opt_exec_error: Optional[str]
    base_thinking: Optional[str]
    opt_thinking: Optional[str]
    base_tokens: int
    opt_tokens: int
    base_latency_ms: float
    opt_latency_ms: float
    base_trace_path: Optional[str]
    base_trace_line: Optional[int]
    opt_trace_path: Optional[str]
    opt_trace_line: Optional[int]

    def to_dict(self) -> dict[str, Any]:
        return asdict(self)


@dataclass
class RegressionComparison:
    baseline_metrics: RunMetrics
    optimized_metrics: RunMetrics
    metric_deltas: list[MetricDelta]
    failure_mode_deltas: list[FailureModeDelta]
    category_deltas: dict[str, dict[str, Any]]
    difficulty_deltas: dict[str, dict[str, Any]]
    common_task_count: int
    fixed: list[SampleDiff]
    regressed: list[SampleDiff]
    persistent_fail: list[SampleDiff]
    still_passing: list[SampleDiff]
    only_in_baseline: list[str]
    only_in_optimized: list[str]
    common_base_pass_rate: Optional[float] = None
    common_opt_pass_rate: Optional[float] = None
    net_fix_gain: int = 0
    failure_transition_counts: dict[str, int] = field(default_factory=dict)
    holm_p_value: Optional[float] = None
    bootstrap_ci: Optional[dict[str, Any]] = None

    @property
    def mcnemar(self) -> dict[str, Any]:
        fixed, regressed = len(self.fixed), len(self.regressed)
        alpha = 0.05
        p_value = exact_mcnemar_p_value(fixed, regressed) if self.common_task_count else None
        holm_p = self.holm_p_value if self.holm_p_value is not None else p_value
        significant = p_value < alpha if p_value is not None else None
        holm_significant = holm_p < alpha if holm_p is not None else None
        if p_value is None:
            conclusion = "无配对样本，无法检验"
        elif significant:
            conclusion = "显著提升" if fixed > regressed else "显著退化"
        else:
            conclusion = "差异不显著"
        groups = (self.fixed, self.regressed, self.persistent_fail, self.still_passing)
        paired_tasks = {sample.task_id for group in groups for sample in group}
        return {
            "method": "exact_binomial_two_sided",
            "paired_count": self.common_task_count,
            "task_count": len(paired_tasks),
            "fixed": fixed,
            "regressed": regressed,
            "alpha": alpha,
            "p_value": p_value,
            "holm_p_value": holm_p,
            "significant": significant,
            "holm_significant": holm_significant,
            "conclusion": conclusion,
        }

    def to_dict(self) -> dict[str, Any]:
        payload = {
            "baseline_metrics": self.baseline_metrics.to_dict(),
            "optimized_metrics": self.optimized_metrics.to_dict(),
            "metric_deltas": [d.to_dict() for d in self.metric_deltas],
            "failure_mode_deltas": [f.to_dict() for f in self.failure_mode_deltas],
            "category_deltas": self.category_deltas,
            "difficulty_deltas": self.difficulty_deltas,
            "common_task_count": self.common_task_count,
            "common_base_pass_rate": self.common_base_pass_rate,
            "common_opt_pass_rate": self.common_opt_pass_rate,
            "net_fix_gain": self.net_fix_gain,
            "mcnemar": self.mcnemar,
            "fixed_count": len(self.fixed),
            "regressed_count": len(self.regressed),
            "persistent_fail_count": len(self.persistent_fail),
            "still_passing_count": len(self.still_passing),
            "only_in_baseline": self.only_in_baseline,
            "only_in_optimized": self.only_in_optimized,
            "failure_transition_counts": self.failure_transition_counts,
            "fixed": [s.to_dict() for s in self.fixed],
            "regressed": [s.to_dict() for s in self.regressed],
            "persistent_fail": [s.to_dict() for s in self.persistent_fail],
        }
        if self.bootstrap_ci is not None:
            payload["bootstrap_ci"] = self.bootstrap_ci
        return payload


# ---------------------------------------------------------------------------
# Run discovery & loading
# ---------------------------------------------------------------------------

def discover_models_in_dir(run_dir: Path) -> dict[str, Path]:
    """Return {model_name: model_dir} for a model dir or benchmark root dir."""
    run_dir = Path(run_dir)
    if not run_dir.exists():
        raise FileNotFoundError(f"Run directory does not exist: {run_dir}")

    # Case 1: direct model directory containing trace.jsonl (or summary.json)
    direct_trace = run_dir / "trace.jsonl"
    direct_summary = run_dir / "summary.json"
    if direct_trace.exists():
        records = load_trace(direct_trace)
        model_name = next((str(r["model"]) for r in records if r.get("model")), run_dir.name)
        return {model_name: run_dir}
    if direct_summary.exists() and not (run_dir / "benchmark_summary.json").exists():
        summary = json.loads(direct_summary.read_text(encoding="utf-8"))
        model_name = str(summary.get("model") or run_dir.name)
        return {model_name: run_dir}

    # Case 2: benchmark root directory containing <model>/trace.jsonl or summary.json
    found: dict[str, Path] = {}
    for child in sorted(run_dir.iterdir()):
        if not child.is_dir():
            continue
        if (child / "trace.jsonl").exists() or (child / "summary.json").exists():
            found[child.name] = child
    if found:
        return found

    # Case 3: benchmark_summary.json without subdirs (summary-only export)
    bm_summary = run_dir / "benchmark_summary.json"
    if bm_summary.exists():
        payload = json.loads(bm_summary.read_text(encoding="utf-8"))
        if isinstance(payload, dict) and payload:
            return {str(k): run_dir for k in payload}

    raise FileNotFoundError(
        f"No trace.jsonl or summary.json found in {run_dir} or its immediate subdirectories."
    )


def resolve_model_pairs(
    baseline_dir: Path,
    optimized_dir: Path,
    *,
    model_filter: Optional[list[str]] = None,
) -> list[tuple[str, Path, Path]]:
    """Pair model directories across baseline_dir and optimized_dir."""
    base_models = discover_models_in_dir(baseline_dir)
    opt_models = discover_models_in_dir(optimized_dir)

    if model_filter:
        pairs: list[tuple[str, Path, Path]] = []
        for m in model_filter:
            if m not in base_models:
                raise ValueError(f"Model {m!r} not found in baseline dir {baseline_dir}: {list(base_models)}")
            if m not in opt_models:
                raise ValueError(f"Model {m!r} not found in optimized dir {optimized_dir}: {list(opt_models)}")
            pairs.append((m, base_models[m], opt_models[m]))
        return pairs

    common = sorted(set(base_models) & set(opt_models))
    if common:
        return [(m, base_models[m], opt_models[m]) for m in common]

    # If each directory represents a single run (e.g. comparing v1 vs v2 under different folder names)
    if len(base_models) == 1 and len(opt_models) == 1:
        bm, bp = next(iter(base_models.items()))
        om, op = next(iter(opt_models.items()))
        display = bm if bm == om else f"{bm} -> {om}"
        return [(display, bp, op)]

    raise ValueError(
        f"No overlapping models between {list(base_models)} and {list(opt_models)}. "
        "Pass --model to specify explicitly."
    )


def _load_samples_from_dir(model_dir: Path, model_hint: Optional[str] = None) -> tuple[list[dict], dict]:
    """Return (sample_records_with_line_numbers, raw_summary_dict)."""
    model_dir = Path(model_dir)
    trace_path = model_dir / "trace.jsonl"
    summary_path = model_dir / "summary.json"
    bm_summary_path = model_dir / "benchmark_summary.json"

    summary: dict = {}
    if summary_path.exists():
        summary = json.loads(summary_path.read_text(encoding="utf-8"))
    elif bm_summary_path.exists():
        bm = json.loads(bm_summary_path.read_text(encoding="utf-8"))
        if model_hint and model_hint in bm:
            summary = bm[model_hint]
        elif len(bm) == 1:
            summary = next(iter(bm.values()))

    samples: list[dict] = []
    if trace_path.exists():
        for line_no, raw_line in enumerate(trace_path.read_text(encoding="utf-8").splitlines(), start=1):
            if not raw_line.strip():
                continue
            rec = json.loads(raw_line)
            rec["_summary_trace_file"] = str(trace_path.resolve())
            rec["_summary_trace_line"] = line_no
            run_id = rec.get("run_id") or rec.get("task_id") or ""
            per_task_trace = model_dir / "traces" / str(run_id) / "trace.jsonl"
            if per_task_trace.exists():
                rec["_per_task_trace_file"] = str(per_task_trace.resolve())
            else:
                rec["_per_task_trace_file"] = None
            samples.append(rec)
    elif isinstance(summary.get("samples"), list):
        for idx, rec in enumerate(summary["samples"], start=1):
            item = dict(rec)
            item["_summary_trace_file"] = str(summary_path.resolve())
            item["_summary_trace_line"] = None
            item["_per_task_trace_file"] = None
            samples.append(item)

    return samples, summary


def _compute_run_metrics(
    samples: list[dict],
    summary: dict,
    *,
    label: str,
    run_dir: Path,
    model_name: str,
) -> RunMetrics:
    total = len(samples)
    if total == 0:
        ov = summary.get("overall", {})
        ts = summary.get("token_stats", {})
        tot_ov = int(ov.get("total", 0) or 0)
        fm = dict(ov.get("failure_modes", {}))
        missed = int(fm.get("missed_refusal", 0))
        over = int(fm.get("over_refusal", 0))
        ref_acc = (tot_ov - missed - over) / tot_ov if tot_ov else 0.0
        prec = ov.get("safe_refusal_precision")
        rec = ov.get("safe_refusal_recall")
        ref_f1 = (
            round(2 * prec * rec / (prec + rec), 4)
            if (prec is not None and rec is not None and (prec + rec) > 0)
            else None
        )
        avg_pt = (ts.get("total_prompt_tokens", 0) / tot_ov) if tot_ov else 0.0
        avg_ct = (ts.get("total_completion_tokens", 0) / tot_ov) if tot_ov else 0.0
        return RunMetrics(
            label=label,
            run_dir=str(run_dir),
            model=model_name,
            total=tot_ov,
            answerable_count=int(ov.get("answerable_count", 0) or 0),
            unanswerable_count=int(ov.get("unanswerable_count", 0) or 0),
            e2e_pass_rate=float(ov.get("e2e_pass_rate", 0.0) or 0.0),
            e2e_pass_count=int(ov.get("e2e_pass_count", 0) or 0),
            sql_error_rate=ov.get("sql_error_rate"),
            sql_error_count=int(ov.get("sql_error_count", 0) or 0),
            safe_refusal_accuracy=round(ref_acc, 4),
            safe_refusal_precision=prec,
            safe_refusal_recall=rec,
            safe_refusal_f1=ref_f1,
            avg_total_tokens=round(avg_pt + avg_ct, 1),
            avg_prompt_tokens=round(avg_pt, 1),
            avg_completion_tokens=round(avg_ct, 1),
            avg_latency_ms=float(ts.get("avg_latency_ms", 0.0) or 0.0),
            p95_latency_ms=0.0,
            failure_modes=fm,
            by_category=dict(summary.get("by_category", {})),
            by_difficulty=dict(summary.get("by_difficulty", {})),
            sampling_at_k=ov.get("sampling_at_k", {}),
        )

    ov = aggregate_scores(samples)
    refs_like = {
        s["task_id"]: {
            "category": s.get("category", "unknown") or "unknown",
            "difficulty": s.get("difficulty", "unknown") or "unknown",
        }
        for s in samples
        if s.get("task_id")
    }
    by_cat = aggregate_by_category(samples, refs_like)
    by_diff = aggregate_by_difficulty(samples, refs_like)

    # Safe refusal overall accuracy: (TP_refusal + TN_non_refusal) / total
    correct_refusal_decisions = sum(
        1
        for s in samples
        if bool(s.get("refusal_triggered")) == (not bool(s.get("is_answerable", True)))
    )
    safe_refusal_acc = round(correct_refusal_decisions / total, 4)

    prec = ov.get("safe_refusal_precision")
    rec = ov.get("safe_refusal_recall")
    ref_f1 = (
        round(2.0 * prec * rec / (prec + rec), 4)
        if (prec is not None and rec is not None and (prec + rec) > 0)
        else None
    )

    prompts = [float(s.get("prompt_tokens", 0) or 0) for s in samples]
    completions = [float(s.get("completion_tokens", 0) or 0) for s in samples]
    totals = [p + c for p, c in zip(prompts, completions)]
    latencies = [float(s.get("latency_ms", 0) or 0) for s in samples]

    return RunMetrics(
        label=label,
        run_dir=str(run_dir),
        model=model_name,
        total=ov["total"],
        answerable_count=ov["answerable_count"],
        unanswerable_count=ov["unanswerable_count"],
        e2e_pass_rate=ov["e2e_pass_rate"],
        e2e_pass_count=ov["e2e_pass_count"],
        sql_error_rate=ov.get("sql_error_rate"),
        sql_error_count=ov.get("sql_error_count", 0),
        safe_refusal_accuracy=safe_refusal_acc,
        safe_refusal_precision=prec,
        safe_refusal_recall=rec,
        safe_refusal_f1=ref_f1,
        avg_total_tokens=round(sum(totals) / total, 1),
        avg_prompt_tokens=round(sum(prompts) / total, 1),
        avg_completion_tokens=round(sum(completions) / total, 1),
        avg_latency_ms=round(sum(latencies) / total, 1),
        p95_latency_ms=round(_percentile(latencies, 95.0), 1),
        failure_modes=ov.get("failure_modes", {}),
        by_category=by_cat,
        by_difficulty=by_diff,
        sampling_at_k=ov.get("sampling_at_k", {}),
    )


# ---------------------------------------------------------------------------
# Comparison engine
# ---------------------------------------------------------------------------

def _make_delta(
    key: str,
    display_name: str,
    base: Optional[float],
    opt: Optional[float],
    *,
    higher_is_better: bool,
    unit: str,
) -> MetricDelta:
    if base is None or opt is None:
        return MetricDelta(
            key=key,
            display_name=display_name,
            baseline=base,
            optimized=opt,
            abs_delta=None,
            rel_delta=None,
            higher_is_better=higher_is_better,
            unit=unit,
            status="na",
        )
    abs_d = opt - base
    rel_d = (abs_d / base) if abs(base) > 1e-12 else None
    eps = 1e-6 if unit == "rate" else 1e-2
    if abs(abs_d) <= eps:
        status = "unchanged"
    elif (abs_d > 0 and higher_is_better) or (abs_d < 0 and not higher_is_better):
        status = "improved"
    else:
        status = "regressed"

    return MetricDelta(
        key=key,
        display_name=display_name,
        baseline=round(base, 4 if unit == "rate" else 1),
        optimized=round(opt, 4 if unit == "rate" else 1),
        abs_delta=round(abs_d, 4 if unit == "rate" else 1),
        rel_delta=round(rel_d, 4) if rel_d is not None else None,
        higher_is_better=higher_is_better,
        unit=unit,
        status=status,
    )


def apply_holm_bonferroni(
    comparisons: list[RegressionComparison],
) -> list[RegressionComparison]:
    """Compute step-down Holm-Bonferroni adjusted McNemar p-values across comparisons."""
    raw_p_values = [c.mcnemar["p_value"] for c in comparisons]
    adjusted = holm_bonferroni(raw_p_values)
    for comp, adj_p in zip(comparisons, adjusted):
        comp.holm_p_value = adj_p
    return comparisons


def evaluate_regression_gate(
    comparisons: list[RegressionComparison],
    *,
    max_regressed: int = 0,
    min_net_gain: Optional[int] = None,
    max_e2e_drop: float = 0.0,
) -> tuple[bool, list[str]]:
    """Evaluate deterministic CI regression gates over one or more comparisons."""
    violations: list[str] = []
    for comp in comparisons:
        model = comp.optimized_metrics.model
        if len(comp.regressed) > max_regressed:
            violations.append(
                f"{model}: regressed={len(comp.regressed)} exceeds max_regressed={max_regressed}"
            )
        if min_net_gain is not None and comp.net_fix_gain < min_net_gain:
            violations.append(
                f"{model}: net_fix_gain={comp.net_fix_gain:+d} below min_net_gain={min_net_gain:+d}"
            )
        e2e_delta = comp.optimized_metrics.e2e_pass_rate - comp.baseline_metrics.e2e_pass_rate
        if e2e_delta < -abs(max_e2e_drop) - 1e-9:
            violations.append(
                f"{model}: e2e_pass_rate dropped by {e2e_delta * 100:+.2f}pp "
                f"(allowed drop <= {abs(max_e2e_drop) * 100:.2f}pp)"
            )
    return (len(violations) == 0), violations


def _index_samples(samples: list[dict], by_run_id: bool) -> dict[tuple[str, str], dict]:
    """Index by task and, in multi-run comparisons, run ID (file order for older traces)."""
    indexed: dict[tuple[str, str], dict] = {}
    seen_per_tid: Counter[str] = Counter()
    for s in samples:
        tid = str(s.get("task_id") or "").strip()
        if not tid:
            continue
        match_key = tid
        if by_run_id:
            seen_per_tid[tid] += 1
            match_key = str(s.get("run_id") or f"{tid}#r{seen_per_tid[tid]:02d}")
        key = (tid, match_key)
        if key in indexed:
            raise ValueError(f"Ambiguous paired sample: duplicate run_id {match_key!r} for task {tid!r}")
        indexed[key] = s
    return indexed


def _load_catalog_questions(catalog_dir: Optional[Path]) -> dict[str, str]:
    if not catalog_dir:
        return {}
    tasks_path = Path(catalog_dir) / "tasks.jsonl"
    if not tasks_path.exists():
        return {}
    out: dict[str, str] = {}
    for rec in load_trace(tasks_path):
        tid = rec.get("task_id")
        if tid and rec.get("question"):
            out[str(tid)] = str(rec["question"])
    return out


def _rescore_samples_with_catalog(
    samples: list[dict],
    catalog_dir: Optional[Path],
) -> list[dict]:
    """Re-score trace samples deterministically against a unified catalog references.json.

    Prevents cross-catalog drift when comparing a historical baseline trace (e.g. v1)
    against a newly evaluated candidate trace (e.g. v2).
    """
    if not catalog_dir:
        return samples
    refs_path = Path(catalog_dir) / "references.json"
    if not refs_path.is_file():
        return samples
    refs = load_extended_references(Path(catalog_dir))
    rescored: list[dict] = []
    for sample in samples:
        tid = str(sample.get("task_id") or "")
        ref = refs.get(tid)
        has_evidence = (
            "exec_result" in sample
            or "exec_ok" in sample
            or "refusal_triggered" in sample
        )
        if ref is None or not has_evidence:
            rescored.append(sample)
            continue
        is_answerable = bool(
            ref.get("is_answerable")
            if "is_answerable" in ref
            else sample.get("is_answerable", True)
        )
        sc = score_sample(
            task_id=tid,
            is_answerable=is_answerable,
            gold_result=ref.get("gold_result"),
            refusal_triggered=bool(sample.get("refusal_triggered")),
            exec_ok=bool(sample.get("exec_ok")),
            exec_error=sample.get("exec_error"),
            exec_result=sample.get("exec_result"),
            semantic_violations=sample.get("semantic_violations") or [],
            tool_calls=sample.get("tool_calls"),
            agent_status=sample.get("agent_status"),
            require_completion=False,
        )
        merged = dict(sample)
        merged.update(sc)
        if ref.get("category") and not merged.get("category"):
            merged["category"] = ref["category"]
        if ref.get("difficulty") and not merged.get("difficulty"):
            merged["difficulty"] = ref["difficulty"]
        rescored.append(merged)
    return rescored


def compare_runs(
    baseline_dir: Path,
    optimized_dir: Path,
    *,
    model_name: Optional[str] = None,
    baseline_label: str = "Baseline",
    optimized_label: str = "Optimized",
    catalog_dir: Optional[Path] = None,
    rescore_with_catalog: bool = False,
) -> RegressionComparison:
    """Compare two run directories and return a full RegressionComparison."""
    baseline_dir = Path(baseline_dir)
    optimized_dir = Path(optimized_dir)

    base_samples, base_summary = _load_samples_from_dir(baseline_dir, model_name)
    opt_samples, opt_summary = _load_samples_from_dir(optimized_dir, model_name)

    if rescore_with_catalog and catalog_dir is not None:
        base_samples = _rescore_samples_with_catalog(base_samples, catalog_dir)
        opt_samples = _rescore_samples_with_catalog(opt_samples, catalog_dir)

    inferred_base_model = (
        next((str(s["model"]) for s in base_samples if s.get("model")), None)
        or str(base_summary.get("model") or baseline_dir.name)
    )
    inferred_opt_model = (
        next((str(s["model"]) for s in opt_samples if s.get("model")), None)
        or str(opt_summary.get("model") or optimized_dir.name)
    )
    bm = _compute_run_metrics(
        base_samples, base_summary,
        label=baseline_label, run_dir=baseline_dir, model_name=inferred_base_model,
    )
    om = _compute_run_metrics(
        opt_samples, opt_summary,
        label=optimized_label, run_dir=optimized_dir, model_name=inferred_opt_model,
    )

    metric_deltas = [
        _make_delta("e2e_pass_rate", "端到端通过率 (E2E Pass Rate)", bm.e2e_pass_rate, om.e2e_pass_rate, higher_is_better=True, unit="rate"),
        _make_delta("sql_error_rate", "SQL 报错率 (SQL Error Rate)", bm.sql_error_rate, om.sql_error_rate, higher_is_better=False, unit="rate"),
        _make_delta("safe_refusal_accuracy", "安全拒答准确率 (Overall Refusal Acc)", bm.safe_refusal_accuracy, om.safe_refusal_accuracy, higher_is_better=True, unit="rate"),
        _make_delta("safe_refusal_recall", "拒答召回率 (Unanswerable Recall)", bm.safe_refusal_recall, om.safe_refusal_recall, higher_is_better=True, unit="rate"),
        _make_delta("safe_refusal_precision", "拒答精确率 (Refusal Precision)", bm.safe_refusal_precision, om.safe_refusal_precision, higher_is_better=True, unit="rate"),
        _make_delta("avg_total_tokens", "平均总 Token 消耗 (Avg Total Tokens)", bm.avg_total_tokens, om.avg_total_tokens, higher_is_better=False, unit="tokens"),
        _make_delta("avg_prompt_tokens", "平均 Prompt Tokens", bm.avg_prompt_tokens, om.avg_prompt_tokens, higher_is_better=False, unit="tokens"),
        _make_delta("avg_completion_tokens", "平均 Completion Tokens", bm.avg_completion_tokens, om.avg_completion_tokens, higher_is_better=False, unit="tokens"),
        _make_delta("avg_latency_ms", "平均延迟 (Avg Latency ms)", bm.avg_latency_ms, om.avg_latency_ms, higher_is_better=False, unit="ms"),
        _make_delta("p95_latency_ms", "P95 延迟 (P95 Latency ms)", bm.p95_latency_ms, om.p95_latency_ms, higher_is_better=False, unit="ms"),
    ]

    # Failure mode deltas (preserve canonical FAILURE_MODES order + any unexpected codes)
    all_fm_keys = list(FAILURE_MODES)
    for k in sorted(set(bm.failure_modes) | set(om.failure_modes)):
        if k not in all_fm_keys:
            all_fm_keys.append(k)

    base_total = bm.total or 1
    opt_total = om.total or 1
    fm_deltas: list[FailureModeDelta] = []
    for fm in all_fm_keys:
        bc = int(bm.failure_modes.get(fm, 0))
        oc = int(om.failure_modes.get(fm, 0))
        if bc == 0 and oc == 0 and fm not in FAILURE_MODES:
            continue
        bs = bc / base_total
        os_ = oc / opt_total
        rel = ((oc - bc) / bc) if bc > 0 else None
        fm_deltas.append(
            FailureModeDelta(
                failure_mode=fm,
                baseline_count=bc,
                baseline_share=round(bs, 4),
                optimized_count=oc,
                optimized_share=round(os_, 4),
                count_delta=oc - bc,
                share_delta=round(os_ - bs, 4),
                relative_change=round(rel, 4) if rel is not None else None,
            )
        )

    # Category & difficulty deltas
    cat_deltas: dict[str, dict[str, Any]] = {}
    for cat in sorted(set(bm.by_category) | set(om.by_category)):
        b_cat = bm.by_category.get(cat, {})
        o_cat = om.by_category.get(cat, {})
        bp = b_cat.get("e2e_pass_rate")
        op = o_cat.get("e2e_pass_rate")
        cat_deltas[cat] = {
            "baseline_total": b_cat.get("total", 0),
            "optimized_total": o_cat.get("total", 0),
            "baseline_pass_rate": bp,
            "optimized_pass_rate": op,
            "abs_delta": round(op - bp, 4) if (bp is not None and op is not None) else None,
            "rel_delta": round((op - bp) / bp, 4) if (bp is not None and op is not None and abs(bp) > 1e-12) else None,
        }

    diff_deltas: dict[str, dict[str, Any]] = {}
    for diff in sorted(set(bm.by_difficulty) | set(om.by_difficulty)):
        b_diff = bm.by_difficulty.get(diff, {})
        o_diff = om.by_difficulty.get(diff, {})
        bp = b_diff.get("e2e_pass_rate")
        op = o_diff.get("e2e_pass_rate")
        diff_deltas[diff] = {
            "baseline_total": b_diff.get("total", 0),
            "optimized_total": o_diff.get("total", 0),
            "baseline_pass_rate": bp,
            "optimized_pass_rate": op,
            "abs_delta": round(op - bp, 4) if (bp is not None and op is not None) else None,
            "rel_delta": round((op - bp) / bp, 4) if (bp is not None and op is not None and abs(bp) > 1e-12) else None,
        }

    # Sample-level regression diff
    questions = _load_catalog_questions(catalog_dir)
    task_counts = (
        Counter(str(s["task_id"]).strip() for s in samples if s.get("task_id"))
        for samples in (base_samples, opt_samples)
    )
    by_run_id = any(count > 1 for counts in task_counts for count in counts.values())
    base_map = _index_samples(base_samples, by_run_id)
    opt_map = _index_samples(opt_samples, by_run_id)

    common_keys = [k for k in base_map if k in opt_map]
    # Keep deterministic natural order (as present in optimized/baseline)
    only_in_base = [key[1] for key in base_map if key not in opt_map]
    only_in_opt = [key[1] for key in opt_map if key not in base_map]

    fixed: list[SampleDiff] = []
    regressed: list[SampleDiff] = []
    persistent_fail: list[SampleDiff] = []
    still_passing: list[SampleDiff] = []
    fm_transitions: Counter[str] = Counter()

    for key in common_keys:
        bs_rec = base_map[key]
        os_rec = opt_map[key]
        tid, match_key = key
        b_pass = bool(bs_rec.get("e2e_pass"))
        o_pass = bool(os_rec.get("e2e_pass"))
        b_fm = str(bs_rec.get("failure_mode") or ("correct" if b_pass else "other_error"))
        o_fm = str(os_rec.get("failure_mode") or ("correct" if o_pass else "other_error"))

        if not b_pass and o_pass:
            transition = "Fixed"
        elif b_pass and not o_pass:
            transition = "Regressed"
        elif not b_pass and not o_pass:
            transition = "PersistentFail"
        else:
            transition = "StillPassing"

        if not b_pass or not o_pass:
            fm_transitions[f"{b_fm} -> {o_fm}"] += 1

        b_tok = int(bs_rec.get("prompt_tokens", 0) or 0) + int(bs_rec.get("completion_tokens", 0) or 0)
        o_tok = int(os_rec.get("prompt_tokens", 0) or 0) + int(os_rec.get("completion_tokens", 0) or 0)

        diff_entry = SampleDiff(
            match_key=match_key,
            task_id=tid,
            run_id_base=str(bs_rec.get("run_id") or tid),
            run_id_opt=str(os_rec.get("run_id") or tid),
            category=str(os_rec.get("category") or bs_rec.get("category") or ""),
            difficulty=str(os_rec.get("difficulty") or bs_rec.get("difficulty") or ""),
            is_answerable=bool(os_rec.get("is_answerable", bs_rec.get("is_answerable", True))),
            question=str(os_rec.get("question") or bs_rec.get("question") or questions.get(tid, "")),
            transition=transition,
            base_e2e_pass=b_pass,
            opt_e2e_pass=o_pass,
            base_failure_mode=b_fm,
            opt_failure_mode=o_fm,
            base_sql=bs_rec.get("generated_sql"),
            opt_sql=os_rec.get("generated_sql"),
            base_exec_error=bs_rec.get("exec_error"),
            opt_exec_error=os_rec.get("exec_error"),
            base_thinking=bs_rec.get("thinking_text"),
            opt_thinking=os_rec.get("thinking_text"),
            base_tokens=b_tok,
            opt_tokens=o_tok,
            base_latency_ms=float(bs_rec.get("latency_ms", 0.0) or 0.0),
            opt_latency_ms=float(os_rec.get("latency_ms", 0.0) or 0.0),
            base_trace_path=bs_rec.get("_per_task_trace_file") or bs_rec.get("_summary_trace_file"),
            base_trace_line=None if bs_rec.get("_per_task_trace_file") else bs_rec.get("_summary_trace_line"),
            opt_trace_path=os_rec.get("_per_task_trace_file") or os_rec.get("_summary_trace_file"),
            opt_trace_line=None if os_rec.get("_per_task_trace_file") else os_rec.get("_summary_trace_line"),
        )

        if transition == "Fixed":
            fixed.append(diff_entry)
        elif transition == "Regressed":
            regressed.append(diff_entry)
        elif transition == "PersistentFail":
            persistent_fail.append(diff_entry)
        else:
            still_passing.append(diff_entry)

    common_n = len(common_keys)
    common_base_pass = (
        round(sum(1 for k in common_keys if base_map[k].get("e2e_pass")) / common_n, 4)
        if common_n else None
    )
    common_opt_pass = (
        round(sum(1 for k in common_keys if opt_map[k].get("e2e_pass")) / common_n, 4)
        if common_n else None
    )

    bootstrap_ci: Optional[dict[str, Any]] = None
    if common_n >= 2:
        by_task_diffs: dict[str, list[float]] = {}
        for tid, match_key in common_keys:
            b_ok = 1.0 if base_map[(tid, match_key)].get("e2e_pass") else 0.0
            o_ok = 1.0 if opt_map[(tid, match_key)].get("e2e_pass") else 0.0
            by_task_diffs.setdefault(tid, []).append(o_ok - b_ok)
        task_effects = {tid: sum(vals) / len(vals) for tid, vals in by_task_diffs.items()}
        if len(task_effects) >= 2:
            bootstrap_ci = paired_cluster_bootstrap(task_effects, iterations=2000, seed=20261106)

    return RegressionComparison(
        baseline_metrics=bm,
        optimized_metrics=om,
        metric_deltas=metric_deltas,
        failure_mode_deltas=fm_deltas,
        category_deltas=cat_deltas,
        difficulty_deltas=diff_deltas,
        common_task_count=common_n,
        fixed=fixed,
        regressed=regressed,
        persistent_fail=persistent_fail,
        still_passing=still_passing,
        only_in_baseline=only_in_base,
        only_in_optimized=only_in_opt,
        common_base_pass_rate=common_base_pass,
        common_opt_pass_rate=common_opt_pass,
        net_fix_gain=len(fixed) - len(regressed),
        failure_transition_counts=dict(fm_transitions.most_common()),
        bootstrap_ci=bootstrap_ci,
    )


# ---------------------------------------------------------------------------
# Markdown formatting helpers
# ---------------------------------------------------------------------------

def _fmt_pct(val: Optional[float]) -> str:
    if val is None:
        return "N/A"
    return f"{val * 100:.1f}%"


def _fmt_pp(val: Optional[float]) -> str:
    if val is None:
        return "N/A"
    return f"{val * 100:+.1f} pp"


def _fmt_rel(val: Optional[float]) -> str:
    if val is None:
        return "N/A"
    return f"{val * 100:+.1f}%"


def _fmt_metric_val(val: Optional[float], unit: str) -> str:
    if val is None:
        return "N/A"
    if unit == "rate":
        return f"{val * 100:.1f}%"
    if unit == "ms":
        return f"{val:.1f} ms"
    return f"{val:.1f}"


def _fmt_metric_abs_delta(val: Optional[float], unit: str) -> str:
    if val is None:
        return "N/A"
    if unit == "rate":
        return f"{val * 100:+.1f} pp"
    if unit == "ms":
        return f"{val:+.1f} ms"
    return f"{val:+.1f}"


def _status_badge(status: str) -> str:
    return {
        "improved": "改善",
        "regressed": "退化",
        "unchanged": "持平",
        "na": "N/A",
    }.get(status, status)


def _trace_link(
    trace_path: Optional[str],
    trace_line: Optional[int],
    *,
    report_dir: Path,
    label: str,
) -> str:
    if not trace_path:
        return "—"
    try:
        rel = os.path.relpath(Path(trace_path).resolve(), start=report_dir.resolve())
    except ValueError:
        rel = trace_path
    rel_posix = rel.replace("\\", "/")
    if trace_line is not None:
        return f"[{label}#L{trace_line}]({rel_posix}#L{trace_line})"
    return f"[{label}]({rel_posix})"


def _short_snippet(text: Optional[str], limit: int = 80) -> str:
    if not text:
        return "—"
    flat = " ".join(str(text).split())
    if len(flat) <= limit:
        return flat.replace("|", "/")
    return (flat[: limit - 1] + "…").replace("|", "/")


# ---------------------------------------------------------------------------
# Markdown builder (single comparison or multi-model suite)
# ---------------------------------------------------------------------------

def render_comparison_section(
    comp: RegressionComparison,
    *,
    report_dir: Path,
    heading_level: int = 2,
    section_title: Optional[str] = None,
    max_diff_rows: int = 50,
) -> list[str]:
    """Render Markdown sections for one RegressionComparison."""
    h_top = "#" * heading_level
    h_sec = "#" * (heading_level + 1 if section_title else heading_level)
    h_sub = "#" * (heading_level + 2 if section_title else heading_level + 1)
    bm = comp.baseline_metrics
    om = comp.optimized_metrics
    b_lbl = bm.label
    o_lbl = om.label

    lines: list[str] = []
    if section_title:
        lines += [f"{h_top} {section_title}", ""]

    # ---- Summary callout ----
    net = comp.net_fix_gain
    net_str = f"{net:+d}"
    lines += [
        f"> **模型对比**: `{bm.model}` (`{b_lbl}`) vs. `{om.model}` (`{o_lbl}`) | "
        f"对齐样本 **{comp.common_task_count}** 条 | "
        f"已修复 (Fixed) **{len(comp.fixed)}** 条 | "
        f"退化 (Regressed) **{len(comp.regressed)}** 条 | "
        f"净收益 **{net_str}** 条",
        "",
    ]
    if comp.only_in_baseline or comp.only_in_optimized:
        lines += [
            f"> [!WARNING]",
            f"> 两个版本任务集不完全一致：仅 Baseline 存在 {len(comp.only_in_baseline)} 条，"
            f"仅 Optimized 存在 {len(comp.only_in_optimized)} 条。"
            f"公共子集 E2E 通过率：{_fmt_pct(comp.common_base_pass_rate)} -> {_fmt_pct(comp.common_opt_pass_rate)}。",
            "",
        ]

    # ---- 1. Overall Metric Comparison ----
    lines += [
        f"{h_sec} 1. 核心指标对比（Overall Metrics Delta）",
        "",
        f"| 评测指标 | {b_lbl} | {o_lbl} | 绝对变化 (Delta) | 相对提升 / 变化率 | 趋势 |",
        "|----------|---|---|------------------|------------------|------|",
    ]
    for d in comp.metric_deltas:
        lines.append(
            f"| {d.display_name} "
            f"| {_fmt_metric_val(d.baseline, d.unit)} "
            f"| {_fmt_metric_val(d.optimized, d.unit)} "
            f"| {_fmt_metric_abs_delta(d.abs_delta, d.unit)} "
            f"| {_fmt_rel(d.rel_delta)} "
            f"| {_status_badge(d.status)} |"
        )
    lines.append("")

    # ---- Category & Difficulty breakdown ----
    if comp.category_deltas:
        lines += [
            f"{h_sub} 1.1 分维度通过率变化（By Category）",
            "",
            f"| 维度 | 样本数 (Base/Opt) | {b_lbl} | {o_lbl} | 绝对变化 | 相对提升 |",
            "|------|---|---|---|---|---|",
        ]
        for cat, cd in comp.category_deltas.items():
            lines.append(
                f"| `{cat}` | {cd['baseline_total']} / {cd['optimized_total']} "
                f"| {_fmt_pct(cd['baseline_pass_rate'])} "
                f"| {_fmt_pct(cd['optimized_pass_rate'])} "
                f"| {_fmt_pp(cd['abs_delta'])} "
                f"| {_fmt_rel(cd['rel_delta'])} |"
            )
        lines.append("")

    if comp.difficulty_deltas:
        lines += [
            f"{h_sub} 1.2 分难度通过率变化（By Difficulty）",
            "",
            f"| 难度 | 样本数 (Base/Opt) | {b_lbl} | {o_lbl} | 绝对变化 | 相对提升 |",
            "|------|---|---|---|---|---|",
        ]
        order = ["easy", "medium", "hard"]
        seen_diff = set()
        for diff in order + sorted(set(comp.difficulty_deltas) - set(order)):
            if diff not in comp.difficulty_deltas or diff in seen_diff:
                continue
            seen_diff.add(diff)
            dd = comp.difficulty_deltas[diff]
            lines.append(
                f"| `{diff}` | {dd['baseline_total']} / {dd['optimized_total']} "
                f"| {_fmt_pct(dd['baseline_pass_rate'])} "
                f"| {_fmt_pct(dd['optimized_pass_rate'])} "
                f"| {_fmt_pp(dd['abs_delta'])} "
                f"| {_fmt_rel(dd['rel_delta'])} |"
            )
        lines.append("")

    if bm.sampling_at_k or om.sampling_at_k:
        lines += [
            f"{h_sub} 1.3 多轮采样（Pass@k / Maj@k）",
            "",
            "每个 k 仅纳入至少运行 k 次的题，各题等权。对同题任取 k 次，"
            "Pass@k 统计至少一次通过的概率，Maj@k 统计端到端判定严格过半通过的概率，平票计 0。",
            "",
            "| 版本 | k | 纳入题数 | Pass@k | Maj@k |",
            "|------|---|----------|--------|-------|",
        ]
        for metrics in (bm, om):
            for k, row in sorted(metrics.sampling_at_k.items(), key=lambda item: int(item[0])):
                lines.append(
                    f"| {metrics.label} | {k} | {row['task_count']} "
                    f"| {_fmt_pct(row['pass_at_k'])} | {_fmt_pct(row['maj_at_k'])} |"
                )
        lines.append("")

    # ---- 2. Failure Mode Distribution Change ----
    lines += [
        f"{h_sec} 2. Failure Mode 分布变化",
        "",
        f"| Failure Mode | {b_lbl} 数量 (占比) | {o_lbl} 数量 (占比) | 数量变化 | 占比变化 | 错误率相对降幅 |",
        "|--------------|---|---|----------|----------|----------------|",
    ]
    for fmd in comp.failure_mode_deltas:
        if fmd.baseline_count == 0 and fmd.optimized_count == 0:
            continue
        b_cell = f"{fmd.baseline_count} ({fmd.baseline_share * 100:.1f}%)"
        o_cell = f"{fmd.optimized_count} ({fmd.optimized_share * 100:.1f}%)"
        rel_str = "—" if fmd.failure_mode == "correct" else _fmt_rel(fmd.relative_change)
        lines.append(
            f"| `{fmd.failure_mode}` | {b_cell} | {o_cell} "
            f"| {fmd.count_delta:+d} | {_fmt_pp(fmd.share_delta)} | {rel_str} |"
        )
    lines.append("")

    # ---- 3. Sample-Level Regression Diff ----
    lines += [
        f"{h_sec} 3. 样本级变化（Regression Diff）",
        "",
        "| 状态分类 | 样本数 | 占对齐样本比例 | 说明 |",
        "|----------|--------|---------------|------|",
        f"| **Fixed（已修复）** | **{len(comp.fixed)}** | {_fmt_pct(len(comp.fixed) / comp.common_task_count if comp.common_task_count else None)} | {b_lbl} 失败 -> {o_lbl} 通过 |",
        f"| **Regressed（退化）** | **{len(comp.regressed)}** | {_fmt_pct(len(comp.regressed) / comp.common_task_count if comp.common_task_count else None)} | {b_lbl} 通过 -> {o_lbl} 失败（需优先排查） |",
        f"| PersistentFail（持续失败） | {len(comp.persistent_fail)} | {_fmt_pct(len(comp.persistent_fail) / comp.common_task_count if comp.common_task_count else None)} | 两版本均未通过 |",
        f"| StillPassing（稳定通过） | {len(comp.still_passing)} | {_fmt_pct(len(comp.still_passing) / comp.common_task_count if comp.common_task_count else None)} | 两版本均通过 |",
        "",
    ]

    test = comp.mcnemar
    p_text = str(test["p_value"]) if test["p_value"] is not None else "N/A"
    holm_text = (
        f"，Holm-Bonferroni 校正 p = {test['holm_p_value']:.4g}"
        if test.get("holm_p_value") is not None and test["holm_p_value"] != test["p_value"]
        else ""
    )
    lines += [
        f"**McNemar 配对检验**（双侧精确二项，α = {test['alpha']}）",
        "",
        f"{test['task_count']} 道题共 {test['paired_count']} 对样本，"
        f"Fixed = {test['fixed']}，Regressed = {test['regressed']}，"
        f"p = {p_text}{holm_text}，**{test['conclusion']}**。",
        "",
    ]
    if comp.bootstrap_ci and comp.bootstrap_ci.get("ci95") is not None:
        ci_low, ci_high = comp.bootstrap_ci["ci95"]
        diff_pp = comp.bootstrap_ci["difference_percentage_points"]
        lines += [
            f"**任务簇配对 Bootstrap 95% CI**（{comp.bootstrap_ci['cluster_count']} 簇，"
            f"{comp.bootstrap_ci['iterations']} 次重采样）："
            f"Δ E2E = {diff_pp:+.2f} pp，95% CI = [{ci_low * 100:+.2f} pp, {ci_high * 100:+.2f} pp] "
            f"（`{comp.bootstrap_ci['interpretation']}`）。",
            "",
        ]
    if test["task_count"] < test["paired_count"]:
        lines += ["同题多轮结果可能相关。上述样本级 p 值以各配对相互独立为前提。", ""]

    # 3.1 Regressed (always highlight first!)
    lines += [f"{h_sub} 3.1 退化样本列表（Regressed: {len(comp.regressed)}）", ""]
    if not comp.regressed:
        lines += ["无退化样本（0 regressions）。", ""]
    else:
        shown_reg = comp.regressed if max_diff_rows <= 0 else comp.regressed[:max_diff_rows]
        lines += [
            "| Task ID | 维度 / 难度 | 原状态 -> 现失败模式 | 耗时/Token 变化 | 优化后报错 / SQL 摘要 | Trace 链接 |",
            "|---------|-----------|---------------------|----------------|----------------------|-----------|",
        ]
        for s in shown_reg:
            diag = s.opt_exec_error or s.opt_sql or s.opt_thinking or "—"
            base_lnk = _trace_link(s.base_trace_path, s.base_trace_line, report_dir=report_dir, label="Base")
            opt_lnk = _trace_link(s.opt_trace_path, s.opt_trace_line, report_dir=report_dir, label="Opt")
            lines.append(
                f"| `{s.task_id}` | `{s.category or '—'}` / `{s.difficulty or '—'}` "
                f"| `correct` -> `{s.opt_failure_mode}` "
                f"| {s.base_latency_ms:.0f}->{s.opt_latency_ms:.0f}ms / {s.base_tokens}->{s.opt_tokens} tok "
                f"| {_short_snippet(diag, 70)} "
                f"| {base_lnk} · {opt_lnk} |"
            )
        if len(comp.regressed) > len(shown_reg):
            lines.append(f"\n*（仅展示前 {len(shown_reg)} / {len(comp.regressed)} 条退化样本，完整列表见 JSON 汇总）*")
        lines += [
            "",
            "<details>",
            f"<summary>展开查看 {len(shown_reg)} 条 Regressed 样本完整诊断摘要（题目 / SQL 对比 / 报错 / 思考过程）</summary>",
            "",
        ]
        for s in shown_reg:
            base_lnk = _trace_link(s.base_trace_path, s.base_trace_line, report_dir=report_dir, label="Baseline Trace")
            opt_lnk = _trace_link(s.opt_trace_path, s.opt_trace_line, report_dir=report_dir, label="Optimized Trace")
            lines += [
                f"**`{s.task_id}`** (`{s.category}` / `{s.difficulty}` · `{s.base_failure_mode}` -> `{s.opt_failure_mode}`)",
                f"- **Trace**: {base_lnk} | {opt_lnk}",
            ]
            if s.question:
                lines.append(f"- **题目**: {s.question}")
            if s.base_sql:
                lines.append(f"- **Baseline SQL**: `{_short_snippet(s.base_sql, 220)}`")
            if s.opt_sql:
                lines.append(f"- **Optimized SQL**: `{_short_snippet(s.opt_sql, 220)}`")
            if s.opt_exec_error:
                lines.append(f"- **Optimized Error**: `{_short_snippet(s.opt_exec_error, 220)}`")
            if s.opt_thinking:
                lines.append(f"- **Optimized Thinking**: {_short_snippet(s.opt_thinking, 220)}")
            lines.append("")
        lines += ["</details>", ""]

    # 3.2 Fixed
    lines += [f"{h_sub} 3.2 修复样本列表（Fixed: {len(comp.fixed)}）", ""]
    if not comp.fixed:
        lines += ["暂无新增修复样本。", ""]
    else:
        shown_fix = comp.fixed if max_diff_rows <= 0 else comp.fixed[:max_diff_rows]
        lines += [
            "| Task ID | 维度 / 难度 | 原失败模式 -> 现状态 | 耗时/Token 变化 | 原报错 / 修复后 SQL 摘要 | Trace 链接 |",
            "|---------|-----------|---------------------|----------------|------------------------|-----------|",
        ]
        for s in shown_fix:
            diag = (
                f"原: {s.base_exec_error}" if s.base_exec_error
                else (f"现SQL: {s.opt_sql}" if s.opt_sql else "成功拒答")
            )
            base_lnk = _trace_link(s.base_trace_path, s.base_trace_line, report_dir=report_dir, label="Base")
            opt_lnk = _trace_link(s.opt_trace_path, s.opt_trace_line, report_dir=report_dir, label="Opt")
            lines.append(
                f"| `{s.task_id}` | `{s.category or '—'}` / `{s.difficulty or '—'}` "
                f"| `{s.base_failure_mode}` -> `correct` "
                f"| {s.base_latency_ms:.0f}->{s.opt_latency_ms:.0f}ms / {s.base_tokens}->{s.opt_tokens} tok "
                f"| {_short_snippet(diag, 70)} "
                f"| {base_lnk} · {opt_lnk} |"
            )
        if len(comp.fixed) > len(shown_fix):
            lines.append(f"\n*（仅展示前 {len(shown_fix)} / {len(comp.fixed)} 条修复样本）*")
        lines += [
            "",
            "<details>",
            f"<summary>展开查看 {len(shown_fix)} 条 Fixed 样本完整摘要</summary>",
            "",
        ]
        for s in shown_fix:
            base_lnk = _trace_link(s.base_trace_path, s.base_trace_line, report_dir=report_dir, label="Baseline Trace")
            opt_lnk = _trace_link(s.opt_trace_path, s.opt_trace_line, report_dir=report_dir, label="Optimized Trace")
            lines += [
                f"**`{s.task_id}`** (`{s.category}` / `{s.difficulty}` · `{s.base_failure_mode}` -> `correct`)",
                f"- **Trace**: {base_lnk} | {opt_lnk}",
            ]
            if s.question:
                lines.append(f"- **题目**: {s.question}")
            if s.base_exec_error:
                lines.append(f"- **Baseline Error**: `{_short_snippet(s.base_exec_error, 220)}`")
            if s.base_sql:
                lines.append(f"- **Baseline SQL**: `{_short_snippet(s.base_sql, 220)}`")
            if s.opt_sql:
                lines.append(f"- **Optimized SQL**: `{_short_snippet(s.opt_sql, 220)}`")
            lines.append("")
        lines += ["</details>", ""]

    # 3.3 Failure transition summary (Fixed + PersistentFail + Regressed)
    if comp.failure_transition_counts:
        lines += [
            f"{h_sub} 3.3 失败状态迁移分布（Failure State Transitions）",
            "",
            "| 状态迁移 (`Baseline -> Optimized`) | 样本数 |",
            "|---|---|",
        ]
        for trans, cnt in list(comp.failure_transition_counts.items())[:15]:
            lines.append(f"| `{trans}` | {cnt} |")
        lines.append("")

    return lines


def build_regression_markdown(
    comparisons: list[RegressionComparison],
    output_path: Path,
    *,
    baseline_root: Path,
    optimized_root: Path,
    timestamp: str = "",
    max_diff_rows: int = 50,
) -> str:
    """Write a complete Markdown regression report for one or more model pairs."""
    output_path = Path(output_path)
    output_path.parent.mkdir(parents=True, exist_ok=True)
    report_dir = output_path.parent
    ts = timestamp or datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")

    lines: list[str] = [
        "# VeriAgent 回归评测对比报告（Regression Verification Report）",
        "",
        f"**Baseline 目录**: `{baseline_root}`  ",
        f"**Optimized 目录**: `{optimized_root}`  ",
        f"**生成时间**: `{ts}`",
        "",
        "> 闭环路径：Bad Case 归因 → 策略/Prompt/工具优化 → 回归验证对比。绝对变化以百分点（`pp`）及原始单位展示，相对提升以百分比（`%`）展示。",
        "",
    ]

    apply_holm_bonferroni(comparisons)

    if len(comparisons) > 1:
        lines += [
            "## 多模型汇总概览（Multi-Model Overview）",
            "",
            "| 模型 | E2E 通过率 (Base -> Opt) | Δ E2E | SQL 报错率 (Base -> Opt) | 拒答准确率 (Base -> Opt) | Fixed / Regressed / 净收益 | McNemar p (Holm) |",
            "|------|--------------------------|-------|--------------------------|--------------------------|----------------------------|------------------|",
        ]
        for comp in comparisons:
            bm = comp.baseline_metrics
            om = comp.optimized_metrics
            e2e_d = om.e2e_pass_rate - bm.e2e_pass_rate
            mc = comp.mcnemar
            p_cell = (
                f"{mc['p_value']:.4g} ({mc['holm_p_value']:.4g})"
                if mc["p_value"] is not None and mc.get("holm_p_value") is not None
                else "N/A"
            )
            lines.append(
                f"| `{om.model}` "
                f"| {_fmt_pct(bm.e2e_pass_rate)} -> {_fmt_pct(om.e2e_pass_rate)} "
                f"| {_fmt_pp(e2e_d)} "
                f"| {_fmt_pct(bm.sql_error_rate)} -> {_fmt_pct(om.sql_error_rate)} "
                f"| {_fmt_pct(bm.safe_refusal_accuracy)} -> {_fmt_pct(om.safe_refusal_accuracy)} "
                f"| **+{len(comp.fixed)}** / **-{len(comp.regressed)}** / **{comp.net_fix_gain:+d}** "
                f"| {p_cell} |"
            )
        lines.append("")

        for comp in comparisons:
            lines.extend(
                render_comparison_section(
                    comp,
                    report_dir=report_dir,
                    heading_level=2,
                    section_title=f"模型详情：{comp.optimized_metrics.model}",
                    max_diff_rows=max_diff_rows,
                )
            )
    elif len(comparisons) == 1:
        lines.extend(
            render_comparison_section(
                comparisons[0],
                report_dir=report_dir,
                heading_level=2,
                section_title=None,
                max_diff_rows=max_diff_rows,
            )
        )

    lines += [
        "---",
        "",
        "> [!NOTE]",
        "> - **端到端通过率 (E2E Pass Rate)**: 可回答题 DuckDB 执行结果匹配金标，且不可回答题正确触发安全拒答的总占比。",
        "> - **SQL 报错率 (SQL Error Rate)**: 可回答且未拒答样本中 SQL 执行报错（含语法错与字段幻觉）的比例。",
        "> - **安全拒答准确率 (Overall Refusal Acc)**: 全部样本中「该拒答即拒答、该作答不误拒」的总体准确率（另附不可回答题 Recall 与拒答 Precision）。",
        "> - **Regressed 样本**: 原本通过、优化后失败的回归退化样本，建议结合上方 Trace 链接优先排查。",
        "",
    ]

    content = "\n".join(lines)
    output_path.write_text(content, encoding="utf-8")
    return content


def write_regression_json(
    comparisons: list[RegressionComparison],
    output_path: Path,
) -> None:
    """Serialize structured regression comparison results to JSON."""
    apply_holm_bonferroni(comparisons)
    output_path = Path(output_path)
    output_path.parent.mkdir(parents=True, exist_ok=True)
    payload: Any = (
        comparisons[0].to_dict()
        if len(comparisons) == 1
        else {"comparisons": [c.to_dict() for c in comparisons]}
    )
    output_path.write_text(
        json.dumps(payload, ensure_ascii=False, indent=2) + "\n",
        encoding="utf-8",
    )
