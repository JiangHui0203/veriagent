"""Multi-turn verifiable conversation engine integrating evidence reuse and Harness recomputation."""

from __future__ import annotations

import re
import time
import uuid
from decimal import Decimal
from typing import Any, Callable

from ...core.contracts import TaskContract
from ...core.ids import new_run_id, new_trace_id
from ...core.trace import UnifiedTraceWriter
from ...core.versioning import VersionStamp, current_git_sha
from ..diagnostics import DiagnosticWorkflow, parse_comparison_periods
from ..harness.audit_receipt import render_markdown
from ..harness.routing import GREEN, RED, YELLOW
from ..runtime.engine import AgentRuntime
from ..workspace import Workspace, WorkspaceManager
from .ambiguity import apply_clarification_option, detect_ambiguities
from .models import AnalysisContext, ConversationState, TurnRecord, TurnTrace
from .resolver import resolve_context, select_base_context, update_conversation_summary
from .router import enforce_execution_policy, route_followup
from .store import ConversationStore, _utc_now, compute_workspace_fingerprints


_LLM_ERROR_MARKERS = (
    "llm_api_error",
    "json_parse_error",
    "json_schema_error",
    "model_request_budget_exhausted",
    "api http",
    "connection refused",
    "timed out",
    "llm ",
)


