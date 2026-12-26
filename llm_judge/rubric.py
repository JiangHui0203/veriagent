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


@dataclass(frozen=True)
class RubricSpec:
    """Domain-configurable rubric specification decoupling LLM-Judge from Olist."""

    name: str
    domain_description: str
    dimensions: tuple[Dimension, ...]
    pass_composite: float = 3.5
    min_dimension: int = 2
    question_language_hint: str = ""

    @property
    def by_id(self) -> dict[str, Dimension]:
        return {d.id: d for d in self.dimensions}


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

OLIST_RUBRIC_SPEC = RubricSpec(
    name="olist_sql_v1",
    domain_description="a Brazilian e-commerce database (Olist)",
    dimensions=RUBRIC,
    pass_composite=PASS_COMPOSITE_THRESHOLD,
    min_dimension=PASS_MIN_DIMENSION_SCORE,
    question_language_hint="Chinese",
)

GENERIC_DATA_AGENT_RUBRIC: tuple[Dimension, ...] = (
    Dimension(
        id="analysis_reasoning",
        display_name="Analysis Reasoning",
        display_name_zh="分析思路合理性",
        weight=1.0,
        guidance=(
            "Evaluate whether the agent correctly decomposed the user question into "
            "requested metrics, entity/time/status filters, grouping dimensions, and "
            "detected data gaps or unanswerable requests without inventing metrics."
        ),
        anchors=(
            AnchorPoint(1, "Completely Wrong",
                        "Misidentified metrics or silently applied wrong filters; "
                        "failed to detect an unanswerable question."),
            AnchorPoint(2, "Mostly Wrong",
                        "Identified some metrics correctly but missed critical "
                        "filters or chose the wrong entity/time scope."),
            AnchorPoint(3, "Partially Correct",
                        "Core metric is right but one secondary filter or scope "
                        "constraint is incorrect."),
            AnchorPoint(4, "Mostly Correct",
                        "All metrics and major filters correct; minor ambiguity "
                        "in one boundary condition."),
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
            "(b) correct aggregation grain matching the business entity, "
            "(c) correct timestamp/filter columns from the workspace schema, "
            "(d) JOIN fanout prevention (pre-aggregate before joining one-to-many "
            "detail tables), and (e) exact entity deduplication (DISTINCT) for counts."
        ),
        anchors=(
            AnchorPoint(1, "Broken / Unexecutable",
                        "SQL has syntax errors, references non-existent tables "
                        "or columns, or fails completely."),
            AnchorPoint(2, "Executes but Semantically Wrong",
                        "SQL runs but produces wrong numbers due to grain error, "
                        "JOIN fanout, or wrong filter/time column."),
            AnchorPoint(3, "Mostly Correct with One Flaw",
                        "SQL is correct except for one semantic issue (e.g., "
                        "missing DISTINCT or minor filter omission)."),
            AnchorPoint(4, "Correct with Minor Style Issue",
                        "SQL is semantically correct; minor style redundancy "
                        "that does not alter query results."),
            AnchorPoint(5, "Fully Correct and Clean",
                        "SQL is semantically exact and well-structured across "
                        "grain, aggregation, filters, and joins."),
        ),
    ),
    Dimension(
        id="conclusion_quality",
        display_name="Conclusion Quality",
        display_name_zh="最终结论解释质量（无幻觉）",
        weight=1.0,
        guidance=(
            "Evaluate the final answer text for: (a) exact faithfulness to the "
            "SQL result (zero fabricated numbers), (b) appropriate refusal when data "
            "or metrics are unavailable, (c) clear units and scope caveats, and "
            "(d) no unsupported causal or factual claims."
        ),
        anchors=(
            AnchorPoint(1, "Severe Hallucination",
                        "Final answer fabricates numbers not in the SQL result, "
                        "or fails to refuse an unanswerable question."),
            AnchorPoint(2, "Significant Errors",
                        "Numbers roughly match SQL but have material rounding, "
                        "unit, or partial hallucination errors."),
            AnchorPoint(3, "Acceptable",
                        "Numbers match SQL; minor presentational issues "
                        "(missing units or slightly ambiguous phrasing)."),
            AnchorPoint(4, "Good",
                        "Numbers match SQL; units, scope, and metric names are "
                        "clear; refusal is accurately stated when needed."),
            AnchorPoint(5, "Excellent",
                        "Perfect fidelity to SQL evidence; clear units and scope; "
                        "appropriate refusal; zero unsupported claims."),
        ),
    ),
)

GENERIC_DATA_AGENT_RUBRIC_SPEC = RubricSpec(
    name="generic_data_agent_v1",
    domain_description="a structured relational SQL workspace database",
    dimensions=GENERIC_DATA_AGENT_RUBRIC,
    pass_composite=PASS_COMPOSITE_THRESHOLD,
    min_dimension=PASS_MIN_DIMENSION_SCORE,
    question_language_hint="",
)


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

    def _recompute(self, rubric_spec: Optional[RubricSpec] = None) -> None:
        scores = {
            "analysis_reasoning": self.analysis_reasoning,
            "sql_correctness": self.sql_correctness,
            "conclusion_quality": self.conclusion_quality,
        }
        dims = rubric_spec.dimensions if rubric_spec is not None else RUBRIC
        pass_comp = rubric_spec.pass_composite if rubric_spec is not None else PASS_COMPOSITE_THRESHOLD
        min_dim = rubric_spec.min_dimension if rubric_spec is not None else PASS_MIN_DIMENSION_SCORE
        total_w = sum(d.weight for d in dims if d.id in scores) or 1.0
        self.composite = sum(
            scores[d.id] * d.weight for d in dims if d.id in scores
        ) / total_w
        self.judge_pass = (
            self.composite >= pass_comp
            and min(scores.values()) >= min_dim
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
