"""Trace Analyzer turning failed evaluation traces into evidence-backed BadCaseRecords."""

from __future__ import annotations

import json
from collections import Counter, defaultdict
from pathlib import Path
from typing import Any, Mapping, Optional, Sequence

from ..core.contracts import BadCaseRecord
from ..core.ids import new_bad_case_id
from .ast_diff_rca import ASTDiffReport, _values_match_gold_ignoring_aliases, diff_sql_ast
from .fix_router import FixRouter
from .taxonomy import lookup_taxonomy


_HALLUCINATION_TABLE_MARKERS = (
    "table with name",
    "referenced table",
    "catalog error",
)


def _infer_stage_from_events(events: Sequence[Mapping[str, Any]]) -> tuple[Optional[str], list[dict[str, Any]]]:
    """Inspect per-task trace events to localize earliest failure stage and collect evidence."""
    evidence: list[dict[str, Any]] = []
    origin: Optional[str] = None
    for idx, ev in enumerate(events):
        etype = str(ev.get("event_type", ""))
        status = str(ev.get("status", "")).lower()
        data = ev.get("data") if isinstance(ev.get("data"), dict) else {}
        if etype in {"run_failed", "sql_execution_completed", "sql_semantic_validation_completed", "verification_completed"}:
            if status in {"error", "fail", "failed"} or data.get("ok") is False or (
                isinstance(data.get("tool_result"), dict) and data["tool_result"].get("ok") is False
            ):
                evidence.append(
                    {
                        "kind": "trace_event",
                        "event_index": idx,
                        "event_type": etype,
                        "summary": str(ev.get("summary", ""))[:200],
                    }
                )
                if origin is None:
                    if etype == "sql_execution_completed":
                        origin = "sql_generation"
                    elif etype in {"sql_semantic_validation_completed", "verification_completed"}:
                        origin = "sql_generation"
                    elif etype == "run_failed":
                        err_type = str(data.get("error_type", "")).upper()
                        if "METRIC" in err_type:
                            origin = "metric_resolution"
                        elif "TABLE" in err_type or "SCHEMA" in err_type:
                            origin = "table_selection"
                        elif "FINAL_ANSWER" in err_type or "UNGROUNDED" in err_type:
                            origin = "final_answer"
                        elif "LLM" in err_type or "JSON" in err_type or "BUDGET" in err_type or "MAX_TURNS" in err_type:
                            origin = "runtime"
    return origin, evidence[:5]


