"""Structured data models for multi-turn verifiable conversations."""

from __future__ import annotations

from dataclasses import asdict, dataclass, field
from typing import Any


VALID_INTENTS = frozenset(
    {
        "NEW_TASK",
        "REFINE",
        "DRILL_DOWN",
        "COMPARE",
        "EXPLAIN",
        "VERIFY",
        "CLARIFY",
    }
)

VALID_EXECUTION_PATHS = frozenset(
    {
        "evidence_reuse",
        "recompute",
        "explain_verified",
        "clarify",
        "refusal",
        "failed",
    }
)

FAILURE_CATEGORIES = frozenset(
    {
        "context_reference_error",
        "intent_routing_error",
        "constraint_inheritance_error",
        "invalid_constraint_override",
        "question_rewrite_error",
        "sql_generation_error",
        "sql_execution_error",
        "business_metric_error",
        "result_validation_error",
        "historical_evidence_misuse",
        "out_of_scope_or_unsubstantiated_refusal",
    }
)


def _coerce_constraint_item(item: Any) -> list[str]:
    if item is None:
        return []
    if isinstance(item, str):
        s = item.strip()
        return [s] if s else []
    if isinstance(item, (int, float)) and not isinstance(item, bool):
        return [str(item)]
    if isinstance(item, dict):
        # Support structured LLM outputs like {"field": "state", "value": "SP"} or {"time_range": "2017"}
        if "field" in item and "value" in item:
            op = str(item.get("op") or item.get("operator") or "=").strip()
            return [f"{item['field']} {op} {item['value']}".strip()]
        if "from" in item and "to" in item:
            return [f"{item['from']} -> {item['to']}".strip()]
        parts = []
        for k, v in item.items():
            if v in (None, "", [], {}):
                continue
            if isinstance(v, list):
                joined = ", ".join(str(x).strip() for x in v if x not in (None, ""))
                if joined:
                    parts.append(f"{k}: {joined}")
            else:
                parts.append(f"{k}: {v}")
        return parts
    return [str(item).strip()] if str(item).strip() else []


def _str_list(val: Any, name: str) -> list[str]:
    if val is None:
        return []
    if isinstance(val, str):
        s = val.strip()
        return [s] if s else []
    if isinstance(val, dict):
        return _coerce_constraint_item(val)
    if isinstance(val, list):
        out: list[str] = []
        for x in val:
            out.extend(_coerce_constraint_item(x))
        return out
    raise ValueError(f"{name} must be a list of strings")


@dataclass
class AnalysisContext:
    """Structured business analysis state carried across turns."""

    original_question: str = ""
    standalone_question: str = ""
    topic: str = ""
    metric_ids: list[str] = field(default_factory=list)
    metric_definitions: dict[str, str] = field(default_factory=dict)
    tables: list[str] = field(default_factory=list)
    columns: list[str] = field(default_factory=list)
    time_range: str = ""
    time_field: str = ""
    filters: list[str] = field(default_factory=list)
    group_by: list[str] = field(default_factory=list)
    granularity: str = ""
    sort_by: str = ""
    top_k: int | None = None
    comparison: str = ""
    last_sql: str | None = None
    result_ref: str | None = None
    receipt_ref: str | None = None
    decision: str | None = None
    data_fingerprint: str = ""
    metric_fingerprint: str = ""
    confirmed_constraints: list[str] = field(default_factory=list)
    inferred_constraints: list[str] = field(default_factory=list)
    pending_clarifications: list[str] = field(default_factory=list)

    def to_dict(self) -> dict[str, Any]:
        return asdict(self)

    @classmethod
    def from_dict(cls, data: dict[str, Any] | None) -> "AnalysisContext":
        if not isinstance(data, dict):
            return cls()
        known = {f for f in cls.__dataclass_fields__}
        filtered = {k: v for k, v in data.items() if k in known}
        return cls(**filtered)

    def is_empty(self) -> bool:
        return not any(
            [
                self.standalone_question,
                self.metric_ids,
                self.tables,
                self.time_range,
                self.filters,
                self.group_by,
                self.granularity,
            ]
        )

    def compact_summary(self) -> dict[str, Any]:
        """Token-efficient structured snapshot for prompt injection."""
        summary: dict[str, Any] = {}
        for key in (
            "topic",
            "standalone_question",
            "metric_ids",
            "tables",
            "time_range",
            "time_field",
            "filters",
            "group_by",
            "granularity",
            "sort_by",
            "top_k",
            "comparison",
            "decision",
            "confirmed_constraints",
        ):
            val = getattr(self, key)
            if val not in ("", None, [], {}):
                summary[key] = val
        return summary


