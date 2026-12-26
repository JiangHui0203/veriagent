"""Confidence calibration (ECE / Brier / reliability bins) and 4-state evaluation triage.

Implements:
  - Brier Score and Expected Calibration Error (ECE) + Maximum Calibration Error (MCE)
    with per-bin reliability diagram statistics (pure Python, zero ML dependencies).
  - Judge calibration against deterministic or human gold verdicts.
  - EvaluationDecisionEngine: deterministic-first 4-state automated triage
    (AUTO_PASS / AUTO_FAIL / SECOND_JUDGE / ESCALATE_HUMAN / ABSTAIN).
  - Human calibration split leakage validator (`judge_cal_dev` vs `judge_cal_val`) and
    human annotation record schema validator.
"""

from __future__ import annotations

import math
from dataclasses import asdict, dataclass, field
from typing import Any, Mapping, Optional, Sequence

from .judge import PairwiseResult, PointwiseResult
from .rubric import PASS_COMPOSITE_THRESHOLD


# ---------------------------------------------------------------------------
# Calibration metrics (Brier Score, ECE, MCE, reliability bins)
# ---------------------------------------------------------------------------

def _validate_prob(value: float) -> float:
    p = float(value)
    if math.isnan(p) or p < 0.0 or p > 1.0:
        raise ValueError(f"Probability/confidence must lie in [0, 1], got {value!r}")
    return p


def brier_score(probs: Sequence[float], labels: Sequence[bool | int]) -> float:
    """Compute Brier score: mean((p_i - y_i)^2) for binary outcomes y_i in {0, 1}."""
    if len(probs) != len(labels):
        raise ValueError("probs and labels must have the same length")
    n = len(probs)
    if n == 0:
        raise ValueError("Cannot compute Brier score on empty inputs")
    total = 0.0
    for p_raw, y_raw in zip(probs, labels):
        p = _validate_prob(p_raw)
        y = 1.0 if bool(y_raw) else 0.0
        total += (p - y) ** 2
    return total / n


def expected_calibration_error(
    probs: Sequence[float],
    labels: Sequence[bool | int],
    *,
    n_bins: int = 10,
) -> dict[str, Any]:
    """Compute ECE, MCE, Brier score, and reliability-diagram bins."""
    if len(probs) != len(labels):
        raise ValueError("probs and labels must have the same length")
    if not isinstance(n_bins, int) or n_bins < 1:
        raise ValueError("n_bins must be a positive integer")
    n = len(probs)
    if n == 0:
        return {
            "count": 0,
            "n_bins": n_bins,
            "ece": 0.0,
            "mce": 0.0,
            "brier_score": 0.0,
            "avg_confidence": 0.0,
            "accuracy": 0.0,
            "bins": [],
        }

    cleaned_p = [_validate_prob(p) for p in probs]
    cleaned_y = [1.0 if bool(y) else 0.0 for y in labels]

    bucket_p: list[list[float]] = [[] for _ in range(n_bins)]
    bucket_y: list[list[float]] = [[] for _ in range(n_bins)]
    for p, y in zip(cleaned_p, cleaned_y):
        idx = min(n_bins - 1, int(p * n_bins))
        bucket_p[idx].append(p)
        bucket_y[idx].append(y)

    ece = 0.0
    mce = 0.0
    bins: list[dict[str, Any]] = []
    for idx in range(n_bins):
        lower = idx / n_bins
        upper = (idx + 1) / n_bins
        cnt = len(bucket_p[idx])
        if cnt == 0:
            bins.append(
                {
                    "bin_index": idx,
                    "lower": round(lower, 4),
                    "upper": round(upper, 4),
                    "count": 0,
                    "avg_confidence": None,
                    "accuracy": None,
                    "gap": None,
                }
            )
            continue
        avg_conf = sum(bucket_p[idx]) / cnt
        acc = sum(bucket_y[idx]) / cnt
        gap = abs(acc - avg_conf)
        ece += (cnt / n) * gap
        mce = max(mce, gap)
        bins.append(
            {
                "bin_index": idx,
                "lower": round(lower, 4),
                "upper": round(upper, 4),
                "count": cnt,
                "avg_confidence": round(avg_conf, 4),
                "accuracy": round(acc, 4),
                "gap": round(gap, 4),
            }
        )

    brier = brier_score(cleaned_p, cleaned_y)
    return {
        "count": n,
        "n_bins": n_bins,
        "ece": round(ece, 4),
        "mce": round(mce, 4),
        "brier_score": round(brier, 4),
        "avg_confidence": round(sum(cleaned_p) / n, 4),
        "accuracy": round(sum(cleaned_y) / n, 4),
        "bins": bins,
    }


