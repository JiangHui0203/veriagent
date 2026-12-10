"""Human/Rule agreement evaluation for LLM-as-Judge outputs.

Aligns Pointwise Judge scores against:
  1. Deterministic DuckDB execution results (`e2e_pass` / `failure_mode`) from
     benchmark runner JSONL traces.
  2. Optional human-annotated Gold Sets (`gold_pass` plus optional 1-5 dimension
     ratings).

Computes (without external ML dependencies):
  - Binary Agreement (observed pass/fail match rate / Exact Match on pass/fail)
  - Cohen's Kappa (binary pass/fail, plus quadratic-weighted Kappa for 1-5)
  - Precision, Recall, Specificity, F1, 2x2 Confusion Matrix
  - Rating Exact Match & Within-1 agreement + Spearman rho (when 1-5 human ratings exist)
  - Per-category, per-difficulty, and per-failure-mode score calibration
  - Pass-threshold sensitivity sweep
"""

from __future__ import annotations

import json
import math
from dataclasses import asdict, dataclass, field
from pathlib import Path
from typing import Any, Optional

from .judge import PointwiseResult
from .rubric import PASS_MIN_DIMENSION_SCORE


# ---------------------------------------------------------------------------
# Statistical helpers (pure Python)
# ---------------------------------------------------------------------------

def cohen_kappa_binary(y_pred: list[bool], y_gold: list[bool]) -> float:
    """Compute binary Cohen's Kappa between two boolean label lists."""
    if len(y_pred) != len(y_gold):
        raise ValueError("y_pred and y_gold must have the same length")
    n = len(y_pred)
    if n == 0:
        return 0.0
    po = sum(1 for p, g in zip(y_pred, y_gold) if bool(p) == bool(g)) / n
    p_yes_pred = sum(1 for p in y_pred if p) / n
    p_yes_gold = sum(1 for g in y_gold if g) / n
    pe = p_yes_pred * p_yes_gold + (1.0 - p_yes_pred) * (1.0 - p_yes_gold)
    if abs(1.0 - pe) < 1e-12:
        return 0.0
    return (po - pe) / (1.0 - pe)


def interpret_kappa(kappa: float) -> str:
    """Landis & Koch (1977) interpretation band for Cohen's Kappa."""
    if kappa < 0.0:
        return "Poor (<0.00)"
    if kappa < 0.21:
        return "Slight (0.00–0.20)"
    if kappa < 0.41:
        return "Fair (0.21–0.40)"
    if kappa < 0.61:
        return "Moderate (0.41–0.60)"
    if kappa < 0.81:
        return "Substantial (0.61–0.80)"
    return "Almost Perfect (0.81–1.00)"


def quadratic_weighted_kappa(
    y_pred: list[int],
    y_gold: list[int],
    *,
    min_rating: int = 1,
    max_rating: int = 5,
) -> float:
    """Compute Quadratic Weighted Kappa (QWK) for ordinal 1-5 ratings."""
    if len(y_pred) != len(y_gold):
        raise ValueError("y_pred and y_gold must have the same length")
    n = len(y_pred)
    if n == 0:
        return 0.0

    k = max_rating - min_rating + 1
    obs = [[0] * k for _ in range(k)]
    hist_a = [0] * k
    hist_b = [0] * k

    for a, b in zip(y_pred, y_gold):
        ia = max(0, min(k - 1, int(a) - min_rating))
        ib = max(0, min(k - 1, int(b) - min_rating))
        obs[ia][ib] += 1
        hist_a[ia] += 1
        hist_b[ib] += 1

    denom_norm = (k - 1) ** 2 if k > 1 else 1
    num = 0.0
    den = 0.0
    for i in range(k):
        for j in range(k):
            w = ((i - j) ** 2) / denom_norm
            expected = (hist_a[i] * hist_b[j]) / n
            num += w * obs[i][j]
            den += w * expected

    if abs(den) < 1e-12:
        return 0.0
    return 1.0 - (num / den)


def _average_ranks(values: list[float]) -> list[float]:
    n = len(values)
    indexed = sorted(enumerate(values), key=lambda pair: pair[1])
    ranks = [0.0] * n
    i = 0
    while i < n:
        j = i + 1
        while j < n and indexed[j][1] == indexed[i][1]:
            j += 1
        avg_rank = (i + j - 1) / 2.0 + 1.0
        for pos in range(i, j):
            ranks[indexed[pos][0]] = avg_rank
        i = j
    return ranks


