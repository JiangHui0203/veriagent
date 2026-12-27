"""Dataset-agnostic verifiable analysis runtime supporting arbitrary Workspaces and multi-row results."""

from __future__ import annotations

import json
import re
from dataclasses import asdict, dataclass, field
from datetime import date
from decimal import Decimal
from pathlib import Path
from typing import Any, Callable

from ...core.ids import new_run_id, new_trace_id
from ...core.trace import UnifiedTraceWriter
from ..llm.prompts import (
    generic_analysis_messages,
    generic_final_answer_messages,
    generic_sql_generation_messages,
    generic_sql_repair_messages,
)
from ..llm.schemas import FinalAnswer, SQLGeneration
from ..runner.answer_validation import verify_structured_answer
from ..runtime.context_assembler import fit_rows_to_window
from ..runtime.recovery import RecoveryManager
from ..runtime.state_machine import AgentState, StateMachineTracker
from ..verification.consensus_router import ConsensusRouter, GREEN, RED, YELLOW, normalize_generic as _normalized_generic
from ..verification.l2_structural import run_l2_structural_checks
from ..verification.pipeline import VerificationPipeline
from ..workspace import Workspace
from .audit_receipt import ERRORS, build_receipt, render_markdown
from .database import EvidenceDB
from .runtime import WINDOW, column_hints, conservative_tokens


VALID_SHAPES = frozenset({"scalar", "table", "series"})


@dataclass(frozen=True)
class GenericAnalysis:
    status: str
    analysis: str
    needed_tables: list[str]
    result_shape: str = "scalar"
    target_columns: list[str] = field(default_factory=list)
    metric_ids: list[str] = field(default_factory=list)
    refusal_reason: str = ""

    @classmethod
    def from_dict(cls, payload: dict[str, Any]) -> "GenericAnalysis":
        status = payload.get("status", "answerable")
        if status not in {"answerable", "unsupported"}:
            raise ValueError("status must be 'answerable' or 'unsupported'")
        analysis = payload.get("analysis")
        if not isinstance(analysis, str) or not analysis.strip():
            raise ValueError("analysis must be a non-empty string")
        needed_tables = payload.get("needed_tables", [])
        if not isinstance(needed_tables, list) or not all(
            isinstance(t, str) and t.strip() for t in needed_tables
        ):
            raise ValueError("needed_tables must be a list of non-empty strings")
        result_shape = payload.get("result_shape", "scalar")
        if result_shape not in VALID_SHAPES:
            raise ValueError(f"result_shape must be one of {sorted(VALID_SHAPES)}")
        targets = payload.get("target_columns", [])
        if (
            not isinstance(targets, list)
            or len(targets) > 128
            or any(not isinstance(v, str) or not v.isidentifier() for v in targets)
            or len(set(t.casefold() for t in targets)) != len(targets)
        ):
            raise ValueError("target_columns must contain unique valid SQL identifiers")
        metric_ids = payload.get("metric_ids", [])
        if not isinstance(metric_ids, list) or not all(isinstance(m, str) for m in metric_ids):
            raise ValueError("metric_ids must be a list of strings")
        refusal_reason = payload.get("refusal_reason", "")
        if not isinstance(refusal_reason, str):
            raise ValueError("refusal_reason must be a string")
        if status == "answerable" and not targets:
            raise ValueError("answerable analysis must specify target_columns")
        return cls(
            status=status,
            analysis=analysis,
            needed_tables=needed_tables,
            result_shape=result_shape,
            target_columns=targets,
            metric_ids=[m.strip() for m in metric_ids if m.strip()],
            refusal_reason=refusal_reason.strip(),
        )

    def to_dict(self) -> dict[str, Any]:
        return asdict(self)