def _classify_zero_vote_failure(candidates: list[dict[str, Any]]) -> str:
    """Distinguish LLM/API failures from DuckDB SQL execution failures when 0 votes succeed."""
    if not candidates:
        return "sql_execution_error"
    has_sql_exec_error = any(c.get("execution_error") for c in candidates)
    llm_failures = 0
    for cand in candidates:
        err = str(cand.get("error") or "").lower()
        if any(marker in err for marker in _LLM_ERROR_MARKERS) and not cand.get("execution_error"):
            llm_failures += 1
    if llm_failures > 0 and not has_sql_exec_error:
        return "llm_api_error"
    return "sql_execution_error"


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
        refusal_threshold: int | None = None,
        temperature: float = 0.3,
        referenced_turn_id: str | None = None,
        client_turn_id: str | None = None,
        timeout: float = 5.0,
        enable_verifier_repair: bool = True,
        enable_ambiguity_check: bool = False,
        selected_option_id: str | None = None,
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
            turn_id = f"turn_{len(state.turns) + 1:03d}_{uuid.uuid4().hex[:6]}"
            trace_id = new_trace_id()
            fallback_parent_turn_id = state.turns[-1].turn_id if state.turns else None
            emit(
                "context_loaded",
                {
                    "conversation_id": conversation_id,
                    "turn_id": turn_id,
                    "trace_id": trace_id,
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

            # Check if the user clicked a structured ClarificationOption from a prior NEEDS_CLARIFICATION turn.
            resolved_from_option = False
            effective_question = question.strip()
            option_metric_ids: list[str] = []
            option_constraint = ""
            if selected_option_id and state.turns:
                for prev in reversed(state.turns):
                    if prev.decision != "NEEDS_CLARIFICATION" or not prev.clarification_options:
                        continue
                    matched_opt = next(
                        (opt for opt in prev.clarification_options if opt.get("option_id") == selected_option_id),
                        None,
                    )
                    if matched_opt is not None:
                        effective_question, option_metric_ids, option_constraint = apply_clarification_option(
                            prev.raw_question, matched_opt
                        )
                        resolved_from_option = True
                        break

            # Stage 1: Follow-up Intent Routing (persist a failed TurnRecord on router error).
            router_client = client_factory(0.0)
            router_model = str(getattr(router_client, "model", "unknown"))
            trace_writer = UnifiedTraceWriter(
                output_root=workspace.traces_dir,
                run_id=f"{turn_id}_{trace_id}",
                task_id=turn_id,
                model=router_model,
                execution_backend="conversation_engine",
                trace_id=trace_id,
                workspace_id=workspace.workspace_id,
                conversation_id=conversation_id,
                turn_id=turn_id,
            )
            trace_writer.emit(
                event_type="context_loaded",
                step=0,
                status="info",
                summary=f"Loaded conversation context ({len(state.turns)} prior turns).",
                data={
                    "turn_count": len(state.turns),
                    "data_fp": data_fp,
                    "metric_fp": metric_fp,
                    "is_stale": is_stale,
                    "selected_option_id": selected_option_id,
                },
            )
            try:
                if resolved_from_option:
                    from .models import IntentRoute

                    route = IntentRoute(
                        intent="NEW_TASK" if state.active_context.is_empty() else "REFINE",
                        referenced_turn_ids=[referenced_turn_id] if referenced_turn_id else [],
                        standalone_question=effective_question,
                        added_constraints=[option_constraint] if option_constraint else [],
                        metric_ids=option_metric_ids or None,
                        requires_execution=True,
                        topic=effective_question[:60],
                    )
                    router_usage = {"llm_calls": 0, "prompt_tokens": 0, "completion_tokens": 0}
                else:
                    route, router_usage = route_followup(
                        effective_question,
                        state,
                        workspace,
                        router_client,
                        referenced_turn_id=referenced_turn_id,
                        max_context_tokens=self.max_context_tokens,
                    )
            except Exception as router_exc:
                elapsed_ms = round((time.monotonic() - started) * 1000, 1)
                err_text = str(router_exc)
                trace_writer.emit(
                    event_type="run_failed",
                    step=1,
                    status="error",
                    summary="Intent routing failed.",
                    data={"error_type": "ROUTER_ERROR", "error": err_text},
                )
                trace_writer.finalize(
                    status="FAILED",
                    final_answer={"answer": f"对话路由失败：{err_text}", "key_values": {}, "limitations": [err_text]},
                )
                failed_trace = TurnTrace(
                    conversation_id=conversation_id,
                    turn_id=turn_id,
                    parent_turn_id=fallback_parent_turn_id,
                    run_id=None,
                    raw_question=question.strip(),
                    referenced_turn_ids=[referenced_turn_id] if referenced_turn_id else [],
                    intent_route={"intent": "NEW_TASK", "requires_execution": False, "standalone_question": question.strip()},
                    context_diff={},
                    standalone_question=question.strip(),
                    requires_execution=False,
                    execution_path="failed",
                    decision="FAILED",
                    result_source="failed",
                    elapsed_ms=elapsed_ms,
                    failure_category="router_error",
                    error=err_text,
                    trace_id=trace_id,
                    receipt_id=None,
                    trace_path=str(trace_writer.trace_path),
                )
                failed_turn = TurnRecord(
                    turn_id=turn_id,
                    parent_turn_id=fallback_parent_turn_id,
                    conversation_id=conversation_id,
                    workspace_id=workspace.workspace_id,
                    created_at=_utc_now(),
                    raw_question=question.strip(),
                    standalone_question=question.strip(),
                    referenced_turn_ids=[referenced_turn_id] if referenced_turn_id else [],
                    intent_route=failed_trace.intent_route,
                    context_before=state.active_context.to_dict(),
                    context_after=state.active_context.to_dict(),
                    context_diff={},
                    execution_path="failed",
                    run_id=None,
                    decision="FAILED",
                    answer={"answer": f"意图路由失败，未能执行分析：{err_text}", "key_values": {}, "limitations": [err_text]},
                    result=None,
                    receipt=None,
                    receipt_markdown="",
                    stale_warning=stale_warning,
                    trace=failed_trace.to_dict(),
                    client_turn_id=client_turn_id,
                    trace_id=trace_id,
                    receipt_id=None,
                    candidates=[],
                    route=None,
                )
                state.turns.append(failed_turn)
                state.data_fingerprint = data_fp
                state.metric_fingerprint = metric_fp
                state.summary = update_conversation_summary(state)
                self.store.save(workspace, state)
                emit(
                    "turn_completed",
                    {
                        "turn_id": turn_id,
                        "trace_id": trace_id,
                        "decision": "FAILED",
                        "execution_path": "failed",
                        "error": err_text,
                    },
                )
                return failed_turn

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
                effective_question,
                route,
                base_ctx,
                ref_turn,
                is_stale=is_stale,
            )
            clarification_options: list[dict[str, Any]] = []
            if (
                enable_ambiguity_check
                and not resolved_from_option
                and execution_path in {"recompute", "explain_verified"}
            ):
                amb_report = detect_ambiguities(
                    enforced_route.standalone_question or effective_question,
                    workspace,
                    active_context=base_ctx,
                )
                if amb_report.is_ambiguous:
                    from .models import IntentRoute

                    execution_path = "clarify"
                    clarification_options = [opt.to_dict() for opt in amb_report.options]
                    enforced_route = IntentRoute(
                        **{
                            **enforced_route.to_dict(),
                            "intent": "CLARIFY",
                            "requires_execution": False,
                            "ambiguities": [f.summary for f in amb_report.findings],
                            "clarification_question": amb_report.clarification_question,
                        }
                    )
            route_payload = {
                "intent": enforced_route.intent,
                "requires_execution": enforced_route.requires_execution,
                "execution_path": execution_path,
                "referenced_turn_ids": enforced_route.referenced_turn_ids,
            }
            emit("intent_routed", route_payload)
            trace_writer.emit(
                event_type="intent_routed",
                step=1,
                status="info",
                summary=f"Routed intent {enforced_route.intent} -> {execution_path}.",
                data=route_payload,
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
            trace_writer.emit(
                event_type="context_resolved",
                step=2,
                status="info",
                summary="Resolved business constraints and standalone question.",
                data={"context_diff": context_diff, "standalone_question": standalone_question},
            )

            parent_turn_id = ref_turn.turn_id if ref_turn is not None else fallback_parent_turn_id
            run_id: str | None = None
            decision: str | None = None
            answer: dict[str, Any] | None = None
            result: dict[str, Any] | None = None
            receipt: dict[str, Any] | None = None
            receipt_id: str | None = None
            receipt_markdown = ""
            candidates_summary: list[dict[str, Any]] = []
            harness_route: dict[str, Any] | None = None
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
                emit(
                    "clarification_requested",
                    {
                        "question": clarification_question,
                        "ambiguities": ambiguities,
                        "options": clarification_options,
                    },
                )
                trace_writer.emit(
                    event_type="clarification_requested",
                    step=3,
                    status="info",
                    summary="Requested user clarification.",
                    data={
                        "question": clarification_question,
                        "ambiguities": ambiguities,
                        "options": clarification_options,
                    },
                )

            elif execution_path == "evidence_reuse" and ref_turn is not None:
                emit("evidence_reuse", {"referenced_turn_id": ref_turn.turn_id, "intent": enforced_route.intent})
                trace_writer.emit(
                    event_type="evidence_reuse",
                    step=3,
                    status="success",
                    summary=f"Reused verified evidence from {ref_turn.turn_id}.",
                    data={"referenced_turn_id": ref_turn.turn_id, "intent": enforced_route.intent},
                )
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
                receipt_id = ref_turn.receipt_id or ((receipt or {}).get("receipt_id"))
                receipt_markdown = ref_turn.receipt_markdown
                candidates_summary = list(ref_turn.candidates or [])
                harness_route = ref_turn.route
                result_source = f"evidence_reuse:{ref_turn.turn_id}"

            else:
                # Path 3 (explain_verified) with two explicit comparison periods -> 4-Step DiagnosticWorkflow!
                used_diagnostic_workflow = False
                if execution_path == "explain_verified":
                    parsed_periods = parse_comparison_periods(standalone_question)
                    if parsed_periods is not None and workspace.metric_store().list_metrics():
                        try:
                            run_id = new_run_id()
                            preferred_metric = (
                                (enforced_route.metric_ids or [None])[0]
                                or (next_ctx.metric_ids or [None])[0]
                            )
                            emit(
                                "diagnostic_started",
                                {
                                    "run_id": run_id,
                                    "trace_id": trace_id,
                                    "standalone_question": standalone_question,
                                    "periods": [p.to_dict() for p in parsed_periods],
                                },
                            )
                            diag_report = DiagnosticWorkflow(timeout=timeout).run(
                                workspace,
                                standalone_question,
                                metric_id=preferred_metric,
                                base_period=parsed_periods[0],
                                comp_period=parsed_periods[1],
                                client=None,
                            )
                            used_diagnostic_workflow = True
                            run_id = diag_report.run_id
                            decision = diag_report.decision
                            result_source = "diagnostic_workflow"
                            base_rcp = diag_report.step_receipts[0] if diag_report.step_receipts else None
                            if base_rcp is not None:
                                receipt = {**base_rcp, "diagnostic_report": diag_report.to_dict()}
                                receipt_id = base_rcp.get("receipt_id")
                                receipt_markdown = render_markdown(base_rcp)
                                result = base_rcp.get("result")
                            else:
                                receipt = {
                                    "receipt_id": None,
                                    "decision": decision,
                                    "gap": diag_report.gap,
                                    "diagnostic_report": diag_report.to_dict(),
                                }
                                receipt_id = None
                                receipt_markdown = ""
                                result = None

                            kv: dict[str, Any] = {
                                "metric_id": diag_report.metric_id,
                                "baseline_value": diag_report.baseline_value,
                                "comparison_value": diag_report.comparison_value,
                                "absolute_delta": diag_report.absolute_delta,
                                "pct_change": diag_report.pct_change,
                                "primary_factor": diag_report.primary_factor,
                            }
                            if diag_report.primary_dimension_driver:
                                kv["primary_dimension"] = diag_report.primary_dimension_driver.get("dimension")
                                kv["primary_driver"] = diag_report.primary_dimension_driver.get("slice")
                            caveat = "统计说明：以上因素分解基于数据库实算的统计分布与相关性，不构成因果关系证明。"
                            lims = list(diag_report.limitations)
                            if caveat not in lims:
                                lims.append(caveat)
                            if stale_warning:
                                lims = [stale_warning, *lims]
                            answer = {
                                "answer": diag_report.summary_markdown,
                                "key_values": kv,
                                "limitations": lims,
                                "diagnostic_report": diag_report.to_dict(),
                            }
                            trace_writer.emit(
                                event_type="receipt_issued",
                                step=4,
                                status="success" if decision == GREEN else "warning",
                                summary=f"DiagnosticWorkflow completed ({decision}, {len(diag_report.step_receipts)} receipts).",
                                data={
                                    "receipt_id": receipt_id,
                                    "run_id": run_id,
                                    "decision": decision,
                                    "step_receipt_count": len(diag_report.step_receipts),
                                    "l4_grounding": diag_report.l4_grounding_check,
                                },
                            )
                            tables, time_field = _extract_tables_and_time(receipt)
                            if tables:
                                next_ctx.tables = tables
                            if time_field:
                                next_ctx.time_field = time_field
                            next_ctx.metric_ids = [diag_report.metric_id]
                            next_ctx.decision = decision
                            next_ctx.receipt_ref = receipt_id or f"{turn_id}:diagnostic"
                            if decision == GREEN and result and result.get("rows"):
                                next_ctx.last_sql = ((receipt or {}).get("reproduce") or {}).get("sql")
                                next_ctx.result_ref = f"{turn_id}:result"
                                next_ctx.columns = list(result.get("columns", []))
                            elif decision == RED:
                                execution_path = "refusal"
                                next_ctx.result_ref = None
                                next_ctx.last_sql = None
                            elif decision == YELLOW:
                                next_ctx.result_ref = None
                                next_ctx.last_sql = None
                        except ValueError:
                            used_diagnostic_workflow = False

                if not used_diagnostic_workflow:
                    # Path 2 (recompute) or fallback Path 3 (explain_verified) -> full deterministic Harness!
                    run_id = new_run_id()
                    analysis_question = standalone_question
                    if execution_path == "explain_verified":
                        analysis_question = (
                            f"{standalone_question}（请查询数据库分解可验证的统计维度因素，如订单量、单均金额或类别分布；"
                            "只陈述数据支持的统计观察，不要编造因果结论。）"
                        )
                    emit(
                        "analysis_started",
                        {
                            "run_id": run_id,
                            "trace_id": trace_id,
                            "standalone_question": analysis_question,
                            "n_samples": n_samples,
                        },
                    )

                    temp = 0.0 if n_samples == 1 else temperature
                    analysis_client = client_factory(temp)
                    version_stamp = VersionStamp(
                        code_git_sha=current_git_sha(),
                        dataset_sha256=data_fp,
                        metric_contract_sha256=metric_fp,
                        model_id=str(getattr(analysis_client, "model", router_model)),
                    )
                    runtime = AgentRuntime(workspace_manager=self.manager)
                    contract = TaskContract(
                        task_id=turn_id,
                        workspace_id=workspace.workspace_id,
                        question=analysis_question,
                        execution_mode="voting_harness",
                        profile="generic",
                        n_samples=n_samples,
                        vote_threshold=threshold,
                        conversation_id=conversation_id,
                        turn_id=turn_id,
                        versions=version_stamp,
                    )
                    effective_refusal_threshold = (
                        refusal_threshold
                        if refusal_threshold is not None
                        else (n_samples // 2 + 1 if n_samples >= 3 else None)
                    )
                    runtime_outcome = runtime.execute(
                        contract,
                        analysis_client,
                        workspace=workspace,
                        timeout=timeout,
                        enable_verifier_repair=enable_verifier_repair,
                        refusal_threshold=effective_refusal_threshold,
                        on_event=on_event,
                        run_id=run_id,
                        trace_id=trace_id,
                        write_trace=False,
                    )
                    analysis_out = runtime_outcome.raw_output
                    for trans in analysis_out.get("state_transitions") or []:
                        trace_writer.emit(
                            event_type="state_transition",
                            step=3,
                            status="info",
                            summary=f"{trans.get('from_state')} -> {trans.get('to_state')} ({trans.get('trigger')})",
                            data=trans,
                        )
                    run_calls, run_pt, run_ct = _collect_run_tokens(analysis_out)
                    total_llm_calls += run_calls
                    total_prompt_tokens += run_pt
                    total_completion_tokens += run_ct

                    decision = analysis_out["delivery"]["decision"]
                    answer = analysis_out.get("answer")
                    receipt = analysis_out.get("receipt")
                    receipt_id = analysis_out.get("receipt_id") or ((receipt or {}).get("receipt_id"))
                    receipt_markdown = analysis_out.get("receipt_markdown", "")
                    candidates_summary = list(analysis_out.get("candidates_summary") or [])
                    harness_route = analysis_out.get("route")
                    result = (receipt or {}).get("result")

                    for cand in candidates_summary:
                        trace_writer.emit(
                            event_type="sample_completed",
                            step=3,
                            status="success" if cand.get("status") != "failed" else "error",
                            summary=f"Sample {cand.get('sample')} finished with {cand.get('status')}.",
                            data=cand,
                        )
                    trace_writer.emit(
                        event_type="receipt_issued",
                        step=4,
                        status="success" if decision == GREEN else "warning",
                        summary=f"Issued audit receipt {receipt_id} ({decision}).",
                        data={
                            "receipt_id": receipt_id,
                            "run_id": run_id,
                            "decision": decision,
                            "votes": (harness_route or {}).get("votes", 0),
                            "total": (harness_route or {}).get("total", len(candidates_summary)),
                        },
                    )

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
                    next_ctx.receipt_ref = receipt_id or f"{turn_id}:receipt"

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
                            failure_category = _classify_zero_vote_failure(analysis_out.get("candidates") or [])
                            error_msg = ((receipt or {}).get("confidence") or {}).get("error")

            elapsed_ms = round((time.monotonic() - started) * 1000, 1)
            trace_writer.emit(
                event_type="turn_completed",
                step=5,
                status="success" if decision == GREEN else "info",
                summary=f"Turn {turn_id} completed ({execution_path} / {decision}).",
                data={
                    "turn_id": turn_id,
                    "run_id": run_id,
                    "receipt_id": receipt_id,
                    "decision": decision,
                    "execution_path": execution_path,
                    "elapsed_ms": elapsed_ms,
                    "failure_category": failure_category,
                },
            )
            trace_writer.finalize(
                status=decision or "COMPLETED",
                final_answer=answer or {"answer": clarification_question or "", "key_values": {}, "limitations": []},
                receipt_id=receipt_id,
                extra={"execution_path": execution_path, "analysis_run_id": run_id},
            )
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
                trace_id=trace_id,
                receipt_id=receipt_id,
                trace_path=str(trace_writer.trace_path),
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
                clarification_options=clarification_options,
                ambiguities=ambiguities,
                stale_warning=stale_warning,
                trace=trace.to_dict(),
                client_turn_id=client_turn_id,
                trace_id=trace_id,
                receipt_id=receipt_id,
                candidates=candidates_summary,
                route=harness_route,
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

            emit(
                "turn_completed",
                {
                    "turn_id": turn_id,
                    "run_id": run_id,
                    "trace_id": trace_id,
                    "receipt_id": receipt_id,
                    "decision": decision,
                    "execution_path": execution_path,
                },
            )
            return turn
