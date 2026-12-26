"""CoT-first prompt templates for Pointwise and Pairwise Judge modes.

Protocol (enforced by prompt):
  1. Judge outputs free-form Chain-of-Thought reasoning.
  2. Judge outputs a structured JSON block (between ```json ... ```) .
  3. Parser extracts JSON; CoT is preserved for calibration analysis.

Pointwise JSON schema:
  {
    "analysis_reasoning": <int 1-5>,
    "sql_correctness":    <int 1-5>,
    "conclusion_quality": <int 1-5>,
    "brief_verdict":      "<one-sentence summary>"
  }

Pairwise JSON schema:
  {
    "winner": "A" | "B" | "tie",
    "margin": "clear" | "slight" | "negligible",
    "brief_verdict": "<one-sentence summary>"
  }
"""

from __future__ import annotations

import json
from typing import Any, Optional

from .rubric import RUBRIC, RubricSpec

# ---------------------------------------------------------------------------
# System message (shared across both modes)
# ---------------------------------------------------------------------------

JUDGE_SYSTEM_MESSAGE = """\
You are an expert evaluator for data-analysis AI agents that answer business \
questions using SQL on a Brazilian e-commerce database (Olist). \
Your job is to judge agent responses fairly and rigorously.

Evaluation principles:
- Always reason step-by-step BEFORE giving scores.
- Be strict about SQL grain errors, JOIN fanout, and time-field misuse.
- Be strict about hallucinated numbers that do not come from SQL results.
- Reward correct safe refusals for unanswerable questions.
- Do NOT be lenient just because the final number "looks reasonable".
- Output your Chain-of-Thought reasoning first, then a JSON block.
"""


def build_system_message(rubric_spec: Optional[RubricSpec] = None) -> str:
    """Return the system prompt for a domain-specific or generic RubricSpec."""
    if rubric_spec is None:
        return JUDGE_SYSTEM_MESSAGE
    return (
        f"You are an expert evaluator for data-analysis AI agents that answer analytical "
        f"questions using SQL on {rubric_spec.domain_description}. "
        "Your job is to judge agent responses fairly and rigorously.\n\n"
        "Evaluation principles:\n"
        "- Always reason step-by-step BEFORE giving scores.\n"
        "- Be strict about SQL grain errors, JOIN fanout, and time-field misuse.\n"
        "- Be strict about hallucinated numbers that do not come from SQL results.\n"
        "- Reward correct safe refusals for unanswerable questions.\n"
        '- Do NOT be lenient just because the final number "looks reasonable".\n'
        "- Output your Chain-of-Thought reasoning first, then a JSON block.\n"
    )


# ---------------------------------------------------------------------------
# Rubric anchor block (injected into both prompt types)
# ---------------------------------------------------------------------------

def _rubric_block(rubric_spec: Optional[RubricSpec] = None) -> str:
    dims = rubric_spec.dimensions if rubric_spec is not None else RUBRIC
    lines = ["## Scoring Rubric\n"]
    for dim in dims:
        lines.append(f"### {dim.display_name} ({dim.display_name_zh})")
        lines.append(dim.guidance)
        lines.append(dim.anchor_text())
        lines.append("")
    return "\n".join(lines)


# ---------------------------------------------------------------------------
# Pointwise prompt
# ---------------------------------------------------------------------------

