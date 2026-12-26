"""Paired cluster bootstrap; repeated runs stay inside their task/cluster."""

from collections import defaultdict

from .core.stats import paired_cluster_bootstrap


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
        return {
            "task_count": 0,
            "cluster_count": 0,
            "difference": None,
            "ci95": None,
            "interpretation": "NO_OBSERVATIONS",
        }
    by_task = defaultdict(list)
    outcomes = {"helped": 0, "harmed": 0, "both_passed": 0, "both_failed": 0}
    for key, b in left.items():
        a = right[key]
        by_task[key[0]].append(int(a["passed"]) - int(b["passed"]))
        outcome = {
            (False, True): "helped",
            (True, False): "harmed",
            (True, True): "both_passed",
            (False, False): "both_failed",
        }[(bool(b["passed"]), bool(a["passed"]))]
        outcomes[outcome] += 1
    effects = {task: sum(rows) / len(rows) for task, rows in by_task.items()}
    boot = paired_cluster_bootstrap(effects, clusters, iterations=iterations, seed=seed)
    return {
        "pairs": len(left),
        "task_count": boot["task_count"],
        "cluster_count": boot["cluster_count"],
        "difference": boot["difference"],
        "difference_percentage_points": boot["difference_percentage_points"],
        "ci95": boot["ci95"],
        "method": boot["method"],
        "iterations": boot["iterations"],
        "seed": boot["seed"],
        "task_effects": effects,
        **outcomes,
        "interpretation": boot["interpretation"],
        "limitations": (
            "Exploratory hand-authored within-database tasks; few clusters or zero observed "
            "differences can yield unstable/degenerate intervals. Zero observed errors is not "
            "proof of zero risk."
        ),
    }