def judge_verdict_confidence(
    result: PointwiseResult,
    *,
    pass_threshold: float = PASS_COMPOSITE_THRESHOLD,
) -> tuple[float, str]:
    """Return `(confidence, source)` for a PointwiseResult's binary pass/fail verdict."""
    if not result.parse_ok:
        return 0.5, "parse_failure_fallback"
    if result.confidence is not None:
        return _validate_prob(result.confidence), "explicit"
    # Deterministic proxy: distance from pass threshold normalized to [0.5, 1.0].
    max_dist = max(5.0 - pass_threshold, pass_threshold - 1.0, 1.0)
    dist = abs(float(result.score.composite) - pass_threshold)
    proxy = 0.5 + 0.5 * min(1.0, dist / max_dist)
    return round(proxy, 4), "composite_proxy"


def compute_judge_calibration(
    pointwise_results: Sequence[PointwiseResult],
    gold_pass_map: Mapping[str, bool],
    *,
    n_bins: int = 10,
    pass_threshold: float = PASS_COMPOSITE_THRESHOLD,
) -> dict[str, Any]:
    """Evaluate calibration of Pointwise Judge confidence against gold pass/fail agreement."""
    probs: list[float] = []
    correct_labels: list[bool] = []
    sources: set[str] = set()
    for res in pointwise_results:
        if res.task_id not in gold_pass_map:
            continue
        conf, src = judge_verdict_confidence(res, pass_threshold=pass_threshold)
        probs.append(conf)
        correct_labels.append(bool(res.score.judge_pass) == bool(gold_pass_map[res.task_id]))
        sources.add(src)

    cal = expected_calibration_error(probs, correct_labels, n_bins=n_bins)
    if not sources:
        cal["confidence_source"] = "none"
    elif len(sources) == 1:
        cal["confidence_source"] = next(iter(sources))
    else:
        cal["confidence_source"] = "mixed"
    return cal


# ---------------------------------------------------------------------------
# 4-State Evaluation Decision Engine (+ ABSTAIN)
# ---------------------------------------------------------------------------

AUTO_PASS = "AUTO_PASS"
AUTO_FAIL = "AUTO_FAIL"
SECOND_JUDGE = "SECOND_JUDGE"
ESCALATE_HUMAN = "ESCALATE_HUMAN"
ABSTAIN = "ABSTAIN"

DECISION_STATES = frozenset({AUTO_PASS, AUTO_FAIL, SECOND_JUDGE, ESCALATE_HUMAN, ABSTAIN})


@dataclass(frozen=True)
class DecisionOutcome:
    task_id: str
    decision: str
    confidence: Optional[float]
    reason: str
    deterministic_pass: Optional[bool] = None
    judge_pass: Optional[bool] = None
    conflict_flag: bool = False
    metadata: dict[str, Any] = field(default_factory=dict)

    def to_dict(self) -> dict[str, Any]:
        return asdict(self)