def analyze_sample_failure(
    sample: Mapping[str, Any],
    *,
    reference: Optional[Mapping[str, Any]] = None,
    trace_path: Optional[Path] = None,
    trace_line: Optional[int] = None,
    per_task_events: Optional[Sequence[Mapping[str, Any]]] = None,
    eval_id: str = "",
    fix_router: Optional[FixRouter] = None,
) -> Optional[BadCaseRecord]:
    """Perform evidence-backed root cause analysis on one failed benchmark sample.

    Returns None if `sample["e2e_pass"]` is True.
    """
    if sample.get("e2e_pass") is True:
        return None

    router = fix_router or FixRouter()
    task_id = str(sample.get("task_id") or "")
    run_id = str(sample.get("run_id") or task_id)
    trace_id = str(sample.get("trace_id") or run_id)
    receipt_id = sample.get("receipt_id")
    category = str(sample.get("category") or (reference or {}).get("category") or "")
    failure_mode = str(sample.get("failure_mode") or "other_error")
    agent_error_type = str(sample.get("agent_error_type") or "").upper()
    agent_error = str(sample.get("agent_error") or "")
    exec_error = str(sample.get("exec_error") or "")
    generated_sql = sample.get("generated_sql")
    gold_sql = (reference or {}).get("gold_sql")
    gold_result = (reference or {}).get("gold_result")
    semantic_violations = list(sample.get("semantic_violations") or [])
    rag_attr = sample.get("rag_attribution")

    evidence_refs: list[dict[str, Any]] = []
    if trace_path is not None:
        evidence_refs.append(
            {
                "kind": "benchmark_trace",
                "path": str(trace_path),
                "line": trace_line,
            }
        )
    event_origin: Optional[str] = None
    if per_task_events:
        event_origin, ev_refs = _infer_stage_from_events(per_task_events)
        evidence_refs.extend(ev_refs)

    ast_report: Optional[ASTDiffReport] = None
    sub_type = "unknown_failure"
    detected_stage = "offline_scoring"
    direct_cause = ""
    upstream_trigger: Optional[str] = None

    # 1. Refusal boundary error that already progressed past analysis into SQL generation/execution
    # takes precedence over downstream final-answer transport errors (e.g., 200-row prompt overflow on unanswerable task).
    if failure_mode == "missed_refusal" and (generated_sql or sample.get("exec_result") is not None):
        sub_type = "missed_refusal"
        detected_stage = "offline_scoring"
        expected_reason = (reference or {}).get("expected_refusal_reason") or "unanswerable task"
        direct_cause = f"Model answered an unanswerable task instead of refusing ({expected_reason})."
        upstream_trigger = "analysis stage did not trigger STOP_WITH_DATA_GAP"
    # 1b. Explicit infrastructure / runtime errors
    elif agent_error_type in {"LLM_API_ERROR", "MCP_SESSION_ERROR", "RETRIEVER_ERROR"} or rag_attr == "infrastructure_failure":
        sub_type = "llm_api_error"
        detected_stage = "runtime"
        direct_cause = f"Runtime/API failure ({agent_error_type or 'INFRA'}): {agent_error[:240]}"
        upstream_trigger = "external LLM endpoint or transport error"
    elif agent_error_type in {"JSON_PARSE_ERROR", "JSON_SCHEMA_ERROR"}:
        sub_type = "json_parse_or_schema_error"
        detected_stage = "runtime"
        direct_cause = f"Structured output validation failed ({agent_error_type}): {agent_error[:240]}"
        upstream_trigger = "model violated required JSON schema or repair budget exhausted"
    elif agent_error_type in {"MODEL_REQUEST_BUDGET_EXHAUSTED", "MAX_TURNS"}:
        sub_type = "budget_or_turn_exhausted"
        detected_stage = "runtime"
        direct_cause = f"Run stopped after exhausting budget/turns ({agent_error_type}): {agent_error[:240]}"
        upstream_trigger = "repeated repairs or tool loops consumed entire request budget"
    # 2. RAG miss attribution
    elif rag_attr == "retrieval_failure":
        sub_type = "rag_metric_miss"
        detected_stage = "offline_scoring"
        direct_cause = (
            f"Gold metric(s) {sample.get('gold_metric_ids')} were not retrieved "
            f"(retrieved={sample.get('retrieved_metric_ids')})."
        )
        upstream_trigger = "MetricContractStore retrieval missed required metric definition"
    # 3. Refusal boundary failures
    elif failure_mode == "missed_refusal":
        sub_type = "missed_refusal"
        detected_stage = "offline_scoring"
        expected_reason = (reference or {}).get("expected_refusal_reason") or "unanswerable task"
        direct_cause = f"Model answered an unanswerable task instead of refusing ({expected_reason})."
        upstream_trigger = "analysis stage did not trigger STOP_WITH_DATA_GAP"
    elif failure_mode == "over_refusal":
        sub_type = "over_refusal"
        detected_stage = "analysis"
        direct_cause = f"Model falsely refused an answerable task (status={sample.get('agent_status')})."
        upstream_trigger = "analysis refusal policy or metric lookup rejected a valid question"
    # 4. SQL execution & schema errors
    elif failure_mode == "field_hallucination":
        detected_stage = "sql_execution"
        lower_err = exec_error.lower()
        if any(m in lower_err for m in _HALLUCINATION_TABLE_MARKERS):
            sub_type = "table_hallucination"
            direct_cause = f"SQL referenced missing table: {exec_error[:240]}"
            upstream_trigger = "table_selection or sql_generation hallucinated physical table name"
        else:
            sub_type = "field_hallucination"
            direct_cause = f"SQL referenced missing column/function: {exec_error[:240]}"
            upstream_trigger = "sql_generation invented column/function absent from inspected schema"
    elif failure_mode == "sql_error":
        detected_stage = "sql_execution"
        lower_err = exec_error.lower()
        if "timeout" in lower_err or "deadline" in lower_err:
            sub_type = "sql_timeout"
            direct_cause = f"DuckDB query timed out: {exec_error[:240]}"
            upstream_trigger = "expensive unindexed join or query exceeded execution deadline"
        elif "read-only" in lower_err or "forbidden" in lower_err or "not allowed" in lower_err:
            sub_type = "sql_sandbox_blocked"
            direct_cause = f"SQL blocked by read-only AST sandbox: {exec_error[:240]}"
            upstream_trigger = "sql_generation emitted forbidden function or non-SELECT syntax"
        else:
            sub_type = "sql_syntax_error"
            direct_cause = f"DuckDB execution error: {exec_error[:240]}"
            upstream_trigger = "sql_generation produced invalid DuckDB SQL or type mismatch"
    # 5. Final answer grounding / alias rejection when SQL itself matched gold numerically (or no SQL/gold to diff)
    elif agent_error_type in {"FINAL_ANSWER_MISMATCH", "UNGROUNDED_ANSWER"} and (
        sample.get("result_matched") is True
        or not (generated_sql and gold_sql)
        or (
            _values_match_gold_ignoring_aliases(sample.get("exec_result"), gold_result)
            and any(
                str(c).lower().endswith(("_p1", "_p2", "_h1", "_h2", "_1", "_2", "_2017", "_2018"))
                for c in ((sample.get("exec_result") or {}).get("columns") or ())
            )
        )
    ):
        detected_stage = "final_answer"
        sub_type = "ungrounded_answer" if agent_error_type == "UNGROUNDED_ANSWER" else "answer_alias_or_value_mismatch"
        direct_cause = f"Final answer validation failed ({agent_error_type}): {agent_error[:240]}"
        upstream_trigger = "answer verifier rejected column alias or numeric mismatch with SQL result"
    # 6. Metric contract not found
    elif agent_error_type == "METRIC_NOT_FOUND":
        detected_stage = "metric_resolution"
        sub_type = "metric_contract_not_found"
        direct_cause = f"Metric contract lookup failed: {agent_error[:240]}"
        upstream_trigger = "analysis selected an unmapped metric alias"
    # 7. SQL executed cleanly (`scope_error` / `join_error` / multi-row / alias fail): run deterministic AST-Diff RCA!
    elif generated_sql and gold_sql:
        ast_report = diff_sql_ast(
            generated_sql,
            gold_sql,
            generated_result=sample.get("exec_result"),
            gold_result=gold_result,
            semantic_violations=semantic_violations,
        )
        sub_type = ast_report.primary_sub_type
        detected_stage = (
            "final_answer"
            if agent_error_type == "FINAL_ANSWER_MISMATCH"
            else ("verification" if failure_mode == "join_error" else "offline_scoring")
        )
        direct_cause = ast_report.direct_cause
        upstream_trigger = ast_report.upstream_trigger
    elif failure_mode == "join_error":
        sub_type = "join_fanout"
        detected_stage = "verification"
        direct_cause = f"Semantic verifier flagged JOIN fanout ({semantic_violations})."
        upstream_trigger = "sql_generation joined one-to-many tables without pre-aggregation"
    else:
        sub_type = "unknown_failure"
        detected_stage = "offline_scoring"
        direct_cause = f"Failure mode `{failure_mode}` with error={agent_error or exec_error or 'none'}."
        upstream_trigger = event_origin

    entry = lookup_taxonomy(sub_type)
    origin_stage = event_origin if (event_origin and entry.origin_stage == "unknown") else entry.origin_stage

    if generated_sql:
        evidence_refs.append({"kind": "generated_sql", "sql": str(generated_sql)[:1200]})
    if gold_sql:
        evidence_refs.append({"kind": "gold_sql", "sql": str(gold_sql)[:1200]})
    if exec_error:
        evidence_refs.append({"kind": "exec_error", "error": exec_error[:500]})
    if sample.get("exec_result") is not None or gold_result is not None:
        evidence_refs.append(
            {
                "kind": "result_comparison",
                "observed": sample.get("exec_result"),
                "gold": gold_result,
            }
        )

    plan = router.route(
        failure_sub_type=sub_type,
        origin_stage=origin_stage,
        task_id=task_id,
        category=category,
        ast_diff=ast_report,
        rag_attribution=rag_attr,
    )

    return BadCaseRecord(
        bad_case_id=new_bad_case_id(),
        task_id=task_id,
        run_id=run_id,
        trace_id=trace_id,
        eval_id=eval_id,
        receipt_id=receipt_id,
        origin_stage=origin_stage,
        detected_stage=detected_stage,
        failure_category=entry.category,
        failure_sub_type=sub_type,
        direct_cause=direct_cause,
        upstream_trigger=upstream_trigger,
        ast_diff=ast_report.to_dict() if ast_report is not None else None,
        evidence_refs=tuple(evidence_refs),
        fix_target=plan.fix_target,
        verification_plan={
            **plan.verification_plan,
            "priority": plan.priority,
            "rationale": plan.rationale,
            "action_items": list(plan.action_items),
        },
        resolution_status="TRIAGED",
    )


