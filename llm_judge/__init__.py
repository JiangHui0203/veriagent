"""llm_judge: LLM-as-Judge evaluation and calibration module for VeriAgent.

Submodules:
  rubric    – Fine-grained 1-5 rubric definitions (3 dimensions)
  prompts   – CoT-first prompt templates for Pointwise and Pairwise modes
  judge     – Core scoring engine (single call + position-swap calibration)
  agreement – Human/rule alignment metrics (Kappa, EM, binary F1)
  report    – Markdown calibration report generator
"""

from .rubric import Dimension, RubricScore, RUBRIC
from .judge import (
    LLMJudge,
    PairwiseResult,
    PairwiseRound,
    PointwiseResult,
    PositionBiasStats,
    compute_position_bias_stats,
)
from .agreement import AgreementEvaluator, AgreementReport, load_gold_pass_map, load_gold_set
from .report import build_calibration_report

__all__ = [
    "Dimension",
    "RubricScore",
    "RUBRIC",
    "LLMJudge",
    "PointwiseResult",
    "PairwiseResult",
    "PairwiseRound",
    "PositionBiasStats",
    "compute_position_bias_stats",
    "AgreementEvaluator",
    "AgreementReport",
    "load_gold_pass_map",
    "load_gold_set",
    "build_calibration_report",
]
