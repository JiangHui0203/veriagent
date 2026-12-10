"""Paired cluster bootstrap; repeated runs stay inside their task/cluster."""

from collections import defaultdict
import random


def paired_difference(before, after, clusters, *, iterations=10000, seed=20261106):
    def index(cases):
        rows = {(c["task_id"], c["repeat"]): c for c in cases}
        if len(rows) != len(cases):
            raise ValueError("Duplicate task/repeat pair")
        return rows
    left, right = index(before), index(after)
    if left.keys() != right.keys():
        raise ValueError("Missing paired runs")
    if not left:
        return {"task_count": 0, "cluster_count": 0, "difference": None, "ci95": None,
                "interpretation": "NO_OBSERVATIONS"}
    by_task = defaultdict(list)
    outcomes = {"helped": 0, "harmed": 0, "both_passed": 0, "both_failed": 0}
    for key, b in left.items():
        a = right[key]
        by_task[key[0]].append(int(a["passed"]) - int(b["passed"]))
        outcome = {(False, True): "helped", (True, False): "harmed", (True, True): "both_passed", (False, False): "both_failed"}[(bool(b["passed"]), bool(a["passed"]))]
        outcomes[outcome] += 1
    effects = {task: sum(rows) / len(rows) for task, rows in by_task.items()}
    grouped = defaultdict(list)
    for task, effect in effects.items():
        grouped[clusters[task]].append(effect)
    values = list(grouped.values())
    point = sum(effects.values()) / len(effects)
    rng = random.Random(seed)
    samples = []
    if len(values) >= 2:
        for _ in range(iterations):
            draw = [v for _ in values for v in rng.choice(values)]
            samples.append(sum(draw) / len(draw))
        samples.sort()
    ci = [samples[int(0.025 * (len(samples) - 1))], samples[int(0.975 * (len(samples) - 1))]] if samples else None
    return {"pairs": len(left), "task_count": len(effects), "cluster_count": len(values),
            "difference": point, "difference_percentage_points": 100 * point, "ci95": ci,
            "method": "paired_cluster_percentile_bootstrap", "iterations": iterations, "seed": seed,
            "task_effects": effects, **outcomes,
            "interpretation": "UNCERTAIN" if ci is None or ci[0] <= 0 <= ci[1] else "POSITIVE" if ci[0] > 0 else "NEGATIVE",
            "limitations": "Exploratory hand-authored within-database tasks; few clusters or zero observed differences can yield unstable/degenerate intervals. Zero observed errors is not proof of zero risk."}
