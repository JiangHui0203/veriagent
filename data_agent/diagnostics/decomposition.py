"""Zero-residual deterministic mathematical decompositions for What -> Why diagnostics.

Implements:
  1. LMDI-I (Logarithmic Mean Divisia Index) exact multiplicative decomposition for Y = Volume * Avg,
     with automatic exact Shapley midpoint fallback when any factor is <= 0.
  2. Kitagawa-Shapley exact rate-vs-mix decomposition for average metrics (Avg = sum(w_i * avg_i)).
  3. Exact additive dimensional contribution ranking with reconciliation auditing.
"""

from __future__ import annotations

import math
from typing import Any, Optional

from .models import DimensionBreakdown, DimensionSlice, FactorContribution, FactorDecomposition


def _safe_pct_change(base: float, comp: float) -> Optional[float]:
    if abs(base) < 1e-12:
        return None
    return round((comp - base) / abs(base) * 100.0, 2)


def _safe_share(part: float, total: float) -> Optional[float]:
    if abs(total) < 1e-12:
        return None
    return round(part / total * 100.0, 2)


def logarithmic_mean(a: float, b: float) -> float:
    """Exact logarithmic mean L(a, b) = (b - a) / (ln(b) - ln(a)) for positive reals."""
    if a <= 0.0 or b <= 0.0:
        raise ValueError("logarithmic_mean requires strictly positive inputs")
    if math.isclose(a, b, rel_tol=1e-12, abs_tol=1e-12):
        return a
    return (b - a) / (math.log(b) - math.log(a))


def decompose_volume_times_avg(
    base_volume: float,
    comp_volume: float,
    base_total: float,
    comp_total: float,
) -> FactorDecomposition:
    """Exact zero-residual decomposition of Y = Volume * Avg_Per_Unit."""
    total_delta = comp_total - base_total
    base_avg = (base_total / base_volume) if abs(base_volume) > 1e-12 else 0.0
    comp_avg = (comp_total / comp_volume) if abs(comp_volume) > 1e-12 else 0.0

    if base_volume > 0.0 and comp_volume > 0.0 and base_total > 0.0 and comp_total > 0.0:
        method = "LMDI-I"
        l_mean = logarithmic_mean(base_total, comp_total)
        d_vol = l_mean * math.log(comp_volume / base_volume)
        d_avg = l_mean * math.log(comp_avg / base_avg)
    else:
        method = "Shapley-Exact"
        d_vol = 0.5 * (base_avg + comp_avg) * (comp_volume - base_volume)
        d_avg = 0.5 * (base_volume + comp_volume) * (comp_avg - base_avg)

    residual = total_delta - (d_vol + d_avg)
    dominant = "volume" if abs(d_vol) >= abs(d_avg) else "avg_per_unit"

    factors = [
        FactorContribution(
            factor="volume",
            label="业务量（Volume）",
            base_value=round(base_volume, 4),
            comp_value=round(comp_volume, 4),
            delta=round(comp_volume - base_volume, 4),
            pct_change=_safe_pct_change(base_volume, comp_volume),
            contribution_value=round(d_vol, 2),
            contribution_share=_safe_share(d_vol, total_delta),
        ),
        FactorContribution(
            factor="avg_per_unit",
            label="单均水平（Avg per Unit）",
            base_value=round(base_avg, 2),
            comp_value=round(comp_avg, 2),
            delta=round(comp_avg - base_avg, 2),
            pct_change=_safe_pct_change(base_avg, comp_avg),
            contribution_value=round(d_avg, 2),
            contribution_share=_safe_share(d_avg, total_delta),
        ),
    ]
    return FactorDecomposition(
        method=method,
        baseline_total=round(base_total, 2),
        comparison_total=round(comp_total, 2),
        total_delta=round(total_delta, 2),
        residual=round(residual, 8) + 0.0,
        dominant_factor=dominant,
        factors=factors,
    )


def decompose_average_rate_vs_mix(
    slices: list[dict[str, Any]],
    baseline_avg: float,
    comparison_avg: float,
) -> FactorDecomposition:
    """Kitagawa-Shapley exact zero-residual decomposition of weighted average shift into Rate + Mix."""
    total_base_vol = sum(float(s.get("base_volume") or 0.0) for s in slices)
    total_comp_vol = sum(float(s.get("comp_volume") or 0.0) for s in slices)
    total_delta = comparison_avg - baseline_avg

    rate_effect = 0.0
    mix_effect = 0.0
    if total_base_vol > 0.0 and total_comp_vol > 0.0:
        for s in slices:
            bv = float(s.get("base_volume") or 0.0)
            cv = float(s.get("comp_volume") or 0.0)
            w0 = bv / total_base_vol
            w1 = cv / total_comp_vol
            r0 = float(s.get("base_value") or 0.0)
            r1 = float(s.get("comp_value") or 0.0)
            # When a slice is absent in one period (0 volume), attribute cleanly to mix using the active period's rate
            if bv == 0.0 and cv > 0.0:
                r0 = r1
            elif cv == 0.0 and bv > 0.0:
                r1 = r0
            rate_effect += 0.5 * (w0 + w1) * (r1 - r0)
            mix_effect += 0.5 * (r0 + r1) * (w1 - w0)

    residual = total_delta - (rate_effect + mix_effect)
    dominant = "rate_effect" if abs(rate_effect) >= abs(mix_effect) else "mix_effect"
    factors = [
        FactorContribution(
            factor="rate_effect",
            label="组内单均变化（Within-Group Rate Effect）",
            base_value=round(baseline_avg, 2),
            comp_value=round(comparison_avg, 2),
            delta=round(rate_effect, 2),
            pct_change=None,
            contribution_value=round(rate_effect, 2),
            contribution_share=_safe_share(rate_effect, total_delta),
        ),
        FactorContribution(
            factor="mix_effect",
            label="结构占比变化（Mix Shift Effect）",
            base_value=round(total_base_vol, 2),
            comp_value=round(total_comp_vol, 2),
            delta=round(mix_effect, 2),
            pct_change=None,
            contribution_value=round(mix_effect, 2),
            contribution_share=_safe_share(mix_effect, total_delta),
        ),
    ]
    return FactorDecomposition(
        method="Kitagawa-Mix",
        baseline_total=round(baseline_avg, 2),
        comparison_total=round(comparison_avg, 2),
        total_delta=round(total_delta, 2),
        residual=round(residual, 6) + 0.0,
        dominant_factor=dominant,
        factors=factors,
    )