@dataclass(frozen=True)
class IntentRoute:
    """Validated structured output from the Follow-up Intent Router."""

    intent: str
    referenced_turn_ids: list[str] = field(default_factory=list)
    standalone_question: str = ""
    inherited_constraints: list[str] = field(default_factory=list)
    added_constraints: list[str] = field(default_factory=list)
    updated_constraints: list[str] = field(default_factory=list)
    removed_constraints: list[str] = field(default_factory=list)
    requires_execution: bool = True
    ambiguities: list[str] = field(default_factory=list)
    clarification_question: str = ""
    # Optional structured slot updates emitted by the router.
    time_range: str | None = None
    granularity: str | None = None
    group_by: list[str] | None = None
    comparison: str | None = None
    metric_ids: list[str] | None = None
    sort_by: str | None = None
    top_k: int | None = None
    topic: str | None = None

    @classmethod
    def from_dict(cls, payload: dict[str, Any]) -> "IntentRoute":
        if not isinstance(payload, dict):
            raise ValueError("IntentRoute payload must be a JSON object")
        intent = str(payload.get("intent", "")).strip().upper()
        if intent not in VALID_INTENTS:
            raise ValueError(f"intent must be one of {sorted(VALID_INTENTS)}, got {intent!r}")
        standalone = payload.get("standalone_question", "")
        if standalone is None:
            standalone = ""
        if not isinstance(standalone, str):
            raise ValueError("standalone_question must be a string")
        requires_execution = payload.get("requires_execution", True)
        if isinstance(requires_execution, str) and requires_execution.strip().lower() in {"true", "false"}:
            requires_execution = requires_execution.strip().lower() == "true"
        if not isinstance(requires_execution, bool):
            raise ValueError("requires_execution must be a boolean")
        clarification_question = payload.get("clarification_question", "")
        if clarification_question is None:
            clarification_question = ""
        if not isinstance(clarification_question, str):
            raise ValueError("clarification_question must be a string")

        top_k_raw = payload.get("top_k")
        if isinstance(top_k_raw, str) and top_k_raw.strip().isdigit():
            top_k_raw = int(top_k_raw.strip())
        if top_k_raw in (0, ""):
            top_k_raw = None
        if top_k_raw is not None and (isinstance(top_k_raw, bool) or not isinstance(top_k_raw, int) or top_k_raw < 1):
            raise ValueError("top_k must be a positive integer or null")

        def opt_str(k: str) -> str | None:
            v = payload.get(k)
            if v is None:
                return None
            if isinstance(v, str):
                return v.strip() or None
            if isinstance(v, dict):
                parts = _coerce_constraint_item(v)
                return "; ".join(parts) if parts else None
            return str(v).strip() or None

        opt_list = lambda k: (_str_list(payload[k], k) if payload.get(k) is not None else None)

        return cls(
            intent=intent,
            referenced_turn_ids=_str_list(payload.get("referenced_turn_ids"), "referenced_turn_ids"),
            standalone_question=standalone.strip(),
            inherited_constraints=_str_list(payload.get("inherited_constraints"), "inherited_constraints"),
            added_constraints=_str_list(payload.get("added_constraints"), "added_constraints"),
            updated_constraints=_str_list(payload.get("updated_constraints"), "updated_constraints"),
            removed_constraints=_str_list(payload.get("removed_constraints"), "removed_constraints"),
            requires_execution=requires_execution,
            ambiguities=_str_list(payload.get("ambiguities"), "ambiguities"),
            clarification_question=clarification_question.strip(),
            time_range=opt_str("time_range"),
            granularity=opt_str("granularity"),
            group_by=opt_list("group_by"),
            comparison=opt_str("comparison"),
            metric_ids=opt_list("metric_ids"),
            sort_by=opt_str("sort_by"),
            top_k=top_k_raw,
            topic=opt_str("topic"),
        )

    def to_dict(self) -> dict[str, Any]:
        return asdict(self)


