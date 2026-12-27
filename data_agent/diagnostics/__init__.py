"""Verifiable What -> Why 4-step diagnostic attribution workflow (L1-L4 protected)."""

from .decomposition import (
    decompose_average_rate_vs_mix,
    decompose_volume_times_avg,
    logarithmic_mean,
    rank_dimension_slices,
)
from .models import (
    DiagnosticReport,
    DimensionBreakdown,
    DimensionSlice,
    FactorContribution,
    FactorDecomposition,
    PeriodSpec,
)
from .workflow import (
    DiagnosticWorkflow,
    discover_dimensions,
    parse_comparison_periods,
)

__all__ = [
    "DiagnosticReport",
    "DiagnosticWorkflow",
    "DimensionBreakdown",
    "DimensionSlice",
    "FactorContribution",
    "FactorDecomposition",
    "PeriodSpec",
    "decompose_average_rate_vs_mix",
    "decompose_volume_times_avg",
    "discover_dimensions",
    "logarithmic_mean",
    "parse_comparison_periods",
    "rank_dimension_slices",
]
