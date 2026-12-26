"""Unified Kernel (L0) data contracts shared across all VeriAgent planes."""

from __future__ import annotations

from dataclasses import asdict, dataclass, field
from datetime import date, datetime, timezone
from decimal import Decimal
from typing import Any, Literal, Optional

from .versioning import VersionStamp


def utc_now_iso() -> str:
    return datetime.now(timezone.utc).isoformat()


def json_safe(value: Any) -> Any:
    """Recursively coerce Decimal, date/datetime, tuples/sets, and to_dict() objects for JSON."""
    if isinstance(value, Decimal):
        return float(value)
    if isinstance(value, (datetime, date)):
        return value.isoformat()
    if isinstance(value, dict):
        return {str(key): json_safe(item) for key, item in value.items()}
    if isinstance(value, (list, tuple, set)):
        return [json_safe(item) for item in value]
    if hasattr(value, "to_dict") and callable(value.to_dict):
        return json_safe(value.to_dict())
    return value


@dataclass(frozen=True)
class TaskContract:
    """Unified specification of one analytical task submitted to the runtime."""

    task_id: str
    workspace_id: str
    question: str
    execution_mode: Literal["fixed_stage", "voting_harness", "tool_loop"] = "voting_harness"
    profile: Literal["baseline", "v2", "generic"] = "generic"
    n_samples: int = 3
    vote_threshold: Optional[int] = None
    max_model_requests: int = 12
    max_repairs: int = 2
    enable_rag: bool = False
    conversation_id: Optional[str] = None
    turn_id: Optional[str] = None
    referenced_turn_id: Optional[str] = None
    constraints: dict[str, Any] = field(default_factory=dict)
    versions: VersionStamp = field(default_factory=VersionStamp)

    def __post_init__(self) -> None:
        if not self.task_id.strip():
            raise ValueError("task_id must be non-empty")
        if not self.workspace_id.strip():
            raise ValueError("workspace_id must be non-empty")
        if not self.question.strip():
            raise ValueError("question must be non-empty")
        if self.n_samples < 1:
            raise ValueError("n_samples must be >= 1")
        if self.max_model_requests < 1:
            raise ValueError("max_model_requests must be >= 1")

    def to_dict(self) -> dict[str, Any]:
        return json_safe(asdict(self))

    @classmethod
    def from_dict(cls, data: dict[str, Any]) -> "TaskContract":
        known = cls.__dataclass_fields__
        filtered = {k: v for k, v in data.items() if k in known}
        if "versions" in filtered and isinstance(filtered["versions"], dict):
            filtered["versions"] = VersionStamp.from_dict(filtered["versions"])
        return cls(**filtered)


@dataclass(frozen=True)
class MetricContract:
    """Unified versioned business metric contract across Olist & arbitrary workspaces."""

    metric_id: str
    display_name: str
    definition: str = ""
    grain: str = ""
    time_field: Optional[str] = None
    default_scope: str = ""
    required_tables: tuple[str, ...] = ()
    is_count: bool = False
    empty_policy: Literal["null", "zero", "unspecified"] = "null"
    formula_hint: str = ""
    critical_rules: tuple[str, ...] = ()
    machine_rules: tuple[dict[str, Any], ...] = ()
    aliases: tuple[str, ...] = ()
    confusion_notes: str = ""
    supported_executable: bool = True
    contract_version: str = "2.0"

    def __post_init__(self) -> None:
        if not isinstance(self.metric_id, str) or not self.metric_id.strip():
            raise ValueError("metric_id must be a non-empty string")

    def to_dict(self) -> dict[str, Any]:
        return {
            "metric_id": self.metric_id,
            "display_name": self.display_name,
            "definition": self.definition,
            "grain": self.grain,
            "time_field": self.time_field,
            "default_scope": self.default_scope,
            "required_tables": list(self.required_tables),
            "is_count": self.is_count,
            "empty_policy": self.empty_policy,
            "formula_hint": self.formula_hint,
            "critical_rules": list(self.critical_rules),
            "machine_rules": list(self.machine_rules),
            "aliases": list(self.aliases),
            "confusion_notes": self.confusion_notes,
            "supported_executable": self.supported_executable,
            "contract_version": self.contract_version,
        }

    @classmethod
    def from_dict(cls, data: dict[str, Any]) -> "MetricContract":
        return cls(
            metric_id=str(data["metric_id"]).strip(),
            display_name=str(data.get("display_name") or data["metric_id"]),
            definition=str(data.get("definition", "")),
            grain=str(data.get("grain", "")),
            time_field=data.get("time_field"),
            default_scope=str(data.get("default_scope", "")),
            required_tables=tuple(data.get("required_tables") or ()),
            is_count=bool(data.get("is_count", False)),
            empty_policy=data.get("empty_policy", "null"),
            formula_hint=str(data.get("formula_hint", "")),
            critical_rules=tuple(data.get("critical_rules") or ()),
            machine_rules=tuple(data.get("machine_rules") or ()),
            aliases=tuple(data.get("aliases") or ()),
            confusion_notes=str(data.get("confusion_notes", "")),
            supported_executable=bool(data.get("supported_executable", True)),
            contract_version=str(data.get("contract_version", "2.0")),
        )