def _compact_table_profiles(
    profile: dict[str, Any],
    *,
    selected_tables: set[str] | None = None,
    summary_only: bool = False,
) -> list[dict[str, Any]]:
    """Build a token-efficient table profile summary for prompts."""
    out = []
    for tbl in profile.get("tables", []):
        if selected_tables is not None and tbl["table"] not in selected_tables:
            continue
        if summary_only:
            item: dict[str, Any] = {
                "table": tbl["table"],
                "row_count": tbl["row_count"],
                "columns": [f"{c['name']} ({c['type']})" for c in tbl.get("columns", [])],
            }
            if tbl.get("primary_key_candidates"):
                item["primary_keys"] = tbl["primary_key_candidates"]
            if tbl.get("description"):
                item["description"] = tbl["description"]
            out.append(item)
            continue
        cols = []
        for col in tbl.get("columns", []):
            entry: dict[str, Any] = {"name": col["name"], "type": col["type"]}
            if col.get("is_unique"):
                entry["unique"] = True
            if "min" in col and "max" in col:
                entry["range"] = [col["min"], col["max"]]
            if "enum_values" in col:
                entry["enum_values"] = col["enum_values"][:10]
            elif "sample_values" in col:
                entry["sample_values"] = col["sample_values"][:2]
            cols.append(entry)
        item = {
            "table": tbl["table"],
            "row_count": tbl["row_count"],
            "columns": cols,
        }
        if tbl.get("primary_key_candidates"):
            item["primary_keys"] = tbl["primary_key_candidates"]
        if tbl.get("description"):
            item["description"] = tbl["description"]
        out.append(item)
    return out


def generic_coverage_gap(question: str, profile: dict[str, Any]) -> dict[str, Any] | None:
    """Detect explicit ISO date ranges completely outside all temporal columns in the workspace."""
    coverage = profile.get("temporal_coverage") or {}
    extents = [
        (field_name, bounds)
        for field_name, bounds in coverage.items()
        if isinstance(bounds, list) and len(bounds) == 2 and all(isinstance(b, str) and len(b) >= 10 for b in bounds)
    ]
    if not extents:
        return None
    dates = re.findall(r"(?<!\d)(\d{4}-\d{2}-\d{2})(?!\d)", question)
    if len(dates) < 2:
        return None
    try:
        start = min(date.fromisoformat(d) for d in dates)
        end = max(date.fromisoformat(d) for d in dates)
    except ValueError:
        return None
    global_min = min(b[0][:10] for _, b in extents)
    global_max = max(b[1][:10] for _, b in extents)
    if end.isoformat() < global_min or start.isoformat() > global_max:
        return {
            "kind": "outside_coverage",
            "requested": [str(start), str(end)],
            "observed_global": [global_min, global_max],
            "observed_fields": {k: v for k, v in extents},
        }
    return None


def generic_refusal_evidence(
    question: str,
    refusal_reason: str,
    profile: dict[str, Any],
    available_metric_ids: set[str],
) -> dict[str, Any] | None:
    """Require deterministic evidence anchored in the question before accepting a refusal."""
    schema_tokens = {
        s.casefold()
        for tbl in profile.get("tables", [])
        for s in (tbl["table"], *(c["name"] for c in tbl.get("columns", [])))
    }
    metric_tokens = {m.casefold() for m in available_metric_ids}

    # 1. Missing technical identifier (snake_case or ALLCAPS) cited in both refusal and question.
    names = re.findall(r"[A-Za-z][A-Za-z_0-9]*", refusal_reason)
    missing_ids = sorted(
        {
            n
            for n in names
            if n.casefold() in question.casefold()
            and n.casefold() not in schema_tokens
            and n.casefold() not in metric_tokens
            and ("_" in n or (n.isupper() and len(n) >= 3))
        }
    )
    if missing_ids:
        return {
            "kind": "missing_identifier",
            "requested": missing_ids,
            "available_tables": {
                tbl["table"]: [c["name"] for c in tbl.get("columns", [])]
                for tbl in profile.get("tables", [])
            },
        }

    # 2. Out-of-range year or date mentioned in refusal and question.
    coverage = profile.get("temporal_coverage") or {}
    extents = [b for b in coverage.values() if isinstance(b, list) and len(b) == 2 and all(b)]
    if extents:
        global_min_year = min(int(str(b[0])[:4]) for b in extents)
        global_max_year = max(int(str(b[1])[:4]) for b in extents)
        years = [int(y) for y in re.findall(r"\b(19\d{2}|20\d{2})\b", refusal_reason) if y in question]
        outside_years = [y for y in years if y < global_min_year or y > global_max_year]
        if outside_years:
            return {
                "kind": "outside_coverage",
                "requested_years": sorted(set(outside_years)),
                "observed_year_range": [global_min_year, global_max_year],
                "observed_fields": coverage,
            }

    # 3. Substantiated missing concept / business field explicitly quoted from the question.
    term = refusal_reason.removeprefix("UNSUPPORTED:").strip()
    if term and term.casefold() in question.casefold() and term.casefold() not in schema_tokens and term.casefold() not in metric_tokens:
        return {
            "kind": "missing_concept",
            "requested": term,
            "available_tables": {
                tbl["table"]: [c["name"] for c in tbl.get("columns", [])]
                for tbl in profile.get("tables", [])
            },
        }
    return None


