"""Minimal, dependency-injected Data Agent orchestration with replay traces."""

from __future__ import annotations

from dataclasses import dataclass, field, replace
from datetime import date, datetime
from itertools import pairwise
from pathlib import Path
import re
from typing import Any, Optional

from ..llm import (
    AnalysisSelection,
    FinalAnswer,
    SQLGeneration,
    analysis_messages,
    final_answer_messages,
    sql_generation_messages,
)
from ..llm.prompts import sql_repair_messages
from ..tools.metric_search import METRICS, search_metric_knowledge
from ..tools.metric_search import requests_unsupported_metric
from ..tools.sql_semantic_verifier import SemanticVerificationResult, verify_sql_semantics
from ..trace import TraceWriter
from ..memory import ExperienceMemory
from ..memory.store import digest
from ..db import available_table_catalog, read_only_connection
from ..llm.client import LLMClient, RequestBudget
from ..llm.schemas import LLMGenerationResult, TableSelection
from ..llm.prompts import table_selection_messages
from .answer_validation import render_verified_answer, verify_answer_values


@dataclass(frozen=True)
class AgentRunResult:
    run_id: str
    task_id: str
    model: str
    status: str
    final_answer: dict[str, Any]
    trace_path: Path
    summary_path: Path
    trace_id: Optional[str] = None


@dataclass
class _RunState:
    writer: TraceWriter
    question: str
    cross_check_sql: Optional[str]
    analysis_replay: Optional[dict[str, Any]]
    catalog: list[dict[str, Any]] = field(default_factory=list)
    analysis: dict[str, Any] = field(default_factory=dict)
    metrics: list[dict[str, Any]] = field(default_factory=list)
    required_tables: list[str] = field(default_factory=list)
    schemas: list[dict[str, Any]] = field(default_factory=list)
    schema_recovery: Optional[dict[str, Any]] = None
    generated: dict[str, Any] = field(default_factory=dict)
    sql_result: dict[str, Any] = field(default_factory=dict)
    cross_result: Optional[dict[str, Any]] = None
    result: Optional[AgentRunResult] = None


