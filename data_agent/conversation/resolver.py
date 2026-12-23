"""Context resolution, constraint inheritance, and token-budgeted tiered conversation memory."""

from __future__ import annotations

import json
import re
from typing import Any

from ..harness.runtime import conservative_tokens
from .models import AnalysisContext, ConversationState, IntentRoute, TurnRecord


def _dedupe(items: list[str]) -> list[str]:
    seen: set[str] = set()
    out: list[str] = []
    for item in items:
        norm = item.strip()
        key = norm.casefold()
        if norm and key not in seen:
            seen.add(key)
            out.append(norm)
    return out


def _matches_removed(constraint: str, removed: list[str]) -> bool:
    c_low = constraint.casefold()
    for rem in removed:
        r_low = rem.casefold()
        if r_low and (r_low == c_low or r_low in c_low or c_low in r_low):
            return True
    return False


def build_tiered_memory(
    state: ConversationState,
    *,
    max_recent_turns: int = 5,
    max_context_tokens: int = 3000,
) -> dict[str, Any]:
    """Assemble bounded tiered memory: structured state + recent turn summaries + compressed summary.

    Never dumps full raw tables into prompt context; enforces token budget using conservative_tokens.
    """
    active_snapshot = state.active_context.compact_summary()
    candidates = state.turns[-max_recent_turns:] if max_recent_turns > 0 else []

    def _summarize_turn(turn: TurnRecord) -> dict[str, Any]:
        entry: dict[str, Any] = {
            "turn_id": turn.turn_id,
            "raw_question": turn.raw_question,
            "standalone_question": turn.standalone_question,
            "intent": turn.intent_route.get("intent"),
            "decision": turn.decision,
            "execution_path": turn.execution_path,
        }
        if turn.result and turn.decision == "AUTO_DELIVER":
            entry["result_summary"] = {
                "columns": turn.result.get("columns", []),
                "row_count": len(turn.result.get("rows", [])),
                "truncated": bool(turn.result.get("truncated", False)),
                "sample_rows": turn.result.get("rows", [])[:4],
            }
        elif turn.decision == "STOP_WITH_DATA_GAP" and turn.receipt:
            entry["gap_evidence"] = (turn.receipt.get("confidence") or {}).get("gap_evidence")
        elif turn.decision == "NEEDS_HUMAN_REVIEW":
            entry["unconfirmed_notice"] = "Candidate results are NOT confirmed facts."
        if turn.context_after:
            ctx = AnalysisContext.from_dict(turn.context_after)
            entry["constraints"] = {
                "time_range": ctx.time_range,
                "filters": ctx.filters,
                "granularity": ctx.granularity,
                "metric_ids": ctx.metric_ids,
            }
        return entry

    recent = [_summarize_turn(t) for t in candidates]
    summary_text = state.summary

    # Enforce token budget by trimming oldest recent turns first, then truncating summary.
    while recent:
        probe = [
            {
                "role": "user",
                "content": json.dumps(
                    {"active": active_snapshot, "recent": recent, "summary": summary_text},
                    ensure_ascii=False,
                ),
            }
        ]
        if conservative_tokens(probe) <= max_context_tokens:
            break
        recent.pop(0)

    if len(summary_text) > 800:
        probe = [
            {
                "role": "user",
                "content": json.dumps(
                    {"active": active_snapshot, "recent": recent, "summary": summary_text},
                    ensure_ascii=False,
                ),
            }
        ]
        if conservative_tokens(probe) > max_context_tokens:
            summary_text = summary_text[-800:]

    return {
        "active_context": active_snapshot,
        "recent_turns": recent,
        "summary": summary_text,
        "trimmed_turn_count": max(0, len(state.turns) - len(recent)),
    }


def update_conversation_summary(state: ConversationState, *, keep_recent: int = 4) -> str:
    """Compress older turns into a concise chronological summary without altering confirmed constraints."""
    if len(state.turns) <= keep_recent:
        return state.summary
    older = state.turns[:-keep_recent]
    lines: list[str] = []
    for t in older[-8:]:
        intent = t.intent_route.get("intent", "TASK")
        status = t.decision or t.execution_path
        lines.append(f"[{t.turn_id}|{intent}|{status}] {t.standalone_question or t.raw_question}")
    return "\n".join(lines)


