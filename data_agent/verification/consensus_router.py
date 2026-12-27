"""Unified execution consensus router supporting strict Olist and semantic generic voting modes."""

from __future__ import annotations

from decimal import Decimal
import json
import re
from typing import Any, Literal


GREEN = "AUTO_DELIVER"
YELLOW = "NEEDS_HUMAN_REVIEW"
RED = "STOP_WITH_DATA_GAP"

_MONTH_START_RE = re.compile(r"\d{4}-\d{2}-01(?:[T ]00:00:00(?:\.0+)?)?")


def normalize_strict(candidate: dict[str, Any]) -> list[Any] | None:
    """Exact column-name + exact Decimal representation (used for frozen Olist benchmarks)."""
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


def _canonical_generic_cell(value: Any, *, collapse_month_start: bool = False) -> list[Any]:
    if type(value) in (int, float, Decimal):
        num = Decimal(str(value)).quantize(Decimal("0.01"))
        exact = format(num, "f").rstrip("0").rstrip(".")
        return ["number", exact if num else "0"]
    if isinstance(value, str):
        text = value.strip()
        if collapse_month_start and _MONTH_START_RE.fullmatch(text):
            return ["value", text[:7]]
        return ["value", text]
    return ["value", value]


def normalize_generic(candidate: dict[str, Any]) -> list[Any] | None:
    """Alias-agnostic, 0.01-rounded, YYYY-MM-01-normalized representation for generic workspaces."""
    if candidate.get("status") == "gap" and candidate.get("gap"):
        return ["gap", candidate["gap"]]
    result = candidate.get("result")
    if result is None or result.get("truncated"):
        return None
    rows = result.get("rows") or []
    columns = result.get("columns") or []
    if not columns:
        return None
    month_cols = set()
    for col_idx in range(len(columns)):
        vals = [str(r[col_idx]).strip() for r in rows if col_idx < len(r) and r[col_idx] is not None]
        if vals and all(_MONTH_START_RE.fullmatch(v) for v in vals):
            month_cols.add(col_idx)
    norm_rows = [
        [_canonical_generic_cell(row[i], collapse_month_start=(i in month_cols)) for i in range(len(columns))]
        for row in rows
    ]
    return ["result", len(columns), norm_rows]


class ConsensusRouter:
    """Single parameterized execution-cluster voting router for GREEN / YELLOW / RED triage."""

    def __init__(self, mode: Literal["strict", "generic"] = "strict") -> None:
        if mode not in {"strict", "generic"}:
            raise ValueError(f"Unknown ConsensusRouter mode: {mode!r}")
        self.mode = mode
        self._normalize = normalize_strict if mode == "strict" else normalize_generic

    def clusters(self, candidates: list[dict[str, Any]], *, executed: bool = False) -> list[dict[str, Any]]:
        grouped: dict[str, dict[str, Any]] = {}
        for c in candidates:
            if not executed and c["status"] == "failed":
                continue
            value = self._normalize(c)
            if value is None:
                continue
            key = json.dumps(value, sort_keys=True, ensure_ascii=False)
            group = grouped.setdefault(key, {"normalized": value, "samples": []})
            group["samples"].append(c["sample"])
        return sorted(grouped.values(), key=lambda g: (-len(g["samples"]), g["samples"][0]))

    def decide(
        self,
        candidates: list[dict[str, Any]],
        threshold: int,
        *,
        refusal_threshold: int | None = None,
    ) -> dict[str, Any]:
        n = len(candidates)
        if not 1 <= threshold <= n or len({c["sample"] for c in candidates}) != n:
            raise ValueError("Invalid vote threshold or duplicate samples")
        if refusal_threshold is not None and not 1 <= refusal_threshold <= n:
            raise ValueError("Invalid refusal_threshold: must be in 1..n")

        groups = self.clusters(candidates, executed=False)
        gap_groups = [g for g in groups if g["normalized"][0] == "gap"]
        result_groups = [g for g in groups if g["normalized"][0] == "result"]
        total_gap_votes = sum(len(g["samples"]) for g in gap_groups)
        top_result_votes = len(result_groups[0]["samples"]) if result_groups else 0

        votes = len(groups[0]["samples"]) if groups else 0
        winner = groups[0]["samples"][0] if groups else None
        decision = YELLOW

        if refusal_threshold is None:
            # Legacy unanimous-identical-gap mode (100% backward compatible).
            if groups:
                kind = groups[0]["normalized"][0]
                if kind == "gap" and votes == n:
                    decision = RED
                elif kind == "result" and votes >= threshold and (
                    len(groups) == 1 or votes > len(groups[1]["samples"])
                ):
                    decision = GREEN
        else:
            # Independent RED threshold: aggregate all deterministically verified gap refusals
            # while requiring strict plurality over any competing answerable result cluster.
            if gap_groups and total_gap_votes >= refusal_threshold and total_gap_votes > top_result_votes:
                decision = RED
                votes = total_gap_votes
                winner = gap_groups[0]["samples"][0]
            elif (
                result_groups
                and top_result_votes >= threshold
                and top_result_votes > total_gap_votes
                and (len(result_groups) == 1 or top_result_votes > len(result_groups[1]["samples"]))
            ):
                decision = GREEN
                votes = top_result_votes
                winner = result_groups[0]["samples"][0]

        executions = self.clusters(candidates, executed=True)
        representatives = {json.dumps(g["normalized"], sort_keys=True): g["samples"][0] for g in groups}
        top = [
            representatives.get(json.dumps(g["normalized"], sort_keys=True), g["samples"][0])
            for g in executions[:2]
        ]
        seen = {c["sql"] for c in candidates if c["sample"] in top}
        for c in candidates:
            if len(top) == 2:
                break
            if c["status"] == "failed" and (not top or c["sql"] not in seen):
                top.append(c["sample"])
                seen.add(c["sql"])

        return {
            "decision": decision,
            "votes": votes,
            "total": n,
            "threshold": threshold,
            "refusal_threshold": n if refusal_threshold is None else refusal_threshold,
            "gap_votes": total_gap_votes,
            "winner": winner,
            "top2": top,
            "clusters": groups,
            "execution_clusters": executions,
            "ineligible": [c["sample"] for c in candidates if c["status"] == "failed"],
        }