def _bounded_final_messages(
    question: str,
    sql_result: dict[str, Any],
    targets: list[str],
    *,
    result_shape: str,
    resolved_metrics: list[dict[str, Any]],
    count_tokens: Callable[[list[dict[str, str]]], int],
) -> list[dict[str, str]]:
    rows = sql_result.get("rows", [])
    size = min(20, len(rows))
    while True:
        preview = {**sql_result, "rows": rows[:size], "truncated": sql_result.get("truncated", False) or size < len(rows)}
        messages = generic_final_answer_messages(
            question,
            preview,
            targets,
            result_shape=result_shape,
            resolved_metrics=resolved_metrics or None,
        )
        if count_tokens(messages) + 32 + 256 <= WINDOW:
            return messages
        if size <= 1:
            return messages
        size //= 2


class GenericSampleRunner:
    """Dataset-agnostic verifiable sampler for any Workspace."""

    def __init__(
        self,
        workspace: Workspace,
        client: Any,
        *,
        timeout: float = 5.0,
        max_repairs: int = 2,
        enable_l2_repair: bool = False,
        enable_l3_repair: bool = False,
        enable_verifier_repair: bool = False,
        json_repair_attempts: int = 2,
    ) -> None:
        self.workspace = workspace
        self.client = client
        self.db = EvidenceDB(workspace.database_path, timeout=timeout)
        self.profile = workspace.load_profile()
        self.metric_store = workspace.metric_store()
        self.max_repairs = max_repairs
        self.enable_l2_repair = bool(enable_l2_repair or enable_verifier_repair)
        self.enable_l3_repair = bool(enable_l3_repair or enable_verifier_repair)
        self.json_repair_attempts = json_repair_attempts
        self._recovery = RecoveryManager(max_repairs=max_repairs)
        self._count_tokens = getattr(client, "count_tokens", conservative_tokens)
        self._verifier = VerificationPipeline(
            self.db,
            mode="generic",
            detail_tables=self.detail_tables,
            unique_parent_tables=self.unique_parent_tables or None,
        )

    @property
    def detail_tables(self) -> list[str]:
        return list(self.profile.get("detail_tables", []))

    @property
    def unique_parent_tables(self) -> dict[str, set[str]]:
        result: dict[str, set[str]] = {}
        for tbl in self.profile.get("tables") or []:
            pks = tbl.get("primary_key_candidates") or []
            if pks:
                result[str(tbl["table"]).lower()] = {str(k).lower() for k in pks}
        return result

    def sample(self, question: str, number: int, handoff: list[dict[str, Any]] | None = None) -> dict[str, Any]:
        c: dict[str, Any] = {
            "sample": number,
            "sql": None,
            "result": None,
            "repairs": 0,
            "metric_ids": [],
            "attempts": [],
            "stages": [],
            "status": "failed",
        }

        def generate(stage: str, messages: list[dict[str, str]], schema: Any) -> dict[str, Any]:
            reply = self.client.generate_json(messages, schema, max_attempts=self.json_repair_attempts)
            c["stages"].append(
                {
                    "stage": stage,
                    "prompt_tokens": reply.prompt_tokens,
                    "completion_tokens": reply.completion_tokens,
                    "error": reply.error,
                }
            )
            if not reply.ok:
                raise ValueError(reply.error or f"{stage} failed")
            return reply.data

        try:
            gap = generic_coverage_gap(question, self.profile)
            if gap:
                return {**c, "status": "gap", "gap": gap}

            available_metrics = self.metric_store.list_metrics()
            compact_metrics = [
                {
                    "metric_id": m["metric_id"],
                    "display_name": m["display_name"],
                    "definition": m["definition"],
                    "required_tables": m["required_tables"],
                }
                for m in available_metrics
            ]
            metric_knowledge = (
                self.metric_store.search_knowledge(question, top_k=3)
                if available_metrics
                else None
            )
            compact_profiles = _compact_table_profiles(self.profile, summary_only=True)
            messages = generic_analysis_messages(
                question,
                compact_profiles,
                relationships=self.profile.get("relationships", []),
                temporal_coverage=self.profile.get("temporal_coverage", {}),
                available_metrics=compact_metrics or None,
                metric_knowledge=metric_knowledge,
                mode=self.workspace.mode,
                handoff=handoff,
            )
            analysis = generate("analysis", messages, GenericAnalysis)
            c["analysis"] = analysis
            c["result_shape"] = analysis["result_shape"]

            available_metric_ids = {m["metric_id"] for m in available_metrics}
            if analysis["status"] == "unsupported":
                reason = analysis["refusal_reason"] or analysis["analysis"]
                gap = generic_refusal_evidence(question, reason, self.profile, available_metric_ids)
                if gap:
                    return {**c, "status": "gap", "gap": gap}
                raise ValueError("Unsubstantiated refusal: " + reason)

            # Resolve optional metric contracts.
            resolved_metrics: list[dict[str, Any]] = []
            count_columns: set[str] = set()
            for mid in analysis.get("metric_ids", []):
                lookup = self.metric_store.lookup(mid)
                if lookup.ok:
                    resolved_metrics.append(lookup.result)
                    c["metric_ids"].append(lookup.result["metric_id"])
                    if lookup.result.get("is_count"):
                        count_columns.add(lookup.result["metric_id"])
                elif self.workspace.mode == "contracted":
                    gap = generic_refusal_evidence(question, mid, self.profile, available_metric_ids)
                    if gap:
                        return {**c, "status": "gap", "gap": gap}
                    raise ValueError("Unknown contracted metric: " + mid)

            targets = analysis["target_columns"]
            result_shape = analysis["result_shape"]
            c["target_columns"] = targets

            valid_table_names = set(self.db.schema.keys())
            needed_tables = {t for t in analysis["needed_tables"] if t in valid_table_names}
            for m in resolved_metrics:
                needed_tables.update(t for t in m.get("required_tables", []) if t in valid_table_names)
            if not needed_tables:
                needed_tables = valid_table_names

            selected_schemas = _compact_table_profiles(self.profile, selected_tables=needed_tables)
            relevant_rels = [
                r
                for r in self.profile.get("relationships", [])
                if r["left_table"] in needed_tables and r["right_table"] in needed_tables
            ]

            sql_messages = generic_sql_generation_messages(
                question,
                selected_schemas,
                targets,
                result_shape=result_shape,
                relationships=relevant_rels,
                resolved_metrics=resolved_metrics or None,
            )

            result: dict[str, Any] | None = None
            for attempt in range(self.max_repairs + 1):
                c["repairs"] = attempt
                generated = generate("sql_repair" if attempt else "sql_generation", sql_messages, SQLGeneration)
                query = generated["sql"]
                c.update(sql=query, result=None, execution_error=None)
                entry: dict[str, Any] = {"sql": query}
                c["attempts"].append(entry)
                try:
                    result = self.db.execute(query)
                    c["result"] = entry["result"] = result
                    if sorted(result["columns"]) != sorted(targets):
                        raise ValueError("Expected exact output columns " + json.dumps(targets))
                    if result_shape == "scalar":
                        if len(result["rows"]) != 1:
                            raise ValueError(f"Expected 1 aggregate row for scalar query, got {len(result['rows'])}")
                        if all(v is None for v in result["rows"][0]):
                            raise ValueError("Query returned NULL aggregates. Check filters, aliases and join conditions.")
                    else:
                        if not result["rows"]:
                            raise ValueError("Query returned zero rows. Check filters and join conditions.")
                        if all(all(v is None for v in row) for row in result["rows"]):
                            raise ValueError("Query returned all-NULL rows.")

                    v_checks = [
                        chk.to_dict()
                        for chk in self._verifier.verify_sql_candidate(
                            query,
                            result,
                            metric_ids=c["metric_ids"],
                            resolved_metrics=resolved_metrics or None,
                            question=question,
                        )
                    ]
                    c["verification_checks"] = v_checks
                    entry["verification_checks"] = v_checks
                    c["l2_checks"] = [chk for chk in v_checks if chk.get("level") == "L2_LOGIC"]
                    repair_levels: list[str] = []
                    if self.enable_l2_repair:
                        repair_levels.append("L2_LOGIC")
                    if self.enable_l3_repair:
                        repair_levels.append("L3_SEMANTIC")
                    if repair_levels and attempt < self.max_repairs:
                        v_diag = self._recovery.summarize_verification_failures(
                            v_checks,
                            levels=tuple(repair_levels),
                        )
                        if v_diag is not None:
                            c["verifier_repair_triggers"] = c.get("verifier_repair_triggers", 0) + 1
                            raise ValueError(v_diag)
                    break
                except ERRORS as exc:
                    diagnostic = entry["error"] = str(exc)
                    if c["result"] is None:
                        c["execution_error"] = diagnostic
                    rec_decision = self._recovery.decide_sql_recovery(
                        attempt=attempt,
                        diagnostic=diagnostic,
                    )
                    if rec_decision.action == "fail_fast":
                        raise
                    hints = column_hints(query, self.db) if rec_decision.include_column_hints else None
                    sql_messages = generic_sql_repair_messages(
                        question,
                        selected_schemas,
                        targets,
                        query,
                        diagnostic,
                        result_shape=result_shape,
                        relationships=relevant_rels,
                        resolved_metrics=resolved_metrics or None,
                        hints=hints,
                    )

            assert result is not None
            ans_messages = _bounded_final_messages(
                question,
                result,
                targets,
                result_shape=result_shape,
                resolved_metrics=resolved_metrics,
                count_tokens=self._count_tokens,
            )
            final_answer = generate("final_answer", ans_messages, FinalAnswer)
            verified = verify_structured_answer(
                final_answer,
                result,
                targets,
                result_shape=result_shape,
                count_columns=count_columns,
            )
            c.update(status="verified", answer=verified)
        except ERRORS as exc:
            c["error"] = str(exc)
        return c


