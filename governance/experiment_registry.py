"""Persistent ExperimentRegistry with deterministic regression-gated promotion decisions."""

from __future__ import annotations

import json
from dataclasses import replace
from pathlib import Path
from typing import Any, Literal, Optional

from ..core.contracts import ExperimentRecord
from ..core.storage import atomic_write_text, file_lock
from ..evaluation.regression_report import (
    RegressionComparison,
    evaluate_regression_gate,
)


PromotionDecision = Literal["PENDING", "PROMOTED", "REJECTED", "ROLLED_BACK"]


class ExperimentRegistry:
    """Concurrency-safe registry tracking optimization experiments and promotion verdicts."""

    def __init__(self, registry_path: Path) -> None:
        self.registry_path = Path(registry_path)
        self.registry_path.parent.mkdir(parents=True, exist_ok=True)
        self._lock_path = self.registry_path.with_suffix(self.registry_path.suffix + ".lock")

    def _read_all_unlocked(self) -> dict[str, ExperimentRecord]:
        if not self.registry_path.is_file():
            return {}
        out: dict[str, ExperimentRecord] = {}
        for line in self.registry_path.read_text(encoding="utf-8").splitlines():
            if not line.strip():
                continue
            rec = ExperimentRecord.from_dict(json.loads(line))
            out[rec.experiment_id] = rec
        return out

    def _write_all_unlocked(self, records: dict[str, ExperimentRecord]) -> None:
        body = "".join(
            json.dumps(rec.to_dict(), ensure_ascii=False) + "\n"
            for rec in records.values()
        )
        atomic_write_text(self.registry_path, body)

    def register(self, record: ExperimentRecord, *, overwrite: bool = False) -> ExperimentRecord:
        with file_lock(self._lock_path):
            records = self._read_all_unlocked()
            if record.experiment_id in records and not overwrite:
                raise ValueError(f"Experiment {record.experiment_id!r} already exists")
            records[record.experiment_id] = record
            self._write_all_unlocked(records)
        return record

    def get(self, experiment_id: str) -> Optional[ExperimentRecord]:
        with file_lock(self._lock_path):
            return self._read_all_unlocked().get(experiment_id)

    def list_all(self, *, kind: Optional[str] = None, decision: Optional[str] = None) -> list[ExperimentRecord]:
        with file_lock(self._lock_path):
            items = list(self._read_all_unlocked().values())
        return [
            r
            for r in items
            if (kind is None or r.kind == kind)
            and (decision is None or r.promotion_decision == decision)
        ]

    def update_decision(
        self,
        experiment_id: str,
        decision: PromotionDecision,
        *,
        regression_summary: Optional[dict[str, Any]] = None,
        notes: Optional[str] = None,
    ) -> ExperimentRecord:
        with file_lock(self._lock_path):
            records = self._read_all_unlocked()
            if experiment_id not in records:
                raise KeyError(f"Unknown experiment_id: {experiment_id!r}")
            cur = records[experiment_id]
            updated = replace(
                cur,
                promotion_decision=decision,
                regression_summary=(
                    regression_summary if regression_summary is not None else cur.regression_summary
                ),
                notes=notes if notes is not None else cur.notes,
            )
            records[experiment_id] = updated
            self._write_all_unlocked(records)
            return updated

    def decide_promotion(
        self,
        experiment_id: str,
        comparison: RegressionComparison,
        *,
        max_regressed: int = 0,
        min_net_gain: int = 1,
        max_e2e_drop: float = 0.0,
        require_holm_significant: bool = False,
    ) -> ExperimentRecord:
        """Deterministically evaluate regression gates and record PROMOTED or REJECTED."""
        passed, violations = evaluate_regression_gate(
            [comparison],
            max_regressed=max_regressed,
            min_net_gain=min_net_gain,
            max_e2e_drop=max_e2e_drop,
        )
        mc = comparison.mcnemar
        if require_holm_significant and not mc.get("holm_significant"):
            passed = False
            violations.append(
                f"Holm-Bonferroni adjusted McNemar p={mc.get('holm_p_value')} is not significant at alpha={mc.get('alpha')}"
            )

        decision: PromotionDecision = "PROMOTED" if passed else "REJECTED"
        summary = {
            "baseline_model": comparison.baseline_metrics.model,
            "candidate_model": comparison.optimized_metrics.model,
            "baseline_e2e_pass_rate": comparison.baseline_metrics.e2e_pass_rate,
            "candidate_e2e_pass_rate": comparison.optimized_metrics.e2e_pass_rate,
            "e2e_delta_pp": round(
                (comparison.optimized_metrics.e2e_pass_rate - comparison.baseline_metrics.e2e_pass_rate) * 100.0,
                2,
            ),
            "fixed_count": len(comparison.fixed),
            "regressed_count": len(comparison.regressed),
            "net_fix_gain": comparison.net_fix_gain,
            "mcnemar": mc,
            "bootstrap_ci": comparison.bootstrap_ci,
            "gate_passed": passed,
            "gate_violations": violations,
        }
        note_text = (
            "Passed all deterministic regression gates."
            if passed
            else "Rejected by regression gate: " + "; ".join(violations)
        )
        return self.update_decision(
            experiment_id,
            decision,
            regression_summary=summary,
            notes=note_text,
        )
