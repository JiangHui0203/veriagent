"""Multi-turn verifiable conversation engine integrating evidence reuse and Harness recomputation."""

from __future__ import annotations

import re
import time
import uuid
from decimal import Decimal
from typing import Any, Callable

from ..harness.generic_runtime import analyze_question
from ..harness.routing import GREEN, RED, YELLOW
from ..workspace import Workspace, WorkspaceManager
from .models import AnalysisContext, ConversationState, TurnRecord, TurnTrace
from .resolver import resolve_context, select_base_context, update_conversation_summary
from .router import enforce_execution_policy, route_followup
from .store import ConversationStore, _utc_now, compute_workspace_fingerprints


def _is_num(val: Any) -> bool:
    return not isinstance(val, bool) and isinstance(val, (int, float, Decimal))


def _answer_verify_from_receipt(
    question: str,
    ref_turn: TurnRecord,
    workspace: Workspace,
    stale_warning: str | None = None,
) -> dict[str, Any]:
    """Deterministically explain SQL, filters, tables, metrics, and audit evidence from a historical turn."""
    receipt = ref_turn.receipt or {}
    scope = receipt.get("scope") or {}
    reproduce = receipt.get("reproduce") or {}
    confidence = receipt.get("confidence") or {}
    cardinality = receipt.get("cardinality") or {}

    sql = reproduce.get("sql")
    tables = scope.get("tables") or []
    time_cols = scope.get("time_columns") or []
    conditions = scope.get("conditions") or []
    metric_ids = reproduce.get("metric_ids") or []
    store = workspace.metric_store()
    metric_defs = {}
    for mid in metric_ids:
        res = store.lookup(mid)
        if res.ok and res.result:
            metric_defs[mid] = res.result.get("definition", "")

    lines = [f"核查对象：第 {ref_turn.turn_id} 轮（状态：{ref_turn.decision}，投票：{confidence.get('votes', 0)}/{confidence.get('total', 0)}）。"]
    if tables:
        lines.append("使用数据表：" + "、".join(tables) + "。")
    if time_cols:
        lines.append("时间字段：" + "、".join(time_cols) + "。")
    if metric_defs:
        lines.append("指标口径：" + "；".join(f"{k}: {v}" for k, v in metric_defs.items()) + "。")
    if conditions:
        preds = [f"{c.get('kind', 'WHERE')} {c.get('predicate', '')}" for c in conditions]
        lines.append("筛选条件：" + "；".join(preds) + "。")
    if cardinality.get("probes"):
        probe_text = "；".join(
            f"{p.get('stage')}: {p.get('rows')} 行" for p in cardinality["probes"] if p.get("rows") is not None
        )
        if probe_text:
            lines.append("DuckDB 中间基数探针：" + probe_text + "。")
    if sql:
        lines.append("完整可执行 SQL 与审核回执已附于本轮 Audit Receipt。")
    if stale_warning:
        lines.append(f"注意：{stale_warning}")

    limitations = [stale_warning] if stale_warning else []
    if ref_turn.decision == YELLOW:
        limitations.append("该历史轮次处于 NEEDS_HUMAN_REVIEW（黄灯）状态，其候选结果尚未确认为最终业务事实。")
    elif ref_turn.decision == RED:
        limitations.append("该历史轮次为安全拒答（STOP_WITH_DATA_GAP），未产出数值结论。")

    return {
        "shape": "scalar",
        "answer": "\n".join(lines),
        "key_values": {
            "referenced_turn_id": ref_turn.turn_id,
            "referenced_decision": ref_turn.decision,
            "tables": tables,
            "time_columns": time_cols,
            "metric_ids": metric_ids,
        },
        "columns": (ref_turn.result or {}).get("columns", []),
        "rows": (ref_turn.result or {}).get("rows", []),
        "row_count": len((ref_turn.result or {}).get("rows", [])),
        "truncated": bool((ref_turn.result or {}).get("truncated", False)),
        "chart_hint": {"type": "table"},
        "limitations": limitations,
    }