def spearman_correlation(xs: list[float], ys: list[float]) -> Optional[float]:
    """Compute tie-adjusted Spearman rank correlation without scipy."""
    if len(xs) != len(ys) or len(xs) < 2:
        return None
    rx = _average_ranks(xs)
    ry = _average_ranks(ys)
    mean_x = sum(rx) / len(rx)
    mean_y = sum(ry) / len(ry)
    cov = sum((a - mean_x) * (b - mean_y) for a, b in zip(rx, ry))
    var_x = sum((a - mean_x) ** 2 for a in rx)
    var_y = sum((b - mean_y) ** 2 for b in ry)
    denom = math.sqrt(var_x * var_y)
    if denom < 1e-12:
        return None
    return cov / denom


def _binary_metrics(y_pred: list[bool], y_gold: list[bool]) -> dict[str, Any]:
    n = len(y_pred)
    if n == 0:
        return {
            "total": 0,
            "judge_pass_count": 0,
            "gold_pass_count": 0,
            "binary_agreement": 0.0,
            "cohen_kappa": 0.0,
            "precision": None,
            "recall": None,
            "f1": None,
            "specificity": None,
            "confusion_matrix": {"tp": 0, "fp": 0, "tn": 0, "fn": 0},
        }

    tp = sum(1 for p, g in zip(y_pred, y_gold) if p and g)
    fp = sum(1 for p, g in zip(y_pred, y_gold) if p and not g)
    tn = sum(1 for p, g in zip(y_pred, y_gold) if not p and not g)
    fn = sum(1 for p, g in zip(y_pred, y_gold) if not p and g)

    agreement = (tp + tn) / n
    kappa = cohen_kappa_binary(y_pred, y_gold)
    precision = tp / (tp + fp) if (tp + fp) > 0 else None
    recall = tp / (tp + fn) if (tp + fn) > 0 else None
    specificity = tn / (tn + fp) if (tn + fp) > 0 else None
    f1 = (
        (2.0 * precision * recall / (precision + recall))
        if (precision is not None and recall is not None and (precision + recall) > 0)
        else None
    )

    return {
        "total": n,
        "judge_pass_count": tp + fp,
        "gold_pass_count": tp + fn,
        "binary_agreement": round(agreement, 4),
        "cohen_kappa": round(kappa, 4),
        "precision": round(precision, 4) if precision is not None else None,
        "recall": round(recall, 4) if recall is not None else None,
        "f1": round(f1, 4) if f1 is not None else None,
        "specificity": round(specificity, 4) if specificity is not None else None,
        "confusion_matrix": {"tp": tp, "fp": fp, "tn": tn, "fn": fn},
    }


# ---------------------------------------------------------------------------
# Report dataclass
# ---------------------------------------------------------------------------

@dataclass
class AgreementReport:
    """Comprehensive alignment report between Pointwise Judge and Gold labels."""
    total: int
    evaluated: int
    parse_ok_count: int
    judge_pass_count: int
    gold_pass_count: int
    exact_match: float                  # Exact binary match (or human 1-5 EM if provided)
    binary_agreement: float             # (TP + TN) / evaluated
    cohen_kappa: float                  # Binary Cohen's Kappa
    kappa_interpretation: str
    precision: Optional[float]
    recall: Optional[float]
    f1: Optional[float]
    specificity: Optional[float]
    confusion_matrix: dict[str, int]    # {"tp": ..., "fp": ..., "tn": ..., "fn": ...}
    mean_composite_gold_pass: Optional[float] = None
    mean_composite_gold_fail: Optional[float] = None
    by_category: dict[str, dict] = field(default_factory=dict)
    by_difficulty: dict[str, dict] = field(default_factory=dict)
    by_failure_mode: dict[str, dict] = field(default_factory=dict)
    threshold_sweep: list[dict] = field(default_factory=list)
    human_rating_alignment: Optional[dict[str, dict]] = None
    disagreements: list[dict] = field(default_factory=list)

    def to_dict(self) -> dict[str, Any]:
        return asdict(self)


# ---------------------------------------------------------------------------
# Evaluator
# ---------------------------------------------------------------------------

_DEFAULT_THRESHOLDS = (2.5, 3.0, 3.5, 4.0, 4.5)


