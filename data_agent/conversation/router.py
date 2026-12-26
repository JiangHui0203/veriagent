"""Follow-up Intent Router with deterministic policy guards (cannot bypass required verification)."""

from __future__ import annotations

import re
from typing import Any

from ..harness.routing import GREEN
from ..llm.prompts import conversation_intent_messages
from ..workspace import Workspace
from .models import AnalysisContext, ConversationState, IntentRoute, TurnRecord
from .resolver import build_tiered_memory, is_ambiguous_pronoun_removal, select_base_context


ALWAYS_EXECUTE_INTENTS = frozenset({"NEW_TASK", "REFINE", "DRILL_DOWN", "COMPARE"})

# Patterns that can be answered deterministically from a complete verified table.
DETERMINISTIC_LOOKUP_PATTERNS = (
    r"(哪|那个|哪个|什么|哪一).{0,8}(最高|最大|最多|第一|最低|最小|最少|排名|前\s*\d+|top\s*\d+)",
    r"(which|what).{0,20}(highest|largest|maximum|max|lowest|smallest|minimum|min|top\s*\d+)",
    r"(最高|最大|最低|最小).{0,8}(是|多少|哪个)",
)


def can_answer_from_verified_table(question: str, ref_turn: TurnRecord | None) -> bool:
    """Check whether the question asks for a deterministic lookup over a complete GREEN result."""
    if ref_turn is None or ref_turn.decision != GREEN:
        return False
    result = ref_turn.result
    if not result or result.get("truncated") or not result.get("rows"):
        return False
    q = question.strip().lower()
    return any(re.search(pat, q) for pat in DETERMINISTIC_LOOKUP_PATTERNS)


def enforce_execution_policy(
    question: str,
    route: IntentRoute,
    base_context: AnalysisContext,
    ref_turn: TurnRecord | None,
    *,
    is_stale: bool = False,
) -> tuple[IntentRoute, str]:
    """Programmatically verify and override router suggestions so LLM cannot skip required SQL execution.

    Returns (enforced_route, execution_path) where execution_path is one of:
      'clarify' | 'evidence_reuse' | 'recompute' | 'explain_verified'
    """
    # 1. Deterministic ambiguity guard for bare pronoun removals.
    if route.intent != "CLARIFY" and is_ambiguous_pronoun_removal(question, base_context):
        options = list(dict.fromkeys([*base_context.filters, *base_context.metric_ids]))
        enforced = IntentRoute(
            intent="CLARIFY",
            referenced_turn_ids=list(route.referenced_turn_ids),
            standalone_question=question,
            requires_execution=False,
            ambiguities=[f"Unclear pronoun reference; candidate targets: {', '.join(options)}"],
            clarification_question=(
                f"当前存在多个可移除的条件或指标（{', '.join(options)}），请明确您希望去掉哪一项？"
            ),
        )
        return enforced, "clarify"

    if route.intent == "CLARIFY":
        enforced = IntentRoute(
            **{
                **route.to_dict(),
                "requires_execution": False,
                "clarification_question": route.clarification_question
                or "当前问题存在歧义，请补充具体的指标、筛选条件或时间范围。",
            }
        )
        return enforced, "clarify"

    # 2. VERIFY inspects historical SQL, metric definitions, filters, and audit receipt directly.
    if route.intent == "VERIFY":
        if ref_turn is not None and (ref_turn.receipt is not None or ref_turn.result is not None):
            enforced = IntentRoute(**{**route.to_dict(), "requires_execution": False})
            return enforced, "evidence_reuse"
        # No historical turn to verify -> fall back to clarify
        enforced = IntentRoute(
            **{
                **route.to_dict(),
                "intent": "CLARIFY",
                "requires_execution": False,
                "clarification_question": "当前会话还没有可核查的历史计算结果，请先提出一个数据分析问题。",
            }
        )
        return enforced, "clarify"

    # 3. Deterministic lookup on a complete, fresh GREEN result (e.g. "哪个季度最高？").
    if (
        not route.requires_execution
        and not is_stale
        and route.intent in {"EXPLAIN", "COMPARE"}
        and can_answer_from_verified_table(question, ref_turn)
    ):
        return route, "evidence_reuse"

    # 4. EXPLAIN asking "why" -> must run verified factor analysis on DB (never fabricate causes).
    if route.intent == "EXPLAIN":
        if not is_stale and can_answer_from_verified_table(question, ref_turn):
            enforced = IntentRoute(**{**route.to_dict(), "requires_execution": False})
            return enforced, "evidence_reuse"
        enforced = IntentRoute(**{**route.to_dict(), "requires_execution": True})
        return enforced, "explain_verified"

    # 5. Any NEW_TASK / REFINE / DRILL_DOWN / COMPARE or stale/non-GREEN reference MUST execute SQL!
    if route.intent in ALWAYS_EXECUTE_INTENTS or is_stale or ref_turn is None or ref_turn.decision != GREEN:
        enforced = IntentRoute(**{**route.to_dict(), "requires_execution": True})
        return enforced, "recompute"

    # Default fail-safe: execute SQL through the full deterministic harness.
    enforced = IntentRoute(**{**route.to_dict(), "requires_execution": True})
    return enforced, "recompute"


