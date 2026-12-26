"""Evaluation metrics and Baseline A / Baseline B / Proposed runner for multi-turn dialogues."""

from __future__ import annotations

import time
from decimal import Decimal
from pathlib import Path
from typing import Any, Callable, Mapping, Optional

from ..core.sql_sandbox import execute_readonly_query
from ..data_agent.conversation import ConversationEngine, ConversationStore
from ..data_agent.conversation.engine import _collect_run_tokens
from ..data_agent.harness.generic_runtime import analyze_question
from ..data_agent.workspace import Workspace, WorkspaceManager
from .core.numeric import (
    is_count_column,
    numeric_equal,
    tabular_results_match,
    to_decimal,
)
from .multi_turn_tasks import MULTI_TURN_GOLD_SQL


def _token_overlap(expected: list[str], actual: list[str]) -> bool:
    if not expected:
        return True
    joined_actual = " ".join(actual).casefold()
    matched = sum(1 for item in expected if item.casefold() in joined_actual)
    return matched / len(expected) >= 0.5


def evaluate_gold_sql_map(
    database_path: Path,
    dialogs: list[dict[str, Any]],
    *,
    gold_sql_map: Optional[Mapping[tuple[str, int], str]] = None,
) -> dict[tuple[str, int], dict[str, Any]]:
    """Execute deterministic gold SQL against DuckDB (sandboxed read-only) for each dialog turn."""
    sql_map = MULTI_TURN_GOLD_SQL if gold_sql_map is None else gold_sql_map
    evaluated: dict[tuple[str, int], dict[str, Any]] = {}
    for dialog in dialogs:
        did = dialog["dialog_id"]
        for spec in dialog["turns"]:
            turn_no = int(spec["turn"])
            sql = spec.get("expected_sql") or sql_map.get((did, turn_no))
            if not sql:
                continue
            res = execute_readonly_query(Path(database_path), sql, max_rows=1000)
            evaluated[(did, turn_no)] = {
                "columns": res["columns"],
                "rows": [list(r) for r in res["rows"]],
                "row_count": res["returned_rows"],
            }
    return evaluated


def match_turn_numeric_result(
    actual_result: Optional[Mapping[str, Any]],
    expected_result: Optional[Mapping[str, Any]],
    *,
    abs_tol: Decimal = Decimal("0.02"),
) -> bool:
    """Deterministically check whether an actual DuckDB turn result matches gold numbers.

    1. Direct tabular match (order-insensitive, exact for counts, ±0.02 for floats).
    2. Fallback numeric-signature match when dimension formatting differs (e.g.
       `'2017-Q1'` vs `1` or `'2017-10'` vs `10`): enforces exact row count, exact
       count columns, matching numeric values per row, and matching non-numeric
       categorical labels (e.g. state codes `'SP'`, `'RJ'`).
    """
    if not isinstance(actual_result, Mapping) or not isinstance(expected_result, Mapping):
        return False
    if tabular_results_match(actual_result, expected_result, abs_tol=abs_tol, order_sensitive=False):
        return True

    a_rows = list(actual_result.get("rows") or [])
    e_cols = list(expected_result.get("columns") or [])
    e_rows = list(expected_result.get("rows") or [])
    if len(a_rows) != len(e_rows) or not e_rows:
        return False

    # Classify expected columns into pure-numeric metric columns vs non-numeric dimension labels.
    # Ignore integer-only period columns like `quarter` (1..4) in pure numeric extraction when
    # there are other numeric metric columns, since models may format quarter as `'2017-Q1'`.
    period_col_names = {"quarter", "month", "year", "order_month", "order_quarter"}
    metric_indices: list[int] = []
    label_indices: list[int] = []
    for idx, col in enumerate(e_cols):
        col_l = str(col).strip().lower()
        col_vals = [row[idx] for row in e_rows if idx < len(row)]
        all_num = bool(col_vals) and all(to_decimal(v) is not None for v in col_vals)
        if all_num and col_l not in period_col_names:
            metric_indices.append(idx)
        elif not all_num and col_l not in period_col_names:
            label_indices.append(idx)

    if not metric_indices:
        return False

    def _row_matches(a_row: list[Any], e_row: list[Any]) -> bool:
        a_nums = [to_decimal(v) for v in a_row if to_decimal(v) is not None]
        a_strs = [str(v).strip().casefold() for v in a_row if v is not None]

        # Every expected categorical label (e.g. customer_state='SP') must appear in actual row.
        for li in label_indices:
            lbl = str(e_row[li]).strip().casefold()
            if lbl and lbl not in a_strs:
                return False

        # Every expected metric value must match a distinct numeric value in actual row.
        used_a: set[int] = set()
        for mi in metric_indices:
            col_name = str(e_cols[mi]) if mi < len(e_cols) else ""
            exact = is_count_column(col_name)
            matched_idx = None
            for ai, aval in enumerate(a_nums):
                if ai in used_a:
                    continue
                if numeric_equal(aval, e_row[mi], is_count=exact, abs_tol=abs_tol):
                    matched_idx = ai
                    break
            if matched_idx is None:
                return False
            used_a.add(matched_idx)
        return True

    unmatched = list(range(len(a_rows)))
    for e_row in e_rows:
        found = None
        for pos, a_idx in enumerate(unmatched):
            if _row_matches(list(a_rows[a_idx]), list(e_row)):
                found = pos
                break
        if found is None:
            return False
        unmatched.pop(found)
    return True


