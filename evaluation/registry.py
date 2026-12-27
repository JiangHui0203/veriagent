"""Versioned BenchmarkRegistry for all VeriAgent evaluation datasets and splits.

Provides an explicit single registry tracking:
  - benchmark_id & version
  - split ("frozen_eval" | "dev" | "val" | "test" | "smoke")
  - capability_tags & difficulty_tiers
  - protected_from_training flag (for contamination guard integration)
"""

from __future__ import annotations

from dataclasses import asdict, dataclass
from pathlib import Path
from typing import Any, Optional

REPO_ROOT = Path(__file__).resolve().parents[1]

VALID_SPLITS = frozenset({"frozen_eval", "dev", "val", "test", "smoke"})


@dataclass(frozen=True)
class BenchmarkSpec:
    benchmark_id: str
    version: str
    split: str
    description: str
    path: str
    modality: str = "single_turn_sql"
    task_count: Optional[int] = None
    capability_tags: tuple[str, ...] = ()
    difficulty_tiers: tuple[str, ...] = ()
    protected_from_training: bool = True

    def __post_init__(self) -> None:
        if not self.benchmark_id.strip():
            raise ValueError("benchmark_id cannot be empty")
        if self.split not in VALID_SPLITS:
            raise ValueError(f"split must be one of {sorted(VALID_SPLITS)}, got {self.split!r}")

    def resolve_path(self, repo_root: Path = REPO_ROOT) -> Path:
        p = Path(self.path)
        return p if p.is_absolute() else (Path(repo_root) / p)

    def to_dict(self) -> dict[str, Any]:
        d = asdict(self)
        d["capability_tags"] = list(self.capability_tags)
        d["difficulty_tiers"] = list(self.difficulty_tiers)
        return d


class BenchmarkRegistry:
    """In-memory registry of versioned VeriAgent benchmark catalogs and splits."""

    def __init__(self, specs: Optional[list[BenchmarkSpec]] = None) -> None:
        self._specs: dict[str, BenchmarkSpec] = {}
        for spec in specs or []:
            self.register(spec)

    def register(self, spec: BenchmarkSpec, *, overwrite: bool = False) -> BenchmarkSpec:
        if spec.benchmark_id in self._specs and not overwrite:
            raise ValueError(f"Benchmark {spec.benchmark_id!r} is already registered")
        self._specs[spec.benchmark_id] = spec
        return spec

    def get(self, benchmark_id: str) -> BenchmarkSpec:
        if benchmark_id not in self._specs:
            raise KeyError(
                f"Unknown benchmark {benchmark_id!r}. Known: {sorted(self._specs)}"
            )
        return self._specs[benchmark_id]

    def has(self, benchmark_id: str) -> bool:
        return benchmark_id in self._specs

    def resolve_path(self, benchmark_id: str, *, repo_root: Path = REPO_ROOT) -> Path:
        return self.get(benchmark_id).resolve_path(repo_root)

    def list_benchmarks(
        self,
        *,
        split: Optional[str] = None,
        modality: Optional[str] = None,
        protected_only: bool = False,
    ) -> list[BenchmarkSpec]:
        out: list[BenchmarkSpec] = []
        for spec in self._specs.values():
            if split is not None and spec.split != split:
                continue
            if modality is not None and spec.modality != modality:
                continue
            if protected_only and not spec.protected_from_training:
                continue
            out.append(spec)
        return out

    def list_protected(self) -> list[BenchmarkSpec]:
        return self.list_benchmarks(protected_only=True)

    def to_dict(self) -> dict[str, Any]:
        return {k: v.to_dict() for k, v in self._specs.items()}


