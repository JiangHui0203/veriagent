"""Unified declarative Post-Training Runner consolidating 4090 (v1) and A100 (v2) pipelines.

Closes the full Plane 3 loop:
  BadCaseStore clusters -> 6 Hard Admission Gates (`admission.py`) ->
  Declarative Train / Serve / Benchmark Plan -> Regression Gate ->
  ExperimentRegistry (`PROMOTED` / `REJECTED`).
"""

from __future__ import annotations

from dataclasses import asdict, dataclass, field
import json
from pathlib import Path
from typing import Any, Literal, Optional

import yaml

from ..core.contamination import MultiBenchmarkContaminationGuard
from ..core.contracts import DatasetManifest, ExperimentRecord
from ..core.hashing import file_sha256
from ..core.ids import new_experiment_id
from ..evaluation.regression_report import (
    apply_holm_bonferroni,
    compare_runs,
    evaluate_regression_gate,
)
from ..governance.experiment_registry import ExperimentRegistry
from .admission import AdmissionReport, admit_dataset


class AdmissionGateError(RuntimeError):
    """Raised when a training dataset fails one or more hard admission gates."""

    def __init__(self, message: str, *, report: AdmissionReport) -> None:
        super().__init__(message)
        self.report = report


@dataclass(frozen=True)
class TrainingSpec:
    """Declarative specification for one SFT / DPO post-training experiment."""

    experiment_id: str
    kind: Literal["sft", "dpo"]
    parent_baseline_id: str
    profile: Literal["4090", "a100"] = "a100"
    model_name_or_path: str = "Qwen/Qwen3-8B"
    dataset_dir: str = "results/post_training/train_v2"
    dataset_filename: Optional[str] = None
    filter_stats_filename: str = "filter_stats.json"
    lengths_filename: Optional[str] = None
    eval_benchmark_id: str = "olist_extended_v2"
    catalog_path: str = "results/extended_catalog_v2"
    database_path: Optional[str] = None
    output_dir: str = "results/post_training/runs/latest"
    target_bad_case_clusters: tuple[str, ...] = ()
    require_admission_pass: bool = True
    min_on_policy_ratio: float = 0.50
    max_regressed: int = 0
    min_net_gain: int = 1
    max_e2e_drop: float = 0.0
    require_holm_significant: bool = False

    def resolved_dataset_file(self) -> Path:
        fname = self.dataset_filename or ("dpo_train.json" if self.kind == "dpo" else "sft_train.json")
        return Path(self.dataset_dir) / fname

    def resolved_filter_stats_file(self) -> Optional[Path]:
        p = Path(self.dataset_dir) / self.filter_stats_filename
        if p.is_file():
            return p
        alt = Path(self.dataset_dir) / (f"{self.kind}_filter_stats.json")
        return alt if alt.is_file() else None

    def resolved_lengths_file(self) -> Optional[Path]:
        if self.lengths_filename:
            p = Path(self.dataset_dir) / self.lengths_filename
            return p if p.is_file() else None
        p = Path(self.dataset_dir) / f"{self.kind}_lengths.json"
        return p if p.is_file() else None

    def to_dict(self) -> dict[str, Any]:
        d = asdict(self)
        d["target_bad_case_clusters"] = list(self.target_bad_case_clusters)
        return d

    @classmethod
    def from_yaml(cls, path: Path) -> "TrainingSpec":
        data = yaml.safe_load(Path(path).read_text(encoding="utf-8")) or {}
        if "experiment_id" not in data:
            data["experiment_id"] = new_experiment_id()
        if "target_bad_case_clusters" in data:
            data["target_bad_case_clusters"] = tuple(data["target_bad_case_clusters"] or ())
        known = cls.__dataclass_fields__
        return cls(**{k: v for k, v in data.items() if k in known})


