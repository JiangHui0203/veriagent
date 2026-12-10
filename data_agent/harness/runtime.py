"""Independent v3 sampling stages. Frozen tasks supply only the question."""
from __future__ import annotations

import json
import re
from dataclasses import dataclass
from datetime import date

from sqlglot import exp

from ..llm.client import LLMClient
from ..llm.prompts import analysis_messages, final_answer_messages, sql_generation_messages, sql_repair_messages
from ..llm.schemas import AnalysisSelection, FinalAnswer, SQLGeneration
from ..runner.answer_validation import verify_answer_values
from ..tools.metric_search import METRICS, search_metric_definition
from .audit_receipt import ERRORS, visible_query
from .database import parse_query

WINDOW = 8192


def completion_budget(messages, count_tokens, *, window=WINDOW, maximum=2048):
    available = window - count_tokens(messages) - 32
    if available < 1:
        raise ValueError("Prompt exceeds service context after reserving template margin")
    return min(maximum, available)


def conservative_tokens(messages):
    # Upper bound for byte-level BPE plus this two-message chat template.
    return 128 + sum(len(m["content"].encode("utf-8")) + 32 for m in messages)


def local_counter(path):
    from jinja2.sandbox import ImmutableSandboxedEnvironment
    from tokenizers import Tokenizer
    from pathlib import Path

    path = Path(path)
    tok = Tokenizer.from_file(str(path / "tokenizer.json"))
    tok.no_truncation()
    tok.no_padding()
    jinja = path / "chat_template.jinja"
    template = jinja.read_text() if jinja.exists() else json.loads((path / "tokenizer_config.json").read_text())["chat_template"]
    chat = ImmutableSandboxedEnvironment(trim_blocks=True, lstrip_blocks=True).from_string(template)
    def count(messages):
        rendered = chat.render(messages=messages, enable_thinking=False, add_generation_prompt=True)
        return len(tok.encode(rendered, add_special_tokens=False).ids)
    return count


class BudgetClient(LLMClient):
    def __init__(self, config, count_tokens=conservative_tokens, transport=None):
        super().__init__(config, transport)
        self.count_tokens = count_tokens

    def _request(self, messages):
        budget = completion_budget(messages, self.count_tokens, maximum=self.config.max_tokens)
        return self._chat_completion(messages, response_format={"type": "json_object"}, max_tokens=budget)


def set_payload(messages, update):
    payload = json.loads(messages[-1]["content"])
    update(payload)
    return [*messages[:-1], {**messages[-1], "content": json.dumps(payload, ensure_ascii=False)}]


@dataclass(frozen=True)
class V3Analysis(AnalysisSelection):
    target_columns: list[str]

    @classmethod
    def from_dict(cls, data):
        base = AnalysisSelection.from_dict(data)
        targets = data.get("target_columns", [])
        if (not isinstance(targets, list) or len(targets) > 128 or
                any(not isinstance(v, str) or not v.isidentifier() for v in targets) or
                len(set(t.casefold() for t in targets)) != len(targets)):
            raise ValueError("target_columns must contain unique SQL output names")
        return cls(**base.to_dict(), target_columns=targets)


def column_hints(query, db):
    hints = {"tables": db.schema, "ctes": {}}
    try:
        tree = parse_query(query)
    except ERRORS:
        return hints
    for cte in tree.find_all(exp.CTE):
        try:
            block = visible_query(cte.this, cte.this.copy())
            description = db._query("DESCRIBE " + block)
            names = [v[0] for v in description["rows"]]
            aliases = cte.alias_column_names
            hints["ctes"][cte.alias] = [*aliases, *names[len(aliases):]]
        except ERRORS:
            continue  # Only cite output columns that DuckDB could bind.
    return hints


def target_prompt(messages, target_columns, *, hints=None):
    def update(payload):
        payload["target_columns"] = target_columns
        payload["requirements"] = [r for r in payload["requirements"] if
                                   "column per selected metric" not in r and "exact metric_id column aliases" not in r]
        payload["requirements"].append("Return one aggregate row with exactly the target_columns aliases.")
        if hints is not None:
            payload["legal_columns"] = hints
    return set_payload(messages, update)


def final_prompt(question, metrics, result, targets, count_tokens):
    # Drop complete rows, retaining valid JSON, the column contract and original row count.
    rows = result["rows"]
    size = min(8, len(rows))
    while True:
        preview = {**result, "rows": rows[:size], "truncated": size < len(rows)}
        messages = set_payload(final_answer_messages(question, metrics, preview),
                               lambda p: p.update(target_columns=targets))
        if count_tokens(messages) + 32 + 256 <= WINDOW:
            return messages
        if not size:
            raise ValueError("Final-answer contract alone exceeds context")
        size //= 2


def coverage_gap(question, db):
    # The benchmark contracts share one purchase-time basis. Only use a unique basis.
    fields = {m["time_field"] for m in METRICS.values()}
    ranges = [(k, v) for k, v in db.coverage().items() if k.split(".")[-1] in fields and
              isinstance(v, list) and all(v)]
    dates = re.findall(r"(?<!\d)(\d{4}-\d{2}-\d{2})(?!\d)", question)
    if len(ranges) != 1 or len(dates) < 2:
        return None
    try:
        start, end = min(date.fromisoformat(v) for v in dates), max(date.fromisoformat(v) for v in dates)
    except ValueError:
        return None
    field, extent = ranges[0]
    if end.isoformat() < extent[0][:10] or start.isoformat() > extent[1][:10]:
        return {"kind": "outside_coverage", "field": field, "requested": [str(start), str(end)], "observed": extent}
    return None