@dataclass
class TurnTrace:
    """Full structured observability trace for one conversation turn."""

    conversation_id: str
    turn_id: str
    parent_turn_id: str | None
    run_id: str | None
    raw_question: str
    referenced_turn_ids: list[str]
    intent_route: dict[str, Any]
    context_diff: dict[str, Any]
    standalone_question: str
    requires_execution: bool
    execution_path: str
    sql: str | None = None
    receipt_ref: str | None = None
    decision: str | None = None
    result_source: str = "recompute"
    llm_calls: int = 0
    prompt_tokens: int = 0
    completion_tokens: int = 0
    elapsed_ms: float = 0.0
    failure_category: str | None = None
    error: str | None = None
    trace_id: str | None = None
    receipt_id: str | None = None
    trace_path: str | None = None

    def to_dict(self) -> dict[str, Any]:
        return asdict(self)


@dataclass
class TurnRecord:
    """Persistent single turn inside a multi-turn conversation."""

    turn_id: str
    parent_turn_id: str | None
    conversation_id: str
    workspace_id: str
    created_at: str
    raw_question: str
    standalone_question: str
    referenced_turn_ids: list[str]
    intent_route: dict[str, Any]
    context_before: dict[str, Any]
    context_after: dict[str, Any]
    context_diff: dict[str, Any]
    execution_path: str
    run_id: str | None
    decision: str | None
    answer: dict[str, Any] | None
    result: dict[str, Any] | None
    receipt: dict[str, Any] | None
    receipt_markdown: str = ""
    clarification_question: str | None = None
    clarification_options: list[dict[str, Any]] = field(default_factory=list)
    ambiguities: list[str] = field(default_factory=list)
    stale_warning: str | None = None
    trace: dict[str, Any] = field(default_factory=dict)
    client_turn_id: str | None = None
    trace_id: str | None = None
    receipt_id: str | None = None
    candidates: list[dict[str, Any]] = field(default_factory=list)
    route: dict[str, Any] | None = None

    def to_dict(self) -> dict[str, Any]:
        return asdict(self)

    @classmethod
    def from_dict(cls, data: dict[str, Any]) -> "TurnRecord":
        known = {f for f in cls.__dataclass_fields__}
        return cls(**{k: v for k, v in data.items() if k in known})


@dataclass
class ConversationState:
    """Top-level persistent state for a multi-turn analytical conversation."""

    conversation_id: str
    workspace_id: str
    title: str
    created_at: str
    updated_at: str
    active_context: AnalysisContext = field(default_factory=AnalysisContext)
    turns: list[TurnRecord] = field(default_factory=list)
    summary: str = ""
    data_fingerprint: str = ""
    metric_fingerprint: str = ""

    def to_dict(self) -> dict[str, Any]:
        return {
            "conversation_id": self.conversation_id,
            "workspace_id": self.workspace_id,
            "title": self.title,
            "created_at": self.created_at,
            "updated_at": self.updated_at,
            "active_context": self.active_context.to_dict(),
            "turns": [t.to_dict() for t in self.turns],
            "summary": self.summary,
            "data_fingerprint": self.data_fingerprint,
            "metric_fingerprint": self.metric_fingerprint,
        }

    @classmethod
    def from_dict(cls, data: dict[str, Any]) -> "ConversationState":
        return cls(
            conversation_id=data["conversation_id"],
            workspace_id=data["workspace_id"],
            title=data.get("title", "Untitled Conversation"),
            created_at=data.get("created_at", ""),
            updated_at=data.get("updated_at", ""),
            active_context=AnalysisContext.from_dict(data.get("active_context")),
            turns=[TurnRecord.from_dict(t) for t in data.get("turns", [])],
            summary=data.get("summary", ""),
            data_fingerprint=data.get("data_fingerprint", ""),
            metric_fingerprint=data.get("metric_fingerprint", ""),
        )

    def to_summary(self) -> dict[str, Any]:
        last_turn = self.turns[-1] if self.turns else None
        return {
            "conversation_id": self.conversation_id,
            "workspace_id": self.workspace_id,
            "title": self.title,
            "created_at": self.created_at,
            "updated_at": self.updated_at,
            "turn_count": len(self.turns),
            "last_question": last_turn.raw_question if last_turn else "",
            "last_decision": last_turn.decision if last_turn else None,
            "active_topic": self.active_context.topic,
        }