def analyze_trace_file(
    trace_path: Path,
    *,
    catalog_dir: Optional[Path] = None,
    per_task_traces_dir: Optional[Path] = None,
    eval_id: str = "",
) -> list[BadCaseRecord]:
    """Analyze every failed sample in a benchmark `trace.jsonl` into BadCaseRecords."""
    trace_path = Path(trace_path)
    references: dict[str, dict[str, Any]] = {}
    if catalog_dir is not None:
        refs_file = Path(catalog_dir) / "references.json"
        if refs_file.is_file():
            references = json.loads(refs_file.read_text(encoding="utf-8"))

    traces_root = per_task_traces_dir or (trace_path.parent / "traces")
    router = FixRouter()
    records: list[BadCaseRecord] = []

    for line_no, raw in enumerate(trace_path.read_text(encoding="utf-8").splitlines(), start=1):
        if not raw.strip():
            continue
        sample = json.loads(raw)
        if sample.get("e2e_pass") is True:
            continue
        tid = str(sample.get("task_id") or "")
        rid = str(sample.get("run_id") or tid)
        per_task_events: Optional[list[dict[str, Any]]] = None
        ev_file = traces_root / rid / "trace.jsonl"
        if ev_file.is_file():
            per_task_events = [
                json.loads(line)
                for line in ev_file.read_text(encoding="utf-8").splitlines()
                if line.strip()
            ]
        bc = analyze_sample_failure(
            sample,
            reference=references.get(tid),
            trace_path=trace_path.resolve(),
            trace_line=line_no,
            per_task_events=per_task_events,
            eval_id=eval_id,
            fix_router=router,
        )
        if bc is not None:
            records.append(bc)
    return records


