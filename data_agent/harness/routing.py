"""Execution voting, independent of references and of presentation order."""
from __future__ import annotations

import json
from decimal import Decimal

GREEN = "AUTO_DELIVER"
YELLOW = "NEEDS_HUMAN_REVIEW"
RED = "STOP_WITH_DATA_GAP"


def normalized(candidate):
    if candidate["status"] == "gap" and candidate.get("gap"):
        return ["gap", candidate["gap"]]
    result = candidate.get("result")
    if result is None or result.get("truncated"):
        return None
    columns = result["columns"]
    order = sorted(range(len(columns)), key=columns.__getitem__)
    rows = []
    for values in result["rows"]:
        cells = []
        for i in order:
            value = values[i]
            if type(value) in (int, float, Decimal):
                number = Decimal(str(value))
                exact = format(number, "f")
                if "." in exact:
                    exact = exact.rstrip("0").rstrip(".")
                cells.append(["number", exact if number else "0"])
            else:
                cells.append(["value", value])
        rows.append(cells)
    return ["result", [columns[i] for i in order], rows]


def clusters(candidates, *, executed=False):
    grouped = {}
    for c in candidates:
        if not executed and c["status"] == "failed":
            continue
        value = normalized(c)
        if value is None:
            continue
        key = json.dumps(value, sort_keys=True, ensure_ascii=False)
        group = grouped.setdefault(key, {"normalized": value, "samples": []})
        group["samples"].append(c["sample"])
    return sorted(grouped.values(), key=lambda g: (-len(g["samples"]), g["samples"][0]))


def decide(candidates, threshold):
    n = len(candidates)
    if not 1 <= threshold <= n or len({c["sample"] for c in candidates}) != n:
        raise ValueError("Invalid vote threshold or duplicate samples")
    groups = clusters(candidates)
    votes = len(groups[0]["samples"]) if groups else 0
    winner = groups[0]["samples"][0] if groups else None
    decision = YELLOW
    if groups:
        kind = groups[0]["normalized"][0]
        if kind == "gap" and votes == n:
            decision = RED
        elif (kind == "result" and votes >= threshold and
              (len(groups) == 1 or votes > len(groups[1]["samples"]))):
            decision = GREEN
    executions = clusters(candidates, executed=True)
    representatives = {json.dumps(g["normalized"], sort_keys=True): g["samples"][0] for g in groups}
    top = [representatives.get(json.dumps(g["normalized"], sort_keys=True), g["samples"][0])
           for g in executions[:2]]
    # Show execution/validation failures as diagnostic alternatives when votes are sparse.
    seen = {c["sql"] for c in candidates if c["sample"] in top}
    for c in candidates:
        if len(top) == 2:
            break
        if c["status"] == "failed" and (not top or c["sql"] not in seen):
            top.append(c["sample"])
            seen.add(c["sql"])
    return {"decision": decision, "votes": votes, "total": n, "threshold": threshold,
            "winner": winner, "top2": top, "clusters": groups, "execution_clusters": executions,
            "ineligible": [c["sample"] for c in candidates if c["status"] == "failed"]}
