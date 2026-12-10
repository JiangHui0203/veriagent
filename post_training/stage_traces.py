"""Export the actual JSON exchanges of the minimal/v2 runner."""

from __future__ import annotations

import json
import re
from collections import Counter, defaultdict
from pathlib import PurePosixPath

from veriagent.data_agent.db import METRIC_CONTRACT_PATH, PROJECT_DIR
from veriagent.data_agent.llm.schemas import AnalysisSelection, FinalAnswer, SQLGeneration, TableSelection
from veriagent.data_agent.runner.answer_validation import verify_answer_values
from veriagent.data_agent.tools.sql_executor import execute_sql
from veriagent.data_agent.tools.sql_semantic_verifier import verify_sql_semantics
from veriagent.evaluation.benchmark_scoring import result_matches_gold


SCHEMAS = {"analysis": AnalysisSelection, "table_selection": TableSelection, "sql_generation": SQLGeneration,
           "sql_repair": SQLGeneration, "final_answer": FinalAnswer}
CONTEXT_FIELDS = {
    "analysis": {"available_metrics", "available_tables", "boundary_policy"},
    "table_selection": {"resolved_metric_definitions", "available_tables", "previous_needed_tables"},
    "sql_generation": {"resolved_metric_definitions", "relevant_schemas", "requirements"},
    "sql_repair": {"resolved_metric_definitions", "relevant_schemas", "previous_sql", "diagnostic"},
    "final_answer": {"resolved_metric_definitions", "sql_result", "cross_check_result"},
}
ROLES = {"system": "system", "user": "human", "assistant": "gpt"}


def _invalid_constant(text):
    raise ValueError(f"Not a JSON number: {text}")


def _decode_prefix(call, question):
    stage, messages = call.get("stage"), call.get("messages")
    if stage not in SCHEMAS or not isinstance(messages, list):
        raise ValueError("Missing stage or messages")
    if len(messages) < 2 or len(messages) % 2:
        raise ValueError("Expected a system message and a complete generation prefix")
    prefix = []
    for i, msg in enumerate(messages):
        expected = "system" if i == 0 else ("user" if i % 2 else "assistant")
        if (not isinstance(msg, dict) or msg.keys() != {"role", "content"} or msg["role"] != expected
                or not isinstance(msg["content"], str)):
            raise ValueError("Unsupported minimal/v2 message")
        prefix.append((msg["role"], msg["content"]))
    # A retry adds the invalid assistant reply and a user repair instruction.
    # The first user message still contains the complete stage payload.
    payload = json.loads(prefix[1][1])
    if not isinstance(payload, dict) or payload.get("question") != question:
        raise ValueError("Question does not match the stage")
    if not CONTEXT_FIELDS[stage] <= payload.keys() or not isinstance(payload.get("output_schema"), dict):
        raise ValueError("Incomplete stage input")
    return tuple(prefix), payload


def _decode_reply(stage, raw, payload):
    reply = json.loads(raw, parse_constant=_invalid_constant)
    if not isinstance(reply, dict):
        raise ValueError("Expected a JSON object")
    parsed = SCHEMAS[stage].from_dict(reply).to_dict()
    if parsed.keys() != reply.keys() or reply.keys() != payload["output_schema"].keys():
        raise ValueError("Reply does not match the requested output fields")
    return reply


_CONTRACT_SUFFIX = "/" + METRIC_CONTRACT_PATH.relative_to(PROJECT_DIR).as_posix()


def _portable_prefix(prefix, payload, recorded_root):
    roots = {recorded_root} if isinstance(recorded_root, str) else set()
    # Older traces have no checkout metadata. The runtime supplied the
    # contract location even when the checkout directory had a different name.
    for metric in payload.get("resolved_metric_definitions", []):
        path = metric.get("contract_path") if isinstance(metric, dict) else None
        if isinstance(path, str) and path.endswith(_CONTRACT_SUFFIX):
            roots.add(path[:-len(_CONTRACT_SUFFIX)])
    roots = {root.rstrip("/") for root in roots if PurePosixPath(root).is_absolute()} - {""}
    if not roots:
        return prefix
    # Match at path-component boundaries. Do not canonicalize whitespace,
    # JSON field order, file names, URI paths or neighboring checkout names.
    spellings = roots | {json.dumps(root, ensure_ascii=ascii_only)[1:-1]
                         for root in roots for ascii_only in (False, True)}
    alternatives = "|".join(re.escape(root) for root in sorted(spellings, key=len, reverse=True))
    pattern = re.compile(r"(?<![A-Za-z0-9_./~:%+-])(?:" + alternatives + r")(/|(?=$|[\s\"']))")
    return tuple((role, pattern.sub(lambda m: "" if m[1] == "/" else ".", content)) for role, content in prefix)


