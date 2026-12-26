"""Deterministic FixRouter mapping evidence-backed root causes to concrete fix targets."""

from __future__ import annotations

from dataclasses import asdict, dataclass
from typing import Any, Optional

from .ast_diff_rca import ASTDiffReport
from .taxonomy import FixTarget, lookup_taxonomy


@dataclass(frozen=True)
class FixPlan:
    fix_target: FixTarget
    priority: str  # "P0" | "P1" | "P2"
    rationale: str
    action_items: tuple[str, ...]
    verification_plan: dict[str, Any]

    def to_dict(self) -> dict[str, Any]:
        return {
            **asdict(self),
            "action_items": list(self.action_items),
        }


class FixRouter:
    """Route a diagnosed BadCase to the exact engineering/data layer that should fix it.

    Enforces anti-over-training discipline:
      - Gold catalog defects -> `evaluation_catalog` (never fine-tune on broken gold).
      - RAG / metric lookup misses -> `metric_contract_or_rag`.
      - Runtime / JSON / API / answer-formatter bugs -> `runtime_engineering`.
      - Safety / refusal boundary / JOIN fanout -> `prompt_or_verifier_policy` first.
      - Clean-contract SQL reasoning/logic gaps -> `post_training_data`.
    """

    def route(
        self,
        *,
        failure_sub_type: str,
        origin_stage: str,
        task_id: str,
        category: str = "",
        ast_diff: Optional[ASTDiffReport] = None,
        rag_attribution: Optional[str] = None,
    ) -> FixPlan:
        entry = lookup_taxonomy(failure_sub_type)
        target: FixTarget = entry.default_fix_target

        # Override with highest-precision evidence signals.
        if ast_diff is not None and ast_diff.is_eval_gold_suspect:
            target = "evaluation_catalog"
            return FixPlan(
                fix_target=target,
                priority="P0",
                rationale="AST-Diff detected a closed-midnight boundary bug in gold SQL; fix/upgrade evaluation catalog instead of training.",
                action_items=(
                    "Re-score against half-open catalog (olist_extended_v2).",
                    "Verify whether candidate matches v2 gold before adding any training sample.",
                ),
                verification_plan={
                    "required_checks": ["dual_catalog_v1_v2_diff"],
                    "target_task_ids": [task_id],
                    "regression_gate": {"max_regressed": 0},
                },
            )

        if rag_attribution == "retrieval_failure" or failure_sub_type == "rag_metric_miss":
            target = "metric_contract_or_rag"
            return FixPlan(
                fix_target=target,
                priority="P0",
                rationale="Required metric contract never reached the model context (retrieval miss).",
                action_items=(
                    "Add synonym/alias or BM25/tag enrichment in MetricContractStore.",
                    "Verify Recall@5 improves on failing query before considering model training.",
                ),
                verification_plan={
                    "required_checks": ["metric_rag_recall_at_5", "offline_regression_gate"],
                    "target_task_ids": [task_id],
                    "regression_gate": {"max_regressed": 0},
                },
            )

        if target == "runtime_engineering":
            return FixPlan(
                fix_target=target,
                priority="P0",
                rationale=f"Failure originated in runtime/infrastructure ({failure_sub_type} at {origin_stage}); fix deterministic engineering layer.",
                action_items=(
                    f"Inspect {origin_stage} error handling, JSON repair, retry/timeout, or answer validation.",
                    "Add deterministic offline unit test reproducing this failure mode.",
                ),
                verification_plan={
                    "required_checks": ["pytest_offline_suite", "offline_regression_gate"],
                    "target_task_ids": [task_id],
                    "regression_gate": {"max_regressed": 0},
                },
            )

        if target == "prompt_or_verifier_policy":
            actions = (
                "Add or strengthen deterministic L2/L3 verification check and targeted repair feedback.",
                "Update stage prompt boundary policy only if deterministic verifier cannot resolve it.",
            )
            if failure_sub_type in {"missed_refusal", "over_refusal"}:
                actions = (
                    "Check deterministic coverage/contract refusal guard before LLM generation.",
                    "Calibrate refusal boundary policy and verify precision/recall trade-off on unanswerable slice.",
                )
            elif failure_sub_type == "join_fanout":
                actions = (
                    "Enforce L2 JOIN fanout pre-aggregation check in VerificationPipeline with repair prompt.",
                    "If persistent after L2 repair, add pre-aggregated CTE pairs to targeted SFT/on-policy DPO slice.",
                )
            return FixPlan(
                fix_target=target,
                priority="P1",
                rationale=f"Deterministic policy/verifier can prevent {failure_sub_type} more reliably and cheaply than weight updates.",
                action_items=actions,
                verification_plan={
                    "required_checks": ["verification_pipeline_unit", "offline_regression_gate"],
                    "target_task_ids": [task_id],
                    "target_category": category,
                    "regression_gate": {"max_regressed": 0, "min_net_gain": 1},
                },
            )

        # Default: targeted post-training data (SFT / on-policy DPO with 6 admission gates)
        return FixPlan(
            fix_target=target,
            priority="P1",
            rationale=(
                f"Clean contract and runtime; {failure_sub_type} reflects SQL logic/schema generation gap "
                "suitable for targeted post-training data."
            ),
            action_items=(
                f"Generate contamination-free training samples targeting `{failure_sub_type}` ({category or 'general'}).",
                "Pass all 6 hard gates in `post_training.admission` (including >=50% on-policy ratio for DPO).",
                "Run paired McNemar + Holm-Bonferroni regression gate before promoting adapter.",
            ),
            verification_plan={
                "required_checks": [
                    "admission_6_gates",
                    "paired_mcnemar_holm",
                    "offline_regression_gate",
                ],
                "target_task_ids": [task_id],
                "target_sub_type": failure_sub_type,
                "target_category": category,
                "regression_gate": {"max_regressed": 0, "min_net_gain": 1},
            },
        )
