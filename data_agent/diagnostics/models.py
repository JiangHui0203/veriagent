"""Typed data models for VeriAgent's 4-step verifiable What -> Why DiagnosticWorkflow."""

from __future__ import annotations

from dataclasses import asdict, dataclass, field
from typing import Any, Optional


@dataclass(frozen=True)
class PeriodSpec:
    """Half-open temporal window [start, end) in ISO YYYY-MM-DD format."""

    label: str
    start: str
    end: str

    def to_dict(self) -> dict[str, Any]:
        return asdict(self)


@dataclass(frozen=True)
class FactorContribution:
    factor: str  # "volume" | "avg_per_unit" | "rate_effect" | "mix_effect"
    label: str
    base_value: float
    comp_value: float
    delta: float
    pct_change: Optional[float]
    contribution_value: float
    contribution_share: Optional[float]

    def to_dict(self) -> dict[str, Any]:
        return asdict(self)


@dataclass(frozen=True)
class FactorDecomposition:
    method: str  # "LMDI-I" | "Shapley-Exact" | "Kitagawa-Mix" | "Volume-Only"
    baseline_total: float
    comparison_total: float
    total_delta: float
    residual: float
    dominant_factor: str
    factors: list[FactorContribution] = field(default_factory=list)

    def to_dict(self) -> dict[str, Any]:
        return {
            "method": self.method,
            "baseline_total": self.baseline_total,
            "comparison_total": self.comparison_total,
            "total_delta": self.total_delta,
            "residual": self.residual,
            "dominant_factor": self.dominant_factor,
            "factors": [f.to_dict() for f in self.factors],
        }


@dataclass(frozen=True)
class DimensionSlice:
    value: str
    base_value: float
    comp_value: float
    delta: float
    pct_change: Optional[float]
    share_of_total_delta: Optional[float]
    base_volume: Optional[float] = None
    comp_volume: Optional[float] = None

    def to_dict(self) -> dict[str, Any]:
        return asdict(self)


@dataclass(frozen=True)
class DimensionBreakdown:
    dimension: str
    table: str
    column: str
    metric_kind: str  # "additive" | "average"
    total_base: float
    total_comp: float
    total_delta: float
    reconciled: bool
    reconciliation_gap: float
    primary_driver: Optional[DimensionSlice]
    top_positive_drivers: list[DimensionSlice] = field(default_factory=list)
    top_negative_drags: list[DimensionSlice] = field(default_factory=list)
    all_slices_count: int = 0
    receipt_id: Optional[str] = None
    verification_status: str = "PASS"

    def to_dict(self) -> dict[str, Any]:
        return {
            "dimension": self.dimension,
            "table": self.table,
            "column": self.column,
            "metric_kind": self.metric_kind,
            "total_base": self.total_base,
            "total_comp": self.total_comp,
            "total_delta": self.total_delta,
            "reconciled": self.reconciled,
            "reconciliation_gap": self.reconciliation_gap,
            "primary_driver": self.primary_driver.to_dict() if self.primary_driver else None,
            "top_positive_drivers": [s.to_dict() for s in self.top_positive_drivers],
            "top_negative_drags": [s.to_dict() for s in self.top_negative_drags],
            "all_slices_count": self.all_slices_count,
            "receipt_id": self.receipt_id,
            "verification_status": self.verification_status,
        }


@dataclass
class DiagnosticReport:
    workspace_id: str
    run_id: str
    trace_id: str
    question: str
    decision: str  # AUTO_DELIVER | NEEDS_HUMAN_REVIEW | STOP_WITH_DATA_GAP
    metric_id: str
    metric_display_name: str
    metric_kind: str  # "additive" | "average" | "count"
    base_period: Optional[PeriodSpec] = None
    comp_period: Optional[PeriodSpec] = None
    baseline_value: Optional[float] = None
    comparison_value: Optional[float] = None
    absolute_delta: Optional[float] = None
    pct_change: Optional[float] = None
    direction: str = "flat"  # "increase" | "decrease" | "flat" | "unknown"
    factor_decomposition: Optional[FactorDecomposition] = None
    dimension_breakdowns: list[DimensionBreakdown] = field(default_factory=list)
    primary_factor: Optional[str] = None
    primary_dimension_driver: Optional[dict[str, Any]] = None
    summary_markdown: str = ""
    narrative_source: str = "deterministic"  # "deterministic" | "llm_verified" | "deterministic_fallback_after_l4_catch"
    l4_grounding_check: dict[str, Any] = field(default_factory=dict)
    step_receipts: list[dict[str, Any]] = field(default_factory=list)
    gap: Optional[dict[str, Any]] = None
    limitations: list[str] = field(default_factory=list)
    elapsed_ms: float = 0.0

    def to_dict(self) -> dict[str, Any]:
        return {
            "workspace_id": self.workspace_id,
            "run_id": self.run_id,
            "trace_id": self.trace_id,
            "question": self.question,
            "decision": self.decision,
            "metric_id": self.metric_id,
            "metric_display_name": self.metric_display_name,
            "metric_kind": self.metric_kind,
            "base_period": self.base_period.to_dict() if self.base_period else None,
            "comp_period": self.comp_period.to_dict() if self.comp_period else None,
            "baseline_value": self.baseline_value,
            "comparison_value": self.comparison_value,
            "absolute_delta": self.absolute_delta,
            "pct_change": self.pct_change,
            "direction": self.direction,
            "factor_decomposition": self.factor_decomposition.to_dict() if self.factor_decomposition else None,
            "dimension_breakdowns": [b.to_dict() for b in self.dimension_breakdowns],
            "primary_factor": self.primary_factor,
            "primary_dimension_driver": self.primary_dimension_driver,
            "summary_markdown": self.summary_markdown,
            "narrative_source": self.narrative_source,
            "l4_grounding_check": self.l4_grounding_check,
            "step_receipts": self.step_receipts,
            "gap": self.gap,
            "limitations": list(self.limitations),
            "elapsed_ms": self.elapsed_ms,
        }