_GENERIC_ROUTER = ConsensusRouter(mode="generic")


def decide_generic(
    candidates: list[dict[str, Any]],
    threshold: int,
    *,
    refusal_threshold: int | None = None,
) -> dict[str, Any]:
    """Execution voting for generic workspaces (delegates to unified ConsensusRouter)."""
    return _GENERIC_ROUTER.decide(candidates, threshold, refusal_threshold=refusal_threshold)


def summarize_candidate(candidate: dict[str, Any]) -> dict[str, Any]:
    """Return a compact, JSON-safe summary of one sample draw for receipts & UI persistence."""
    result = candidate.get("result") or {}
    return {
        "sample": candidate.get("sample"),
        "status": candidate.get("status"),
        "repairs": candidate.get("repairs", 0),
        "sql": candidate.get("sql"),
        "result_shape": candidate.get("result_shape"),
        "metric_ids": list(candidate.get("metric_ids") or []),
        "returned_rows": result.get("returned_rows") if isinstance(result, dict) else None,
        "columns": list(result.get("columns") or []) if isinstance(result, dict) else [],
        "truncated": bool(result.get("truncated", False)) if isinstance(result, dict) else False,
        "error": candidate.get("error"),
        "execution_error": candidate.get("execution_error"),
        "gap": candidate.get("gap"),
    }


