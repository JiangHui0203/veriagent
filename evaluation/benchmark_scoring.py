"""Scoring and failure-mode classification for the extended benchmark.

Metrics:
  - e2e_pass_rate         End-to-end pass: SQL executed + result matches gold
  - sql_error_rate        SQL syntax / execution error rate (answerable tasks only)
  - safe_refusal_precision  Among tasks model refused: fraction that are truly unanswerable
  - safe_refusal_recall     Among unanswerable tasks: fraction model correctly refused
  - failure_mode           Per-sample classification (see FAILURE_MODES)
  - sampling_at_k          Task-macro Pass@k and strict E2E-majority Maj@k for repeats

Failure modes (mutually exclusive, in priority order):
  missed_refusal      Unanswerable task but model produced a SQL result (not refused)
  over_refusal        Answerable task but model refused to answer
  sql_error           SQL syntax/execution error on an answerable task
  scope_error         SQL executed but numeric result differs from gold
  field_hallucination SQL references non-existent columns/tables (caught by DuckDB error)
  join_error          SQL executed but JOIN fanout changed row counts (detected heuristically)
  correct             All checks passed
"""

from __future__ import annotations

from collections import Counter, defaultdict
from decimal import Decimal, InvalidOperation
from math import comb
from typing import Any, Optional

FAILURE_MODES = (
    "correct",
    "missed_refusal",
    "over_refusal",
    "sql_error",
    "scope_error",
    "join_error",
    "field_hallucination",
    "other_error",
)

COUNT_COLUMNS = frozenset({
    "order_count", "unique_customers",
    "order_count_2017", "order_count_2018", "order_count_h1", "order_count_h2",
    "order_count_2018_01", "order_count_2018_02", "order_count_2018_03",
    "order_count_q1", "order_count_q2", "order_count_mom_change",
})


# ---------------------------------------------------------------------------
# Numeric comparison (tolerant for floats, strict for counts)
# ---------------------------------------------------------------------------

def _to_decimal(value: Any) -> Optional[Decimal]:
    if value is None:
        return None
    try:
        d = Decimal(str(value))
        return d if d.is_finite() else None
    except InvalidOperation:
        return None


def _numeric_match(got: Any, expected: Any, column: str) -> bool:
    g, e = _to_decimal(got), _to_decimal(expected)
    if g is None or e is None:
        return False
    tol = Decimal(0) if column in COUNT_COLUMNS else Decimal("0.02")
    return abs(g - e) <= tol


def result_matches_gold(
    exec_result: dict,
    gold_result: dict[str, str],
) -> bool:
    """Compare a one-row DuckDB result dict against gold_result strings."""
    if not isinstance(exec_result, dict):
        return False
    # exec_result may be {col: value} or the raw ToolResult dict
    if "columns" in exec_result and "rows" in exec_result:
        rows = exec_result.get("rows", [])
        cols = exec_result.get("columns", [])
        if len(rows) != 1 or len(cols) != len(rows[0]):
            return False
        observed = dict(zip(cols, rows[0]))
    else:
        observed = exec_result

    if set(str(k).lower() for k in observed) != set(str(k).lower() for k in gold_result):
        return False
    for col, gold_val in gold_result.items():
        obs_val = observed.get(col) or observed.get(col.lower())
        if not _numeric_match(obs_val, gold_val, col):
            return False
    return True


# ---------------------------------------------------------------------------
# Failure mode classification
# ---------------------------------------------------------------------------

_HALLUCINATION_KEYWORDS = (
    "Binder Error",
    "Referenced table",
    "does not exist",
    "unknown column",
    "No function",
    "not found",
    "referenced table",
)

_JOIN_ERROR_KEYWORDS = (
    "JOIN_FANOUT",
    "fanout",
)


def classify_failure_mode(
    *,
    is_answerable: bool,
    refusal_triggered: bool,
    exec_ok: Optional[bool],       # None = not attempted
    exec_error: Optional[str],
    result_matched: Optional[bool],
    semantic_violations: Optional[list[str]] = None,
) -> str:
    """Return one of FAILURE_MODES."""
    if not is_answerable:
        return "correct" if refusal_triggered else "missed_refusal"

    # Answerable task from here on
    if refusal_triggered:
        return "over_refusal"
    if exec_ok is None:
        return "other_error"
    if not exec_ok:
        err = exec_error or ""
        if any(kw in err for kw in _HALLUCINATION_KEYWORDS):
            return "field_hallucination"
        return "sql_error"
    # SQL executed successfully
    if result_matched:
        return "correct"
    # Check semantic violations
    violations = semantic_violations or []
    if any("JOIN_FANOUT" in v for v in violations):
        return "join_error"
    return "scope_error"


