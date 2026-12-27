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
from ..runtime.recovery import RecoveryManager
from ..tools.metric_search import METRICS, search_metric_definition
from ..verification.pipeline import VerificationPipeline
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
    import threading

    path = Path(path)
    tok = Tokenizer.from_file(str(path / "tokenizer.json"))
    tok.no_truncation()
    tok.no_padding()
    jinja = path / "chat_template.jinja"
    template = jinja.read_text() if jinja.exists() else json.loads((path / "tokenizer_config.json").read_text())["chat_template"]
    chat = ImmutableSandboxedEnvironment(trim_blocks=True, lstrip_blocks=True).from_string(template)
    lock = threading.Lock()
    def count(messages):
        rendered = chat.render(messages=messages, enable_thinking=False, add_generation_prompt=True)
        with lock:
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


@dataclass(frozen=True)
class TolerantV3Analysis(AnalysisSelection):
    """Tolerant parser for SFT models not trained on the optional target_columns key."""

    target_columns: list[str]
    sanitized_target_columns: bool = False

    @classmethod
    def from_dict(cls, data):
        base = AnalysisSelection.from_dict(data)
        raw = data.get("target_columns")
        if raw is None or raw == []:
            return cls(**base.to_dict(), target_columns=[], sanitized_target_columns=False)
        if (
            isinstance(raw, list)
            and len(raw) <= 128
            and all(isinstance(v, str) and v.isidentifier() for v in raw)
            and len({v.casefold() for v in raw}) == len(raw)
        ):
            return cls(**base.to_dict(), target_columns=list(raw), sanitized_target_columns=False)
        return cls(**base.to_dict(), target_columns=[], sanitized_target_columns=True)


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


_CONTEXT_TABLE_COL_RE = re.compile(
    r"(?:使用|从|查|关联|from|join|table|column|字段|表)\s*([A-Za-z][A-Za-z_0-9]{2,})"
    r"|([A-Za-z][A-Za-z_0-9]{2,})\s*(?:表|字段|table|column)",
    re.IGNORECASE,
)
_PAREN_TERM_RE = re.compile(r"[（(]([^（）()]{2,40})[）)]")


def refusal_evidence(question, selected, db, *, analysis_text=""):
    """Require a missing catalog object/contract anchored in the actual question."""
    schema = {s.casefold() for t, cols in db.schema.items() for s in (t, *cols)}
    evidence_text = f"{selected}\n{analysis_text}" if analysis_text else selected
    names = re.findall(r"[A-Za-z][A-Za-z_0-9]*", evidence_text)
    missing = {
        n
        for n in names
        if n.casefold() in question.casefold()
        and n.casefold() not in schema
        and n.casefold() not in METRICS
        and ("_" in n or (n.isupper() and len(n) >= 3))
    }
    # Also accept lowercase table/column identifiers explicitly named as a table/column
    # in the question (e.g. "使用 sellers 表", "refunds 表") and cited by the model.
    q_explicit_objs = {
        (m.group(1) or m.group(2)).casefold()
        for m in _CONTEXT_TABLE_COL_RE.finditer(question)
    }
    if q_explicit_objs:
        ev_tokens = {tok.casefold(): tok for tok in names}
        for obj_cf in q_explicit_objs:
            if obj_cf in ev_tokens and obj_cf not in schema and obj_cf not in METRICS:
                missing.add(ev_tokens[obj_cf])
    if missing:
        return {
            "kind": "missing_identifier",
            "requested": sorted(missing),
            "available_columns": db.schema,
            "available_metrics": sorted(METRICS),
        }
    term = selected.removeprefix("UNSUPPORTED:").strip()
    if term and term in question and not search_metric_definition(term).ok:
        return {"kind": "missing_metric_contract", "requested": term, "available_metrics": sorted(METRICS)}
    # Handle bilingual refusals like "UNSUPPORTED: average customer rating (评分)"
    # where the verbatim unsupported term from the question is quoted in parentheses.
    for sub in _PAREN_TERM_RE.findall(term):
        sub = sub.strip()
        if (
            sub
            and sub in question
            and sub.casefold() not in schema
            and sub.casefold() not in METRICS
            and not search_metric_definition(sub).ok
        ):
            return {"kind": "missing_metric_contract", "requested": sub, "available_metrics": sorted(METRICS)}
    return None