class EvaluationDecisionEngine:
    """Deterministic-first 4-state triage engine for evaluation verdicts.

    Rules (in strict priority order):
      1. Deterministic oracle (DuckDB gold match / SQL safety / execution check)
         always takes precedence when `deterministic_authoritative=True`. Any
         disagreement with LLM-Judge is recorded via `conflict_flag=True` for RCA.
         When `deterministic_authoritative=False` (e.g., gold-set audit mode),
         disagreement routes to `ESCALATE_HUMAN`.
      2. Pairwise position inconsistency (when provided): hard reversal routes to
         `ESCALATE_HUMAN`, soft shift routes to `SECOND_JUDGE`.
      3. Parse failure or missing judge signal -> `ESCALATE_HUMAN` (on parse error)
         or `ABSTAIN` (no signals).
      4. Clear high-confidence pointwise verdict -> `AUTO_PASS` / `AUTO_FAIL`.
      5. Borderline / medium confidence -> `SECOND_JUDGE`.
      6. Low confidence -> `ESCALATE_HUMAN`.
    """

    def __init__(
        self,
        *,
        high_confidence_threshold: float = 0.80,
        second_judge_threshold: float = 0.60,
        auto_pass_composite: float = 4.0,
        auto_fail_composite: float = 2.5,
        auto_pass_min_dim: int = 3,
        deterministic_authoritative: bool = True,
    ) -> None:
        self.high_confidence_threshold = high_confidence_threshold
        self.second_judge_threshold = second_judge_threshold
        self.auto_pass_composite = auto_pass_composite
        self.auto_fail_composite = auto_fail_composite
        self.auto_pass_min_dim = auto_pass_min_dim
        self.deterministic_authoritative = deterministic_authoritative

    def decide(
        self,
        task_id: str,
        *,
        deterministic_pass: Optional[bool] = None,
        pointwise: Optional[PointwiseResult] = None,
        pairwise: Optional[PairwiseResult] = None,
    ) -> DecisionOutcome:
        judge_pass = (
            bool(pointwise.score.judge_pass)
            if (pointwise is not None and pointwise.parse_ok)
            else None
        )
        conf: Optional[float] = None
        conf_source = "none"
        if pointwise is not None:
            conf, conf_source = judge_verdict_confidence(pointwise)

        # 1. Deterministic oracle present.
        if deterministic_pass is not None:
            conflict = judge_pass is not None and (bool(deterministic_pass) != judge_pass)
            if conflict and not self.deterministic_authoritative:
                return DecisionOutcome(
                    task_id=task_id,
                    decision=ESCALATE_HUMAN,
                    confidence=conf,
                    reason="deterministic_judge_conflict_audit",
                    deterministic_pass=bool(deterministic_pass),
                    judge_pass=judge_pass,
                    conflict_flag=True,
                    metadata={"confidence_source": conf_source},
                )
            return DecisionOutcome(
                task_id=task_id,
                decision=AUTO_PASS if deterministic_pass else AUTO_FAIL,
                confidence=1.0,
                reason=(
                    "deterministic_oracle_with_judge_conflict"
                    if conflict
                    else ("deterministic_and_judge_agree" if judge_pass is not None else "deterministic_oracle")
                ),
                deterministic_pass=bool(deterministic_pass),
                judge_pass=judge_pass,
                conflict_flag=conflict,
                metadata={"judge_confidence": conf, "confidence_source": conf_source},
            )

        # 2. Pairwise inconsistency check (position bias detected).
        if pairwise is not None and not pairwise.is_consistent:
            if pairwise.is_hard_reversal:
                return DecisionOutcome(
                    task_id=task_id,
                    decision=ESCALATE_HUMAN,
                    confidence=conf,
                    reason="pairwise_hard_reversal",
                    judge_pass=judge_pass,
                    metadata={"calibrated_winner": pairwise.calibrated_winner},
                )
            return DecisionOutcome(
                task_id=task_id,
                decision=SECOND_JUDGE,
                confidence=conf,
                reason="pairwise_soft_shift",
                judge_pass=judge_pass,
                metadata={"calibrated_winner": pairwise.calibrated_winner},
            )

        # 3. Missing or broken pointwise signal.
        if pointwise is None:
            return DecisionOutcome(
                task_id=task_id,
                decision=ABSTAIN,
                confidence=None,
                reason="no_evaluation_signal",
            )
        if not pointwise.parse_ok:
            return DecisionOutcome(
                task_id=task_id,
                decision=ESCALATE_HUMAN,
                confidence=0.0,
                reason="judge_parse_error",
                metadata={"parse_error": pointwise.parse_error},
            )

        assert conf is not None
        sc = pointwise.score
        min_dim = min(sc.analysis_reasoning, sc.sql_correctness, sc.conclusion_quality)

        # 4. Clear high-confidence AUTO_PASS / AUTO_FAIL.
        if (
            sc.judge_pass
            and sc.composite >= self.auto_pass_composite
            and min_dim >= self.auto_pass_min_dim
            and conf >= self.high_confidence_threshold
        ):
            return DecisionOutcome(
                task_id=task_id,
                decision=AUTO_PASS,
                confidence=conf,
                reason="high_confidence_judge_pass",
                judge_pass=True,
                metadata={"composite": round(sc.composite, 3), "min_dim": min_dim, "confidence_source": conf_source},
            )

        if (
            not sc.judge_pass
            and (sc.composite <= self.auto_fail_composite or min_dim <= 1)
            and conf >= self.high_confidence_threshold
        ):
            return DecisionOutcome(
                task_id=task_id,
                decision=AUTO_FAIL,
                confidence=conf,
                reason="high_confidence_judge_fail",
                judge_pass=False,
                metadata={"composite": round(sc.composite, 3), "min_dim": min_dim, "confidence_source": conf_source},
            )

        # 5. Borderline -> SECOND_JUDGE; low confidence -> ESCALATE_HUMAN.
        if conf >= self.second_judge_threshold:
            return DecisionOutcome(
                task_id=task_id,
                decision=SECOND_JUDGE,
                confidence=conf,
                reason="borderline_judge_verdict",
                judge_pass=sc.judge_pass,
                metadata={"composite": round(sc.composite, 3), "min_dim": min_dim, "confidence_source": conf_source},
            )

        return DecisionOutcome(
            task_id=task_id,
            decision=ESCALATE_HUMAN,
            confidence=conf,
            reason="low_confidence_judge_verdict",
            judge_pass=sc.judge_pass,
            metadata={"composite": round(sc.composite, 3), "min_dim": min_dim, "confidence_source": conf_source},
        )