def score_multi_turn_runs(
    dialogs: list[dict[str, Any]],
    dialog_results: list[dict[str, Any]],
    *,
    database_path: Optional[Path] = None,
    gold_results: Optional[Mapping[tuple[str, int], Mapping[str, Any]]] = None,
    enforce_numeric_in_e2e: Optional[bool] = None,
) -> dict[str, Any]:
    """Compute multi-turn evaluation metrics (9 core metrics + deterministic numeric assertions)."""
    resolved_gold: dict[tuple[str, int], Mapping[str, Any]] = {}
    if gold_results is not None:
        resolved_gold = {k: v for k, v in gold_results.items()}
    elif database_path is not None:
        resolved_gold = evaluate_gold_sql_map(Path(database_path), dialogs)

    enforce_numeric = (
        bool(resolved_gold)
        if enforce_numeric_in_e2e is None
        else bool(enforce_numeric_in_e2e)
    )

    total_turns = 0
    intent_hits = 0
    inherit_total = 0
    inherit_hits = 0
    mod_total = 0
    mod_hits = 0
    turn_passes = 0
    dialog_all_passes = 0
    ungrounded_reuse = 0
    reuse_opportunities = 0
    unnecessary_sql = 0
    total_tokens = 0
    total_latency_ms = 0.0
    numeric_checked = 0
    numeric_passed = 0

    by_id = {r["dialog_id"]: r for r in dialog_results}
    for dialog in dialogs:
        did = dialog["dialog_id"]
        rec = by_id.get(did)
        if not rec:
            continue
        all_ok = True
        for spec, actual in zip(dialog["turns"], rec["turns"]):
            total_turns += 1
            intent = (actual.get("intent_route") or {}).get("intent")
            if intent == spec["expected_intent"]:
                intent_hits += 1

            diff = actual.get("context_diff") or {}
            if spec["expected_inherited"]:
                inherit_total += 1
                if _token_overlap(spec["expected_inherited"], diff.get("inherited") or []):
                    inherit_hits += 1

            expected_mods = [*spec["expected_updated"], *spec["expected_removed"]]
            if expected_mods:
                mod_total += 1
                actual_mods = [*(diff.get("updated") or []), *(diff.get("removed") or [])]
                if _token_overlap(expected_mods, actual_mods):
                    mod_hits += 1

            outcome_ok = actual.get("decision") == spec["expected_outcome"]

            turn_key = (did, int(spec["turn"]))
            if turn_key in resolved_gold:
                numeric_checked += 1
                actual_res = actual.get("result") or (actual.get("receipt") or {}).get("result")
                num_ok = match_turn_numeric_result(actual_res, resolved_gold[turn_key])
                if num_ok:
                    numeric_passed += 1
                if enforce_numeric and not num_ok:
                    outcome_ok = False

            if outcome_ok:
                turn_passes += 1
            else:
                all_ok = False

            if not spec["expected_requires_execution"]:
                reuse_opportunities += 1
                if actual.get("run_id") is not None:
                    unnecessary_sql += 1

            if actual.get("execution_path") == "evidence_reuse" and not actual.get("receipt"):
                ungrounded_reuse += 1

            trace = actual.get("trace") or {}
            total_tokens += int(trace.get("prompt_tokens") or 0) + int(trace.get("completion_tokens") or 0)
            total_latency_ms += float(trace.get("elapsed_ms") or 0.0)

        if all_ok and len(rec["turns"]) == len(dialog["turns"]):
            dialog_all_passes += 1

    metrics: dict[str, Any] = {
        "dialog_count": len(dialogs),
        "turn_count": total_turns,
        "intent_accuracy": round(intent_hits / total_turns, 4) if total_turns else 0.0,
        "inheritance_accuracy": round(inherit_hits / inherit_total, 4) if inherit_total else 1.0,
        "modification_removal_accuracy": round(mod_hits / mod_total, 4) if mod_total else 1.0,
        "turn_e2e_pass_rate": round(turn_passes / total_turns, 4) if total_turns else 0.0,
        "conversation_all_pass_rate": round(dialog_all_passes / len(dialogs), 4) if dialogs else 0.0,
        "ungrounded_history_reuse_rate": round(ungrounded_reuse / total_turns, 4) if total_turns else 0.0,
        "unnecessary_sql_execution_rate": (
            round(unnecessary_sql / reuse_opportunities, 4) if reuse_opportunities else 0.0
        ),
        "avg_tokens_per_turn": round(total_tokens / total_turns, 1) if total_turns else 0.0,
        "avg_latency_ms": round(total_latency_ms / total_turns, 1) if total_turns else 0.0,
    }
    if numeric_checked > 0:
        metrics["numeric_checked_turns"] = numeric_checked
        metrics["numeric_passed_turns"] = numeric_passed
        metrics["numeric_accuracy"] = round(numeric_passed / numeric_checked, 4)
    return metrics