def _strings(value, field=None):
    if isinstance(value, dict):
        for key, item in value.items():
            yield from _strings(item, key)
    elif isinstance(value, list):
        for item in value:
            yield from _strings(item, field)
    elif isinstance(value, str):
        yield field, value


def _contaminated(guard, question, prefix, reply):
    # Include previous assistant replies and SQL in repair prompts, as well as
    # any retrieved examples. Compare each text separately to retain paraphrase sensitivity.
    fields = set(_strings(reply))
    for _, content in prefix:
        try:
            fields.update(_strings(json.loads(content)))
        except ValueError:
            fields.add((None, content))
    queries = []
    for field, text in fields:
        if field in {"sql", "previous_sql", "gold_sql"} or re.match(r"\s*(select|with)\b", text, re.I):
            queries.append(text)
        queries.extend(re.findall(r"```(?:sql|duckdb)?\s+(.*?)```", text, flags=re.I | re.S))
        # A malformed reply may still contain a complete, quoted SQL field.
        for literal in re.findall(r'"(?:sql|previous_sql|gold_sql)"\s*:\s*("(?:\\.|[^"\\])*")', text):
            try:
                queries.append(json.loads(literal))
            except ValueError:
                continue
    return guard.rejects(question, *queries, context_texts={text for _, text in fields})


def _label(stage, reply, payload, row, passed, database, reference):
    failure = row["failure_mode"]
    if stage == "analysis":
        ids = {item["metric_id"] for item in payload["available_metrics"]}
        unsupported = any(item.strip().upper().startswith("UNSUPPORTED") for item in reply["metrics"])
        supported = set(reply["metrics"]) <= ids
        refusal = unsupported and not reply["needed_tables"]
        if passed:
            if (not row["is_answerable"] and refusal) or (row["is_answerable"] and supported):
                # A later table-selection intervention corrected the original selection.
                if not any(c.get("stage") == "table_selection" for c in row["stage_calls"]):
                    return "chosen"
        elif ((failure == "over_refusal" and row["refusal_triggered"] and refusal)
              or (failure == "missed_refusal" and not row["is_answerable"] and supported)):
            return "rejected"
    elif stage in {"sql_generation", "sql_repair"}:
        if reply["sql"].strip() != (row.get("generated_sql") or "").strip():
            return None
        if passed and row["is_answerable"]:
            return "chosen"
        if failure in {"scope_error", "join_error", "sql_error", "field_hallucination"}:
            replay = execute_sql(reply["sql"], max_rows=1, database_path=database)
            if not replay.ok and row.get("exec_ok") is False:
                return "rejected"
            if (replay.ok and row.get("result_matched") is False and
                    (reference is None or not result_matches_gold(replay.result, reference["gold_result"]))):
                return "rejected"
    elif stage == "final_answer" and payload.get("sql_result") == row.get("exec_result"):
        try:
            verify_answer_values(reply, payload["sql_result"], payload["resolved_metric_definitions"])
        except ValueError:
            if row.get("agent_error_type") == "FINAL_ANSWER_MISMATCH":
                return "rejected"
        else:
            if passed and row["is_answerable"]:
                return "chosen"
    elif stage == "table_selection" and passed and row["is_answerable"]:
        return "chosen"
    return None


def _messages(prefix):
    return [{"from": ROLES[role], "value": content} for role, content in prefix]


def stage_semantics_ok(row, sql, database):
    repairs = [c for c in row["stage_calls"] if isinstance(c, dict) and c.get("stage") == "sql_repair"
               and c.get("accepted") is True]
    if not repairs:
        return not row.get("semantic_violations")
    # The runner's shadow verifier saw the initial SQL. Verify the actual
    # replacement against the contracts seen at repair time and the live DB.
    try:
        call = repairs[-1]
        _, payload = _decode_prefix(call, row["question"])
        reply = _decode_reply(call["stage"], call["raw_reply"], payload)
        if reply["sql"].strip() != sql or not payload["previous_sql"]:
            return False
        checked = verify_sql_semantics(row["question"], sql, payload["resolved_metric_definitions"],
                                       payload["relevant_schemas"], database)
        # As for an unrepaired query, reject violations. A documented coverage
        # warning can coexist with a matching independent DuckDB oracle.
        return not checked.violations and all(w["code"] != "VERIFIER_UNSUPPORTED_OR_ERROR" for w in checked.warnings)
    except (ValueError, TypeError, KeyError, AttributeError):
        return False