def select_base_context(
    state: ConversationState,
    referenced_turn_ids: list[str],
    *,
    explicit_reference_turn_id: str | None = None,
) -> tuple[AnalysisContext, TurnRecord | None]:
    """Resolve base context by priority: explicit reference > router reference > latest valid context."""
    target_id = explicit_reference_turn_id or (referenced_turn_ids[0] if referenced_turn_ids else None)
    if target_id:
        for turn in reversed(state.turns):
            if turn.turn_id == target_id:
                ctx = AnalysisContext.from_dict(turn.context_after)
                if not ctx.is_empty():
                    return ctx, turn
                return AnalysisContext.from_dict(turn.context_before), turn

    # Fall back to latest turn with a non-empty context (preferring AUTO_DELIVER).
    for turn in reversed(state.turns):
        if turn.decision == "AUTO_DELIVER":
            ctx = AnalysisContext.from_dict(turn.context_after)
            if not ctx.is_empty():
                return ctx, turn

    if not state.active_context.is_empty():
        last_turn = state.turns[-1] if state.turns else None
        return AnalysisContext.from_dict(state.active_context.to_dict()), last_turn

    return AnalysisContext(), (state.turns[-1] if state.turns else None)


def resolve_context(
    base_context: AnalysisContext,
    route: IntentRoute,
    raw_question: str,
    *,
    data_fingerprint: str,
    metric_fingerprint: str,
) -> tuple[AnalysisContext, dict[str, list[str]], str]:
    """Merge constraints according to intent and priority, returning (next_context, context_diff, standalone_question)."""
    if route.intent == "NEW_TASK":
        next_ctx = AnalysisContext(
            original_question=raw_question,
            standalone_question=route.standalone_question or raw_question,
            topic=route.topic or raw_question[:60],
            metric_ids=list(route.metric_ids or []),
            time_range=route.time_range or "",
            filters=_dedupe(list(route.added_constraints)),
            group_by=list(route.group_by or []),
            granularity=route.granularity or "",
            sort_by=route.sort_by or "",
            top_k=route.top_k,
            comparison=route.comparison or "",
            data_fingerprint=data_fingerprint,
            metric_fingerprint=metric_fingerprint,
            confirmed_constraints=_dedupe(list(route.added_constraints)),
        )
        diff = {
            "inherited": [],
            "added": _dedupe(list(route.added_constraints)),
            "updated": [],
            "removed": _dedupe(
                [
                    *(base_context.filters or []),
                    *([f"time_range={base_context.time_range}"] if base_context.time_range else []),
                ]
            ),
        }
        return next_ctx, diff, next_ctx.standalone_question

    if route.intent in {"VERIFY", "CLARIFY"}:
        preserved = AnalysisContext.from_dict(base_context.to_dict())
        preserved.data_fingerprint = data_fingerprint
        preserved.metric_fingerprint = metric_fingerprint
        if route.intent == "CLARIFY":
            preserved.pending_clarifications = list(route.ambiguities)
        diff = {
            "inherited": _dedupe(list(route.inherited_constraints or base_context.confirmed_constraints)),
            "added": [],
            "updated": [],
            "removed": [],
        }
        standalone = route.standalone_question or raw_question
        return preserved, diff, standalone

    # REFINE / DRILL_DOWN / COMPARE / EXPLAIN: inherit unchanged constraints, apply updates & removals.
    removed = list(route.removed_constraints)
    kept_filters = [f for f in base_context.filters if not _matches_removed(f, removed)]
    kept_confirmed = [c for c in base_context.confirmed_constraints if not _matches_removed(c, removed)]

    merged_filters = _dedupe([*kept_filters, *route.added_constraints])
    merged_confirmed = _dedupe([*kept_confirmed, *route.inherited_constraints, *route.added_constraints])

    # Apply updated_constraints (e.g. "quarter -> month" or "2017 -> 2018")
    for upd in route.updated_constraints:
        if "->" in upd:
            old_part, new_part = [p.strip() for p in upd.split("->", 1)]
            merged_filters = [f for f in merged_filters if not _matches_removed(f, [old_part])]
            merged_confirmed = [c for c in merged_confirmed if not _matches_removed(c, [old_part])]
            if new_part:
                merged_confirmed = _dedupe([*merged_confirmed, new_part])

    time_range = route.time_range if route.time_range is not None else base_context.time_range
    if any(_matches_removed(time_range, [r]) for r in removed) and route.time_range is None:
        time_range = ""

    granularity = route.granularity if route.granularity is not None else base_context.granularity
    group_by = list(route.group_by) if route.group_by is not None else list(base_context.group_by)
    metric_ids = list(route.metric_ids) if route.metric_ids is not None else list(base_context.metric_ids)
    sort_by = route.sort_by if route.sort_by is not None else base_context.sort_by
    top_k = route.top_k if route.top_k is not None else base_context.top_k
    comparison = route.comparison if route.comparison is not None else base_context.comparison

    standalone = route.standalone_question or _fallback_rewrite(raw_question, base_context, merged_filters, time_range, granularity)

    next_ctx = AnalysisContext(
        original_question=raw_question,
        standalone_question=standalone,
        topic=route.topic or base_context.topic or standalone[:60],
        metric_ids=metric_ids,
        metric_definitions=dict(base_context.metric_definitions),
        tables=list(base_context.tables),
        columns=list(base_context.columns),
        time_range=time_range,
        time_field=base_context.time_field,
        filters=merged_filters,
        group_by=group_by,
        granularity=granularity,
        sort_by=sort_by,
        top_k=top_k,
        comparison=comparison,
        last_sql=base_context.last_sql,
        result_ref=base_context.result_ref,
        receipt_ref=base_context.receipt_ref,
        decision=base_context.decision,
        data_fingerprint=data_fingerprint,
        metric_fingerprint=metric_fingerprint,
        confirmed_constraints=merged_confirmed,
        inferred_constraints=list(base_context.inferred_constraints),
        pending_clarifications=[],
    )

    inherited = _dedupe(
        route.inherited_constraints
        or [c for c in base_context.confirmed_constraints if not _matches_removed(c, removed)]
    )
    diff = {
        "inherited": inherited,
        "added": _dedupe(list(route.added_constraints)),
        "updated": _dedupe(list(route.updated_constraints)),
        "removed": _dedupe(removed),
    }
    return next_ctx, diff, standalone