def summarize_bad_cases(records: Sequence[BadCaseRecord]) -> dict[str, Any]:
    """Aggregate BadCaseRecords into root-cause clusters and fix-target queues."""
    by_category = Counter(r.failure_category for r in records)
    by_sub_type = Counter(r.failure_sub_type for r in records)
    by_origin = Counter(r.origin_stage for r in records)
    by_fix_target = Counter(r.fix_target for r in records)

    clusters_map: dict[tuple[str, str], list[BadCaseRecord]] = defaultdict(list)
    for r in records:
        clusters_map[(r.failure_sub_type, r.fix_target)].append(r)

    clusters = [
        {
            "cluster_id": f"{sub_type}::{fix_target}",
            "failure_sub_type": sub_type,
            "failure_category": items[0].failure_category,
            "fix_target": fix_target,
            "count": len(items),
            "task_ids": sorted({i.task_id for i in items}),
            "sample_direct_cause": items[0].direct_cause,
        }
        for (sub_type, fix_target), items in sorted(
            clusters_map.items(),
            key=lambda kv: (-len(kv[1]), kv[0][0]),
        )
    ]

    eval_gold_suspects = sorted(
        {
            r.task_id
            for r in records
            if isinstance(r.ast_diff, dict) and r.ast_diff.get("is_eval_gold_suspect")
        }
    )

    return {
        "total_bad_cases": len(records),
        "by_category": dict(by_category.most_common()),
        "by_sub_type": dict(by_sub_type.most_common()),
        "by_origin_stage": dict(by_origin.most_common()),
        "by_fix_target": dict(by_fix_target.most_common()),
        "eval_gold_suspect_tasks": eval_gold_suspects,
        "clusters": clusters,
    }
