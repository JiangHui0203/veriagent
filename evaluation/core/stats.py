"""Unified statistical primitives for VeriAgent offline evaluation and regression.

Provides a single canonical implementation for:
  - Exact two-sided McNemar test on matched discordant pairs
  - Step-down Holm-Bonferroni family-wise error rate correction
  - Paired cluster percentile bootstrap confidence intervals
  - Linear-interpolation percentiles
"""

from __future__ import annotations

import math
import random
from collections import defaultdict
from typing import Any, Mapping, Optional, Sequence, overload


def exact_mcnemar_p_value(fixed: int, regressed: int) -> float:
    """Two-sided conditional binomial test on discordant matched pairs."""
    if min(fixed, regressed) < 0:
        raise ValueError("McNemar counts must be non-negative")
    if abs(fixed - regressed) <= 1:
        return 1.0
    n = fixed + regressed
    coefficient = tail = 1
    for i in range(1, min(fixed, regressed) + 1):
        coefficient = coefficient * (n - i + 1) // i
        tail += coefficient
    return (2 * tail) / (1 << n)


def _validate_p_value(value: float) -> float:
    p = float(value)
    if math.isnan(p) or p < 0.0 or p > 1.0:
        raise ValueError(f"p-value must lie in [0, 1], got {value!r}")
    return p


@overload
def holm_bonferroni(p_values: Sequence[Optional[float]]) -> list[Optional[float]]: ...


@overload
def holm_bonferroni(p_values: Mapping[str, Optional[float]]) -> dict[str, Optional[float]]: ...


def holm_bonferroni(
    p_values: Sequence[Optional[float]] | Mapping[str, Optional[float]],
) -> list[Optional[float]] | dict[str, Optional[float]]:
    """Step-down Holm-Bonferroni adjusted p-values (preserving input order/keys).

    None entries are ignored when counting the number of tested hypotheses `m`
    and are returned as None in their original positions.
    """
    if isinstance(p_values, Mapping):
        keys = list(p_values.keys())
        adjusted_list = holm_bonferroni([p_values[k] for k in keys])
        return dict(zip(keys, adjusted_list))

    items = list(p_values)
    valid: list[tuple[int, float]] = [
        (idx, _validate_p_value(val))
        for idx, val in enumerate(items)
        if val is not None
    ]
    m = len(valid)
    result: list[Optional[float]] = [None] * len(items)
    if m == 0:
        return result

    ordered = sorted(valid, key=lambda pair: (pair[1], pair[0]))
    running_max = 0.0
    for rank, (orig_idx, raw_p) in enumerate(ordered):
        adj = min(1.0, max(running_max, (m - rank) * raw_p))
        running_max = adj
        result[orig_idx] = adj
    return result


def percentile(values: Sequence[float], pct: float) -> float:
    """Linear-interpolation percentile in [0, 100]."""
    if not values:
        return 0.0
    if pct < 0.0 or pct > 100.0:
        raise ValueError(f"pct must lie in [0, 100], got {pct!r}")
    ordered = sorted(float(v) for v in values)
    if len(ordered) == 1:
        return ordered[0]
    rank = (pct / 100.0) * (len(ordered) - 1)
    low = int(math.floor(rank))
    high = min(low + 1, len(ordered) - 1)
    frac = rank - low
    return ordered[low] + (ordered[high] - ordered[low]) * frac


def paired_cluster_bootstrap(
    task_effects: Mapping[str, float],
    clusters: Optional[Mapping[str, Any]] = None,
    *,
    iterations: int = 10000,
    seed: int = 20261106,
    alpha: float = 0.05,
) -> dict[str, Any]:
    """Paired cluster percentile bootstrap over per-task paired effects.

    Each task stays inside its assigned cluster (defaults to one cluster per task).
    Resamples clusters with replacement and evaluates the mean effect across
    drawn tasks.
    """
    if iterations < 1:
        raise ValueError("iterations must be >= 1")
    if not (0.0 < alpha < 1.0):
        raise ValueError("alpha must lie strictly in (0, 1)")
    if not task_effects:
        return {
            "task_count": 0,
            "cluster_count": 0,
            "difference": None,
            "difference_percentage_points": None,
            "ci95": None,
            "alpha": alpha,
            "method": "paired_cluster_percentile_bootstrap",
            "iterations": iterations,
            "seed": seed,
            "interpretation": "NO_OBSERVATIONS",
        }

    grouped: dict[Any, list[float]] = defaultdict(list)
    for task_id, effect in task_effects.items():
        cluster_key = clusters[task_id] if clusters is not None else task_id
        grouped[cluster_key].append(float(effect))

    values = list(grouped.values())
    point = sum(float(v) for v in task_effects.values()) / len(task_effects)
    rng = random.Random(seed)
    samples: list[float] = []
    if len(values) >= 2:
        for _ in range(iterations):
            draw = [v for _ in values for v in rng.choice(values)]
            samples.append(sum(draw) / len(draw))
        samples.sort()

    if samples:
        low_idx = int((alpha / 2.0) * (len(samples) - 1))
        high_idx = int((1.0 - alpha / 2.0) * (len(samples) - 1))
        ci: Optional[list[float]] = [samples[low_idx], samples[high_idx]]
    else:
        ci = None

    if ci is None or ci[0] <= 0.0 <= ci[1]:
        interpretation = "UNCERTAIN"
    elif ci[0] > 0.0:
        interpretation = "POSITIVE"
    else:
        interpretation = "NEGATIVE"

    return {
        "task_count": len(task_effects),
        "cluster_count": len(values),
        "difference": point,
        "difference_percentage_points": 100.0 * point,
        "ci95": ci,
        "alpha": alpha,
        "method": "paired_cluster_percentile_bootstrap",
        "iterations": iterations,
        "seed": seed,
        "interpretation": interpretation,
    }