def _fallback_rewrite(
    raw_question: str,
    base: AnalysisContext,
    filters: list[str],
    time_range: str,
    granularity: str,
) -> str:
    parts = [raw_question]
    context_notes = []
    if base.standalone_question:
        context_notes.append(f"基于上一轮问题「{base.standalone_question}」")
    if time_range:
        context_notes.append(f"时间范围：{time_range}")
    if granularity:
        context_notes.append(f"聚合粒度：{granularity}")
    if filters:
        context_notes.append("筛选条件：" + "、".join(filters))
    if context_notes:
        parts.append("（" + "；".join(context_notes) + "）")
    return "".join(parts)


def is_ambiguous_pronoun_removal(question: str, base_context: AnalysisContext) -> bool:
    """Detect bare ambiguous removal/modification pronouns when multiple candidate constraints exist."""
    q = question.strip().lower()
    bare_patterns = (
        r"^(把)?(这个|那个|它|这一项|这个条件|那个条件)(去掉|删掉|删除|移除|取消)[。！？!?.]*$",
        r"^(remove|drop|delete|exclude)\s+(this|that|it)[.?!]*$",
    )
    if not any(re.match(pat, q) for pat in bare_patterns):
        return False
    candidates = _dedupe([*base_context.filters, *base_context.metric_ids, *base_context.confirmed_constraints])
    return len(candidates) >= 2
