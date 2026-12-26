"""llm_judge: LLM-as-Judge evaluation and calibration module for VeriAgent.

Submodules:
  rubric      – Fine-grained 1-5 rubric definitions & domain-agnostic RubricSpec
  prompts     – CoT-first prompt templates for Pointwise and Pairwise modes
  judge       – Core scoring engine (public LLMClient.generate_text + position-swap calibration)
  agreement   – Human/rule alignment metrics (Kappa, EM, binary F1)
  calibration – Confidence calibration (ECE, Brier, reliability bins) & 4-state decision engine
  report      – Markdown calibration report generator
"""

from .agreement import AgreementEvaluator, AgreementReport, load_gold_pass_map, load_gold_set
from .calibration import (
    ABSTAIN,
    AUTO_FAIL,
    AUTO_PASS,
    DECISION_STATES,
    ESCALATE_HUMAN,
    SECOND_JUDGE,
    DecisionOutcome,
    EvaluationDecisionEngine,
    brier_score,
    compute_judge_calibration,
    expected_calibration_error,
    judge_verdict_confidence,
    validate_calibration_splits,
    validate_human_calibration_records,
)
from .judge import (
    LLMJudge,
    PairwiseResult,
    PairwiseRound,
    PointwiseResult,
    PositionBiasStats,
    compute_position_bias_stats,
)
from .report import build_calibration_report
from .rubric import (
    GENERIC_DATA_AGENT_RUBRIC,
    GENERIC_DATA_AGENT_RUBRIC_SPEC,
    OLIST_RUBRIC_SPEC,
    RUBRIC,
    Dimension,
    RubricScore,
    RubricSpec,
)

__all__ = [
    "ABSTAIN",
    "AUTO_FAIL",
    "AUTO_PASS",
    "AgreementEvaluator",
    "AgreementReport",
    "DECISION_STATES",
    "DecisionOutcome",
    "Dimension",
    "ESCALATE_HUMAN",
    "EvaluationDecisionEngine",
    "GENERIC_DATA_AGENT_RUBRIC",
    "GENERIC_DATA_AGENT_RUBRIC_SPEC",
    "LLMJudge",
    "OLIST_RUBRIC_SPEC",
    "PairwiseResult",
    "PairwiseRound",
    "PointwiseResult",
    "PositionBiasStats",
    "RUBRIC",
    "RubricScore",
    "RubricSpec",
    "SECOND_JUDGE",
    "brier_score",
    "build_calibration_report",
    "compute_judge_calibration",
    "compute_position_bias_stats",
    "expected_calibration_error",
    "judge_verdict_confidence",
    "load_gold_pass_map",
    "load_gold_set",
    "validate_calibration_splits",
    "validate_human_calibration_records",
]