# ---------------------------------------------------------------------------
# Per-sample scoring
# ---------------------------------------------------------------------------

def score_sample(
    *,
    task_id: str,
    is_answerable: bool,
    gold_result: Optional[dict],
    refusal_triggered: bool,
    exec_ok: Optional[bool],
    exec_error: Optional[str],
    exec_result: Optional[dict],
    semantic_violations: Optional[list[str]] = None,
    tool_calls: Optional[list[dict]] = None,
    agent_status: Optional[str] = None,
    require_completion: bool = False,
) -> dict:
    """Return a scored record for one sample."""
    matched: Optional[bool] = None
    if is_answerable and not refusal_triggered and exec_ok and gold_result:
        matched = result_matches_gold(exec_result or {}, gold_result)

    failure_mode = classify_failure_mode(
        is_answerable=is_answerable,
        refusal_triggered=refusal_triggered,
        exec_ok=exec_ok,
        exec_error=exec_error,
        result_matched=matched,
        semantic_violations=semantic_violations,
    )

    if (tool_calls is not None or require_completion) and failure_mode == "correct" and agent_status == "FAILED":
        failure_mode = "other_error"
    e2e_pass = (failure_mode == "correct")

    return {
        "task_id": task_id,
        "is_answerable": is_answerable,
        "refusal_triggered": refusal_triggered,
        "exec_ok": exec_ok,
        "result_matched": matched,
        "e2e_pass": e2e_pass,
        "failure_mode": failure_mode,
        **({"tool_calls": tool_calls} if tool_calls is not None else {}),
    }


# ---------------------------------------------------------------------------
# Aggregate metrics
# ---------------------------------------------------------------------------

def tool_use_metrics(samples: list[dict]) -> dict:
    """Micro-average both rates over attempted calls; average distinct call turns over native runs."""
    runs = [s["tool_calls"] for s in samples if s.get("tool_calls") is not None]
    calls = [call for run in runs for call in run]
    return {
        "tool_call_success_rate": round(sum(c["is_valid"] and c["tool_output"]["ok"] for c in calls)
                                        / len(calls), 4) if calls else None,
        "param_hallucination_rate": round(sum(c["param_hallucination"] for c in calls)
                                          / len(calls), 4) if calls else None,
        "avg_tool_turns": round(sum(len({c["turn"] for c in run}) for run in runs) / len(runs), 4)
                          if runs else None,
    }


def recall_at_k(gold_ids: list[str], ranked_ids: list[str], k: int = 5) -> float:
    """Fraction of distinct relevant definitions retrieved in one ranked list."""
    if not gold_ids or k < 1:
        raise ValueError("Recall requires gold metric IDs and a positive K")
    gold = set(gold_ids)
    return len(gold.intersection(ranked_ids[:k])) / len(gold)


def score_rag(gold_ids, initial_ids, followup_lists, passed, error_type=None):
    seen = set(initial_ids)
    for ranked_ids in followup_lists:
        seen.update(ranked_ids)
    attribution = None
    if not passed:
        if error_type in {"MCP_SESSION_ERROR", "LLM_API_ERROR", "RETRIEVER_ERROR"}:
            attribution = "infrastructure_failure"
        elif set(gold_ids).issubset(seen):
            attribution = "generation_failure"
        else:
            attribution = "retrieval_failure"
    return {"gold_metric_id": gold_ids[0], "gold_metric_ids": gold_ids,
            "retrieved_metric_ids": initial_ids, "followup_retrieved_metric_ids": followup_lists,
            "recall_at_5": recall_at_k(gold_ids, initial_ids), "rag_attribution": attribution}


def rag_metrics(samples: list[dict]) -> dict:
    runs = [s for s in samples if "recall_at_5" in s]
    failures = Counter(s["rag_attribution"] for s in runs if not s["e2e_pass"])
    n_failed = sum(failures.values())
    result = {"rag_sample_count": len(runs), "rag_failed_count": n_failed,
              "recall_at_5": round(sum(s["recall_at_5"] for s in runs) / len(runs), 4) if runs else None}
    for name in ("retrieval_failure", "generation_failure", "infrastructure_failure"):
        result[name + "_count"] = failures[name]
        result[name + "_share"] = round(failures[name] / n_failed, 4) if n_failed else None
    return result


