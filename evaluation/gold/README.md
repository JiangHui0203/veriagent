# Human Judge Calibration Gold Set Protocol (`evaluation/gold/`)

This directory defines the versioned schema and split isolation contract for human-annotated LLM-Judge calibration sets (`judge_cal_dev.jsonl` and `judge_cal_val.jsonl`).

> **Zero-Fabrication Rule**: Never populate these files with synthetic, LLM-generated, or copied deterministic labels disguised as human ratings. Populate them only with genuine human annotations recorded with explicit `annotator_id` values.

## Split Isolation

- `judge_cal_dev.jsonl`: Used for tuning judge rubric wording, few-shot anchors, and pass/confidence thresholds.
- `judge_cal_val.jsonl`: Held-out split used strictly for final Cohen's $\kappa$, QWK, ECE, and Brier score verification.
- Zero `task_id` overlap between `judge_cal_dev.jsonl` and `judge_cal_val.jsonl` is enforced programmatically by `veriagent.llm_judge.validate_calibration_splits()`.

## Record Schema (JSONL)

Each line must be a valid JSON object passing `veriagent.llm_judge.validate_human_calibration_records()`:

```json
{
  "task_id": "TW01",
  "annotator_id": "annotator_01",
  "gold_pass": true,
  "analysis_reasoning": 5,
  "sql_correctness": 5,
  "conclusion_quality": 4,
  "overall": 5,
  "notes": "Correct half-open time window and pre-aggregated payment join."
}
```

Required fields:
- `task_id` (`str`, non-empty)
- `annotator_id` (`str`, non-empty; `(task_id, annotator_id)` must be unique)
- `gold_pass` (`bool`)

Optional 1–5 integer rating fields:
- `analysis_reasoning` (`int`, `1..5`)
- `sql_correctness` (`int`, `1..5`)
- `conclusion_quality` (`int`, `1..5`)
- `overall` (`int`, `1..5`)
