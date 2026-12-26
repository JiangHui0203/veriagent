"""Turn scored benchmark repeats into ShareGPT instruction and preference rows."""

from __future__ import annotations

import json
import re
from collections import Counter
from decimal import Decimal, InvalidOperation
from pathlib import Path

from veriagent.data_agent.tools.sql_executor import execute_sql
from veriagent.evaluation.benchmark_scoring import result_matches_gold
from veriagent.evaluation.extended_catalog import load_extended_references, load_extended_tasks
from veriagent.post_training.stage_traces import StageDataset, stage_semantics_ok
from veriagent.post_training.preferences import PreferenceDataset, SOURCE_MODELS


def _trace_files(inputs):
    paths = []
    for entry in map(Path, inputs):
        if entry.is_file():
            matches = [entry]
        elif (entry / "trace.jsonl").is_file():
            matches = [entry / "trace.jsonl"]
        else:
            # benchmark_root/model/trace.jsonl. Deeper files are agent events,
            # with a different schema, not scored samples.
            matches = sorted(entry.glob("*/trace.jsonl"))
        if not matches:
            raise FileNotFoundError(f"No benchmark trace.jsonl at {entry}")
        paths.extend(p.resolve() for p in matches)
    return list(dict.fromkeys(paths))


def _records(inputs, trace_format):
    for path in _trace_files(inputs):
        summary_profile = None
        with path.open(encoding="utf-8") as stream:
            for line_no, line in enumerate(stream, 1):
                if not line.strip():
                    continue
                try:
                    row = json.loads(line)
                    if not isinstance(row, dict) or not all(
                        isinstance(row.get(key), str) and row[key].strip()
                        for key in ("task_id", "question", "failure_mode", "agent_status")
                    ) or not all(isinstance(row.get(key), bool) for key in
                                 ("is_answerable", "refusal_triggered", "e2e_pass")):
                        raise ValueError("expected a scored benchmark_runner sample")
                    for key in ("generated_sql", "final_answer_text"):
                        if row.get(key) is not None and not isinstance(row[key], str):
                            raise ValueError(f"invalid {key}")
                    if trace_format == "auto" and "stage_calls" not in row and row.get("agent_mode") == "minimal":
                        # Historical benchmark rows kept the profile only in the model summary.
                        if summary_profile is None:
                            summary = path.with_name("summary.json")
                            metadata = json.loads(summary.read_text(encoding="utf-8")) if (
                                path.name == "trace.jsonl" and summary.is_file()) else {}
                            summary_profile = metadata.get("profile") or ""
                        if row.get("optimization_profile") == "v2" or summary_profile == "v2":
                            raise ValueError("Missing recorded stage_calls; collect fresh minimal/v2 traces "
                                             "or explicitly select --trace-format legacy for historical flat export")
                except ValueError as exc:
                    raise ValueError(f"{path}:{line_no}: {exc}") from exc
                yield row


def _numeric_row(result):
    if not isinstance(result, dict) or not result or result.get("truncated"):
        return None
    if "rows" in result or "columns" in result:
        rows, columns = result.get("rows"), result.get("columns")
        if not (isinstance(rows, list) and len(rows) == 1 and isinstance(rows[0], (list, tuple))
                and isinstance(columns, list) and columns and len(columns) == len(rows[0])):
            return None
        values = rows[0]
    else:
        columns, values = result.keys(), result.values()
    try:
        numbers = {col.casefold(): Decimal(str(value)) for col, value in zip(columns, values)}
    except (AttributeError, InvalidOperation):
        return None
    if len(numbers) == len(columns) and all(n.is_finite() for n in numbers.values()):
        return numbers
    return None


def _verified_pass(row, sql, answer, reference, database, *, stage=False):
    if row["failure_mode"] != "correct":
        return False
    semantics_ok = stage_semantics_ok(row, sql, database) if stage else not row.get("semantic_violations")
    if not semantics_ok:
        return False
    if not row["is_answerable"]:
        return row["agent_status"] == "STOP_WITH_DATA_GAP" and row["refusal_triggered"] and bool(answer)
    if (row["agent_status"] != "SUCCESS" or row["refusal_triggered"] or not sql
            or row.get("exec_ok") is not True or row.get("result_matched") is not True):
        return False
    return _replay_matches(row, sql, reference, database)