def run_method_on_dialog(
    method: str,
    workspace: Workspace,
    manager: WorkspaceManager,
    dialog: dict[str, Any],
    client_factory: Callable[[float], Any],
    *,
    n_samples: int = 1,
) -> dict[str, Any]:
    """Run one of {'baseline_a', 'baseline_b', 'proposed'} on a multi-turn dialog."""
    if method == "proposed":
        store = ConversationStore(manager)
        engine = ConversationEngine(manager, store)
        conv = store.create(workspace, title=dialog["dialog_id"])
        turns_out = []
        for turn_spec in dialog["turns"]:
            t = engine.submit_turn(
                workspace,
                conv.conversation_id,
                turn_spec["question"],
                client_factory,
                n_samples=n_samples,
            )
            turns_out.append(t.to_dict())
        return {"dialog_id": dialog["dialog_id"], "method": method, "turns": turns_out}

    if method == "baseline_a":
        # Independent single-turn analysis without any prior context.
        turns_out = []
        for turn_spec in dialog["turns"]:
            started = time.perf_counter()
            out = analyze_question(workspace, client_factory(0.0), turn_spec["question"], n_samples=n_samples)
            elapsed_ms = round((time.perf_counter() - started) * 1000.0, 1)
            llm_calls, pt, ct = _collect_run_tokens(out)
            receipt = out.get("receipt")
            turns_out.append(
                {
                    "raw_question": turn_spec["question"],
                    "decision": out["delivery"]["decision"],
                    "run_id": out.get("run_id") or "baseline_a",
                    "execution_path": "recompute",
                    "receipt": receipt,
                    "result": (receipt or {}).get("result"),
                    "intent_route": {"intent": "NEW_TASK"},
                    "context_diff": {},
                    "trace": {
                        "llm_calls": llm_calls,
                        "prompt_tokens": pt,
                        "completion_tokens": ct,
                        "elapsed_ms": elapsed_ms,
                    },
                }
            )
        return {"dialog_id": dialog["dialog_id"], "method": method, "turns": turns_out}

    if method == "baseline_b":
        # Naive raw chat-history concatenation fed into single-turn analyze_question.
        turns_out = []
        raw_history: list[str] = []
        for turn_spec in dialog["turns"]:
            q = turn_spec["question"]
            prompt = ("\n".join(raw_history) + "\nCurrent question: " + q) if raw_history else q
            started = time.perf_counter()
            out = analyze_question(workspace, client_factory(0.0), prompt, n_samples=n_samples)
            elapsed_ms = round((time.perf_counter() - started) * 1000.0, 1)
            llm_calls, pt, ct = _collect_run_tokens(out)
            ans_text = (out.get("answer") or {}).get("answer", "")
            raw_history.append(f"User: {q}\nAssistant: {ans_text}")
            receipt = out.get("receipt")
            turns_out.append(
                {
                    "raw_question": q,
                    "decision": out["delivery"]["decision"],
                    "run_id": out.get("run_id") or "baseline_b",
                    "execution_path": "recompute",
                    "receipt": receipt,
                    "result": (receipt or {}).get("result"),
                    "intent_route": {"intent": "REFINE" if len(raw_history) > 1 else "NEW_TASK"},
                    "context_diff": {},
                    "trace": {
                        "llm_calls": llm_calls,
                        "prompt_tokens": pt,
                        "completion_tokens": ct,
                        "elapsed_ms": elapsed_ms,
                    },
                }
            )
        return {"dialog_id": dialog["dialog_id"], "method": method, "turns": turns_out}

    raise ValueError(f"Unknown method: {method!r}")
