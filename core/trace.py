"""Unified append-only JSONL execution trace writer, schema, and loader (Kernel L0)."""

from __future__ import annotations

from dataclasses import asdict, dataclass, field
from datetime import datetime, timezone
import json
from pathlib import Path
from typing import Any, Callable, Optional

from .contracts import json_safe
from .ids import READABLE_ID_RE, new_trace_id
from .storage import atomic_write_json


EVENT_TYPES = frozenset(
    {
        # Legacy & minimal_runner / tool_calling events
        "run_started",
        "question_received",
        "memory_retrieved",
        "table_catalog_loaded",
        "analysis_replayed",
        "recovery_decision",
        "recovery_attempt_started",
        "recovery_attempt_completed",
        "metric_search_started",
        "metric_knowledge_retrieved",
        "metric_search_completed",
        "schema_inspection_started",
        "schema_inspection_completed",
        "llm_request_started",
        "llm_request_completed",
        "analysis_generated",
        "sql_generated",
        "sql_semantic_validation_started",
        "sql_semantic_validation_completed",
        "tool_call_started",
        "tool_call_completed",
        "sql_execution_completed",
        "cross_check_started",
        "cross_check_completed",
        "data_gap_detected",
        "answer_generated",
        "answer_validation_completed",
        "verification_completed",
        "run_finished",
        "run_failed",
        "audit_started",
        "audit_completed",
        "controller_decision",
        "rollback_started",
        "rollback_completed",
        "sql_repair_generated",
        # Unified Phase 1+ state machine, multi-turn & harness events
        "state_transition",
        "context_loaded",
        "intent_routed",
        "context_resolved",
        "question_rewritten",
        "evidence_reuse",
        "clarification_requested",
        "sample_started",
        "sample_completed",
        "escalation_started",
        "escalation_completed",
        "receipt_issued",
        "turn_completed",
    }
)


@dataclass(frozen=True)
class TraceEvent:
    event_id: int
    event_type: str
    step: int
    status: str
    summary: str
    data: dict[str, Any] = field(default_factory=dict)
    timestamp: Optional[str] = None
    role: Optional[str] = None
    tool: Optional[str] = None
    trace_id: Optional[str] = None

    def __post_init__(self) -> None:
        if not isinstance(self.event_id, int) or self.event_id < 1:
            raise ValueError("event_id must be a positive integer")
        if not isinstance(self.event_type, str) or not self.event_type.strip():
            raise ValueError("event_type must be non-empty")
        if not isinstance(self.step, int) or self.step < 0:
            raise ValueError("step must be a non-negative integer")
        if not isinstance(self.status, str) or not self.status.strip():
            raise ValueError("status must be non-empty")
        if not isinstance(self.summary, str):
            raise ValueError("summary must be a string")
        if not isinstance(self.data, dict):
            raise ValueError("data must be an object")

    @classmethod
    def create(
        cls,
        *,
        event_id: int,
        event_type: str,
        step: int,
        status: str,
        summary: str,
        data: Optional[dict[str, Any]] = None,
        role: Optional[str] = None,
        tool: Optional[str] = None,
        trace_id: Optional[str] = None,
    ) -> "TraceEvent":
        return cls(
            event_id=event_id,
            event_type=event_type,
            step=step,
            status=status,
            summary=summary,
            data=json_safe(data or {}),
            timestamp=datetime.now(timezone.utc).isoformat(),
            role=role,
            tool=tool,
            trace_id=trace_id,
        )

    @classmethod
    def from_dict(cls, payload: dict[str, Any]) -> "TraceEvent":
        required = {"event_id", "event_type", "step", "status", "summary", "data"}
        missing = required - set(payload)
        if missing:
            raise ValueError("trace event missing fields: " + ", ".join(sorted(missing)))
        return cls(
            event_id=payload["event_id"],
            event_type=payload["event_type"],
            step=payload["step"],
            status=payload["status"],
            summary=payload["summary"],
            data=payload["data"],
            timestamp=payload.get("timestamp"),
            role=payload.get("role"),
            tool=payload.get("tool"),
            trace_id=payload.get("trace_id"),
        )

    def to_dict(self) -> dict[str, Any]:
        payload = asdict(self)
        return {key: value for key, value in payload.items() if value is not None}