def _replay_matches(row, sql, reference, database):
    # The runner stores the result it scored but does not embed its gold SQL.
    # Bind the SQL being exported to that result by replay, also checking the
    # independent gold result when the caller supplied the training catalog.
    expected = _numeric_row(row.get("exec_result"))
    if not expected:
        return False
    execution = execute_sql(sql, max_rows=1, database_path=database)
    observed = _numeric_row(execution.result) if execution.ok else None
    if not observed or observed.keys() != expected.keys():
        return False
    # Replaying the very same SQL only needs float round-off tolerance. Use
    # the benchmark's metric-specific tolerances for the independent oracle.
    if any(abs(observed[k] - v) > max(Decimal("1e-9"), abs(v) * Decimal("1e-12"))
           for k, v in expected.items()):
        return False
    return reference is None or result_matches_gold(observed, reference["gold_result"])


def _verified_period_sql(row, reference, database):
    """A correct SQL stage can precede the runtime's derived-metric alias rejection."""
    sql_ok_legacy_or_v2 = (
        (row["e2e_pass"] and row["failure_mode"] == "correct")
        or (row.get("sql_pass") is True and row["failure_mode"] == "other_error")
    )
    if (not reference or reference.get("template_family") != "period_comparison"
            or not sql_ok_legacy_or_v2 or not row["is_answerable"]
            or row["refusal_triggered"] or row.get("exec_ok") is not True or row.get("result_matched") is not True
            or row["agent_status"] != "FAILED" or row.get("agent_error_type") != "FINAL_ANSWER_MISMATCH"
            or row.get("agent_error") != "SQL columns must use the selected metric IDs as aliases"
            or set(row.get("semantic_violations") or []) != {"METRIC_OUTPUT_MISMATCH"}):
        return False
    gold = reference["gold_result"]
    if not all(re.search(rf"(?<![A-Za-z0-9_]){re.escape(k)}(?![A-Za-z0-9_])", row["question"]) for k in gold):
        return False
    oracle = execute_sql(reference["gold_sql"], max_rows=1, database_path=database)
    return (oracle.ok and result_matches_gold(oracle.result, gold)
            and _replay_matches(row, row["generated_sql"], reference, database))


_MODEL_FAILURES = {"sql_error", "scope_error", "join_error", "field_hallucination",
                   "missed_refusal", "over_refusal"}


def _completion(row, sql, answer):
    if row["refusal_triggered"] and answer:
        return answer
    parts = []
    if sql:
        parts.append(f"```sql\n{sql}\n```")
    if row["e2e_pass"] and row.get("agent_mode") == "tool_calling" and "rag_attribution" not in row:
        # Native non-RAG runs score the query, even if their final free text
        # invents a number. Use the replay-checked tool observation as the answer.
        values = _numeric_row(row["exec_result"])
        answer = "查询结果为 " + "，".join(f"{col} = {value}" for col, value in values.items()) + "。"
    # FAILED summaries can contain runner-generated diagnostics. An erroneous
    # model SQL is usable as a negative even when there was no model answer.
    if answer and row["agent_status"] != "FAILED":
        parts.append(answer)
    return "\n\n".join(parts)