def analyze_question(
    workspace: Workspace,
    client: Any,
    question: str,
    *,
    n_samples: int = 3,
    threshold: int | None = None,
    refusal_threshold: int | None = None,
    escalate_client: Any = None,
    timeout: float = 5.0,
    on_event: Callable[[dict[str, Any]], None] | None = None,
    run_id: str | None = None,
    trace_id: str | None = None,
    task_id: str | None = None,
    trace_root: Path | None = None,
    conversation_id: str | None = None,
    turn_id: str | None = None,
    versions: dict[str, Any] | None = None,
    enable_l2_repair: bool = False,
    enable_l3_repair: bool = False,
    enable_verifier_repair: bool = False,
) -> dict[str, Any]:
    """Run end-to-end verifiable analysis (sampling + voting + audit receipt) on any Workspace."""
    if n_samples < 1:
        raise ValueError("n_samples must be >= 1")
    vote_threshold = threshold if threshold is not None else (n_samples // 2 + 1 if n_samples > 1 else 1)
    effective_run_id = run_id or new_run_id()
    effective_trace_id = trace_id or new_trace_id()
    effective_task_id = task_id or effective_run_id
    model_name = str(getattr(client, "model", "unknown"))

    trace_writer: UnifiedTraceWriter | None = None
    if trace_root is not None:
        trace_writer = UnifiedTraceWriter(
            output_root=Path(trace_root),
            run_id=effective_run_id,
            task_id=effective_task_id,
            model=model_name,
            execution_backend="generic_harness",
            trace_id=effective_trace_id,
            workspace_id=workspace.workspace_id,
            conversation_id=conversation_id,
            turn_id=turn_id,
        )
        trace_writer.emit(
            event_type="run_started",
            step=0,
            status="info",
            summary=f"Started generic analysis for {workspace.workspace_id}.",
            data={
                "workspace_id": workspace.workspace_id,
                "question": question,
                "n_samples": n_samples,
                "threshold": vote_threshold,
            },
        )

    def emit(event_type: str, data: dict[str, Any]) -> None:
        if on_event is not None:
            on_event({"type": event_type, **data})

    tracker = StateMachineTracker(initial=AgentState.RECEIVED, trace_writer=trace_writer)
    tracker.transition(AgentState.PLANNING, trigger="analyze_started", step=0)

    sampler = GenericSampleRunner(
        workspace,
        client,
        timeout=timeout,
        enable_l2_repair=enable_l2_repair,
        enable_l3_repair=enable_l3_repair,
        enable_verifier_repair=enable_verifier_repair,
    )
    emit(
        "started",
        {
            "workspace_id": workspace.workspace_id,
            "question": question,
            "n_samples": n_samples,
            "run_id": effective_run_id,
            "trace_id": effective_trace_id,
        },
    )

    tracker.transition(AgentState.GENERATING, trigger="sampling_started", step=1)
    candidates: list[dict[str, Any]] = []
    for i in range(1, n_samples + 1):
        emit("sample_start", {"sample": i, "total": n_samples})
        if trace_writer is not None:
            trace_writer.emit(
                event_type="sample_started",
                step=i,
                status="info",
                summary=f"Sampling candidate {i}/{n_samples}.",
                data={"sample": i, "total": n_samples},
            )
        cand = sampler.sample(question, i)
        candidates.append(cand)
        emit("sample_done", {"sample": i, "status": cand["status"], "repairs": cand["repairs"]})
        if trace_writer is not None:
            trace_writer.emit(
                event_type="sample_completed",
                step=i,
                status="success" if cand["status"] != "failed" else "error",
                summary=f"Candidate {i} finished with status {cand['status']}.",
                data=summarize_candidate(cand),
            )

    any_sql_executed = any(c.get("sql") is not None for c in candidates)
    if any_sql_executed:
        tracker.transition(AgentState.EXECUTING, trigger="sql_candidates_collected", step=n_samples)
        tracker.transition(AgentState.VERIFYING, trigger="verification_started", step=n_samples + 1)
    else:
        tracker.transition(AgentState.ROUTING, trigger="no_sql_candidates", step=n_samples + 1)

    verifier = VerificationPipeline(
        sampler.db,
        mode="generic",
        detail_tables=sampler.detail_tables,
        unique_parent_tables=sampler.unique_parent_tables or None,
    )
    resolved_metric_specs = []
    seen_mids: set[str] = set()
    for c in candidates:
        for mid in c.get("metric_ids") or []:
            if mid not in seen_mids:
                res_m = sampler.metric_store.lookup(mid)
                if res_m.ok and isinstance(res_m.result, dict):
                    resolved_metric_specs.append(res_m.result)
                    seen_mids.add(mid)

    by_id = {c["sample"]: c for c in candidates}
    candidates_summary = [summarize_candidate(c) for c in candidates]

    route, primary_receipt, primary_receipt_markdown, verification_check_objs = verifier.finalize_delivery(
        candidates,
        threshold=vote_threshold,
        refusal_threshold=refusal_threshold,
        resolved_metrics=resolved_metric_specs or None,
        question=question,
        run_id=effective_run_id,
        trace_id=effective_trace_id,
        task_id=effective_task_id,
        versions=versions,
        candidates_summary=candidates_summary,
    )
    primary_receipt_id = primary_receipt["receipt_id"]
    top = [by_id[i] for i in route["top2"]]
    primary = by_id[route["winner"]] if route["winner"] else (top or candidates)[0]

    if trace_writer is not None:
        failed_checks = [c.check_id for c in verification_check_objs if c.status == "FAIL"]
        trace_writer.emit(
            event_type="verification_completed",
            step=n_samples + 1,
            status="error" if failed_checks else "success",
            summary=f"VerificationPipeline completed ({len(verification_check_objs)} checks, {len(failed_checks)} failed).",
            data={
                "receipt_id": primary_receipt_id,
                "checks": [c.to_dict() for c in verification_check_objs],
                "downgraded_by": route.get("downgraded_by", []),
            },
        )

    if any_sql_executed:
        tracker.transition(AgentState.FINALIZING, trigger="verification_done", step=n_samples + 1)
        tracker.transition(AgentState.ROUTING, trigger="consensus_triaged", step=n_samples + 1)

    delivery: dict[str, Any] = {"source": "primary", "decision": route["decision"]}
    answer = primary.get("answer") if route["decision"] == GREEN else None
    escalation = None
    escalation_receipt_id: Optional[str] = None
    final_receipt = primary_receipt
    final_receipt_id = primary_receipt_id
    final_receipt_markdown = primary_receipt_markdown
    final_votes = route["votes"]
    final_total = len(candidates)

    if escalate_client is not None and route["decision"] == YELLOW:
        emit("escalation_start", {"candidates": route["top2"], "primary_receipt_id": primary_receipt_id})
        if trace_writer is not None:
            trace_writer.emit(
                event_type="escalation_started",
                step=n_samples + 1,
                status="info",
                summary=f"Escalating YELLOW primary receipt {primary_receipt_id} to expert model.",
                data={
                    "primary_receipt_id": primary_receipt_id,
                    "candidates": route["top2"],
                    "downgraded_by": route.get("downgraded_by", []),
                },
            )
        handoff = [
            {
                "sql": c.get("sql"),
                "result_columns": (c.get("result") or {}).get("columns"),
                "first_row": ((c.get("result") or {}).get("rows") or [])[:1],
                "error": c.get("error"),
            }
            for c in top
        ]
        expert_sampler = GenericSampleRunner(
            workspace,
            escalate_client,
            timeout=timeout,
            enable_l2_repair=enable_l2_repair,
            enable_l3_repair=enable_l3_repair,
            enable_verifier_repair=enable_verifier_repair,
        )
        expert = expert_sampler.sample(question, 1, handoff=handoff)
        expert_metrics = list(resolved_metric_specs)
        for mid in expert.get("metric_ids") or []:
            if mid not in seen_mids:
                res_m = expert_sampler.metric_store.lookup(mid)
                if res_m.ok and isinstance(res_m.result, dict):
                    expert_metrics.append(res_m.result)
                    seen_mids.add(mid)
        reviewed, esc_receipt, esc_markdown, esc_checks = verifier.finalize_delivery(
            [expert],
            threshold=1,
            resolved_metrics=expert_metrics or None,
            question=question,
            run_id=effective_run_id,
            trace_id=effective_trace_id,
            task_id=effective_task_id,
            versions=versions,
            candidates_summary=[summarize_candidate(expert)],
        )
        escalation_receipt_id = esc_receipt["receipt_id"]
        final_receipt = esc_receipt
        final_receipt_id = escalation_receipt_id
        final_receipt_markdown = esc_markdown
        final_votes = reviewed["votes"]
        final_total = 1
        delivery = {"source": "escalation", "decision": reviewed["decision"]}
        answer = expert.get("answer") if reviewed["decision"] == GREEN else None
        escalation = {
            "candidate": expert,
            "route": reviewed,
            "receipt_id": escalation_receipt_id,
            "receipt": esc_receipt,
            "receipt_markdown": esc_markdown,
        }
        if trace_writer is not None:
            esc_failed = [c.check_id for c in esc_checks if c.status == "FAIL"]
            trace_writer.emit(
                event_type="escalation_completed",
                step=n_samples + 1,
                status="success" if reviewed["decision"] == GREEN else "warning",
                summary=f"Escalation finished with decision {reviewed['decision']} ({escalation_receipt_id}).",
                data={
                    "primary_receipt_id": primary_receipt_id,
                    "escalation_receipt_id": escalation_receipt_id,
                    "decision": reviewed["decision"],
                    "failed_checks": esc_failed,
                    "downgraded_by": reviewed.get("downgraded_by", []),
                },
            )
        emit(
            "escalation_done",
            {
                "decision": reviewed["decision"],
                "primary_receipt_id": primary_receipt_id,
                "escalation_receipt_id": escalation_receipt_id,
            },
        )

    terminal_state = (
        AgentState.DELIVERED_GREEN
        if delivery["decision"] == GREEN
        else (AgentState.DELIVERED_RED if delivery["decision"] == RED else AgentState.DELIVERED_YELLOW)
    )
    tracker.transition(
        terminal_state,
        trigger="delivery_decided",
        reason=f"source={delivery['source']} votes={final_votes}/{final_total}",
        step=n_samples + 1,
    )

    if trace_writer is not None:
        trace_writer.emit(
            event_type="receipt_issued",
            step=n_samples + 1,
            status="success" if delivery["decision"] != YELLOW else "warning",
            summary=f"Issued audit receipt {final_receipt_id} ({delivery['decision']}).",
            data={
                "receipt_id": final_receipt_id,
                "final_receipt_id": final_receipt_id,
                "primary_receipt_id": primary_receipt_id,
                "escalation_receipt_id": escalation_receipt_id,
                "source": delivery["source"],
                "decision": delivery["decision"],
                "votes": final_votes,
                "total": final_total,
            },
        )
        trace_writer.emit(
            event_type="run_finished",
            step=n_samples + 1,
            status="success" if delivery["decision"] == GREEN else "stopped",
            summary=f"Finished with decision {delivery['decision']}.",
            data={
                "decision": delivery["decision"],
                "source": delivery["source"],
                "final_receipt_id": final_receipt_id,
            },
        )
        trace_writer.finalize(
            status=delivery["decision"],
            final_answer=answer or {"answer": "", "key_values": {}, "limitations": []},
            receipt_id=final_receipt_id,
        )

    output: dict[str, Any] = {
        "workspace_id": workspace.workspace_id,
        "run_id": effective_run_id,
        "trace_id": effective_trace_id,
        "receipt_id": final_receipt_id,
        "final_receipt_id": final_receipt_id,
        "primary_receipt_id": primary_receipt_id,
        "escalation_receipt_id": escalation_receipt_id,
        "question": question,
        "route": route,
        "delivery": delivery,
        "answer": answer,
        "receipt": final_receipt,
        "primary_receipt": primary_receipt,
        "receipt_markdown": final_receipt_markdown,
        "candidates": candidates,
        "candidates_summary": candidates_summary,
        "state_transitions": [asdict(t) for t in tracker.history],
    }
    if trace_writer is not None:
        output["trace_path"] = str(trace_writer.trace_path)
        output["summary_path"] = str(trace_writer.summary_path)
    if escalation is not None:
        output["escalation"] = escalation
    emit(
        "completed",
        {
            "decision": delivery["decision"],
            "source": delivery["source"],
            "votes": final_votes,
            "total": final_total,
            "run_id": effective_run_id,
            "trace_id": effective_trace_id,
            "receipt_id": final_receipt_id,
            "final_receipt_id": final_receipt_id,
            "primary_receipt_id": primary_receipt_id,
            "escalation_receipt_id": escalation_receipt_id,
        },
    )
    return output