def refusal_evidence(question, selected, db):
    """Require a missing catalog object/contract anchored in the actual question."""
    schema = {s.casefold() for t, cols in db.schema.items() for s in (t, *cols)}
    names = re.findall(r"[A-Za-z][A-Za-z_0-9]*", selected)
    missing = sorted({n for n in names if n.casefold() in question.casefold()
                      and n.casefold() not in schema and n.casefold() not in METRICS
                      and ("_" in n or n.isupper() and len(n) >= 3)})
    if missing:
        return {"kind": "missing_identifier", "requested": missing, "available_columns": db.schema,
                "available_metrics": sorted(METRICS)}
    term = selected.removeprefix("UNSUPPORTED:").strip()
    if term and term in question and not search_metric_definition(term).ok:
        return {"kind": "missing_metric_contract", "requested": term, "available_metrics": sorted(METRICS)}
    return None


class SampleRunner:
    def __init__(self, db, client):
        self.db = db
        self.client = client

    def sample(self, question, number, handoff=None):
        c = {"sample": number, "sql": None, "result": None, "repairs": 0, "metric_ids": [],
             "attempts": [], "stages": [], "status": "failed"}

        def generate(stage, messages, schema):
            reply = self.client.generate_json(messages, schema, max_attempts=1)
            c["stages"].append({"stage": stage, "prompt_tokens": reply.prompt_tokens,
                                "completion_tokens": reply.completion_tokens, "error": reply.error})
            if not reply.ok:
                raise ValueError(reply.error or f"{stage} failed")
            return reply.data

        try:
            gap = coverage_gap(question, self.db)
            if gap:
                return {**c, "status": "gap", "gap": gap}
            catalog = [{"table": t} for t in self.db.schema]
            available = [{"metric_id": k, "display_name": d["display_name"]} for k, d in METRICS.items()]
            messages = analysis_messages(question, available, available_tables=catalog,
                                         profile="v2", data_coverage=self.db.coverage())

            def extend_analysis(payload):
                payload["output_schema"]["target_columns"] = ["exact SQL aliases for all requested outputs, including periods and derived metrics"]
                payload["boundary_policy"].append("For UNSUPPORTED, cite the missing identifier or metric verbatim from the question.")
                if handoff:
                    payload["review_candidates"] = handoff
            analysis = generate("analysis", set_payload(messages, extend_analysis), V3Analysis)
            c["analysis"] = analysis
            metrics = []
            declared_outputs = []
            for name in analysis["metrics"]:
                resolved = search_metric_definition(name)
                if name.startswith("UNSUPPORTED") or not resolved.ok:
                    gap = refusal_evidence(question, name, self.db)
                    if gap:
                        return {**c, "status": "gap", "gap": gap}
                    raise ValueError("Unsubstantiated refusal or unknown metric: " + name)
                mid = resolved.result["metric_id"]
                output = name if name.isidentifier() and name.startswith(mid + "_") else mid
                if output not in declared_outputs:
                    declared_outputs.append(output)
                if mid not in c["metric_ids"]:
                    metrics.append(resolved.result)
                    c["metric_ids"].append(resolved.result["metric_id"])
            targets = analysis["target_columns"] or declared_outputs
            c["target_columns"] = targets
            tables = set(analysis["needed_tables"]).union(t for m in metrics for t in m["required_tables"])
            schemas = [{"table": t, "columns": [{"name": col, "type": typ} for col, typ in cols.items()]}
                       for t, cols in self.db.schema.items() if t in tables]
            messages = target_prompt(sql_generation_messages(question, metrics, schemas, profile="v2"), targets)
            for attempt in range(3):
                c["repairs"] = attempt
                generated = generate("sql_repair" if attempt else "sql_generation", messages, SQLGeneration)
                query = generated["sql"]
                c.update(sql=query, result=None, execution_error=None)
                entry = {"sql": query}
                c["attempts"].append(entry)
                try:
                    result = self.db.execute(query)
                    c["result"] = entry["result"] = result
                    if len(result["rows"]) != 1 or sorted(result["columns"]) != sorted(targets):
                        raise ValueError("Expected one complete row with aliases " + json.dumps(targets))
                    if all(value is None for value in result["rows"][0]):
                        raise ValueError("Query returned NULL aggregates. Check filters, aliases and join conditions.")
                    break
                except ERRORS as exc:
                    diagnostic = entry["error"] = str(exc)
                    if c["result"] is None:
                        c["execution_error"] = diagnostic
                    if attempt == 2:
                        raise
                    hints = None
                    if re.search(r"binder error|column.*(not found|does not exist)|referenced column", diagnostic, re.I):
                        hints = column_hints(query, self.db)
                    messages = target_prompt(sql_repair_messages(question, metrics, schemas, query, diagnostic),
                                             targets, hints=hints)
            messages = final_prompt(question, metrics, result, targets, self.client.count_tokens)
            answer = generate("final_answer", messages, FinalAnswer)
            canonical = verify_answer_values(answer, result, [{"metric_id": name} for name in targets])
            c.update(status="verified", answer=canonical)
        except ERRORS as exc:
            c["error"] = str(exc)
        return c