# ---------------------------------------------------------------------------
# Human calibration split & schema validation (zero fabricated labels)
# ---------------------------------------------------------------------------

def validate_calibration_splits(
    dev_records: Sequence[Mapping[str, Any]],
    val_records: Sequence[Mapping[str, Any]],
    *,
    strict: bool = True,
) -> dict[str, Any]:
    """Verify strict task_id isolation between judge_cal_dev and judge_cal_val splits."""
    dev_ids = {str(r.get("task_id", "")).strip() for r in dev_records if r.get("task_id")}
    val_ids = {str(r.get("task_id", "")).strip() for r in val_records if r.get("task_id")}
    overlap = sorted(dev_ids & val_ids)
    valid = bool(dev_ids) and bool(val_ids) and not overlap
    if strict and overlap:
        raise ValueError(
            f"Calibration split leakage detected: {len(overlap)} overlapping task_ids "
            f"between judge_cal_dev and judge_cal_val ({overlap[:5]})"
        )
    if strict and (not dev_ids or not val_ids):
        raise ValueError("Both judge_cal_dev and judge_cal_val must be non-empty")
    return {
        "dev_count": len(dev_ids),
        "val_count": len(val_ids),
        "overlap_count": len(overlap),
        "overlapping_task_ids": overlap,
        "valid": valid,
    }


def validate_human_calibration_records(
    records: Sequence[Mapping[str, Any]],
) -> list[str]:
    """Validate human annotation gold-set schema; return list of error strings (empty = valid)."""
    errors: list[str] = []
    seen: set[tuple[str, str]] = set()
    for idx, rec in enumerate(records):
        tid = str(rec.get("task_id", "")).strip()
        annotator = str(rec.get("annotator_id", "")).strip()
        if not tid:
            errors.append(f"Row {idx}: missing non-empty task_id")
        if not annotator:
            errors.append(f"Row {idx} ({tid or '?'}): missing non-empty annotator_id")
        if not isinstance(rec.get("gold_pass"), bool):
            errors.append(f"Row {idx} ({tid or '?'}): gold_pass must be a boolean")
        key = (tid, annotator)
        if tid and annotator:
            if key in seen:
                errors.append(f"Row {idx}: duplicate (task_id, annotator_id)={key}")
            seen.add(key)
        for dim in ("analysis_reasoning", "sql_correctness", "conclusion_quality", "overall"):
            if dim in rec and rec[dim] is not None:
                val = rec[dim]
                if isinstance(val, bool) or not isinstance(val, int) or not (1 <= val <= 5):
                    errors.append(f"Row {idx} ({tid or '?'}): {dim} must be int in 1..5, got {val!r}")
    return errors
