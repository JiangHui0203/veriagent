"""Unified declarative Post-Training Runner consolidating 4090 (v1) and A100 (v2) pipelines.

Closes the full Plane 3 loop:
  BadCaseStore clusters -> 6 Hard Admission Gates (`admission.py`) ->
  Declarative Train / Serve / Benchmark Plan -> Regression Gate ->
  ExperimentRegistry (`PROMOTED` / `REJECTED`).
"""

from __future__ import annotations

from dataclasses import asdict, dataclass, field
from pathlib import Path
from typing import Any, Literal, Optional

import yaml

from ..core.contamination import MultiBenchmarkContaminationGuard
from ..core.contracts import DatasetManifest, ExperimentRecord
from ..core.ids import new_experiment_id
from ..evaluation.regression_report import apply_holm_bonferroni, compare_runs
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

    def evaluate_and_gate(
        self,
        baseline_run_dir: Path,
        candidate_run_dir: Path,
        *,
        catalog_dir: Optional[Path] = None,
        registry: Optional[ExperimentRegistry] = None,
    ) -> ExperimentRecord:
        """Compare candidate vs baseline runs and record PROMOTED / REJECTED in ExperimentRegistry."""
        reg = registry or self.registry
        if reg is None:
            raise ValueError("ExperimentRegistry is required for evaluate_and_gate()")

        if reg.get(self.spec.experiment_id) is None:
            reg.register(
                ExperimentRecord(
                    experiment_id=self.spec.experiment_id,
                    kind=self.spec.kind,
                    parent_baseline_id=self.spec.parent_baseline_id,
                    target_bad_case_clusters=self.spec.target_bad_case_clusters,
                    eval_benchmark_id=self.spec.eval_benchmark_id,
                    promotion_decision="PENDING",
                )
            )

        comp = compare_runs(
            Path(baseline_run_dir),
            Path(candidate_run_dir),
            baseline_label=self.spec.parent_baseline_id,
            optimized_label=self.spec.experiment_id,
            catalog_dir=catalog_dir,
        )
        apply_holm_bonferroni([comp])
        return reg.decide_promotion(
            self.spec.experiment_id,
            comp,
            max_regressed=self.spec.max_regressed,
            min_net_gain=self.spec.min_net_gain,
            max_e2e_drop=self.spec.max_e2e_drop,
            require_holm_significant=self.spec.require_holm_significant,
        )
