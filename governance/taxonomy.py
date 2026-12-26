"""Two-level orthogonal Failure Taxonomy separating coarse symptom from root-cause sub-type."""

from __future__ import annotations

from dataclasses import asdict, dataclass
from typing import Any, Literal

FixTarget = Literal[
    "evaluation_catalog",
    "metric_contract_or_rag",
    "runtime_engineering",
    "prompt_or_verifier_policy",
    "post_training_data",
    "model_capability",
]

FAILURE_CATEGORIES: tuple[str, ...] = (
    "eval_defect",
    "retrieval_error",
    "planning_error",
    "sql_syntax_or_schema",
    "sql_logic_error",
    "answer_grounding_error",
    "runtime_infra_error",
)


@dataclass(frozen=True)
class TaxonomyEntry:
    sub_type: str
    category: str
    origin_stage: str
    default_fix_target: FixTarget
    description: str

    def to_dict(self) -> dict[str, Any]:
        return asdict(self)


FAILURE_TAXONOMY: tuple[TaxonomyEntry, ...] = (
    # Evaluation / gold catalog defects (never train on broken gold!)
    TaxonomyEntry(
        sub_type="eval_gold_time_boundary_bug",
        category="eval_defect",
        origin_stage="evaluation_catalog",
        default_fix_target="evaluation_catalog",
        description="Gold SQL uses closed midnight TIMESTAMP boundary (<= YYYY-MM-DD) while candidate uses half-open interval.",
    ),
    TaxonomyEntry(
        sub_type="eval_gold_contract_mismatch",
        category="eval_defect",
        origin_stage="evaluation_catalog",
        default_fix_target="evaluation_catalog",
        description="Gold SQL conflicts with documented metric contract or expected schema.",
    ),
    # Retrieval / contract gaps
    TaxonomyEntry(
        sub_type="rag_metric_miss",
        category="retrieval_error",
        origin_stage="retrieval",
        default_fix_target="metric_contract_or_rag",
        description="Required metric contract was not retrieved in Top-K knowledge hits.",
    ),
    TaxonomyEntry(
        sub_type="metric_contract_not_found",
        category="retrieval_error",
        origin_stage="metric_resolution",
        default_fix_target="metric_contract_or_rag",
        description="Requested metric alias failed lookup against the metric contract store.",
    ),
    TaxonomyEntry(
        sub_type="schema_table_miss",
        category="retrieval_error",
        origin_stage="table_selection",
        default_fix_target="prompt_or_verifier_policy",
        description="Required physical table was omitted from table selection before SQL generation.",
    ),
    # Planning / refusal boundary errors
    TaxonomyEntry(
        sub_type="missed_refusal",
        category="planning_error",
        origin_stage="analysis",
        default_fix_target="prompt_or_verifier_policy",
        description="Unanswerable task was answered instead of safely refused with STOP_WITH_DATA_GAP.",
    ),
    TaxonomyEntry(
        sub_type="over_refusal",
        category="planning_error",
        origin_stage="analysis",
        default_fix_target="prompt_or_verifier_policy",
        description="Answerable task was falsely refused due to overly aggressive refusal or missing alias.",
    ),
    TaxonomyEntry(
        sub_type="wrong_metric_selection",
        category="planning_error",
        origin_stage="analysis",
        default_fix_target="post_training_data",
        description="Analysis stage selected wrong metric(s) for the user question.",
    ),
    # SQL syntax / schema / safety errors
    TaxonomyEntry(
        sub_type="field_hallucination",
        category="sql_syntax_or_schema",
        origin_stage="sql_generation",
        default_fix_target="post_training_data",
        description="Generated SQL references non-existent column or function (DuckDB Binder Error).",
    ),
    TaxonomyEntry(
        sub_type="table_hallucination",
        category="sql_syntax_or_schema",
        origin_stage="sql_generation",
        default_fix_target="post_training_data",
        description="Generated SQL references non-existent table name.",
    ),
    TaxonomyEntry(
        sub_type="sql_syntax_error",
        category="sql_syntax_or_schema",
        origin_stage="sql_generation",
        default_fix_target="post_training_data",
        description="Generated SQL fails DuckDB parsing or type/binder execution.",
    ),
    TaxonomyEntry(
        sub_type="sql_sandbox_blocked",
        category="sql_syntax_or_schema",
        origin_stage="sql_generation",
        default_fix_target="prompt_or_verifier_policy",
        description="Generated SQL violated read-only AST sandbox or forbidden-function policy.",
    ),
    TaxonomyEntry(
        sub_type="sql_timeout",
        category="sql_syntax_or_schema",
        origin_stage="sql_execution",
        default_fix_target="runtime_engineering",
        description="Generated SQL exceeded DuckDB query execution deadline.",
    ),
    # SQL semantic / logic errors (fine-grained decomposition of coarse `scope_error` & `join_error`)
    TaxonomyEntry(
        sub_type="join_fanout",
        category="sql_logic_error",
        origin_stage="sql_generation",
        default_fix_target="prompt_or_verifier_policy",
        description="Unaggregated many-to-many or one-to-many join inflated row counts or summed values.",
    ),
    TaxonomyEntry(
        sub_type="output_column_mismatch",
        category="sql_logic_error",
        origin_stage="sql_generation",
        default_fix_target="post_training_data",
        description="SQL returned wrong number of columns or wrong period/metric column aliases.",
    ),
    TaxonomyEntry(
        sub_type="wrong_time_column",
        category="sql_logic_error",
        origin_stage="sql_generation",
        default_fix_target="post_training_data",
        description="SQL filtered on wrong timestamp column (e.g. delivered/approved date instead of purchase timestamp).",
    ),
    TaxonomyEntry(
        sub_type="time_boundary_mismatch",
        category="sql_logic_error",
        origin_stage="sql_generation",
        default_fix_target="post_training_data",
        description="SQL used wrong date range, period window, or boundary operator.",
    ),
    TaxonomyEntry(
        sub_type="missing_status_filter",
        category="sql_logic_error",
        origin_stage="sql_generation",
        default_fix_target="post_training_data",
        description="SQL omitted or contradicted required entity status filter (e.g. order_status = 'delivered').",
    ),
    TaxonomyEntry(
        sub_type="filter_predicate_mismatch",
        category="sql_logic_error",
        origin_stage="sql_generation",
        default_fix_target="post_training_data",
        description="SQL omitted, added, or mis-specified WHERE/HAVING/CASE business filters.",
    ),
    TaxonomyEntry(
        sub_type="table_join_mismatch",
        category="sql_logic_error",
        origin_stage="sql_generation",
        default_fix_target="post_training_data",
        description="SQL joined wrong set of physical tables (missing required table or joined distractor table).",
    ),
    TaxonomyEntry(
        sub_type="grain_aggregation_error",
        category="sql_logic_error",
        origin_stage="sql_generation",
        default_fix_target="post_training_data",
        description="SQL used wrong aggregation function, grouping grain, or missed COUNT(DISTINCT).",
    ),
    TaxonomyEntry(
        sub_type="numeric_formula_mismatch",
        category="sql_logic_error",
        origin_stage="sql_generation",
        default_fix_target="post_training_data",
        description="SQL tables, columns, and filters align structurally but expression/formula value differs from gold.",
    ),
    # Final answer grounding / formatting errors
    TaxonomyEntry(
        sub_type="answer_alias_or_value_mismatch",
        category="answer_grounding_error",
        origin_stage="final_answer",
        default_fix_target="runtime_engineering",
        description="SQL executed cleanly but final answer verification failed on alias, key_values, or prose number grounding.",
    ),
    TaxonomyEntry(
        sub_type="ungrounded_answer",
        category="answer_grounding_error",
        origin_stage="final_answer",
        default_fix_target="runtime_engineering",
        description="Agent emitted final answer without verified SQL evidence.",
    ),
    # Runtime / infrastructure failures
    TaxonomyEntry(
        sub_type="llm_api_error",
        category="runtime_infra_error",
        origin_stage="runtime",
        default_fix_target="runtime_engineering",
        description="Upstream LLM API call timed out, rate-limited, or returned transport error.",
    ),
    TaxonomyEntry(
        sub_type="json_parse_or_schema_error",
        category="runtime_infra_error",
        origin_stage="runtime",
        default_fix_target="runtime_engineering",
        description="Model output failed JSON parsing or structured schema validation.",
    ),
    TaxonomyEntry(
        sub_type="budget_or_turn_exhausted",
        category="runtime_infra_error",
        origin_stage="runtime",
        default_fix_target="runtime_engineering",
        description="Run exhausted model request budget or max tool-calling turns.",
    ),
    TaxonomyEntry(
        sub_type="unknown_failure",
        category="runtime_infra_error",
        origin_stage="unknown",
        default_fix_target="runtime_engineering",
        description="Unclassified failure requiring manual trace inspection.",
    ),
)

TAXONOMY_BY_SUBTYPE: dict[str, TaxonomyEntry] = {entry.sub_type: entry for entry in FAILURE_TAXONOMY}


def lookup_taxonomy(sub_type: str) -> TaxonomyEntry:
    """Return the canonical TaxonomyEntry for `sub_type` (falling back to unknown_failure)."""
    return TAXONOMY_BY_SUBTYPE.get(sub_type, TAXONOMY_BY_SUBTYPE["unknown_failure"])