@dataclass(frozen=True)
class VerificationCheck:
    """One structured check result emitted by the independent VerificationPipeline."""

    level: Literal["L1_EXEC", "L2_LOGIC", "L3_SEMANTIC", "L4_DELIVERY"]
    check_id: str
    status: Literal["PASS", "WARN", "FAIL", "UNKNOWN", "SKIPPED"]
    message: str
    evidence: dict[str, Any] = field(default_factory=dict)

    def to_dict(self) -> dict[str, Any]:
        return json_safe(asdict(self))

    @classmethod
    def from_dict(cls, data: dict[str, Any]) -> "VerificationCheck":
        known = cls.__dataclass_fields__
        return cls(**{k: v for k, v in data.items() if k in known})


@dataclass(frozen=True)
class AuditReceiptContract:
    """Full provenance-bound verification receipt issued independently of Agent prose."""

    receipt_id: str
    task_id: str
    run_id: str
    trace_id: str
    decision: Literal["AUTO_DELIVER", "NEEDS_HUMAN_REVIEW", "STOP_WITH_DATA_GAP", "FAILED"]
    votes: int
    total_samples: int
    parsed: Optional[bool]
    checks: tuple[VerificationCheck, ...] = ()
    scope: dict[str, Any] = field(default_factory=dict)
    cardinality: dict[str, Any] = field(default_factory=dict)
    branches: tuple[dict[str, Any], ...] = ()
    candidates_summary: tuple[dict[str, Any], ...] = ()
    reproduce: dict[str, Any] = field(default_factory=dict)
    result: Optional[dict[str, Any]] = None
    versions: VersionStamp = field(default_factory=VersionStamp)
    created_at: str = field(default_factory=utc_now_iso)

    def to_dict(self) -> dict[str, Any]:
        return json_safe(
            {
                "receipt_id": self.receipt_id,
                "task_id": self.task_id,
                "run_id": self.run_id,
                "trace_id": self.trace_id,
                "decision": self.decision,
                "votes": self.votes,
                "total_samples": self.total_samples,
                "parsed": self.parsed,
                "checks": [c.to_dict() for c in self.checks],
                "scope": self.scope,
                "cardinality": self.cardinality,
                "branches": list(self.branches),
                "candidates_summary": list(self.candidates_summary),
                "reproduce": self.reproduce,
                "result": self.result,
                "versions": self.versions.to_dict(),
                "created_at": self.created_at,
            }
        )

    @classmethod
    def from_dict(cls, data: dict[str, Any]) -> "AuditReceiptContract":
        return cls(
            receipt_id=str(data["receipt_id"]),
            task_id=str(data.get("task_id", "")),
            run_id=str(data.get("run_id", "")),
            trace_id=str(data.get("trace_id", "")),
            decision=data["decision"],
            votes=int(data.get("votes", 0)),
            total_samples=int(data.get("total_samples", 0)),
            parsed=data.get("parsed"),
            checks=tuple(VerificationCheck.from_dict(c) for c in (data.get("checks") or ())),
            scope=dict(data.get("scope") or {}),
            cardinality=dict(data.get("cardinality") or {}),
            branches=tuple(data.get("branches") or ()),
            candidates_summary=tuple(data.get("candidates_summary") or ()),
            reproduce=dict(data.get("reproduce") or {}),
            result=data.get("result"),
            versions=VersionStamp.from_dict(data.get("versions")),
            created_at=str(data.get("created_at", "")),
        )


@dataclass(frozen=True)
class EvaluationRecord:
    """Unified offline evaluation output record linked to trace and receipt."""

    eval_id: str
    benchmark_id: str
    benchmark_version: str
    catalog_id: str
    task_id: str
    run_id: str
    trace_id: str
    receipt_id: Optional[str]
    model_id: str
    category: str
    difficulty: str
    is_answerable: bool
    sql_pass: Optional[bool]
    e2e_pass: bool
    failure_category: str
    failure_sub_type: Optional[str] = None
    deterministic_evidence: dict[str, Any] = field(default_factory=dict)
    judge_score: Optional[dict[str, Any]] = None
    judge_confidence: Optional[float] = None
    eval_decision: Literal["AUTO_PASS", "AUTO_FAIL", "SECOND_JUDGE", "ESCALATE_HUMAN", "ABSTAIN"] = "AUTO_PASS"
    cost_usd: Optional[float] = None
    prompt_tokens: int = 0
    completion_tokens: int = 0
    latency_ms: float = 0.0
    versions: VersionStamp = field(default_factory=VersionStamp)

    def to_dict(self) -> dict[str, Any]:
        return json_safe(asdict(self))

    @classmethod
    def from_dict(cls, data: dict[str, Any]) -> "EvaluationRecord":
        known = cls.__dataclass_fields__
        filtered = {k: v for k, v in data.items() if k in known}
        if "versions" in filtered and isinstance(filtered["versions"], dict):
            filtered["versions"] = VersionStamp.from_dict(filtered["versions"])
        return cls(**filtered)