def _answer_deterministic_lookup(question: str, ref_turn: TurnRecord) -> dict[str, Any]:
    """Deterministically compute argmax / argmin / top-k over a complete, verified GREEN SQL table."""
    result = ref_turn.result or {}
    columns: list[str] = list(result.get("columns") or [])
    rows: list[list[Any]] = list(result.get("rows") or [])
    if not columns or not rows or result.get("truncated"):
        raise ValueError("Complete non-truncated verified result is required for deterministic lookup")

    # Identify label column (first non-numeric, else first column) and target numeric column.
    numeric_indices = [
        idx for idx in range(len(columns)) if any(_is_num(r[idx]) for r in rows if idx < len(r))
    ]
    if not numeric_indices:
        raise ValueError("No numeric column available for deterministic comparison")

    q_low = question.lower()
    # Match metric column if explicitly mentioned in question, else pick the last numeric column (typical metric col).
    target_idx = numeric_indices[-1]
    for idx in numeric_indices:
        col_norm = columns[idx].lower().replace("_", " ")
        if columns[idx].lower() in q_low or col_norm in q_low:
            target_idx = idx
            break
    label_idx = next((i for i in range(len(columns)) if i not in numeric_indices), 0)

    is_min = bool(re.search(r"最低|最小|最少|lowest|smallest|minimum|\bmin\b", q_low))
    top_m = re.search(r"(?:前|top)\s*(\d+)", q_low)
    ranked = sorted(
        [r for r in rows if _is_num(r[target_idx])],
        key=lambda r: float(r[target_idx]),
        reverse=not is_min,
    )
    if not ranked:
        raise ValueError("No valid numeric rows to rank")

    metric_col = columns[target_idx]
    label_col = columns[label_idx]
    if top_m:
        k = max(1, min(int(top_m.group(1)), len(ranked)))
        picked = ranked[:k]
        direction = "最低" if is_min else "最高"
        summary_items = [f"{r[label_idx]}（{metric_col}={r[target_idx]}）" for r in picked]
        answer_text = (
            f"基于第 {ref_turn.turn_id} 轮已校验的完整结果，按 {metric_col} {direction}前 {k} 名为："
            + "、".join(summary_items)
            + "。"
        )
        return {
            "shape": "table",
            "answer": answer_text,
            "key_values": {
                "referenced_turn_id": ref_turn.turn_id,
                "row_count": len(picked),
                f"top1_{label_col}": picked[0][label_idx],
                f"top1_{metric_col}": picked[0][target_idx],
            },
            "columns": columns,
            "rows": picked,
            "row_count": len(picked),
            "truncated": False,
            "chart_hint": {"type": "bar", "x": label_col, "y": [metric_col]},
            "limitations": [],
        }

    winner = ranked[0]
    direction = "最低" if is_min else "最高"
    answer_text = (
        f"基于第 {ref_turn.turn_id} 轮已校验的完整结果，{metric_col} {direction}的是 "
        f"{winner[label_idx]}，数值为 {winner[target_idx]}。"
    )
    return {
        "shape": "scalar",
        "answer": answer_text,
        "key_values": {
            "referenced_turn_id": ref_turn.turn_id,
            label_col: winner[label_idx],
            metric_col: winner[target_idx],
        },
        "columns": columns,
        "rows": [winner],
        "row_count": 1,
        "truncated": False,
        "chart_hint": {"type": "kpi", "metrics": [label_col, metric_col]},
        "limitations": [],
    }


def _collect_run_tokens(analysis_result: dict[str, Any]) -> tuple[int, int, int]:
    llm_calls = 0
    prompt_tokens = 0
    completion_tokens = 0
    for cand in analysis_result.get("candidates", []):
        for stage in cand.get("stages", []):
            llm_calls += 1
            prompt_tokens += int(stage.get("prompt_tokens") or 0)
            completion_tokens += int(stage.get("completion_tokens") or 0)
    return llm_calls, prompt_tokens, completion_tokens


def _extract_tables_and_time(receipt: dict[str, Any] | None) -> tuple[list[str], str]:
    if not receipt:
        return [], ""
    scope = receipt.get("scope") or {}
    tables = list(scope.get("tables") or [])
    time_cols = list(scope.get("time_columns") or [])
    return tables, (time_cols[0] if time_cols else "")


