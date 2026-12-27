"""Centralized bounded recovery policy for SQL, L2 structural, and transient runtime errors."""

from __future__ import annotations

from dataclasses import dataclass
import re
from typing import Any, Literal, Optional


_BINDER_RE = re.compile(
    r"binder error|column.*(not found|does not exist)|referenced column|referenced table",
    re.IGNORECASE,
)

NON_RETRYABLE_ERROR_TYPES: frozenset[str] = frozenset(
    {
        "SQL_NOT_READ_ONLY",
        "SQL_TIMEOUT",
        "MODEL_REQUEST_BUDGET_EXHAUSTED",
        "UNSUPPORTED_METRIC",
        "METRIC_SCHEMA_CONFIGURATION_ERROR",
    }
)


@dataclass(frozen=True)
class RecoveryDecision:
    action: Literal["repair_with_hints", "repair_sql", "fail_fast"]
    reason: str
    include_column_hints: bool = False
    diagnostic: str = ""


class RecoveryManager:
    """Decide whether a failed stage should trigger bounded repair or terminate immediately."""

    def __init__(self, *, max_repairs: int = 2) -> None:
        if max_repairs < 0:
            raise ValueError("max_repairs must be >= 0")
        self.max_repairs = max_repairs

    def decide_sql_recovery(
        self,
        *,
        attempt: int,
        diagnostic: str,
        error_type: Optional[str] = None,
    ) -> RecoveryDecision:
        if error_type in NON_RETRYABLE_ERROR_TYPES:
            return RecoveryDecision(
                action="fail_fast",
                reason=f"Non-retryable error type: {error_type}",
                diagnostic=diagnostic,
            )
        if attempt >= self.max_repairs:
            return RecoveryDecision(
                action="fail_fast",
                reason=f"Repair budget exhausted ({attempt}/{self.max_repairs})",
                diagnostic=diagnostic,
            )
        if _BINDER_RE.search(diagnostic or ""):
            return RecoveryDecision(
                action="repair_with_hints",
                reason="Binder/column reference error detected; attach legal table and CTE columns.",
                include_column_hints=True,
                diagnostic=diagnostic,
            )
        return RecoveryDecision(
            action="repair_sql",
            reason="Executable/structural diagnostic eligible for bounded SQL repair.",
            include_column_hints=False,
            diagnostic=diagnostic,
        )

    @staticmethod
    def summarize_verification_failures(
        checks: list[dict[str, Any]],
        *,
        levels: tuple[str, ...] = ("L2_LOGIC", "L3_SEMANTIC"),
    ) -> Optional[str]:
        """Format blocking L2/L3 verification FAIL checks into a concise SQL repair diagnostic."""
        allowed = set(levels)
        failed = [
            c
            for c in checks
            if c.get("level") in allowed and c.get("status") == "FAIL"
        ]
        if not failed:
            return None
        lines = [f"[{c.get('level')}:{c.get('check_id')}] {c.get('message')}" for c in failed]
        label = "/".join(sorted({str(c.get("level")) for c in failed}))
        return f"Deterministic {label} verification failed: " + " ; ".join(lines)

    @staticmethod
    def summarize_l2_failures(checks: list[dict[str, Any]]) -> Optional[str]:
        """Format blocking L2 check failures into a concise deterministic repair diagnostic."""
        failed = [c for c in checks if c.get("level") == "L2_LOGIC" and c.get("status") == "FAIL"]
        if not failed:
            return None
        lines = [f"[{c.get('check_id')}] {c.get('message')}" for c in failed]
        return "Deterministic L2 verification failed: " + " ; ".join(lines)
