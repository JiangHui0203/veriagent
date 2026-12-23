"""Evaluation metrics and Baseline A / Baseline B / Proposed runner for multi-turn dialogues."""

from __future__ import annotations

from typing import Any, Callable

from ..data_agent.conversation import ConversationEngine, ConversationStore
from ..data_agent.harness.generic_runtime import analyze_question
from ..data_agent.harness.routing import GREEN
from ..data_agent.workspace import Workspace, WorkspaceManager


def _token_overlap(expected: list[str], actual: list[str]) -> bool:
    if not expected:
        return True
    joined_actual = " ".join(actual).casefold()
    matched = sum(1 for item in expected if item.casefold() in joined_actual)
    return matched / len(expected) >= 0.5


def score_multi_turn_runs(
    dialogs: list[dict[str, Any]],
    dialog_results: list[dict[str, Any]],
) -> dict[str, Any]:
    """Compute all 9 multi-turn evaluation metrics without fabricating unmeasured numbers."""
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

    by_id = {r["dialog_id"]: r for r in dialog_results}
    for dialog in dialogs:
        rec = by_id.get(dialog["dialog_id"])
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

    return {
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
            out = analyze_question(workspace, client_factory(0.0), turn_spec["question"], n_samples=n_samples)
            turns_out.append(
                {
                    "raw_question": turn_spec["question"],
                    "decision": out["delivery"]["decision"],
                    "run_id": "baseline_a",
                    "execution_path": "recompute",
                    "receipt": out.get("receipt"),
                    "intent_route": {"intent": "NEW_TASK"},
                    "context_diff": {},
                    "trace": {},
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
            out = analyze_question(workspace, client_factory(0.0), prompt, n_samples=n_samples)
            ans_text = (out.get("answer") or {}).get("answer", "")
            raw_history.append(f"User: {q}\nAssistant: {ans_text}")
            turns_out.append(
                {
                    "raw_question": q,
                    "decision": out["delivery"]["decision"],
                    "run_id": "baseline_b",
                    "execution_path": "recompute",
                    "receipt": out.get("receipt"),
                    "intent_route": {"intent": "REFINE" if len(raw_history) > 1 else "NEW_TASK"},
                    "context_diff": {},
                    "trace": {},
                }
            )
        return {"dialog_id": dialog["dialog_id"], "method": method, "turns": turns_out}

    raise ValueError(f"Unknown method: {method!r}")