class ConversationEngine:
    """Executes multi-turn verifiable analytical dialogues on top of VeriAgent Harness."""

    def __init__(
        self,
        manager: WorkspaceManager,
        store: ConversationStore | None = None,
        *,
        max_context_tokens: int = 3000,
    ) -> None:
        self.manager = manager
        self.store = store or ConversationStore(manager)
        self.max_context_tokens = max_context_tokens

    def submit_turn(
        self,
        workspace: Workspace,
        conversation_id: str,
        question: str,
        client_factory: Callable[[float], Any],
        *,
        n_samples: int = 3,
        threshold: int | None = None,
        temperature: float = 0.3,
        referenced_turn_id: str | None = None,
        client_turn_id: str | None = None,
        timeout: float = 5.0,
        on_event: Callable[[dict[str, Any]], None] | None = None,
    ) -> TurnRecord:
        if not question or not question.strip():
            raise ValueError("question must be a non-empty string")

        def emit(event_type: str, data: dict[str, Any]) -> None:
            if on_event is not None:
                on_event({"type": event_type, **data})

        started = time.monotonic()
        with self.store.conversation_lock(workspace.workspace_id, conversation_id):
            state = self.store.get(workspace, conversation_id)

            # Idempotency check: return existing turn on duplicate submission.
            existing = self.store.find_by_client_turn_id(state, client_turn_id)
            if existing is not None:
                emit("duplicate_turn", {"turn_id": existing.turn_id})
                return existing

            data_fp, metric_fp = compute_workspace_fingerprints(workspace)
            emit(
                "context_loaded",
                {
                    "conversation_id": conversation_id,
                    "turn_count": len(state.turns),
                    "active_topic": state.active_context.topic,
                },
            )

            # Check staleness against stored conversation fingerprints.
            stale_reasons: list[str] = []
            if state.data_fingerprint and state.data_fingerprint != data_fp:
                stale_reasons.append("数据文件或表结构已发生变化")
            if state.metric_fingerprint and state.metric_fingerprint != metric_fp:
                stale_reasons.append("业务指标契约已发生变化")
            is_stale = bool(stale_reasons)
            stale_warning = ("检测到" + "、".join(stale_reasons) + "，历史结果可能已失效。") if is_stale else None

            # Stage 1: Follow-up Intent Routing.
            router_client = client_factory(0.0)
            route, router_usage = route_followup(
                question.strip(),
                state,
                workspace,
                router_client,
                referenced_turn_id=referenced_turn_id,
                max_context_tokens=self.max_context_tokens,
            )

            base_ctx, ref_turn = select_base_context(
                state,
                route.referenced_turn_ids,
                explicit_reference_turn_id=referenced_turn_id,
            )
            # Also check staleness specifically against referenced turn's fingerprints.
            if ref_turn is not None:
                ref_ctx = AnalysisContext.from_dict(ref_turn.context_after)
                if (ref_ctx.data_fingerprint and ref_ctx.data_fingerprint != data_fp) or (
                    ref_ctx.metric_fingerprint and ref_ctx.metric_fingerprint != metric_fp
                ):
                    is_stale = True
                    stale_warning = stale_warning or "所引用历史轮次对应的数据或指标口径已更新，已重新执行验证。"

            enforced_route, execution_path = enforce_execution_policy(
                question.strip(),
                route,
                base_ctx,
                ref_turn,
                is_stale=is_stale,
            )
            emit(
                "intent_routed",
                {
                    "intent": enforced_route.intent,
                    "requires_execution": enforced_route.requires_execution,
                    "execution_path": execution_path,
                    "referenced_turn_ids": enforced_route.referenced_turn_ids,
                },
            )

            # Stage 2: Context Resolution & Independent Question Rewrite.
            next_ctx, context_diff, standalone_question = resolve_context(
                base_ctx,
                enforced_route,
                question.strip(),
                data_fingerprint=data_fp,
                metric_fingerprint=metric_fp,
            )
            emit("context_resolved", {"context_diff": context_diff, "active_context": next_ctx.compact_summary()})
            emit("question_rewritten", {"standalone_question": standalone_question})

            turn_id = f"turn_{len(state.turns) + 1:03d}_{uuid.uuid4().hex[:6]}"
            parent_turn_id = ref_turn.turn_id if ref_turn is not None else (state.turns[-1].turn_id if state.turns else None)
            run_id: str | None = None
            decision: str | None = None
            answer: dict[str, Any] | None = None
            result: dict[str, Any] | None = None
            receipt: dict[str, Any] | None = None
            receipt_markdown = ""
            clarification_question: str | None = None
            ambiguities: list[str] = list(enforced_route.ambiguities)
            result_source = execution_path
            failure_category: str | None = None
            error_msg: str | None = None

            total_llm_calls = router_usage["llm_calls"]
            total_prompt_tokens = router_usage["prompt_tokens"]
            total_completion_tokens = router_usage["completion_tokens"]

            # Stage 3: Execute according to verified Execution Strategy.
            if execution_path == "clarify":
                decision = "NEEDS_CLARIFICATION"
                clarification_question = enforced_route.clarification_question
                emit("clarification_requested", {"question": clarification_question, "ambiguities": ambiguities})

            elif execution_path == "evidence_reuse" and ref_turn is not None:
                emit("evidence_reuse", {"referenced_turn_id": ref_turn.turn_id, "intent": enforced_route.intent})
                if enforced_route.intent == "VERIFY":
                    answer = _answer_verify_from_receipt(question.strip(), ref_turn, workspace, stale_warning)
                else:
                    answer = _answer_deterministic_lookup(question.strip(), ref_turn)
                decision = GREEN
                result = {
                    "columns": answer.get("columns", []),
                    "rows": answer.get("rows", []),
                    "returned_rows": answer.get("row_count", 0),
                    "truncated": False,
                }
                receipt = ref_turn.receipt
                receipt_markdown = ref_turn.receipt_markdown
                result_source = f"evidence_reuse:{ref_turn.turn_id}"

            else:
                # Path 2 (recompute) or Path 3 (explain_verified) -> full deterministic Harness!
                run_id = f"run_{uuid.uuid4().hex[:10]}"
                analysis_question = standalone_question
                if execution_path == "explain_verified":
                    analysis_question = (
                        f"{standalone_question}（请查询数据库分解可验证的统计维度因素，如订单量、单均金额或类别分布；"
                        "只陈述数据支持的统计观察，不要编造因果结论。）"
                    )
                emit("analysis_started", {"run_id": run_id, "standalone_question": analysis_question, "n_samples": n_samples})

                temp = 0.0 if n_samples == 1 else temperature
                analysis_client = client_factory(temp)
                analysis_out = analyze_question(
                    workspace,
                    analysis_client,
                    analysis_question,
                    n_samples=n_samples,
                    threshold=threshold,
                    timeout=timeout,
                    on_event=on_event,
                )
                run_calls, run_pt, run_ct = _collect_run_tokens(analysis_out)
                total_llm_calls += run_calls
                total_prompt_tokens += run_pt
                total_completion_tokens += run_ct

                decision = analysis_out["delivery"]["decision"]
                answer = analysis_out.get("answer")
                receipt = analysis_out.get("receipt")
                receipt_markdown = analysis_out.get("receipt_markdown", "")
                result = (receipt or {}).get("result")

                if execution_path == "explain_verified" and answer is not None:
                    caveat = "统计说明：以上因素分解基于数据库实算的统计分布与相关性，不构成因果关系证明。"
                    if caveat not in answer.get("limitations", []):
                        answer["limitations"] = [*answer.get("limitations", []), caveat]

                if stale_warning and answer is not None:
                    answer["limitations"] = [stale_warning, *answer.get("limitations", [])]

                # Populate verified metadata on next_ctx ONLY when run succeeded cleanly.
                tables, time_field = _extract_tables_and_time(receipt)
                if tables:
                    next_ctx.tables = tables
                if time_field:
                    next_ctx.time_field = time_field
                repro = (receipt or {}).get("reproduce") or {}
                if repro.get("metric_ids"):
                    next_ctx.metric_ids = list(repro["metric_ids"])
                next_ctx.decision = decision
                next_ctx.receipt_ref = f"{turn_id}:receipt"

                if decision == GREEN and result and not result.get("truncated") and result.get("rows"):
                    next_ctx.last_sql = repro.get("sql")
                    next_ctx.result_ref = f"{turn_id}:result"
                    next_ctx.columns = list(result.get("columns", []))
                elif decision == RED:
                    execution_path = "refusal"
                    # Preserve prior confirmed result_ref if this was not a brand new topic.
                    next_ctx.result_ref = None
                    next_ctx.last_sql = None
                elif decision == YELLOW:
                    # Candidate results must NEVER be promoted to confirmed facts.
                    next_ctx.result_ref = None
                    next_ctx.last_sql = None
                    if analysis_out["route"]["votes"] == 0:
                        failure_category = "sql_execution_error"
                        error_msg = ((receipt or {}).get("confidence") or {}).get("error")

            elapsed_ms = round((time.monotonic() - started) * 1000, 1)
            trace = TurnTrace(
                conversation_id=conversation_id,
                turn_id=turn_id,
                parent_turn_id=parent_turn_id,
                run_id=run_id,
                raw_question=question.strip(),
                referenced_turn_ids=list(enforced_route.referenced_turn_ids),
                intent_route=enforced_route.to_dict(),
                context_diff=context_diff,
                standalone_question=standalone_question,
                requires_execution=enforced_route.requires_execution,
                execution_path=execution_path,
                sql=((receipt or {}).get("reproduce") or {}).get("sql"),
                receipt_ref=next_ctx.receipt_ref,
                decision=decision,
                result_source=result_source,
                llm_calls=total_llm_calls,
                prompt_tokens=total_prompt_tokens,
                completion_tokens=total_completion_tokens,
                elapsed_ms=elapsed_ms,
                failure_category=failure_category,
                error=error_msg,
            )

            turn = TurnRecord(
                turn_id=turn_id,
                parent_turn_id=parent_turn_id,
                conversation_id=conversation_id,
                workspace_id=workspace.workspace_id,
                created_at=_utc_now(),
                raw_question=question.strip(),
                standalone_question=standalone_question,
                referenced_turn_ids=list(enforced_route.referenced_turn_ids),
                intent_route=enforced_route.to_dict(),
                context_before=base_ctx.to_dict(),
                context_after=next_ctx.to_dict(),
                context_diff=context_diff,
                execution_path=execution_path,
                run_id=run_id,
                decision=decision,
                answer=answer,
                result=result,
                receipt=receipt,
                receipt_markdown=receipt_markdown,
                clarification_question=clarification_question,
                ambiguities=ambiguities,
                stale_warning=stale_warning,
                trace=trace.to_dict(),
                client_turn_id=client_turn_id,
            )

            # Update ConversationState with Evidence-Aware Context Policy:
            # - GREEN (complete) updates active_context cleanly.
            # - NEW_TASK resets active_context even if RED/YELLOW so stale filters never leak.
            # - CLARIFY / RED on follow-up preserves prior valid active_context.
            # - YELLOW records pending unconfirmed state without promoting candidate values.
            state.turns.append(turn)
            if len(state.turns) == 1 and state.title in {"New Analysis", "新对话", ""}:
                state.title = question.strip()[:40]
            if decision == GREEN or enforced_route.intent == "NEW_TASK":
                state.active_context = next_ctx
            elif decision == YELLOW:
                # Keep constraints/topic visible, but clear result_ref so candidates aren't treated as confirmed.
                next_ctx.result_ref = None
                next_ctx.last_sql = None
                state.active_context = next_ctx
            state.data_fingerprint = data_fp
            state.metric_fingerprint = metric_fp
            state.summary = update_conversation_summary(state)
            self.store.save(workspace, state)

            emit("turn_completed", {"turn_id": turn_id, "decision": decision, "execution_path": execution_path})
            return turn