def pointwise_messages(
    *,
    question: str,
    generated_sql: Optional[str],
    exec_status: str,          # "success" | "error" | "not_attempted"
    exec_error: Optional[str],
    exec_result_preview: Optional[str],  # e.g. "order_count=142, payment_value=58321.00"
    final_answer_text: Optional[str],
    is_answerable: bool,
    gold_result_preview: Optional[str] = None,  # Optional: for calibration mode
    extra_context: Optional[dict] = None,
    rubric_spec: Optional[RubricSpec] = None,
    include_confidence: bool = False,
) -> list[dict[str, str]]:
    """Build messages list for a single Pointwise judge call."""
    lang_hint = (
        f" ({rubric_spec.question_language_hint})"
        if rubric_spec is not None and rubric_spec.question_language_hint
        else (" (Chinese)" if rubric_spec is None else "")
    )
    payload_lines = [
        "## Task",
        f"**User question**{lang_hint}: {question}",
        f"**Is question answerable with available data?** {'Yes' if is_answerable else 'No'}",
        "",
        "## Agent Response to Evaluate",
        f"**Generated SQL**:",
        "```sql",
        (generated_sql or "(no SQL generated)").strip(),
        "```",
        "",
        f"**SQL execution status**: {exec_status}",
    ]
    if exec_error:
        payload_lines += [f"**SQL execution error**: {exec_error}", ""]
    if exec_result_preview:
        payload_lines += [f"**SQL result (preview)**: {exec_result_preview}", ""]
    if final_answer_text:
        payload_lines += [
            "**Agent final answer**:",
            final_answer_text.strip(),
            "",
        ]
    else:
        payload_lines += ["**Agent final answer**: (none)", ""]
    if gold_result_preview:
        payload_lines += [
            f"**Gold reference result** (for calibration only): {gold_result_preview}",
            "",
        ]
    if extra_context:
        payload_lines += [
            "**Additional context**:",
            json.dumps(extra_context, ensure_ascii=False, indent=2),
            "",
        ]

    schema_obj: dict[str, Any] = {
        "analysis_reasoning": "<int 1-5>",
        "sql_correctness": "<int 1-5>",
        "conclusion_quality": "<int 1-5>",
        "brief_verdict": "<one sentence>",
    }
    if include_confidence:
        schema_obj["confidence"] = "<float 0.0-1.0 calibrated confidence in your pass/fail judgement>"

    payload_lines += [
        _rubric_block(rubric_spec),
        "## Your Task",
        "1. Write your step-by-step Chain-of-Thought reasoning, covering each of the "
        "   three rubric dimensions. Be specific: quote relevant SQL clauses or answer "
        "   text to support your judgement.",
        "2. After your reasoning, output a JSON block in this exact format:",
        "```json",
        json.dumps(schema_obj, ensure_ascii=False),
        "```",
        "Replace the placeholder strings with actual integer scores (1–5) and your verdict.",
    ]

    user_content = "\n".join(payload_lines)
    return [
        {"role": "system", "content": build_system_message(rubric_spec)},
        {"role": "user", "content": user_content},
    ]


# ---------------------------------------------------------------------------
# Pairwise prompt
# ---------------------------------------------------------------------------

def pairwise_messages(
    *,
    question: str,
    is_answerable: bool,
    response_a: dict[str, Any],   # {sql, exec_status, exec_error, exec_result_preview, final_answer}
    response_b: dict[str, Any],
    gold_result_preview: Optional[str] = None,
    label_a: str = "A",
    label_b: str = "B",
    rubric_spec: Optional[RubricSpec] = None,
) -> list[dict[str, str]]:
    """Build messages list for a single Pairwise judge call.

    label_a / label_b can be swapped by the caller for position-bias experiments.
    """

    def _fmt_response(label: str, r: dict) -> list[str]:
        lines = [f"### Response {label}"]
        lines += ["**SQL**:", "```sql", (r.get("sql") or "(none)").strip(), "```", ""]
        lines.append(f"**Execution**: {r.get('exec_status', 'unknown')}")
        if r.get("exec_error"):
            lines.append(f"**Error**: {r['exec_error']}")
        if r.get("exec_result_preview"):
            lines.append(f"**Result**: {r['exec_result_preview']}")
        if r.get("final_answer"):
            lines += ["**Final answer**:", r["final_answer"].strip()]
        return lines

    lang_hint = (
        f" ({rubric_spec.question_language_hint})"
        if rubric_spec is not None and rubric_spec.question_language_hint
        else (" (Chinese)" if rubric_spec is None else "")
    )
    payload_lines = [
        "## Task",
        f"**User question**{lang_hint}: {question}",
        f"**Is question answerable?** {'Yes' if is_answerable else 'No'}",
        "",
        "## Two Agent Responses to Compare",
        "",
    ]
    payload_lines += _fmt_response(label_a, response_a)
    payload_lines += [""]
    payload_lines += _fmt_response(label_b, response_b)
    payload_lines += [""]

    if gold_result_preview:
        payload_lines += [
            f"**Gold reference result** (for calibration only): {gold_result_preview}",
            "",
        ]

    payload_lines += [
        _rubric_block(rubric_spec),
        "## Your Task",
        f"Compare Response {label_a} and Response {label_b} holistically across all three "
        "rubric dimensions.",
        "",
        "1. Write your step-by-step Chain-of-Thought reasoning. For each dimension, "
        "   explain which response is better and why, citing specific SQL clauses or "
        "   answer text.",
        "2. After your reasoning, output a JSON block in this exact format:",
        "```json",
        json.dumps({
            "winner": f"<{label_a} | {label_b} | tie>",
            "margin": "<clear | slight | negligible>",
            "brief_verdict": "<one sentence explaining the decisive factor>",
        }, ensure_ascii=False),
        "```",
        "Replace the placeholder strings with your actual judgement.",
        f'Note: "winner" must be exactly "{label_a}", "{label_b}", or "tie".',
    ]

    user_content = "\n".join(payload_lines)
    return [
        {"role": "system", "content": build_system_message(rubric_spec)},
        {"role": "user", "content": user_content},
    ]
