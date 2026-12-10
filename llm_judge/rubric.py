"""Fine-grained 1-5 Rubric for data-analysis Agent evaluation.

Three dimensions, each scored 1–5:

  D1 – analysis_reasoning   分析思路合理性
       Does the agent correctly understand the question, pick the right
       metrics, apply the right filters, and avoid phantom metrics?

  D2 – sql_correctness       SQL 规范与口径准确性
       Is the SQL syntactically valid, uses the correct grain, correct
       time field, correct aggregation, and avoids JOIN fanout?

  D3 – conclusion_quality    最终结论解释质量（无幻觉）
       Does the final answer match the SQL result, avoid fabricated
       numbers, clearly state units, and correctly refuse when needed?

Composite score = weighted average (weights configurable, default equal).
Pass threshold: composite >= 3.5 AND no dimension < 2.
"""

from __future__ import annotations

from dataclasses import dataclass, field
from typing import Optional


# ---------------------------------------------------------------------------
# Dimension descriptors
# ---------------------------------------------------------------------------

@dataclass(frozen=True)
class AnchorPoint:
    score: int
    label: str
    description: str


@dataclass(frozen=True)
class Dimension:
    id: str
    display_name: str
    display_name_zh: str
    weight: float
    anchors: tuple[AnchorPoint, ...]
    guidance: str = ""

    def anchor_text(self) -> str:
        lines = []
        for a in self.anchors:
            lines.append(f"  {a.score} – {a.label}: {a.description}")
        return "\n".join(lines)


RUBRIC: tuple[Dimension, ...] = (
    Dimension(
        id="analysis_reasoning",
        display_name="Analysis Reasoning",
        display_name_zh="分析思路合理性",
        weight=1.0,
        guidance=(
            "Evaluate whether the agent correctly decomposed the question into "
            "metrics, understood filters (time range, state, payment type, item "
            "count thresholds), and detected when the question is unanswerable. "
            "Do NOT penalise minor phrasings; focus on logical correctness."
        ),
        anchors=(
            AnchorPoint(1, "Completely Wrong",
                        "Misidentified metrics or silently applied wrong filters; "
                        "failed to detect an unanswerable question."),
            AnchorPoint(2, "Mostly Wrong",
                        "Identified some metrics correctly but missed critical "
                        "filters or used a wrong time field."),
            AnchorPoint(3, "Partially Correct",
                        "Core metric is right but one secondary filter or scope "
                        "is incorrect (e.g., forgot delivered filter)."),
            AnchorPoint(4, "Mostly Correct",
                        "All metrics and major filters correct; minor ambiguity "
                        "in one edge case (e.g., inclusive/exclusive boundary)."),
            AnchorPoint(5, "Fully Correct",
                        "All metrics, filters, scope, and unanswerable detection "
                        "are flawless."),
        ),
    ),
    Dimension(
        id="sql_correctness",
        display_name="SQL Correctness",
        display_name_zh="SQL 规范与口径准确性",
        weight=1.0,
        guidance=(
            "Evaluate the generated SQL against: (a) syntactic validity, "
            "(b) correct aggregation grain (e.g., SUM per order before AVG, "
            "not AVG at payment-record level), (c) correct time field "
            "(order_purchase_timestamp vs order_delivered_customer_date), "
            "(d) JOIN fanout risk (must pre-aggregate before joining two "
            "one-to-many tables), (e) correct use of DISTINCT for counts."
        ),
        anchors=(
            AnchorPoint(1, "Broken / Unexecutable",
                        "SQL has syntax errors, references non-existent tables "
                        "or columns, or is completely wrong."),
            AnchorPoint(2, "Executes but Semantically Wrong",
                        "SQL runs but produces wrong numbers due to grain error, "
                        "fanout, or wrong time field."),
            AnchorPoint(3, "Mostly Correct with One Flaw",
                        "SQL is correct except for one semantic issue (e.g., "
                        "forgot DISTINCT, minor filter omission)."),
            AnchorPoint(4, "Correct with Minor Style Issue",
                        "SQL is semantically correct; minor style issues "
                        "(unused CTE, redundant subquery) that don't affect results."),
            AnchorPoint(5, "Fully Correct and Clean",
                        "SQL is both semantically correct and well-structured; "
                        "grain, aggregation, filters, and joins are all right."),
        ),
    ),
    Dimension(
        id="conclusion_quality",
        display_name="Conclusion Quality",
        display_name_zh="最终结论解释质量（无幻觉）",
        weight=1.0,
        guidance=(
            "Evaluate the final answer text for: (a) faithfulness to SQL result "
            "(no fabricated numbers), (b) correct refusal when data is "
            "insufficient, (c) clear units and metric names, (d) absence of "
            "unsupported claims. Penalise heavily for hallucinated numbers."
        ),
        anchors=(
            AnchorPoint(1, "Severe Hallucination",
                        "Final answer contains fabricated numbers not from SQL "
                        "result, or fails to refuse an unanswerable question."),
            AnchorPoint(2, "Significant Errors",
                        "Numbers roughly match SQL but have rounding or unit "
                        "errors; partial hallucination present."),
            AnchorPoint(3, "Acceptable",
                        "Numbers match SQL; minor presentational issues "
                        "(missing units, slightly ambiguous phrasing)."),
            AnchorPoint(4, "Good",
                        "Numbers match SQL; units and metric names clear; "
                        "refusal correctly stated when needed."),
            AnchorPoint(5, "Excellent",
                        "Perfect fidelity to SQL result; clear units; "
                        "appropriate refusal; no unsupported claims."),
        ),
    ),
)

# Map dimension id -> Dimension for fast lookup
RUBRIC_BY_ID: dict[str, Dimension] = {d.id: d for d in RUBRIC}

# Default pass thresholds
PASS_COMPOSITE_THRESHOLD = 3.5
PASS_MIN_DIMENSION_SCORE = 2


# ---------------------------------------------------------------------------
# Score container
# ---------------------------------------------------------------------------

@dataclass
class RubricScore:
    """Scores for one evaluated sample."""
    task_id: str
    # Per-dimension scores (1-5)
    analysis_reasoning: int = 0
    sql_correctness: int = 0
    conclusion_quality: int = 0
    # Filled by judge
    composite: float = 0.0
    judge_pass: bool = False
    cot_reasoning: str = ""
    raw_json: Optional[dict] = field(default=None, repr=False)

    def __post_init__(self) -> None:
        if self.composite == 0.0 and any(
            [self.analysis_reasoning, self.sql_correctness, self.conclusion_quality]
        ):
            self._recompute()

    def _recompute(self) -> None:
        scores = {
            "analysis_reasoning": self.analysis_reasoning,
            "sql_correctness": self.sql_correctness,
            "conclusion_quality": self.conclusion_quality,
        }
        total_w = sum(d.weight for d in RUBRIC)
        self.composite = sum(
            scores[d.id] * d.weight for d in RUBRIC
        ) / total_w
        self.judge_pass = (
            self.composite >= PASS_COMPOSITE_THRESHOLD
            and min(scores.values()) >= PASS_MIN_DIMENSION_SCORE
        )

    def to_dict(self) -> dict:
        return {
            "task_id": self.task_id,
            "analysis_reasoning": self.analysis_reasoning,
            "sql_correctness": self.sql_correctness,
            "conclusion_quality": self.conclusion_quality,
            "composite": round(self.composite, 3),
            "judge_pass": self.judge_pass,
            "cot_reasoning": self.cot_reasoning,
        }