@dataclass(frozen=True)
class BadCaseRecord:
    """Evidence-backed root-cause record bridging evaluation failures to targeted fixes."""

    bad_case_id: str
    task_id: str
    run_id: str
    trace_id: str
    eval_id: str
    receipt_id: Optional[str]
    origin_stage: str
    detected_stage: str
    failure_category: str
    failure_sub_type: str
    direct_cause: str
    upstream_trigger: Optional[str] = None
    ast_diff: Optional[dict[str, Any]] = None
    evidence_refs: tuple[dict[str, Any], ...] = ()
    fix_target: Literal[
        "evaluation_catalog",
        "metric_contract_or_rag",
        "runtime_engineering",
        "prompt_or_verifier_policy",
        "post_training_data",
        "model_capability",
    ] = "post_training_data"
    verification_plan: dict[str, Any] = field(default_factory=dict)
    resolution_status: Literal["OPEN", "TRIAGED", "FIXED", "VERIFIED", "WONT_FIX"] = "OPEN"
    linked_experiment_id: Optional[str] = None
    created_at: str = field(default_factory=utc_now_iso)

    def to_dict(self) -> dict[str, Any]:
        return json_safe(
            {
                **asdict(self),
                "evidence_refs": list(self.evidence_refs),
            }
        )

    @classmethod
    def from_dict(cls, data: dict[str, Any]) -> "BadCaseRecord":
        known = cls.__dataclass_fields__
        filtered = {k: v for k, v in data.items() if k in known}
        if "evidence_refs" in filtered:
            filtered["evidence_refs"] = tuple(filtered["evidence_refs"] or ())
        return cls(**filtered)


@dataclass(frozen=True)
class DatasetManifest:
    """Content-addressed provenance and admission gate manifest for datasets."""

    dataset_id: str
    dataset_kind: Literal["eval_benchmark", "train_sft", "train_dpo", "human_judge_gold"]
    version: str
    split: Literal["train", "dev", "val", "test", "frozen_eval"]
    catalog_id: Optional[str] = None
    source_trace_sha256s: tuple[str, ...] = ()
    files: dict[str, str] = field(default_factory=dict)
    record_counts: dict[str, int] = field(default_factory=dict)
    contamination_report: dict[str, Any] = field(default_factory=dict)
    admission_gates: dict[str, Any] = field(default_factory=dict)
    created_at: str = field(default_factory=utc_now_iso)

    def to_dict(self) -> dict[str, Any]:
        return json_safe(
            {
                **asdict(self),
                "source_trace_sha256s": list(self.source_trace_sha256s),
            }
        )

    @classmethod
    def from_dict(cls, data: dict[str, Any]) -> "DatasetManifest":
        known = cls.__dataclass_fields__
        filtered = {k: v for k, v in data.items() if k in known}
        if "source_trace_sha256s" in filtered:
            filtered["source_trace_sha256s"] = tuple(filtered["source_trace_sha256s"] or ())
        return cls(**filtered)


@dataclass(frozen=True)
class ExperimentRecord:
    """Lineage record linking bad-case clusters, artifacts, and regression verdicts."""

    experiment_id: str
    kind: Literal["prompt_policy", "verifier_policy", "rag_config", "sft", "dpo", "routing"]
    parent_baseline_id: str
    target_bad_case_clusters: tuple[str, ...] = ()
    artifact_sha256: str = ""
    dataset_id: Optional[str] = None
    eval_benchmark_id: str = ""
    eval_run_id: Optional[str] = None
    regression_summary: dict[str, Any] = field(default_factory=dict)
    promotion_decision: Literal["PENDING", "PROMOTED", "REJECTED", "ROLLED_BACK"] = "PENDING"
    notes: str = ""
    created_at: str = field(default_factory=utc_now_iso)

    def to_dict(self) -> dict[str, Any]:
        return json_safe(
            {
                **asdict(self),
                "target_bad_case_clusters": list(self.target_bad_case_clusters),
            }
        )

    @classmethod
    def from_dict(cls, data: dict[str, Any]) -> "ExperimentRecord":
        known = cls.__dataclass_fields__
        filtered = {k: v for k, v in data.items() if k in known}
        if "target_bad_case_clusters" in filtered:
            filtered["target_bad_case_clusters"] = tuple(filtered["target_bad_case_clusters"] or ())
        return cls(**filtered)