class SampleRunner:
    def __init__(
        self,
        db,
        client,
        *,
        include_target_columns: bool = True,
        enable_verifier_repair: bool = False,
        max_repairs: int = 2,
    ):
        self.db = db
        self.client = client
        self.include_target_columns = include_target_columns
        self.enable_verifier_repair = enable_verifier_repair
        self.max_repairs = max_repairs
        self._verifier = VerificationPipeline(db, mode="strict") if enable_verifier_repair else None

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
                if self.include_target_columns:
                    payload["output_schema"]["target_columns"] = [
                        "optional snake_case SQL output column identifiers only (e.g. order_count_2017); "
                        "never write SQL expressions, spaces, or colons; omit or [] if standard metric_ids suffice"
                    ]
                payload["boundary_policy"].append("For UNSUPPORTED, cite the missing identifier or metric verbatim from the question.")
                if handoff:
                    payload["review_candidates"] = handoff
            analysis = generate("analysis", set_payload(messages, extend_analysis), TolerantV3Analysis)
            c["analysis"] = analysis
            metrics = []
            declared_outputs = []
            for name in analysis["metrics"]:
                resolved = search_metric_definition(name)
                if name.startswith("UNSUPPORTED") or not resolved.ok:
                    gap = refusal_evidence(
                        question,
                        name,
                        self.db,
                        analysis_text=str(analysis.get("analysis") or ""),
                    )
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
            raw_explicit = list(analysis.get("target_columns") or []) if self.include_target_columns else []
            # Guard against models echoing physical table/column names (e.g. orders_order_id) as target_columns.
            schema_tokens = {
                tok.casefold()
                for tbl, cols in self.db.schema.items()
                for col in cols
                for tok in (col, f"{tbl}_{col}")
            }
            if raw_explicit and any(
                t.casefold() in schema_tokens and t.casefold() not in METRICS for t in raw_explicit
            ):
                raw_explicit = []
            explicit_targets = raw_explicit
            targets = explicit_targets or declared_outputs
            c["target_columns"] = targets
            tables = set(analysis["needed_tables"]).union(t for m in metrics for t in m["required_tables"])
            schemas = [{"table": t, "columns": [{"name": col, "type": typ} for col, typ in cols.items()]}
                       for t, cols in self.db.schema.items() if t in tables]
            base_sql_msgs = sql_generation_messages(question, metrics, schemas, profile="v2")
            messages = target_prompt(base_sql_msgs, targets) if explicit_targets else base_sql_msgs
            for attempt in range(self.max_repairs + 1):
                c["repairs"] = attempt
                generated = generate("sql_repair" if attempt else "sql_generation", messages, SQLGeneration)
                query = generated["sql"]
                c.update(sql=query, result=None, execution_error=None)
                entry = {"sql": query}
                c["attempts"].append(entry)
                try:
                    result = self.db.execute(query)
                    c["result"] = entry["result"] = result
                    if explicit_targets:
                        if len(result["rows"]) != 1 or sorted(result["columns"]) != sorted(targets):
                            raise ValueError("Expected one complete row with aliases " + json.dumps(targets))
                    else:
                        if len(result["rows"]) != 1 or not result["columns"] or len(set(result["columns"])) != len(result["columns"]):
                            raise ValueError(
                                "Expected one complete aggregate row with unique column aliases (e.g. "
                                + json.dumps(targets)
                                + ")"
                            )
                    if all(value is None for value in result["rows"][0]):
                        raise ValueError("Query returned NULL aggregates. Check filters, aliases and join conditions.")
                    if self._verifier is not None:
                        v_checks = [
                            chk.to_dict()
                            for chk in self._verifier.verify_sql_candidate(
                                query,
                                result,
                                metric_ids=c["metric_ids"],
                                resolved_metrics=metrics or None,
                                question=question,
                            )
                        ]
                        c["verification_checks"] = v_checks
                        entry["verification_checks"] = v_checks
                        v_diag = RecoveryManager.summarize_verification_failures(
                            v_checks,
                            levels=("L2_LOGIC", "L3_SEMANTIC"),
                        )
                        if v_diag is not None and attempt < self.max_repairs:
                            c["verifier_repair_triggers"] = c.get("verifier_repair_triggers", 0) + 1
                            raise ValueError(v_diag)
                    break
                except ERRORS as exc:
                    diagnostic = entry["error"] = str(exc)
                    if c["result"] is None:
                        c["execution_error"] = diagnostic
                    if attempt == self.max_repairs:
                        raise
                    hints = None
                    if re.search(r"binder error|column.*(not found|does not exist)|referenced column", diagnostic, re.I):
                        hints = column_hints(query, self.db)
                    repair_msgs = sql_repair_messages(question, metrics, schemas, query, diagnostic)
                    if explicit_targets:
                        messages = target_prompt(repair_msgs, targets, hints=hints)
                    else:
                        messages = set_payload(
                            repair_msgs,
                            lambda p, h=hints: p.update(legal_columns=h) if h is not None else None,
                        )
            final_targets = targets if explicit_targets else list(result["columns"])
            c["target_columns"] = final_targets
            messages = final_prompt(question, metrics, result, final_targets, self.client.count_tokens)
            answer = generate("final_answer", messages, FinalAnswer)
            canonical = verify_answer_values(answer, result, [{"metric_id": name} for name in final_targets])
            c.update(status="verified", answer=canonical)
        except ERRORS as exc:
            c["error"] = str(exc)
        return c