class AgreementEvaluator:
    """Align Pointwise Judge verdicts with DuckDB gold results or human Gold Sets."""

    def evaluate(
        self,
        pointwise_results: list[PointwiseResult],
        gold_pass_map: dict[str, bool],
        *,
        references: Optional[dict[str, dict]] = None,
        trace_samples: Optional[dict[str, dict]] = None,
        human_scores: Optional[dict[str, dict]] = None,
        thresholds: tuple[float, ...] = _DEFAULT_THRESHOLDS,
        include_parse_failures: bool = True,
    ) -> AgreementReport:
        """Compute agreement, Cohen's Kappa, failure-mode calibration, and threshold sweep."""
        refs = references or {}
        traces = trace_samples or {}
        hscores = human_scores or {}

        aligned: list[tuple[PointwiseResult, bool]] = []
        for res in pointwise_results:
            if res.task_id not in gold_pass_map:
                continue
            if not include_parse_failures and not res.parse_ok:
                continue
            aligned.append((res, bool(gold_pass_map[res.task_id])))

        total = len(pointwise_results)
        evaluated = len(aligned)
        parse_ok_count = sum(1 for r, _ in aligned if r.parse_ok)

        y_judge = [bool(r.score.judge_pass) for r, _ in aligned]
        y_gold = [g for _, g in aligned]
        headline = _binary_metrics(y_judge, y_gold)

        # Discrimination check: mean composite when gold_pass=True vs False
        pass_composites = [r.score.composite for r, g in aligned if g and r.parse_ok]
        fail_composites = [r.score.composite for r, g in aligned if not g and r.parse_ok]
        mean_pass = (
            round(sum(pass_composites) / len(pass_composites), 3)
            if pass_composites else None
        )
        mean_fail = (
            round(sum(fail_composites) / len(fail_composites), 3)
            if fail_composites else None
        )

        # Breakdown by category & difficulty
        by_cat_groups: dict[str, list[tuple[PointwiseResult, bool]]] = {}
        by_diff_groups: dict[str, list[tuple[PointwiseResult, bool]]] = {}
        by_fm_groups: dict[str, list[PointwiseResult]] = {}

        for res, gold_pass in aligned:
            tid = res.task_id
            ref = refs.get(tid, {})
            tr = traces.get(tid, {})
            cat = ref.get("category") or tr.get("category") or "unknown"
            diff = ref.get("difficulty") or tr.get("difficulty") or "unknown"
            fm = tr.get("failure_mode") or ("correct" if gold_pass else "failed")

            by_cat_groups.setdefault(cat, []).append((res, gold_pass))
            by_diff_groups.setdefault(diff, []).append((res, gold_pass))
            by_fm_groups.setdefault(fm, []).append(res)

        by_category = self._summarize_groups(by_cat_groups)
        by_difficulty = self._summarize_groups(by_diff_groups)
        by_failure_mode = self._summarize_failure_modes(by_fm_groups)

        # Threshold sensitivity sweep
        threshold_sweep: list[dict] = []
        for th in thresholds:
            preds = [
                (
                    r.parse_ok
                    and r.score.composite >= th
                    and min(
                        r.score.analysis_reasoning,
                        r.score.sql_correctness,
                        r.score.conclusion_quality,
                    ) >= PASS_MIN_DIMENSION_SCORE
                )
                for r, _ in aligned
            ]
            m = _binary_metrics(preds, y_gold)
            threshold_sweep.append({
                "threshold": th,
                "binary_agreement": m["binary_agreement"],
                "cohen_kappa": m["cohen_kappa"],
                "precision": m["precision"],
                "recall": m["recall"],
                "f1": m["f1"],
            })

        # Optional human 1-5 dimension alignment
        human_alignment = self._compute_human_alignment(aligned, hscores)

        # Exact match: human overall 1-5 EM if available, else binary exact match
        if human_alignment and "overall_rounded" in human_alignment:
            exact_match = human_alignment["overall_rounded"]["exact_match_rate"]
        else:
            exact_match = headline["binary_agreement"]

        # Disagreements (FP & FN)
        disagreements: list[dict] = []
        for res, gold_pass in aligned:
            j_pass = bool(res.score.judge_pass)
            if j_pass != gold_pass:
                tid = res.task_id
                tr = traces.get(tid, {})
                ref = refs.get(tid, {})
                disagreements.append({
                    "task_id": tid,
                    "error_kind": "FP" if (j_pass and not gold_pass) else "FN",
                    "category": ref.get("category") or tr.get("category") or "",
                    "difficulty": ref.get("difficulty") or tr.get("difficulty") or "",
                    "failure_mode": tr.get("failure_mode") or "",
                    "judge_pass": j_pass,
                    "gold_pass": gold_pass,
                    "composite": round(res.score.composite, 3),
                    "analysis_reasoning": res.score.analysis_reasoning,
                    "sql_correctness": res.score.sql_correctness,
                    "conclusion_quality": res.score.conclusion_quality,
                    "parse_ok": res.parse_ok,
                    "brief_verdict": res.brief_verdict,
                })

        kappa = headline["cohen_kappa"]
        return AgreementReport(
            total=total,
            evaluated=evaluated,
            parse_ok_count=parse_ok_count,
            judge_pass_count=headline["judge_pass_count"],
            gold_pass_count=headline["gold_pass_count"],
            exact_match=round(exact_match, 4),
            binary_agreement=headline["binary_agreement"],
            cohen_kappa=kappa,
            kappa_interpretation=interpret_kappa(kappa),
            precision=headline["precision"],
            recall=headline["recall"],
            f1=headline["f1"],
            specificity=headline["specificity"],
            confusion_matrix=headline["confusion_matrix"],
            mean_composite_gold_pass=mean_pass,
            mean_composite_gold_fail=mean_fail,
            by_category=by_category,
            by_difficulty=by_difficulty,
            by_failure_mode=by_failure_mode,
            threshold_sweep=threshold_sweep,
            human_rating_alignment=human_alignment,
            disagreements=disagreements,
        )

    @staticmethod
    def _summarize_groups(
        groups: dict[str, list[tuple[PointwiseResult, bool]]],
    ) -> dict[str, dict]:
        summary: dict[str, dict] = {}
        for key, items in sorted(groups.items()):
            preds = [bool(r.score.judge_pass) for r, _ in items]
            golds = [g for _, g in items]
            m = _binary_metrics(preds, golds)
            valid = [r.score.composite for r, _ in items if r.parse_ok]
            m["avg_composite"] = round(sum(valid) / len(valid), 3) if valid else None
            summary[key] = m
        return summary

    @staticmethod
    def _summarize_failure_modes(
        groups: dict[str, list[PointwiseResult]],
    ) -> dict[str, dict]:
        summary: dict[str, dict] = {}
        for fm, items in sorted(groups.items()):
            n = len(items)
            valid = [r for r in items if r.parse_ok]
            vn = len(valid)
            pass_cnt = sum(1 for r in items if r.score.judge_pass)
            summary[fm] = {
                "count": n,
                "judge_pass_count": pass_cnt,
                "judge_pass_rate": round(pass_cnt / n, 4) if n else 0.0,
                "avg_composite": round(sum(r.score.composite for r in valid) / vn, 3) if vn else None,
                "avg_analysis_reasoning": (
                    round(sum(r.score.analysis_reasoning for r in valid) / vn, 3) if vn else None
                ),
                "avg_sql_correctness": (
                    round(sum(r.score.sql_correctness for r in valid) / vn, 3) if vn else None
                ),
                "avg_conclusion_quality": (
                    round(sum(r.score.conclusion_quality for r in valid) / vn, 3) if vn else None
                ),
            }
        return summary

    @staticmethod
    def _compute_human_alignment(
        aligned: list[tuple[PointwiseResult, bool]],
        human_scores: dict[str, dict],
    ) -> Optional[dict[str, dict]]:
        if not human_scores:
            return None

        dims = ("analysis_reasoning", "sql_correctness", "conclusion_quality")
        out: dict[str, dict] = {}

        for dim in dims:
            preds: list[int] = []
            golds: list[int] = []
            for res, _ in aligned:
                hs = human_scores.get(res.task_id)
                if not res.parse_ok or not hs or dim not in hs or hs[dim] is None:
                    continue
                preds.append(int(getattr(res.score, dim)))
                golds.append(int(round(float(hs[dim]))))
            if preds:
                out[dim] = _ordinal_metrics(preds, golds)

        # Overall rating if human_scores contains "overall" (1-5)
        ov_preds: list[int] = []
        ov_golds: list[int] = []
        ov_preds_raw: list[float] = []
        ov_golds_raw: list[float] = []
        for res, _ in aligned:
            hs = human_scores.get(res.task_id)
            if not res.parse_ok or not hs or hs.get("overall") is None:
                continue
            ov_preds.append(max(1, min(5, int(round(res.score.composite)))))
            ov_golds.append(max(1, min(5, int(round(float(hs["overall"]))))))
            ov_preds_raw.append(float(res.score.composite))
            ov_golds_raw.append(float(hs["overall"]))
        if ov_preds:
            stats = _ordinal_metrics(ov_preds, ov_golds)
            rho = spearman_correlation(ov_preds_raw, ov_golds_raw)
            stats["spearman_rho"] = round(rho, 4) if rho is not None else None
            out["overall_rounded"] = stats

        return out or None