class PostTrainingRunner:
    """Declarative orchestrator enforcing pre-training admission gates and post-training promotion gates."""

    def __init__(
        self,
        spec: TrainingSpec,
        *,
        registry: Optional[ExperimentRegistry] = None,
    ) -> None:
        self.spec = spec
        self.registry = registry

    def run_admission(
        self,
        *,
        contamination_guard: Optional[MultiBenchmarkContaminationGuard] = None,
        write_manifest: bool = True,
    ) -> tuple[DatasetManifest, AdmissionReport]:
        """Execute all 6 hard admission gates BEFORE any GPU training begins."""
        dataset_file = self.spec.resolved_dataset_file()
        dataset_kind = "train_dpo" if self.spec.kind == "dpo" else "train_sft"
        manifest_out = (
            Path(self.spec.output_dir) / f"{self.spec.experiment_id}_{self.spec.kind}_manifest.json"
            if write_manifest
            else None
        )
        db_path = Path(self.spec.database_path) if self.spec.database_path else None

        manifest, report = admit_dataset(
            dataset_file,
            dataset_kind=dataset_kind,
            version=self.spec.experiment_id,
            database_path=db_path,
            filter_stats_path=self.spec.resolved_filter_stats_file(),
            lengths_path=self.spec.resolved_lengths_file(),
            contamination_guard=contamination_guard,
            min_on_policy_ratio=self.spec.min_on_policy_ratio,
            manifest_output_path=manifest_out,
        )

        if self.registry is not None:
            record = ExperimentRecord(
                experiment_id=self.spec.experiment_id,
                kind=self.spec.kind,
                parent_baseline_id=self.spec.parent_baseline_id,
                target_bad_case_clusters=self.spec.target_bad_case_clusters,
                artifact_sha256=manifest.files.get(dataset_file.name, ""),
                dataset_id=manifest.dataset_id,
                eval_benchmark_id=self.spec.eval_benchmark_id,
                promotion_decision="PENDING" if report.admitted else "REJECTED",
                notes=(
                    f"Admission passed ({report.total_rows} rows)."
                    if report.admitted
                    else f"Blocked before GPU training; failed admission gates: {report.failed_gates}"
                ),
            )
            self.registry.register(record, overwrite=True)

        if self.spec.require_admission_pass and not report.admitted:
            raise AdmissionGateError(
                f"Dataset {dataset_file} rejected by admission gates: {report.failed_gates}",
                report=report,
            )

        return manifest, report

    def plan_commands(self) -> list[dict[str, Any]]:
        """Generate a declarative dry-run execution plan unifying 4090 and A100 profiles."""
        template_name = (
            f"qwen3_8b_lora_{self.spec.kind}_a100_v2.yaml"
            if self.spec.profile == "a100"
            else f"qwen3_8b_lora_{self.spec.kind}.yaml"
        )
        out = Path(self.spec.output_dir)
        return [
            {
                "stage": "admit",
                "description": "Run 6 hard dataset admission gates + mint DatasetManifest",
                "dataset_file": str(self.spec.resolved_dataset_file()),
            },
            {
                "stage": f"train_{self.spec.kind}",
                "description": f"Train LoRA {self.spec.kind.upper()} adapter using profile={self.spec.profile}",
                "template": f"configs/post_training/{template_name}",
                "command": ["llamafactory-cli", "train", str(out / f"{self.spec.kind}.yaml")],
            },
            {
                "stage": "eval",
                "description": f"Evaluate candidate on {self.spec.eval_benchmark_id}",
                "command": [
                    "python",
                    "-m",
                    "veriagent.scripts.data_agent.benchmark_runner",
                    "--catalog",
                    self.spec.catalog_path,
                    "--output-root",
                    str(out / "benchmark"),
                    "--profile",
                    "v2",
                ],
            },
            {
                "stage": "gate",
                "description": "Paired McNemar + Holm-Bonferroni regression gate & ExperimentRegistry decision",
                "command": [
                    "python",
                    "-m",
                    "veriagent.scripts.data_agent.regression_report",
                    "--baseline",
                    str(out / "benchmark" / self.spec.parent_baseline_id),
                    "--optimized",
                    str(out / "benchmark" / self.spec.experiment_id),
                    "--fail-on-regression",
                    "--max-regressed",
                    str(self.spec.max_regressed),
                    "--min-net-gain",
                    str(self.spec.min_net_gain),
                ],
            },
        ]

    def resolved_manifest_file(self) -> Path:
        return Path(self.spec.output_dir) / f"{self.spec.experiment_id}_{self.spec.kind}_manifest.json"

    def _verify_admission_provenance(
        self,
        reg: ExperimentRegistry,
        *,
        manifest_path: Optional[Path] = None,
    ) -> tuple[bool, list[str], dict[str, Any]]:
        """Verify that this experiment passed pre-training admission with an intact DatasetManifest."""
        violations: list[str] = []
        existing = reg.get(self.spec.experiment_id)
        mpath = Path(manifest_path) if manifest_path is not None else self.resolved_manifest_file()
        dataset_file = self.spec.resolved_dataset_file()
        expected_kind = "train_dpo" if self.spec.kind == "dpo" else "train_sft"

        meta: dict[str, Any] = {
            "manifest_path": str(mpath),
            "dataset_file": str(dataset_file),
            "expected_dataset_kind": expected_kind,
            "record_found": existing is not None,
        }

        if existing is None:
            violations.append(
                f"Experiment {self.spec.experiment_id!r} was not registered via pre-training run_admission()."
            )
        else:
            meta["record_dataset_id"] = existing.dataset_id
            meta["record_artifact_sha256"] = existing.artifact_sha256
            meta["prior_decision"] = existing.promotion_decision
            if existing.promotion_decision == "REJECTED":
                violations.append(
                    f"Experiment {self.spec.experiment_id!r} was previously REJECTED before evaluation."
                )
            if not existing.dataset_id:
                violations.append(
                    f"Experiment {self.spec.experiment_id!r} is missing dataset_id from pre-training admission."
                )
            if not existing.artifact_sha256:
                violations.append(
                    f"Experiment {self.spec.experiment_id!r} is missing dataset artifact_sha256 from pre-training admission."
                )

        if not mpath.is_file():
            violations.append(f"Admission DatasetManifest not found at {mpath}.")
            return False, violations, meta

        try:
            manifest = DatasetManifest.from_dict(json.loads(mpath.read_text(encoding="utf-8")))
        except Exception as exc:
            violations.append(f"Failed to parse DatasetManifest at {mpath}: {exc}")
            return False, violations, meta

        meta["manifest_dataset_id"] = manifest.dataset_id
        meta["manifest_dataset_kind"] = manifest.dataset_kind
        meta["manifest_admitted"] = bool(manifest.admission_gates.get("admitted"))

        if manifest.admission_gates.get("admitted") is not True:
            violations.append(
                f"DatasetManifest {manifest.dataset_id} did not pass admission gates "
                f"(failed={manifest.admission_gates.get('failed_gates')})."
            )
        if manifest.dataset_kind != expected_kind:
            violations.append(
                f"DatasetManifest kind mismatch: expected {expected_kind!r}, got {manifest.dataset_kind!r}."
            )
        if existing is not None and existing.dataset_id and manifest.dataset_id != existing.dataset_id:
            violations.append(
                f"DatasetManifest dataset_id ({manifest.dataset_id}) does not match "
                f"ExperimentRecord ({existing.dataset_id})."
            )

        manifest_sha = manifest.files.get(dataset_file.name, "")
        meta["manifest_dataset_sha256"] = manifest_sha
        if not manifest_sha:
            violations.append(
                f"DatasetManifest files does not record checksum for {dataset_file.name!r}."
            )
        elif existing is not None and existing.artifact_sha256 and manifest_sha != existing.artifact_sha256:
            violations.append(
                f"DatasetManifest SHA-256 ({manifest_sha[:12]}) does not match "
                f"ExperimentRecord artifact_sha256 ({existing.artifact_sha256[:12]})."
            )

        if dataset_file.is_file() and manifest_sha:
            actual_sha = file_sha256(dataset_file)
            meta["disk_dataset_sha256"] = actual_sha
            if actual_sha != manifest_sha:
                violations.append(
                    f"Dataset file {dataset_file.name!r} was modified after admission "
                    f"(disk={actual_sha[:12]} != manifest={manifest_sha[:12]})."
                )

        return len(violations) == 0, violations, meta

    def evaluate_and_gate(
        self,
        baseline_run_dir: Path,
        candidate_run_dir: Path,
        *,
        catalog_dir: Optional[Path] = None,
        registry: Optional[ExperimentRegistry] = None,
        manifest_path: Optional[Path] = None,
        require_admission_pass: Optional[bool] = None,
    ) -> ExperimentRecord:
        """Compare candidate vs baseline runs and record PROMOTED / REJECTED in ExperimentRegistry.

        When admission enforcement is enabled (default: ``spec.require_admission_pass``),
        promotion requires verified pre-training admission provenance and an intact
        ``DatasetManifest`` matching the registered experiment's ``dataset_id`` and SHA-256.
        """
        reg = registry or self.registry
        if reg is None:
            raise ValueError("ExperimentRegistry is required for evaluate_and_gate()")

        enforce_admission = (
            self.spec.require_admission_pass
            if require_admission_pass is None
            else bool(require_admission_pass)
        )

        comp = compare_runs(
            Path(baseline_run_dir),
            Path(candidate_run_dir),
            baseline_label=self.spec.parent_baseline_id,
            optimized_label=self.spec.experiment_id,
            catalog_dir=catalog_dir,
            rescore_with_catalog=bool(catalog_dir),
        )
        apply_holm_bonferroni([comp])

        provenance_ok = True
        provenance_violations: list[str] = []
        provenance_meta: dict[str, Any] = {"enforced": enforce_admission}
        if enforce_admission:
            provenance_ok, provenance_violations, prov_details = self._verify_admission_provenance(
                reg, manifest_path=manifest_path
            )
            provenance_meta.update(prov_details)

        if reg.get(self.spec.experiment_id) is None:
            reg.register(
                ExperimentRecord(
                    experiment_id=self.spec.experiment_id,
                    kind=self.spec.kind,
                    parent_baseline_id=self.spec.parent_baseline_id,
                    target_bad_case_clusters=self.spec.target_bad_case_clusters,
                    eval_benchmark_id=self.spec.eval_benchmark_id,
                    promotion_decision="PENDING" if provenance_ok else "REJECTED",
                )
            )

        if enforce_admission and not provenance_ok:
            _, reg_violations = evaluate_regression_gate(
                [comp],
                max_regressed=self.spec.max_regressed,
                min_net_gain=self.spec.min_net_gain,
                max_e2e_drop=self.spec.max_e2e_drop,
            )
            mc = comp.mcnemar
            if self.spec.require_holm_significant and not mc.get("holm_significant"):
                reg_violations.append(
                    f"Holm-Bonferroni adjusted McNemar p={mc.get('holm_p_value')} is not significant at alpha={mc.get('alpha')}"
                )
            summary = {
                "baseline_model": comp.baseline_metrics.model,
                "candidate_model": comp.optimized_metrics.model,
                "baseline_e2e_pass_rate": comp.baseline_metrics.e2e_pass_rate,
                "candidate_e2e_pass_rate": comp.optimized_metrics.e2e_pass_rate,
                "e2e_delta_pp": round(
                    (comp.optimized_metrics.e2e_pass_rate - comp.baseline_metrics.e2e_pass_rate) * 100.0,
                    2,
                ),
                "fixed_count": len(comp.fixed),
                "regressed_count": len(comp.regressed),
                "net_fix_gain": comp.net_fix_gain,
                "mcnemar": mc,
                "bootstrap_ci": comp.bootstrap_ci,
                "provenance_verified": False,
                "provenance": provenance_meta,
                "provenance_violations": provenance_violations,
                "gate_passed": False,
                "gate_violations": provenance_violations + reg_violations,
            }
            return reg.update_decision(
                self.spec.experiment_id,
                "REJECTED",
                regression_summary=summary,
                notes="Rejected by admission provenance gate: " + "; ".join(provenance_violations),
            )

        record = reg.decide_promotion(
            self.spec.experiment_id,
            comp,
            max_regressed=self.spec.max_regressed,
            min_net_gain=self.spec.min_net_gain,
            max_e2e_drop=self.spec.max_e2e_drop,
            require_holm_significant=self.spec.require_holm_significant,
        )
        enriched_summary = dict(record.regression_summary)
        enriched_summary["provenance_verified"] = provenance_ok
        enriched_summary["provenance"] = provenance_meta
        return reg.update_decision(
            self.spec.experiment_id,
            record.promotion_decision,
            regression_summary=enriched_summary,
            notes=record.notes,
        )