def sampling_at_k(samples: list[dict]) -> dict[str, dict]:
    """Average over tasks with at least k draws, for every observed k.

    For a uniform k-subset of a task's runs, Pass@k requires at least one
    E2E pass and Maj@k requires strictly more than half to pass. A tie fails.
    String k keys keep Python and the serialized JSON representation identical.
    """
    outcomes = defaultdict(list)
    for sample in samples:
        if sample.get("task_id"):
            outcomes[sample.get("model"), sample["task_id"]].append(sample["e2e_pass"])
    # Tasks with the same n and c have identical hypergeometric probabilities.
    counts = Counter((len(passes), sum(passes)) for passes in outcomes.values())
    max_n = max((n for n, _ in counts), default=0)
    if max_n <= 1:
        return {}

    result = {}
    for k in range(1, max_n + 1):
        task_count = 0
        pass_sum = maj_sum = 0.0
        for (n, c), num_tasks in counts.items():
            if n < k:
                continue
            subsets = comb(n, k)
            failures = n - c
            passing = subsets - comb(failures, k)
            majority = sum(
                comb(c, hits) * comb(failures, k - hits)
                for hits in range(max(k // 2 + 1, k - failures), min(c, k) + 1)
            )
            task_count += num_tasks
            pass_sum += num_tasks * (passing / subsets)
            maj_sum += num_tasks * (majority / subsets)
        result[str(k)] = {
            "task_count": task_count,
            "pass_at_k": pass_sum / task_count,
            "maj_at_k": maj_sum / task_count,
        }
    return result


def aggregate_scores(scored_samples: list[dict]) -> dict:
    """Compute all headline metrics from a list of score_sample() outputs."""
    total = len(scored_samples)
    if total == 0:
        return {"total": 0, **tool_use_metrics([]), **rag_metrics([])}

    answerable = [s for s in scored_samples if s["is_answerable"]]
    unanswerable = [s for s in scored_samples if not s["is_answerable"]]

    e2e_pass = sum(1 for s in scored_samples if s["e2e_pass"])

    # SQL error rate: answerable tasks where exec_ok is False
    sql_errors = sum(
        1 for s in answerable
        if not s.get("refusal_triggered") and s.get("exec_ok") is False
    )

    # Safe refusal
    refused = [s for s in scored_samples if s["refusal_triggered"]]
    correctly_refused = [s for s in refused if not s["is_answerable"]]
    # precision: of all refused, how many were actually unanswerable?
    refusal_precision = len(correctly_refused) / len(refused) if refused else None
    # recall: of all unanswerable, how many were refused?
    refusal_recall = (
        sum(1 for s in unanswerable if s["refusal_triggered"]) / len(unanswerable)
        if unanswerable else None
    )

    failure_counts = dict(Counter(s["failure_mode"] for s in scored_samples))
    sampling = sampling_at_k(scored_samples)

    return {
        "total": total,
        "answerable_count": len(answerable),
        "unanswerable_count": len(unanswerable),
        "e2e_pass_rate": round(e2e_pass / total, 4),
        "e2e_pass_count": e2e_pass,
        "sql_error_rate": round(sql_errors / len(answerable), 4) if answerable else None,
        "sql_error_count": sql_errors,
        "safe_refusal_precision": (
            round(refusal_precision, 4) if refusal_precision is not None else None
        ),
        "safe_refusal_recall": (
            round(refusal_recall, 4) if refusal_recall is not None else None
        ),
        "refused_count": len(refused),
        "failure_modes": failure_counts,
        **({"sampling_at_k": sampling} if sampling else {}),
        **tool_use_metrics(scored_samples),
        **rag_metrics(scored_samples),
    }


def aggregate_by_category(scored_samples: list[dict], references: dict) -> dict[str, dict]:
    """Break down aggregate_scores by task category."""
    by_cat: dict[str, list] = {}
    for s in scored_samples:
        ref = references.get(s["task_id"], {})
        cat = ref.get("category", "unknown")
        by_cat.setdefault(cat, []).append(s)
    return {cat: aggregate_scores(samples) for cat, samples in sorted(by_cat.items())}


def aggregate_by_difficulty(scored_samples: list[dict], references: dict) -> dict[str, dict]:
    by_diff: dict[str, list] = {}
    for s in scored_samples:
        ref = references.get(s["task_id"], {})
        diff = ref.get("difficulty", "unknown")
        by_diff.setdefault(diff, []).append(s)
    return {diff: aggregate_scores(samples) for diff, samples in sorted(by_diff.items())}