def _ordinal_metrics(y_pred: list[int], y_gold: list[int]) -> dict[str, Any]:
    n = len(y_pred)
    exact = sum(1 for a, b in zip(y_pred, y_gold) if a == b) / n
    within_one = sum(1 for a, b in zip(y_pred, y_gold) if abs(a - b) <= 1) / n
    mae = sum(abs(a - b) for a, b in zip(y_pred, y_gold)) / n
    qwk = quadratic_weighted_kappa(y_pred, y_gold)
    rho = spearman_correlation([float(x) for x in y_pred], [float(x) for x in y_gold])
    return {
        "count": n,
        "exact_match_rate": round(exact, 4),
        "within_one_rate": round(within_one, 4),
        "mae": round(mae, 4),
        "qwk": round(qwk, 4),
        "spearman_rho": round(rho, 4) if rho is not None else None,
    }


# ---------------------------------------------------------------------------
# Loaders
# ---------------------------------------------------------------------------

def load_gold_pass_map(path: Path) -> dict[str, bool]:
    """Load {task_id: bool} from a benchmark trace JSONL or Gold Set JSON/JSONL."""
    gold_map, _, _ = load_gold_set(path)
    return gold_map


def load_gold_set(
    path: Path,
) -> tuple[dict[str, bool], dict[str, dict], dict[str, dict]]:
    """Load gold pass labels, optional human 1-5 scores, and sample records.

    Supports:
      - Benchmark trace JSONL (extracts `e2e_pass` per `task_id`)
      - Gold-set JSONL or JSON (list of dicts or {task_id: dict}) with
        `gold_pass` or `e2e_pass`, plus optional `analysis_reasoning`,
        `sql_correctness`, `conclusion_quality`, `overall` (or nested `human_scores`).
    """
    path = Path(path)
    text = path.read_text(encoding="utf-8")
    records: list[dict] = []

    if path.suffix.lower() == ".json":
        payload = json.loads(text)
        if isinstance(payload, dict):
            for tid, item in payload.items():
                if isinstance(item, dict):
                    records.append({"task_id": tid, **item})
                elif isinstance(item, bool):
                    records.append({"task_id": tid, "gold_pass": item})
        elif isinstance(payload, list):
            records = [r for r in payload if isinstance(r, dict)]
        else:
            raise ValueError(f"Unsupported JSON gold-set structure in {path}")
    else:
        for line in text.splitlines():
            if line.strip():
                obj = json.loads(line)
                if isinstance(obj, dict):
                    records.append(obj)

    gold_pass_map: dict[str, bool] = {}
    human_scores: dict[str, dict] = {}
    samples_by_tid: dict[str, dict] = {}

    for rec in records:
        tid = str(rec.get("task_id", "")).strip()
        if not tid:
            continue
        samples_by_tid[tid] = rec
        if "gold_pass" in rec and rec["gold_pass"] is not None:
            gold_pass_map[tid] = bool(rec["gold_pass"])
        elif "e2e_pass" in rec and rec["e2e_pass"] is not None:
            gold_pass_map[tid] = bool(rec["e2e_pass"])

        hs = rec.get("human_scores") if isinstance(rec.get("human_scores"), dict) else rec
        dims = {}
        for k in ("analysis_reasoning", "sql_correctness", "conclusion_quality", "overall"):
            if k in hs and hs[k] is not None:
                dims[k] = hs[k]
        if dims:
            human_scores[tid] = dims

    return gold_pass_map, human_scores, samples_by_tid