def rank_dimension_slices(
    raw_slices: list[dict[str, Any]],
    *,
    dimension: str,
    table: str,
    column: str,
    metric_kind: str,
    baseline_total: float,
    comparison_total: float,
    top_k: int = 5,
    receipt_id: Optional[str] = None,
    verification_status: str = "PASS",
) -> DimensionBreakdown:
    """Rank dimension slices deterministically and verify additive reconciliation against Step 1 baseline."""
    overall_delta = comparison_total - baseline_total
    slices: list[DimensionSlice] = []

    if metric_kind == "average":
        # Weighted average contribution of slice i = (w1*r1 - w0*r0) - (w1 - w0)*baseline_avg
        # Exact identity: sum_i contrib_i == comparison_avg - baseline_avg!
        tot_bv = sum(float(s.get("base_volume") or 0.0) for s in raw_slices)
        tot_cv = sum(float(s.get("comp_volume") or 0.0) for s in raw_slices)
        recomp_base = (
            sum(float(s.get("base_value") or 0.0) * float(s.get("base_volume") or 0.0) for s in raw_slices) / tot_bv
            if tot_bv > 0
            else 0.0
        )
        recomp_comp = (
            sum(float(s.get("comp_value") or 0.0) * float(s.get("comp_volume") or 0.0) for s in raw_slices) / tot_cv
            if tot_cv > 0
            else 0.0
        )
        for s in raw_slices:
            bv = float(s.get("base_volume") or 0.0)
            cv = float(s.get("comp_volume") or 0.0)
            b_val = float(s.get("base_value") or 0.0)
            c_val = float(s.get("comp_value") or 0.0)
            w0 = bv / tot_bv if tot_bv > 0 else 0.0
            w1 = cv / tot_cv if tot_cv > 0 else 0.0
            # Exact weighted-mean contribution (sums exactly to comparison_avg - baseline_avg)
            contrib = (w1 * c_val - w0 * b_val) - (w1 - w0) * baseline_total
            slices.append(
                DimensionSlice(
                    value=str(s["value"]),
                    base_value=round(b_val, 2),
                    comp_value=round(c_val, 2),
                    delta=round(contrib, 2),
                    pct_change=_safe_pct_change(b_val, c_val),
                    share_of_total_delta=_safe_share(contrib, overall_delta),
                    base_volume=round(bv, 2),
                    comp_volume=round(cv, 2),
                )
            )
        sum_base, sum_comp = recomp_base, recomp_comp
    else:
        sum_base = 0.0
        sum_comp = 0.0
        for s in raw_slices:
            b_val = float(s.get("base_value") or 0.0)
            c_val = float(s.get("comp_value") or 0.0)
            sum_base += b_val
            sum_comp += c_val
            d = c_val - b_val
            slices.append(
                DimensionSlice(
                    value=str(s["value"]),
                    base_value=round(b_val, 2),
                    comp_value=round(c_val, 2),
                    delta=round(d, 2),
                    pct_change=_safe_pct_change(b_val, c_val),
                    share_of_total_delta=_safe_share(d, overall_delta),
                    base_volume=round(float(s["base_volume"]), 2) if s.get("base_volume") is not None else None,
                    comp_volume=round(float(s["comp_volume"]), 2) if s.get("comp_volume") is not None else None,
                )
            )

    gap_base = abs(sum_base - baseline_total)
    gap_comp = abs(sum_comp - comparison_total)
    max_gap = max(gap_base, gap_comp)
    tol = max(0.05, 1e-4 * max(abs(baseline_total), abs(comparison_total), 1.0))
    reconciled = max_gap <= tol

    positives = sorted([s for s in slices if s.delta > 0], key=lambda x: (-x.delta, x.value))
    negatives = sorted([s for s in slices if s.delta < 0], key=lambda x: (x.delta, x.value))

    if overall_delta > 0 and positives:
        primary = positives[0]
    elif overall_delta < 0 and negatives:
        primary = negatives[0]
    elif slices:
        primary = max(slices, key=lambda x: abs(x.delta))
    else:
        primary = None

    return DimensionBreakdown(
        dimension=dimension,
        table=table,
        column=column,
        metric_kind=metric_kind,
        total_base=round(sum_base, 2),
        total_comp=round(sum_comp, 2),
        total_delta=round(sum_comp - sum_base, 2),
        reconciled=reconciled,
        reconciliation_gap=round(max_gap, 4),
        primary_driver=primary,
        top_positive_drivers=positives[:top_k],
        top_negative_drags=negatives[:top_k],
        all_slices_count=len(slices),
        receipt_id=receipt_id,
        verification_status=verification_status,
    )