def route_followup(
    question: str,
    state: ConversationState,
    workspace: Workspace,
    client: Any,
    *,
    referenced_turn_id: str | None = None,
    max_context_tokens: int = 3000,
) -> tuple[IntentRoute, dict[str, Any]]:
    """Route a user follow-up question using structured JSON LLM output + deterministic guards.

    Returns (IntentRoute, router_usage_dict).
    """
    usage = {"llm_calls": 0, "prompt_tokens": 0, "completion_tokens": 0}

    # First turn of a brand-new empty conversation -> directly NEW_TASK without an extra router call.
    if not state.turns and state.active_context.is_empty() and not referenced_turn_id:
        return (
            IntentRoute(
                intent="NEW_TASK",
                referenced_turn_ids=[],
                standalone_question=question.strip(),
                requires_execution=True,
                topic=question.strip()[:60],
            ),
            usage,
        )

    # Fast deterministic check for bare ambiguous pronoun removal before calling LLM.
    base_ctx, _ = select_base_context(state, [], explicit_reference_turn_id=referenced_turn_id)
    if is_ambiguous_pronoun_removal(question, base_ctx):
        options = list(dict.fromkeys([*base_ctx.filters, *base_ctx.metric_ids]))
        return (
            IntentRoute(
                intent="CLARIFY",
                referenced_turn_ids=[referenced_turn_id] if referenced_turn_id else ([state.turns[-1].turn_id] if state.turns else []),
                standalone_question=question.strip(),
                requires_execution=False,
                ambiguities=[f"Ambiguous pronoun target among: {', '.join(options)}"],
                clarification_question=f"当前分析包含多个条件或指标（{', '.join(options)}），请问您具体想去掉哪一项？",
            ),
            usage,
        )

    memory = build_tiered_memory(state, max_context_tokens=max_context_tokens)
    table_catalog = workspace.table_catalog()
    metrics = [
        {"metric_id": m["metric_id"], "display_name": m["display_name"], "definition": m["definition"]}
        for m in workspace.metric_store().list_metrics()
    ]
    messages = conversation_intent_messages(
        question,
        memory["active_context"],
        memory["recent_turns"],
        table_catalog,
        available_metrics=metrics or None,
        explicit_reference_turn_id=referenced_turn_id,
        conversation_summary=memory["summary"],
    )
    reply = client.generate_json(messages, IntentRoute, max_attempts=2)
    usage["llm_calls"] = 1
    usage["prompt_tokens"] = reply.prompt_tokens
    usage["completion_tokens"] = reply.completion_tokens
    if not reply.ok or not reply.data:
        raise ValueError(f"Intent routing failed: {reply.error or 'invalid JSON'}")
    route = IntentRoute.from_dict(reply.data)
    if referenced_turn_id and referenced_turn_id not in route.referenced_turn_ids:
        route = IntentRoute(**{**route.to_dict(), "referenced_turn_ids": [referenced_turn_id, *route.referenced_turn_ids]})
    return route, usage