def format_traces(inputs, database, guard, catalog=None, limit=None, trace_format="auto",
                  *, source_paths=(), sft_sources=None, max_negatives=None):
    training = None
    if catalog is not None:
        _, tasks = load_extended_tasks(catalog, database)
        refs = load_extended_references(catalog)
        training = {t["task_id"]: (t, refs[t["task_id"]]) for t in tasks}
    if trace_format not in {"agent_stage", "legacy", "auto"}:
        raise ValueError(f"Unknown trace format: {trace_format}")
    groups, stats = {}, Counter()
    v2 = bool(source_paths) or sft_sources is not None or max_negatives is not None
    roles = set(SOURCE_MODELS.values())
    if isinstance(sft_sources, str):
        sft_sources = sft_sources.split(",")
    selected_sources = {"teacher"} if sft_sources is None else set(sft_sources)
    if not selected_sources or selected_sources - roles or (max_negatives is not None and max_negatives < 1):
        raise ValueError("Invalid SFT sources or negative cap")
    stages = PreferenceDataset(selected_sources, max_negatives or 1) if v2 else StageDataset()
    files = {path: None for path in _trace_files(inputs)}
    for source, entry in source_paths:
        if source not in roles:
            raise ValueError(f"Unknown trace source: {source}")
        for path in _trace_files([entry]):
            if path in files and files[path] not in {None, source}:
                raise ValueError(f"Conflicting trace sources for {path}")
            files[path] = source
    selected_format = None if trace_format == "auto" else trace_format
    for explicit, row in ((role, row) for path, role in files.items() for row in _records([path], trace_format)):
        stats["traces_read"] += 1
        row_format = "agent_stage" if "stage_calls" in row else "legacy"
        selected_format = selected_format or row_format
        if v2 and selected_format != "agent_stage":
            raise ValueError("Source-aware export requires recorded agent_stage traces")
        if trace_format != "legacy" and row_format != selected_format:
            raise ValueError("Stage export needs recorded stage_calls for every trace; "
                             "collect fresh minimal/v2 traces. Use --trace-format legacy for flat export.")
        if selected_format == "agent_stage" and (row.get("agent_mode") != "minimal"
                or row.get("optimization_profile") != "v2" or not isinstance(row["stage_calls"], list)):
            raise ValueError("Expected recorded minimal/v2 stage_calls")
        task_id, question = row["task_id"], row["question"].strip()
        sql = (row.get("generated_sql") or "").strip()
        answer = (row.get("final_answer_text") or "").strip()
        task, ref = training.get(task_id, (None, None)) if training is not None else (None, None)
        # Both sides of a preference pair must pass, including reference SQL
        # and any SQL quoted separately in the final message.
        quoted = re.findall(r"```(?:sql|duckdb)?\s+(.*?)```", answer, flags=re.I | re.S)
        if re.match(r"(select|with)\b", answer, re.I):
            quoted.append(answer)
        if guard.rejects(question, sql, *quoted, ref and ref["gold_sql"], task_id=task_id, response_text=answer):
            continue
        if training is not None and (not task or question != task["question"]
                                     or row["is_answerable"] != task["is_answerable"]):
            stats["catalog_mismatch"] += 1
            continue
        key = (task_id, question, row["is_answerable"])
        selected = stages.tasks if selected_format == "agent_stage" else groups
        if limit is not None and key not in selected and len(selected) >= limit:
            stats["over_task_limit"] += 1
            continue
        if selected_format == "agent_stage":
            passed = row["e2e_pass"] and _verified_pass(row, sql, answer, ref, database, stage=True)
            known_source = SOURCE_MODELS.get(row.get("model"))
            if explicit and known_source and explicit != known_source:
                raise ValueError(f"Trace model {row['model']} contradicts its {explicit} source")
            source = explicit or known_source
            if v2 and source is None:
                raise ValueError(f"Unknown model {row.get('model')!r}; label it with --source-trace ROLE PATH")
            sql_only = v2 and not passed and source == "teacher" and _verified_period_sql(row, ref, database)
            if sql_only:
                stats["independently_verified_period_sql"] += 1
            elif row["e2e_pass"] and not passed:
                stats["unverified_pass"] += 1
            stages.add(key, row, passed, guard, database, ref, source, sql_only=sql_only)
            continue
        if row["e2e_pass"]:
            if not _verified_pass(row, sql, answer, ref, database):
                stats["unverified_pass"] += 1
                continue
            label = "chosen"
        elif row["failure_mode"] in _MODEL_FAILURES:
            label = "rejected"
        else:
            stats["unscored_failure"] += 1
            continue
        completion = _completion(row, sql, answer)
        if not completion:
            stats["empty_response"] += 1
            continue
        bucket = groups.setdefault(key, {"chosen": set(), "rejected": set()})[label]
        if completion in bucket:
            stats["duplicate_response"] += 1
        else:
            bucket.add(completion)
            stats[label] += 1

    if selected_format == "agent_stage":
        return stages.export(stats)
    sft, dpo = [], []
    for (_, question, _), responses in groups.items():
        prompt = {"from": "human", "value": question}
        negatives = sorted(responses["rejected"] - responses["chosen"])
        for text in sorted(responses["chosen"]):
            chosen = {"from": "gpt", "value": text}
            sft.append({"conversations": [prompt, chosen]})
            for negative in negatives:
                dpo.append({"conversations": [prompt], "chosen": chosen,
                            "rejected": {"from": "gpt", "value": negative}})
    return sft, dpo, {**stats, "trace_format": "legacy", "tasks": len(groups), "sft": len(sft), "dpo": len(dpo)}


DATASET_INFO = {
    "sft_train": {"file_name": "sft_train.json", "formatting": "sharegpt",
                  "columns": {"messages": "conversations"}},
    "dpo_train": {"file_name": "dpo_train.json", "formatting": "sharegpt", "ranking": True,
                  "columns": {"messages": "conversations", "chosen": "chosen", "rejected": "rejected"}},
}