class StageDataset:
    def __init__(self):
        self.tasks = set()
        self.sft_targets = {}
        self.groups = defaultdict(lambda: {"chosen": {}, "rejected": {}})
        self.stats = Counter()
        self.by_stage = defaultdict(Counter)

    def repaired_inputs(self, calls, row, database):
        return {}

    def add(self, task_key, row, passed, guard, database, reference, source=None, *, sql_only=False):
        self.tasks.add(task_key)
        calls = row["stage_calls"]
        if not calls:
            self.stats["no_model_calls"] += 1
        self.stats["stage_calls"] += len(calls)
        failures = self.repaired_inputs(calls, row, database)
        interrupted = row.get("agent_error_type") in {"LLM_API_ERROR", "MODEL_REQUEST_BUDGET_EXHAUSTED"}
        if interrupted:
            self.stats["unscored_failure"] += 1
            if not failures:
                return
        for index, call in enumerate(calls):
            # A later interrupted request supplies no label. The preceding SQL
            # can still have an independent execution diagnostic and failed replay.
            if interrupted and index not in failures:
                continue
            if not isinstance(call, dict):
                self.stats["invalid_stage"] += 1
                continue
            accepted, raw = call.get("accepted"), call.get("raw_reply")
            if accepted is not True:
                self.stats["unaccepted_call"] += 1
            if type(accepted) is not bool or not isinstance(raw, str) or not raw.strip():
                continue
            stage = call.get("stage")
            if sql_only and (stage not in {"sql_generation", "sql_repair"} or not accepted):
                self.stats["excluded_non_sql_stage"] += 1
                continue
            try:
                prefix, payload = _decode_prefix(call, row["question"])
            except (ValueError, KeyError, TypeError, AttributeError):
                self.stats["invalid_stage"] += 1
                continue
            try:
                reply = _decode_reply(stage, raw, payload)
            except (ValueError, KeyError, TypeError, AttributeError):
                if accepted:
                    self.stats["invalid_stage"] += 1
                    continue
                # A real invalid reply is eligible only against an independent
                # chosen answer to this original prefix, never its repair prompt.
                reply, label = raw, "rejected"
            else:
                if not accepted:
                    continue
                try:
                    if stage == "sql_generation" and failures.get(index) == reply["sql"].strip():
                        label = "rejected"
                        self.stats["initial_failed_sql"] += 1
                    elif interrupted:
                        label = None
                    else:
                        label = _label(stage, reply, payload, row, passed or sql_only, database, reference)
                except (ValueError, KeyError, TypeError, AttributeError):
                    self.stats["invalid_stage"] += 1
                    continue
            if not label:
                self.stats["unattributed_call"] += 1
                continue
            if _contaminated(guard, row["question"], prefix, reply):
                self.stats["contaminated_stage"] += 1
                continue
            signature = json.dumps(reply, sort_keys=True, ensure_ascii=False)
            portable = _portable_prefix(prefix, payload, row.get("project_root"))
            self.record(task_key, stage, prefix, portable, signature, raw, label, source)

    def record(self, task_key, stage, prefix, portable, signature, raw, label, source):
        if label == "chosen":
            self.sft_targets.setdefault((task_key, stage, prefix, signature), raw)
        bucket = self.groups[task_key, stage, portable][label]
        if signature in bucket:
            self.stats["duplicate_response"] += 1
            return
        bucket[signature] = (prefix, raw)
        self.by_stage[stage][label] += 1

    def export(self, stats):
        sft, dpo = [], []
        for (_, stage, prefix, _), raw in self.sft_targets.items():
            sft.append({"conversations": [*_messages(prefix), {"from": "gpt", "value": raw}]})
            self.by_stage[stage]["sft"] += 1
        for (_, stage, portable), sides in self.groups.items():
            negatives = sides["rejected"].keys() - sides["chosen"].keys()
            for prefix, raw in sides["chosen"].values():
                chosen = {"from": "gpt", "value": raw}
                for key in sorted(negatives):
                    negative_prefix, negative = sides["rejected"][key]
                    shared = _messages(prefix if prefix == negative_prefix else portable)
                    dpo.append({"conversations": shared, "chosen": chosen,
                                "rejected": {"from": "gpt", "value": negative}})
                    self.by_stage[stage]["dpo"] += 1
        return sft, dpo, {**stats, **self.stats, "trace_format": "agent_stage", "by_stage": dict(self.by_stage),
                          "tasks": len(self.tasks), "sft": len(sft), "dpo": len(dpo)}