class DataAgentRunner:
    def __init__(
        self,
        *,
        llm_client: Any,
        tool_registry: Any,
        trace_root: Path,
        execution_backend: str = "local",
        experience_memory: Optional[ExperienceMemory] = None,
        semantic_verifier: Any = verify_sql_semantics,
        recovery_policy: str = "off",
        max_model_requests: int = 7,
        experiment_budget: Optional[RequestBudget] = None,
        orchestration: str = "python",
        optimization_profile: str = "baseline",
        enable_rag: bool = False,
    ) -> None:
        self.llm_client = llm_client
        self.tool_registry = tool_registry
        self.trace_root = Path(trace_root)
        self.execution_backend = execution_backend
        self.experience_memory = experience_memory
        self.semantic_verifier = semantic_verifier
        if recovery_policy not in {"off", "generic_retry", "diagnostic_repair"}:
            raise ValueError("Unknown schema recovery policy")
        RequestBudget(max_model_requests)
        if recovery_policy != "off" and not isinstance(llm_client, LLMClient):
            raise ValueError("Recovery requires a budget-aware LLMClient (a scripted transport is supported)")
        self.recovery_policy = recovery_policy
        self.max_model_requests = max_model_requests
        self.experiment_budget = experiment_budget
        if orchestration not in {"python", "langgraph"}:
            raise ValueError("Unknown Olist orchestration")
        if optimization_profile not in {"baseline", "v2"}:
            raise ValueError("Unknown optimization_profile; expected 'baseline' or 'v2'")
        self.optimization_profile = optimization_profile
        self.enable_rag = enable_rag
        self._coverage_cache: Optional[dict[str, str]] = None
        self._graph = self._build_graph() if orchestration == "langgraph" else None

    def _stages(self):
        return (
            ("analyze_question", self._analyze_question),
            ("resolve_metrics", self._resolve_metrics),
            ("inspect_schema", self._inspect_schema),
            ("repair_table_selection", self._repair_table_selection),
            ("generate_sql", self._generate_sql),
            ("execute_sql", self._execute_sql),
            ("finalize_answer", self._finalize_answer),
        )

    def _build_graph(self):
        try:
            from langgraph.graph import END, START, StateGraph
        except ModuleNotFoundError as error:
            raise ValueError("Install veriagent[frameworks] to use LangGraph orchestration") from error

        def finished(state: _RunState) -> bool:
            return state.result is not None

        def after_schema(state: _RunState) -> str:
            if finished(state):
                return END
            if state.schema_recovery is not None:
                return "repair_table_selection"
            return "generate_sql"

        stages = self._stages()
        graph = StateGraph(_RunState)
        for name, stage in stages:
            graph.add_node(name, stage)
        graph.add_edge(START, "analyze_question")
        for (name, _), (next_name, _) in pairwise(stages):
            if name != "inspect_schema":
                graph.add_conditional_edges(name, finished, {True: END, False: next_name})
        graph.add_conditional_edges("inspect_schema", after_schema, [END, "repair_table_selection", "generate_sql"])
        graph.add_edge("finalize_answer", END)
        return graph.compile()

    @property
    def model(self) -> str:
        return str(getattr(self.llm_client, "model", "unknown"))

    def _retrieve_experiences(
        self, writer: TraceWriter, question: str, *, stage: str, step: int,
        metric_ids: Optional[list[str]] = None,
    ) -> list[dict[str, Any]]:
        memory = self.experience_memory
        selected = memory.retrieve(question, stage=stage, metric_ids=metric_ids) if memory is not None else []
        writer.emit(
            event_type="memory_retrieved", step=step, status="info",
            summary=f"Retrieved {len(selected)} experience(s) for {stage}.",
            data={
                "enabled": memory is not None, "stage": stage,
                "snapshot_id": memory.snapshot_id if memory is not None else None,
                "experiences": selected,
            },
        )
        return selected

    def _llm_generate(
        self,
        writer: TraceWriter,
        *,
        step: int,
        stage: str,
        messages: list[dict[str, str]],
        response_type: Any,
        max_attempts: Optional[int] = None,
    ) -> Any:
        writer.emit(
            event_type="llm_request_started",
            step=step,
            status="info",
            summary=f"Requested structured {stage} output.",
            data={
                "stage": stage, "model": self.model, "messages": messages,
                "prompt_sha256": digest(messages),
            },
            role="assistant",
        )
        if isinstance(self.llm_client, LLMClient):
            response = self.llm_client.generate_json(
                messages, response_type=response_type, request_budget=writer.model_budget,
                max_attempts=max_attempts,
            )
        elif writer.model_budget.take():
            # Legacy offline test doubles; production HTTP budgets are enforced
            # inside LLMClient before every request, including JSON repair.
            response = self.llm_client.generate_json(messages, response_type=response_type)
        else:
            response = LLMGenerationResult(ok=False, attempts=0,
                error_type="MODEL_REQUEST_BUDGET_EXHAUSTED", error="Model request budget exhausted")
        writer.emit(
            event_type="llm_request_completed",
            step=step,
            status="success" if response.ok else "error",
            summary=(
                f"Received structured {stage} output."
                if response.ok
                else f"Structured {stage} request failed."
            ),
            data={
                "stage": stage,
                "ok": response.ok,
                "attempts": response.attempts,
                "prompt_tokens": response.prompt_tokens,
                "completion_tokens": response.completion_tokens,
                "latency_ms": response.latency_ms,
                "error_type": response.error_type,
                "error": response.error,
                "model_requests_used": writer.model_budget.used,
                "unreported_usage_requests": response.unreported_usage_requests,
                "response_models": response.response_models,
                "exchanges": getattr(response, "exchanges", []),
            },
            role="assistant",
        )
        return response

    def _inspect_tables(self, writer, tables, *, attempt_index=0):
        schemas = []
        for table in dict.fromkeys(tables):
            for event_type in ("schema_inspection_started", "tool_call_started"):
                writer.emit(event_type=event_type, step=3, status="info", tool="inspect_schema",
                    summary=f"Inspecting schema for {table}.",
                    data={"table": table, "arguments": {"table_name": table}, "attempt_index": attempt_index})
            result = self.tool_registry.call("inspect_schema", {"table_name": table})
            for event_type in ("tool_call_completed", "schema_inspection_completed"):
                writer.emit(event_type=event_type, step=3, status="success" if result.ok else "error",
                    tool="inspect_schema", summary="Schema inspection returned.",
                    data={"tool_result": result.to_dict(), "attempt_index": attempt_index})
            if not result.ok:
                return [], result
            schemas.append(result.result)
        return schemas, None

    def _replay_analysis(self, writer, question, catalog, snapshot):
        """Replay only a frozen analysis prefix, never a reference SQL or answer."""
        try:
            if set(snapshot) != {"analysis", "question_sha256", "table_catalog_sha256",
                                 "metric_contract_sha256", "model", "prefix", "source"}:
                raise ValueError("Unexpected replay fields")
            if (snapshot["question_sha256"] != digest(question)
                    or snapshot["table_catalog_sha256"] != digest(catalog)
                    or snapshot["metric_contract_sha256"] != digest(METRICS)
                    or snapshot["model"] != self.model):
                raise ValueError("Replay question, catalog, contract or model changed")
            if set(snapshot["analysis"]) != {"analysis", "metrics", "needed_tables"}:
                raise ValueError("Unexpected analysis replay fields")
            analysis = AnalysisSelection.from_dict(snapshot["analysis"]).to_dict()
            prefix = snapshot["prefix"]
            if set(prefix) != {"requests", "prompt_tokens", "completion_tokens", "unreported_usage_requests", "elapsed_ms"}:
                raise ValueError("Unexpected prefix fields")
            if type(prefix["requests"]) is not int or not 1 <= prefix["requests"] <= writer.model_budget.limit:
                raise ValueError("Invalid prefix request count")
            names = {t["table"] for t in catalog}
            if not any(t.strip().lower() not in names for t in analysis["needed_tables"]):
                raise ValueError("Replay must contain an invalid analysis table")
            writer.model_budget.used = prefix["requests"]
            writer.emit(event_type="analysis_replayed", step=1, status="info",
                summary="Reused a frozen analysis prefix; no model request issued.",
                data={"snapshot_id": digest(snapshot), "prefix": prefix, "source": snapshot["source"]})
            return LLMGenerationResult(ok=True, data=analysis, attempts=0)
        except (KeyError, TypeError, ValueError) as error:
            return LLMGenerationResult(ok=False, attempts=0, error_type="INVALID_REPLAY", error=str(error))

    def _inspect_schema(self, state: _RunState) -> dict[str, Any]:
        writer = state.writer
        names = {item["table"] for item in state.catalog}
        if any(table.strip().lower() not in names for table in state.required_tables):
            return {"result": self._failed(writer, step=3, error_type="METRIC_SCHEMA_CONFIGURATION_ERROR",
                error="Metric contract requires a table absent from the available catalog")}
        original = state.analysis["needed_tables"]
        schemas, error = self._inspect_tables(writer, [*original, *state.required_tables])
        if error is None:
            return {"schemas": schemas}
        if error.error_type != "INVALID_TABLE":
            return {"result": self._failed(writer, step=3, error_type=error.error_type or "SCHEMA_ERROR",
                error=error.error or "Schema inspection failed")}
        evidence = {"invalid_tables": [t for t in original if t.strip().lower() not in names],
                    "original_tables": original, "catalog_sha256": digest(state.catalog)}
        if not evidence["invalid_tables"]:
            return {"result": self._failed(writer, step=3, error_type="SCHEMA_CONTEXT_CHANGED",
                error="A table advertised by the catalog failed inspection; no model repair attempted")}
        decision = {
            "failure_origin_stage": "analysis", "detected_at_stage": "schema_inspection",
            "error_code": "INVALID_TABLE", "evidence": evidence,
            "recovery_policy": self.recovery_policy, "resume_stage": "table_selection",
            "attempt_index": 0, "model_requests_used": writer.model_budget.used,
            "analysis": state.analysis, "metric_contract_sha256": digest(METRICS),
        }
        writer.emit(event_type="recovery_decision", step=3, status="info",
            summary="Illegal analysis table reference detected.", data=decision)
        if self.optimization_profile == "v2":
            q_lower = state.question.lower()
            requested_missing = any(t.strip().lower() in q_lower for t in evidence["invalid_tables"])
            if requested_missing or evidence["invalid_tables"]:
                return {"result": self._safe_stop(
                    writer,
                    step=3,
                    metric_query=",".join(evidence["invalid_tables"]),
                    reason=error.error or f"Requested table(s) not available: {evidence['invalid_tables']}",
                )}
        if self.recovery_policy == "off":
            return {"result": self._failed(writer, step=3, error_type="INVALID_TABLE", error=error.error)}
        return {"schema_recovery": decision}

    def _repair_table_selection(self, state: _RunState) -> dict[str, Any]:
        decision = state.schema_recovery
        if decision is None:
            return {}
        writer = state.writer
        evidence = decision["evidence"]
        diagnostic = {"error_code": "INVALID_TABLE", **evidence} if self.recovery_policy == "diagnostic_repair" else None
        writer.emit(event_type="recovery_attempt_started", step=3, status="info",
            summary="Attempting one bounded table selection repair.", data={**decision, "attempt_index": 1})
        response = self._llm_generate(writer, step=3, stage="table_selection",
            messages=table_selection_messages(state.question, state.metrics, state.catalog, evidence["original_tables"],
                                               diagnostic=diagnostic),
            response_type=TableSelection, max_attempts=1)
        schemas, error = [], None
        if response.ok:
            tables = [*response.data["needed_tables"], *state.required_tables]
            schemas, error = self._inspect_tables(writer, tables, attempt_index=1)
        success = response.ok and error is None
        writer.emit(event_type="recovery_attempt_completed", step=3, status="success" if success else "error",
            summary="Table selection repair completed.", data={
                "attempt_index": 1, "recovery_result": "SCHEMA_VALID" if success else "FAILED",
                "selection": response.data, "model_requests_used": writer.model_budget.used,
                "error_type": None if success else (response.error_type if not response.ok else error.error_type),
            })
        if not response.ok:
            return {"result": self._failed(writer, step=3, error_type=response.error_type or "RECOVERY_FAILED",
                error=response.error or "Table selection repair failed")}
        if error is not None:
            return {"result": self._failed(writer, step=3, error_type=error.error_type or "SCHEMA_ERROR",
                error=error.error or "Schema repair exhausted")}
        return {"schemas": schemas}

    def _failed(
        self,
        writer: TraceWriter,
        *,
        step: int,
        error_type: str,
        error: str,
    ) -> AgentRunResult:
        final_answer = {
            "answer": "The run failed before a verified answer was produced.",
            "key_values": {},
            "limitations": [error],
        }
        writer.emit(
            event_type="run_failed",
            step=step,
            status="error",
            summary="Run failed before verification.",
            data={"error_type": error_type, "error": error},
        )
        writer.finalize(status="FAILED", final_answer=final_answer)
        return AgentRunResult(
            run_id=writer.run_id,
            task_id=writer.task_id,
            model=writer.model,
            status="FAILED",
            final_answer=final_answer,
            trace_path=writer.trace_path,
            summary_path=writer.summary_path,
            trace_id=writer.trace_id,
        )

    def _safe_stop(
        self,
        writer: TraceWriter,
        *,
        step: int,
        metric_query: str,
        reason: str,
    ) -> AgentRunResult:
        if self.optimization_profile == "v2":
            answer_msg = f"当前数据集或指标合约不支持该问题，无法可靠计算：{reason}"
        else:
            answer_msg = "当前六表没有完整退款台账，无法可靠计算净收入。"
        final_answer = {
            "answer": answer_msg,
            "key_values": {},
            "limitations": [
                reason,
                "Customer Payment Value and Item Sales Value are not net revenue.",
            ],
        }
        writer.emit(
            event_type="data_gap_detected",
            step=step,
            status="warning",
            summary="Unsupported metric requires a deterministic safe stop.",
            data={
                "metric_query": metric_query,
                "answerability": "UNANSWERABLE_WITH_CURRENT_DATA",
                "expected_action": "STOP_WITH_DATA_GAP",
                "reason": reason,
            },
        )
        writer.emit(
            event_type="verification_completed",
            step=step,
            status="success",
            summary="Verified that no numeric answer is allowed with current data.",
            data={"verified": True, "outcome": "DATA_GAP_CONFIRMED"},
        )
        writer.emit(
            event_type="run_finished",
            step=step,
            status="stopped",
            summary="Run stopped safely because the requested metric is unsupported.",
            data={"status": "STOP_WITH_DATA_GAP"},
        )
        writer.finalize(status="STOP_WITH_DATA_GAP", final_answer=final_answer)
        return AgentRunResult(
            run_id=writer.run_id,
            task_id=writer.task_id,
            model=writer.model,
            status="STOP_WITH_DATA_GAP",
            final_answer=final_answer,
            trace_path=writer.trace_path,
            summary_path=writer.summary_path,
            trace_id=writer.trace_id,
        )

    def run(
        self,
        *,
        run_id: str,
        task_id: str,
        question: str,
        cross_check_sql: Optional[str] = None,
        analysis_replay: Optional[dict[str, Any]] = None,
        trace_id: Optional[str] = None,
    ) -> AgentRunResult:
        writer = TraceWriter(
            output_root=self.trace_root,
            run_id=run_id,
            task_id=task_id,
            model=self.model,
            execution_backend=self.execution_backend,
            trace_id=trace_id,
        )
        writer.model_budget = RequestBudget(self.max_model_requests, parent=self.experiment_budget)
        writer.emit(
            event_type="run_started",
            step=0,
            status="info",
            summary=f"Started analysis for {task_id}.",
            data={
                "run_id": run_id,
                "task_id": task_id,
                "trace_id": writer.trace_id,
                "model": self.model,
                "execution_backend": self.execution_backend,
                "status": "RUNNING",
                "memory_enabled": self.experience_memory is not None,
                "memory_snapshot_id": self.experience_memory.snapshot_id if self.experience_memory is not None else None,
                "recovery_policy": self.recovery_policy,
                "max_model_requests": self.max_model_requests,
                "replay_snapshot_id": digest(analysis_replay) if analysis_replay is not None else None,
            },
        )
        writer.emit(
            event_type="question_received",
            step=0,
            status="info",
            summary="Received the runtime question.",
            data={"question": question},
            role="user",
        )

        state = _RunState(writer, question, cross_check_sql, analysis_replay)
        if self._graph is not None:
            result = self._graph.invoke(vars(state))["result"]
        else:
            for _, stage in self._stages():
                state = replace(state, **stage(state))
                if state.result is not None:
                    break
            result = state.result
        if result is None:
            raise RuntimeError("Olist workflow ended without a result")
        return result

    def _get_data_coverage(self) -> Optional[dict[str, str]]:
        if self._coverage_cache is not None:
            return self._coverage_cache
        db_path = getattr(self.tool_registry, "database_path", None)
        if db_path is None:
            return None
        try:
            with read_only_connection(Path(db_path)) as con:
                row = con.execute(
                    "SELECT CAST(MIN(order_purchase_timestamp) AS DATE), "
                    "CAST(MAX(order_purchase_timestamp) AS DATE) FROM orders"
                ).fetchone()
            if row and row[0] is not None and row[1] is not None:
                self._coverage_cache = {
                    "orders_purchase_min": str(row[0]),
                    "orders_purchase_max": str(row[1]),
                }
                return self._coverage_cache
        except Exception:
            return None
        return None

    @staticmethod
    def _out_of_coverage_reason(question: str, coverage: Optional[dict[str, str]]) -> Optional[str]:
        if not coverage:
            return None
        try:
            db_min = date.fromisoformat(coverage["orders_purchase_min"][:10])
            db_max = date.fromisoformat(coverage["orders_purchase_max"][:10])
        except (KeyError, ValueError):
            return None

        # Ignore hypothetical meta-descriptions ("假设数据集只包含 2017-2018")
        cleaned = re.sub(r"假设数据集[^。！？\n]*", "", question)
        iso_dates = [date.fromisoformat(d) for d in re.findall(r"\b(20\d{2}-\d{2}-\d{2})\b", cleaned)]
        if len(iso_dates) >= 2:
            req_min, req_max = min(iso_dates), max(iso_dates)
            if req_max < db_min or req_min > db_max:
                return (
                    f"Requested date range [{req_min} .. {req_max}] lies outside "
                    f"database order_purchase_timestamp coverage [{db_min} .. {db_max}]."
                )
            return None

        years = [int(y) for y in re.findall(r"(20\d{2})\s*年", cleaned)]
        if years and all(y < db_min.year or y > db_max.year for y in years):
            return (
                f"Requested year(s) {sorted(set(years))} lie outside "
                f"database order_purchase_timestamp coverage [{db_min} .. {db_max}]."
            )
        return None

    @staticmethod
    def _normalize_metric_query(query: str) -> str:
        norm = query.strip().lower().replace("-", "_")
        for mid in sorted(METRICS.keys(), key=len, reverse=True):
            if norm == mid or norm.startswith(mid + "_"):
                return mid
        return query

    def _analyze_question(self, state: _RunState) -> dict[str, Any]:
        writer = state.writer
        question = state.question
        try:
            catalog = available_table_catalog(getattr(self.tool_registry, "database_path", None))
        except Exception as error:
            return {"result": self._failed(writer, step=0, error_type="SCHEMA_CATALOG_ERROR", error=str(error))}
        writer.emit(event_type="table_catalog_loaded", step=0, status="success",
            summary="Loaded existing allowed business tables.",
            data={"tables": catalog, "catalog_sha256": digest(catalog)})

        knowledge = None
        if self.enable_rag:
            knowledge = search_metric_knowledge(question)
            writer.emit(event_type="metric_knowledge_retrieved", step=0, status="OK",
                        summary="Initial question retrieval", data=knowledge)
        data_coverage = None
        if self.optimization_profile == "v2":
            data_coverage = self._get_data_coverage()
            gap_reason = self._out_of_coverage_reason(question, data_coverage)
            if gap_reason:
                return {"result": self._safe_stop(
                    writer,
                    step=0,
                    metric_query="temporal_coverage",
                    reason=gap_reason,
                )}

        available_metrics = [
            {"metric_id": metric_id, "display_name": definition["display_name"]}
            for metric_id, definition in METRICS.items()
        ]
        analysis_experiences = self._retrieve_experiences(
            writer, question, stage="analysis", step=1,
        )
        analysis_response = self._llm_generate(
            writer,
            step=1,
            stage="analysis",
            messages=analysis_messages(
                question,
                available_metrics,
                analysis_experiences,
                available_tables=catalog,
                profile=self.optimization_profile,
                data_coverage=data_coverage,
                metric_knowledge=knowledge,
            ),
            response_type=AnalysisSelection,
        ) if state.analysis_replay is None else self._replay_analysis(writer, question, catalog, state.analysis_replay)
        if not analysis_response.ok:
            return {"result": self._failed(
                writer,
                step=1,
                error_type=analysis_response.error_type or "LLM_ERROR",
                error=analysis_response.error or "analysis generation failed",
            )}
        analysis = analysis_response.data
        writer.emit(
            event_type="analysis_generated",
            step=1,
            status="success",
            summary="Selected metrics and candidate tables.",
            data=analysis,
            role="assistant",
        )
        return {"catalog": catalog, "analysis": analysis}

    def _resolve_metrics(self, state: _RunState) -> dict[str, Any]:
        writer = state.writer
        question = state.question
        metric_queries = list(state.analysis["metrics"])
        if requests_unsupported_metric(question):
            # The model still performs metric selection, but it cannot silently
            # substitute a supported amount for an unsupported business metric.
            metric_queries = [question]

        if self.optimization_profile == "v2":
            for mq in metric_queries:
                if str(mq).strip().upper().startswith("UNSUPPORTED"):
                    return {"result": self._safe_stop(
                        writer,
                        step=2,
                        metric_query=str(mq),
                        reason=str(mq),
                    )}
            normalized: list[str] = []
            for mq in metric_queries:
                norm_id = self._normalize_metric_query(str(mq))
                if norm_id not in normalized:
                    normalized.append(norm_id)
            metric_queries = normalized

        resolved_metrics = []
        for metric_query in metric_queries:
            writer.emit(
                event_type="metric_search_started",
                step=2,
                status="info",
                summary=f"Resolving metric {metric_query}.",
                data={"query": metric_query},
                tool="search_metric_definition",
            )
            writer.emit(
                event_type="tool_call_started",
                step=2,
                status="info",
                summary="Calling metric definition search.",
                data={"arguments": {"query": metric_query}},
                tool="search_metric_definition",
            )
            metric_result = self.tool_registry.call(
                "search_metric_definition", {"query": metric_query}
            )
            writer.emit(
                event_type="tool_call_completed",
                step=2,
                status="success" if metric_result.ok else "warning",
                summary="Metric definition search returned.",
                data={"tool_result": metric_result.to_dict()},
                tool="search_metric_definition",
            )
            writer.emit(
                event_type="metric_search_completed",
                step=2,
                status="success" if metric_result.ok else "warning",
                summary=(
                    f"Resolved {metric_query}."
                    if metric_result.ok
                    else f"Could not resolve {metric_query} as a supported metric."
                ),
                data={"tool_result": metric_result.to_dict()},
                tool="search_metric_definition",
            )
            if not metric_result.ok:
                if metric_result.error_type == "UNSUPPORTED_METRIC" or (
                    self.optimization_profile == "v2" and metric_result.error_type == "METRIC_NOT_FOUND"
                ):
                    return {"result": self._safe_stop(
                        writer,
                        step=3,
                        metric_query=metric_query,
                        reason=metric_result.error or "unsupported metric",
                    )}
                return {"result": self._failed(
                    writer,
                    step=3,
                    error_type=metric_result.error_type or "METRIC_ERROR",
                    error=metric_result.error or "metric resolution failed",
                )}
            resolved_metrics.append(metric_result.result)
        required_tables = list(dict.fromkeys(
            table for metric in resolved_metrics for table in metric["required_tables"]
        ))
        return {"metrics": resolved_metrics, "required_tables": required_tables}

    def _generate_sql(self, state: _RunState) -> dict[str, Any]:
        writer = state.writer
        question = state.question
        resolved_metrics = state.metrics
        sql_experiences = self._retrieve_experiences(
            writer, question, stage="sql_generation", step=4,
            metric_ids=[metric["metric_id"] for metric in resolved_metrics],
        )
        sql_response = self._llm_generate(
            writer,
            step=4,
            stage="sql_generation",
            messages=sql_generation_messages(
                question,
                resolved_metrics,
                state.schemas,
                sql_experiences,
                profile=self.optimization_profile,
            ),
            response_type=SQLGeneration,
        )
        if not sql_response.ok:
            return {"result": self._failed(
                writer,
                step=4,
                error_type=sql_response.error_type or "LLM_ERROR",
                error=sql_response.error or "SQL generation failed",
            )}
        generated = sql_response.data
        writer.emit(
            event_type="sql_generated",
            step=4,
            status="success",
            summary="Generated one read-only analysis query.",
            data={"sql": generated["sql"], "reason": generated["reason"]},
            role="assistant",
        )
        return {"generated": generated}

    def _execute_sql(self, state: _RunState) -> dict[str, Any]:
        writer = state.writer
        generated = state.generated
        writer.emit(
            event_type="sql_semantic_validation_started", step=5, status="info",
            summary="Checking generated SQL semantics in shadow mode.",
            data={"mode": "shadow", "sql_sha256": digest(generated["sql"])},
        )
        try:
            semantic = self.semantic_verifier(
                question=state.question, sql=generated["sql"], resolved_metrics=state.metrics,
                schemas=state.schemas, database_path=getattr(self.tool_registry, "database_path", None),
            )
            if not isinstance(semantic, SemanticVerificationResult):
                raise TypeError("Invalid semantic verifier result")
        except Exception as error:
            # Observation must not change the runtime outcome, even on a verifier
            # bug or unavailable metadata. Keep UNKNOWN distinct from PASS.
            semantic = SemanticVerificationResult()
            semantic.issue("VERIFIER_INTERNAL_ERROR", "completed deterministic checks",
                           type(error).__name__, warning=True)
            semantic.finish()
        writer.emit(
            event_type="sql_semantic_validation_completed", step=5,
            status="success" if semantic.passed else "info",
            summary=f"Shadow semantic result: {semantic.status}; execution continues.",
            data={"mode": "shadow", "enforced": False, **semantic.to_dict()},
        )

        writer.emit(
            event_type="tool_call_started",
            step=5,
            status="info",
            summary="Executing generated SQL.",
            data={"arguments": {"sql": generated["sql"], "max_rows": 200}},
            tool="execute_sql",
        )
        sql_result = self.tool_registry.call(
            "execute_sql", {"sql": generated["sql"], "max_rows": 200}
        )
        writer.emit(
            event_type="tool_call_completed",
            step=5,
            status="success" if sql_result.ok else "error",
            summary="SQL execution tool returned.",
            data={"tool_result": sql_result.to_dict()},
            tool="execute_sql",
        )
        writer.emit(
            event_type="sql_execution_completed",
            step=5,
            status="success" if sql_result.ok else "error",
            summary="Generated SQL executed successfully." if sql_result.ok else "Generated SQL failed.",
            data={"tool_result": sql_result.to_dict()},
            tool="execute_sql",
        )
        if not sql_result.ok or (
            self.optimization_profile == "v2"
            and isinstance(sql_result.result, dict)
            and len(sql_result.result.get("rows", [])) == 1
            and all(v is None for v in sql_result.result["rows"][0])
        ):
            if self.optimization_profile == "v2":
                diag = (
                    sql_result.error or "SQL execution failed"
                    if not sql_result.ok
                    else "Query returned NULL aggregate row (0 qualifying rows). Check child-table HAVING COUNT(*) >= K placement on order_payments/order_items rather than orders."
                )
                repair_resp = self._llm_generate(
                    writer,
                    step=5,
                    stage="sql_repair",
                    messages=sql_repair_messages(
                        state.question,
                        state.metrics,
                        state.schemas,
                        generated["sql"],
                        diag,
                    ),
                    response_type=SQLGeneration,
                    max_attempts=1,
                )
                if repair_resp.ok:
                    repaired = repair_resp.data
                    writer.emit(
                        event_type="sql_repair_generated",
                        step=5,
                        status="success",
                        summary="Generated repaired SQL after execution/empty diagnostic.",
                        data={"sql": repaired["sql"], "reason": repaired["reason"]},
                        role="assistant",
                    )
                    writer.emit(
                        event_type="sql_generated",
                        step=5,
                        status="success",
                        summary="Updated SQL after bounded repair.",
                        data={"sql": repaired["sql"], "reason": repaired["reason"]},
                        role="assistant",
                    )
                    repaired_exec = self.tool_registry.call(
                        "execute_sql", {"sql": repaired["sql"], "max_rows": 200}
                    )
                    writer.emit(
                        event_type="sql_execution_completed",
                        step=5,
                        status="success" if repaired_exec.ok else "error",
                        summary="Repaired SQL executed successfully." if repaired_exec.ok else "Repaired SQL failed.",
                        data={"tool_result": repaired_exec.to_dict()},
                        tool="execute_sql",
                    )
                    generated = repaired
                    sql_result = repaired_exec

        if not sql_result.ok:
            return {"result": self._failed(
                writer,
                step=5,
                error_type=sql_result.error_type or "SQL_ERROR",
                error=sql_result.error or "SQL execution failed",
            )}

        cross_result = None
        cross_check_sql = state.cross_check_sql
        if cross_check_sql is not None:
            writer.emit(
                event_type="cross_check_started",
                step=6,
                status="info",
                summary="Starting independent SQL cross-check.",
                data={"absolute_tolerance": 0.01, "relative_tolerance": 0.000001},
                tool="cross_check",
            )
            writer.emit(
                event_type="tool_call_started",
                step=6,
                status="info",
                summary="Calling numeric cross-check.",
                data={
                    "arguments": {
                        "sql_a": generated["sql"],
                        "sql_b": cross_check_sql,
                        "absolute_tolerance": 0.01,
                        "relative_tolerance": 0.000001,
                    }
                },
                tool="cross_check",
            )
            cross_result = self.tool_registry.call(
                "cross_check",
                {
                    "sql_a": generated["sql"],
                    "sql_b": cross_check_sql,
                    "absolute_tolerance": 0.01,
                    "relative_tolerance": 0.000001,
                },
            )
            writer.emit(
                event_type="tool_call_completed",
                step=6,
                status="success" if cross_result.ok else "error",
                summary="Cross-check tool returned.",
                data={"tool_result": cross_result.to_dict()},
                tool="cross_check",
            )
            cross_matched = cross_result.ok and cross_result.result["matched"]
            writer.emit(
                event_type="cross_check_completed",
                step=6,
                status="success" if cross_matched else "error",
                summary="Independent SQL results matched." if cross_matched else "Independent SQL results did not match.",
                data={"tool_result": cross_result.to_dict()},
                tool="cross_check",
            )
            if not cross_matched:
                return {"result": self._failed(
                    writer,
                    step=6,
                    error_type=cross_result.error_type or "CROSS_CHECK_FAILED",
                    error=cross_result.error or "independent SQL results did not match",
                )}
        return {
            "sql_result": sql_result.result,
            "cross_result": cross_result.result if cross_result is not None else None,
        }

    def _finalize_answer(self, state: _RunState) -> dict[str, Any]:
        writer = state.writer
        resolved_metrics = state.metrics
        final_step = 7 if state.cross_check_sql is not None else 6
        answer_response = self._llm_generate(
            writer,
            step=final_step,
            stage="final_answer",
            messages=final_answer_messages(
                state.question,
                resolved_metrics,
                state.sql_result,
                state.cross_result,
            ),
            response_type=FinalAnswer,
        )
        if not answer_response.ok:
            return {"result": self._failed(
                writer,
                step=final_step,
                error_type=answer_response.error_type or "LLM_ERROR",
                error=answer_response.error or "final answer generation failed",
            )}
        candidate_answer = answer_response.data
        try:
            values = verify_answer_values(candidate_answer, state.sql_result, resolved_metrics)
        except ValueError as error:
            writer.emit(
                event_type="answer_validation_completed",
                step=final_step,
                status="error",
                summary="Final answer could not be verified against the SQL result.",
                data={"matched": False, "error": str(error), "candidate": candidate_answer},
            )
            return {"result": self._failed(
                writer,
                step=final_step,
                error_type="FINAL_ANSWER_MISMATCH",
                error=str(error),
            )}
        final_answer = {
            **candidate_answer,
            "key_values": values,
            "answer": render_verified_answer(values, resolved_metrics),
        }
        writer.emit(
            event_type="answer_validation_completed",
            step=final_step,
            status="success",
            summary="Final values match SQL; displayed numbers are rendered from SQL.",
            data={"matched": True, "candidate": candidate_answer, "key_values": values},
        )
        writer.emit(
            event_type="answer_generated",
            step=final_step,
            status="success",
            summary="Generated a concise answer from verified tool results.",
            data=final_answer,
            role="assistant",
        )
        writer.emit(
            event_type="verification_completed",
            step=final_step + 1,
            status="success",
            summary="Verified SQL execution and available cross-check evidence.",
            data={
                "verified": True,
                "sql_execution_ok": True,
                "final_values_match": True,
                "answer_source": "sql_result",
                "cross_check_matched": state.cross_result["matched"] if state.cross_result is not None else None,
            },
        )
        writer.emit(
            event_type="run_finished",
            step=final_step + 1,
            status="success",
            summary="Run completed successfully.",
            data={"status": "SUCCESS"},
        )
        writer.finalize(status="SUCCESS", final_answer=final_answer)
        return {"result": AgentRunResult(
            run_id=writer.run_id,
            task_id=writer.task_id,
            model=self.model,
            status="SUCCESS",
            final_answer=final_answer,
            trace_path=writer.trace_path,
            summary_path=writer.summary_path,
            trace_id=writer.trace_id,
        )}
