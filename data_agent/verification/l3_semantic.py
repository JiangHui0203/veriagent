"""Contract-aware L3 semantic verification (checks declared clauses; never blocks on UNKNOWN)."""

from __future__ import annotations

from typing import Any, Iterable, Optional

from ...core.contracts import VerificationCheck


def run_l3_contract_checks(
    ast_scope: dict[str, Any],
    *,
    resolved_metrics: Optional[Iterable[dict[str, Any]]] = None,
    result: Optional[dict[str, Any]] = None,
) -> list[VerificationCheck]:
    """Check explicitly declared MetricContract clauses against observed SQL AST scope.

    Unlike Semantic Verifier v2's blocking UNKNOWN flood, undeclared or open-exploration
    clauses emit `UNKNOWN`/`SKIPPED` transparently and NEVER block valid execution.
    """
    metrics = list(resolved_metrics or ())
    if not metrics:
        return [
            VerificationCheck(
                level="L3_SEMANTIC",
                check_id="metric_contract_coverage",
                status="SKIPPED",
                message="No registered metric contract attached; open-exploration mode.",
            )
        ]

    checks: list[VerificationCheck] = []
    observed_tables = {str(t).lower() for t in (ast_scope.get("tables") or ())}
    observed_time_cols = {
        str(col).split(".")[-1].strip('"').lower()
        for col in (ast_scope.get("time_columns") or ())
    }

    for metric in metrics:
        mid = str(metric.get("metric_id", "unknown"))
        required = {str(t).lower() for t in (metric.get("required_tables") or ())}
        missing_tables = sorted(required - observed_tables)
        if required:
            if missing_tables:
                checks.append(
                    VerificationCheck(
                        level="L3_SEMANTIC",
                        check_id=f"contract_required_tables:{mid}",
                        status="FAIL",
                        message=f"Metric {mid!r} requires table(s) {missing_tables} not present in active SQL scopes.",
                        evidence={"metric_id": mid, "required": sorted(required), "observed": sorted(observed_tables)},
                    )
                )
            else:
                checks.append(
                    VerificationCheck(
                        level="L3_SEMANTIC",
                        check_id=f"contract_required_tables:{mid}",
                        status="PASS",
                        message=f"Metric {mid!r} required tables present.",
                    )
                )

        declared_time = metric.get("time_field")
        if declared_time and observed_time_cols:
            declared_norm = str(declared_time).split(".")[-1].lower()
            if declared_norm not in observed_time_cols:
                checks.append(
                    VerificationCheck(
                        level="L3_SEMANTIC",
                        check_id=f"contract_time_field:{mid}",
                        status="WARN",
                        message=(
                            f"Metric {mid!r} declares time_field={declared_norm!r}, "
                            f"but SQL references {sorted(observed_time_cols)}."
                        ),
                        evidence={
                            "metric_id": mid,
                            "expected_time_field": declared_norm,
                            "observed_time_columns": sorted(observed_time_cols),
                        },
                    )
                )
            else:
                checks.append(
                    VerificationCheck(
                        level="L3_SEMANTIC",
                        check_id=f"contract_time_field:{mid}",
                        status="PASS",
                        message=f"Metric {mid!r} time field {declared_norm!r} matched.",
                    )
                )

    # Flag inclusive `<=` midnight upper bounds on timestamp intervals as transparent L3 warning.
    midnight_warnings = []
    for cond in ast_scope.get("conditions") or []:
        for interval in cond.get("intervals") or []:
            upper = str(interval.get("upper") or "")
            if interval.get("upper_inclusive") and "23:59:59" not in upper and upper:
                midnight_warnings.append({"field": interval.get("field"), "upper": upper})
    if midnight_warnings:
        checks.append(
            VerificationCheck(
                level="L3_SEMANTIC",
                check_id="inclusive_date_upper_bound",
                status="WARN",
                message="Inclusive upper date bound (`<=`) detected; confirm whether end-of-day timestamps should use `< next_day`.",
                evidence={"intervals": midnight_warnings},
            )
        )

    return checks