def _builtin_specs() -> list[BenchmarkSpec]:
    return [
        BenchmarkSpec(
            benchmark_id="olist_extended_v1",
            version="olist_extended_v1",
            split="frozen_eval",
            description="Frozen 88-task Olist single-turn NL2SQL & safe-refusal benchmark (historical baseline).",
            path="results/extended_catalog_v1",
            modality="single_turn_sql",
            task_count=88,
            capability_tags=("time_window", "grain_trap", "distractor", "unanswerable"),
            difficulty_tiers=("easy", "medium", "hard"),
            protected_from_training=True,
        ),
        BenchmarkSpec(
            benchmark_id="olist_extended_v2",
            version="olist_extended_v2",
            split="frozen_eval",
            description="88-task Olist benchmark with half-open timestamp intervals fixing 11 TW midnight boundary bugs.",
            path="results/extended_catalog_v2",
            modality="single_turn_sql",
            task_count=88,
            capability_tags=("time_window", "grain_trap", "distractor", "unanswerable"),
            difficulty_tiers=("easy", "medium", "hard"),
            protected_from_training=True,
        ),
        BenchmarkSpec(
            benchmark_id="multi_turn_v1",
            version="multi_turn_v1",
            split="frozen_eval",
            description="Independent 12-dialog (46-turn) multi-turn analytical reasoning & evidence-reuse benchmark.",
            path="evaluation/multi_turn_tasks.py",
            modality="multi_turn",
            task_count=12,
            capability_tags=("NEW_TASK", "REFINE", "DRILL_DOWN", "COMPARE", "EXPLAIN", "VERIFY", "CLARIFY"),
            difficulty_tiers=("multi_turn",),
            protected_from_training=True,
        ),
        BenchmarkSpec(
            benchmark_id="challenge_dev",
            version="challenge_v1",
            split="dev",
            description="Development split of the harder Olist challenge suite.",
            path="evaluation/challenge_tasks.py",
            modality="single_turn_sql",
            capability_tags=("multi_metric", "complex_filter", "unanswerable"),
            difficulty_tiers=("medium", "hard"),
            protected_from_training=False,
        ),
        BenchmarkSpec(
            benchmark_id="challenge_test",
            version="challenge_v1",
            split="test",
            description="Held-out test split of the harder Olist challenge suite.",
            path="evaluation/challenge_tasks.py",
            modality="single_turn_sql",
            capability_tags=("multi_metric", "complex_filter", "unanswerable"),
            difficulty_tiers=("medium", "hard"),
            protected_from_training=True,
        ),
        BenchmarkSpec(
            benchmark_id="memory_suites_v1",
            version="memory_v1",
            split="frozen_eval",
            description="Memory and metric-retrieval benchmark suites.",
            path="evaluation/memory_tasks.py",
            modality="single_turn_sql",
            capability_tags=("memory", "metric_retrieval"),
            protected_from_training=True,
        ),
        BenchmarkSpec(
            benchmark_id="olist_v0",
            version="olist_v0",
            split="frozen_eval",
            description="Original 10-task Olist v0 core suite (DA01–DA10).",
            path="datasets/olistbr/tasks/v0/tasks_v0.jsonl",
            modality="single_turn_sql",
            task_count=10,
            capability_tags=("time_window", "grain_trap", "unanswerable"),
            protected_from_training=True,
        ),
        BenchmarkSpec(
            benchmark_id="recovery_v0",
            version="recovery_v0",
            split="smoke",
            description="Schema-drift recovery offline benchmark catalog.",
            path="evaluation/recovery_catalog.py",
            modality="recovery",
            capability_tags=("schema_drift", "self_recovery"),
            protected_from_training=False,
        ),
        BenchmarkSpec(
            benchmark_id="saas_revops_v1",
            version="saas_revops_v1",
            split="frozen_eval",
            description="Independent 24-task B2B SaaS Subscription & Billing cross-domain benchmark (5 tables, 6 metric contracts).",
            path="datasets/saas_revops/tasks_v1.jsonl",
            modality="single_turn_sql",
            task_count=24,
            capability_tags=("time_window", "grain_trap", "distractor", "unanswerable", "cross_domain"),
            difficulty_tiers=("medium", "hard"),
            protected_from_training=True,
        ),
    ]


DEFAULT_BENCHMARK_REGISTRY = BenchmarkRegistry(_builtin_specs())


def get_default_registry() -> BenchmarkRegistry:
    """Return the built-in VeriAgent BenchmarkRegistry."""
    return DEFAULT_BENCHMARK_REGISTRY