class UnifiedTraceWriter:
    """Append-only JSONL execution trace writer with provenance IDs and optional event hook."""

    def __init__(
        self,
        *,
        output_root: Path,
        run_id: str,
        task_id: str,
        model: str,
        execution_backend: str = "local",
        trace_id: Optional[str] = None,
        workspace_id: Optional[str] = None,
        conversation_id: Optional[str] = None,
        turn_id: Optional[str] = None,
        on_event: Optional[Callable[[TraceEvent], None]] = None,
        strict_event_types: bool = False,
    ) -> None:
        if not READABLE_ID_RE.fullmatch(run_id) or run_id in {".", ".."}:
            raise ValueError("run_id must be a simple readable identifier")
        self.run_id = run_id
        self.task_id = task_id
        self.trace_id = trace_id or new_trace_id()
        self.model = model
        self.execution_backend = execution_backend
        self.workspace_id = workspace_id
        self.conversation_id = conversation_id
        self.turn_id = turn_id
        self._on_event = on_event
        self._strict_event_types = strict_event_types
        self.run_dir = Path(output_root).resolve() / run_id
        self.run_dir.mkdir(parents=True, exist_ok=True)
        self.trace_path = self.run_dir / "trace.jsonl"
        self.summary_path = self.run_dir / "run_summary.json"
        if self.trace_path.exists() or self.summary_path.exists():
            raise FileExistsError(f"Refusing to overwrite existing run: {self.run_dir}")
        self.trace_path.write_text("", encoding="utf-8")
        self._next_event_id = 1
        self._last_step = 0

    @property
    def event_count(self) -> int:
        return self._next_event_id - 1

    def emit(
        self,
        *,
        event_type: str,
        status: str,
        summary: str,
        data: Optional[dict[str, Any]] = None,
        step: Optional[int] = None,
        role: Optional[str] = None,
        tool: Optional[str] = None,
    ) -> TraceEvent:
        if self._strict_event_types and event_type not in EVENT_TYPES:
            raise ValueError(f"Unknown trace event_type: {event_type!r}")
        event_step = self._last_step if step is None else step
        if event_step < self._last_step:
            raise ValueError("trace step cannot move backwards")
        event = TraceEvent.create(
            event_id=self._next_event_id,
            event_type=event_type,
            step=event_step,
            status=status,
            summary=summary,
            data=data,
            role=role,
            tool=tool,
            trace_id=self.trace_id,
        )
        with self.trace_path.open("a", encoding="utf-8") as handle:
            handle.write(json.dumps(event.to_dict(), ensure_ascii=False) + "\n")
        self._next_event_id += 1
        self._last_step = event_step
        if self._on_event is not None:
            self._on_event(event)
        return event

    def finalize(
        self,
        *,
        status: str,
        final_answer: dict[str, Any],
        receipt_id: Optional[str] = None,
        extra: Optional[dict[str, Any]] = None,
    ) -> Path:
        summary: dict[str, Any] = {
            "schema_version": "2.0",
            "run_id": self.run_id,
            "trace_id": self.trace_id,
            "task_id": self.task_id,
            "model": self.model,
            "execution_backend": self.execution_backend,
            "status": status,
            "final_answer": json_safe(final_answer),
            "event_count": self.event_count,
        }
        if self.workspace_id is not None:
            summary["workspace_id"] = self.workspace_id
        if self.conversation_id is not None:
            summary["conversation_id"] = self.conversation_id
        if self.turn_id is not None:
            summary["turn_id"] = self.turn_id
        if receipt_id is not None:
            summary["receipt_id"] = receipt_id
        budget = getattr(self, "model_budget", None)
        if budget is not None:
            summary["model_requests_used"] = budget.used
            summary["max_model_requests"] = budget.limit
        if extra:
            summary.update(json_safe(extra))
        atomic_write_json(self.summary_path, summary, indent=2, allow_nan=True)
        return self.summary_path


def load_trace(path: Path) -> list[TraceEvent]:
    events: list[TraceEvent] = []
    with Path(path).open("r", encoding="utf-8") as handle:
        for line_number, line in enumerate(handle, start=1):
            if not line.strip():
                continue
            try:
                payload = json.loads(line)
            except json.JSONDecodeError as error:
                raise ValueError(f"invalid trace JSON on line {line_number}") from error
            if not isinstance(payload, dict):
                raise ValueError(f"trace line {line_number} must be an object")
            events.append(TraceEvent.from_dict(payload))

    event_ids = [event.event_id for event in events]
    if len(event_ids) != len(set(event_ids)):
        raise ValueError("event_id values must be unique")
    events.sort(key=lambda event: event.event_id)
    if [event.event_id for event in events] != list(range(1, len(events) + 1)):
        raise ValueError("event_id values must be consecutive and start at 1")
    if any(current.step < previous.step for previous, current in zip(events, events[1:])):
        raise ValueError("trace steps must be non-decreasing")
    return events
