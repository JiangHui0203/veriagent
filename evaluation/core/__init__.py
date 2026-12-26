"""Shared Plane 2 evaluation core primitives (stats, numeric matching, manifest, worker)."""

from .isolated_worker import disable_network_sockets, run_isolated_python_worker
from .manifest import verify_catalog_manifest
from .numeric import (
    COUNT_COLUMNS,
    is_count_column,
    numeric_equal,
    results_match,
    tabular_results_match,
    to_decimal,
)
from .stats import (
    exact_mcnemar_p_value,
    holm_bonferroni,
    paired_cluster_bootstrap,
    percentile,
)

__all__ = [
    "COUNT_COLUMNS",
    "disable_network_sockets",
    "exact_mcnemar_p_value",
    "holm_bonferroni",
    "is_count_column",
    "numeric_equal",
    "paired_cluster_bootstrap",
    "percentile",
    "results_match",
    "run_isolated_python_worker",
    "tabular_results_match",
    "to_decimal",
    "verify_catalog_manifest",
]
