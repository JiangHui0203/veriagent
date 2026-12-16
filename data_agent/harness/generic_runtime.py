"""Dataset-agnostic verifiable analysis runtime supporting arbitrary Workspaces and multi-row results."""

from __future__ import annotations

import json
import re
from dataclasses import asdict, dataclass, field
from datetime import date
from decimal import Decimal
from typing import Any, Callable

from ..llm.prompts import (
    generic_analysis_messages,
    generic_final_answer_messages,
    generic_sql_generation_messages,
    generic_sql_repair_messages,
)
from ..llm.schemas import FinalAnswer, SQLGeneration
from ..runner.answer_validation import verify_structured_answer
from ..workspace import Workspace
from .audit_receipt import ERRORS, build_receipt, render_markdown
from .database import EvidenceDB
from .routing import GREEN, RED, YELLOW, decide
from .runtime import WINDOW, column_hints, conservative_tokens


VALID_SHAPES = frozenset({"scalar", "table", "series"})


@dataclass(frozen=True)
class GenericAnalysis:
    status: str
    analysis: str
    needed_tables: list[str]
    result_shape: str = "scalar"
    target_columns: list[str] = field(default_factory=list)
    metric_ids: list[str] = field(default_factory=list)
    refusal_reason: str = ""

    @classmethod
    def from_dict(cls, payload: dict[str, Any]) -> "GenericAnalysis":
        status = payload.get("status", "answerable")
        if status not in {"answerable", "unsupported"}:
            raise ValueError("status must be 'answerable' or 'unsupported'")
        analysis = payload.get("analysis")
        if not isinstance(analysis, str) or not analysis.strip():
            raise ValueError("analysis must be a non-empty string")
        needed_tables = payload.get("needed_tables", [])
        if not isinstance(needed_tables, list) or not all(
            isinstance(t, str) and t.strip() for t in needed_tables
        ):
            raise ValueError("needed_tables must be a list of non-empty strings")
        result_shape = payload.get("result_shape", "scalar")
        if result_shape not in VALID_SHAPES:
            raise ValueError(f"result_shape must be one of {sorted(VALID_SHAPES)}")
        targets = payload.get("target_columns", [])
        if (
            not isinstance(targets, list)
            or len(targets) > 128
            or any(not isinstance(v, str) or not v.isidentifier() for v in targets)
            or len(set(t.casefold() for t in targets)) != len(targets)
        ):
            raise ValueError("target_columns must contain unique valid SQL identifiers")
        metric_ids = payload.get("metric_ids", [])
        if not isinstance(metric_ids, list) or not all(isinstance(m, str) for m in metric_ids):
            raise ValueError("metric_ids must be a list of strings")
        refusal_reason = payload.get("refusal_reason", "")
        if not isinstance(refusal_reason, str):
            raise ValueError("refusal_reason must be a string")
        if status == "answerable" and not targets:
            raise ValueError("answerable analysis must specify target_columns")
        return cls(
            status=status,
            analysis=analysis,
            needed_tables=needed_tables,
            result_shape=result_shape,
            target_columns=targets,
            metric_ids=[m.strip() for m in metric_ids if m.strip()],
            refusal_reason=refusal_reason.strip(),
        )

    def to_dict(self) -> dict[str, Any]:
        return asdict(self)


def _compact_table_profiles(
    profile: dict[str, Any],
    *,
    selected_tables: set[str] | None = None,
    summary_only: bool = False,
) -> list[dict[str, Any]]:
    """Build a token-efficient table profile summary for prompts."""
    out = []
    for tbl in profile.get("tables", []):
        if selected_tables is not None and tbl["table"] not in selected_tables:
            continue
        if summary_only:
            item: dict[str, Any] = {
                "table": tbl["table"],
                "row_count": tbl["row_count"],
                "columns": [f"{c['name']} ({c['type']})" for c in tbl.get("columns", [])],
            }
            if tbl.get("primary_key_candidates"):
                item["primary_keys"] = tbl["primary_key_candidates"]
            if tbl.get("description"):
                item["description"] = tbl["description"]
            out.append(item)
            continue
        cols = []
        for col in tbl.get("columns", []):
            entry: dict[str, Any] = {"name": col["name"], "type": col["type"]}
            if col.get("is_unique"):
                entry["unique"] = True
            if "min" in col and "max" in col:
                entry["range"] = [col["min"], col["max"]]
            if "enum_values" in col:
                entry["enum_values"] = col["enum_values"][:10]
            elif "sample_values" in col:
                entry["sample_values"] = col["sample_values"][:2]
            cols.append(entry)
        item = {
            "table": tbl["table"],
            "row_count": tbl["row_count"],
            "columns": cols,
        }
        if tbl.get("primary_key_candidates"):
            item["primary_keys"] = tbl["primary_key_candidates"]
        if tbl.get("description"):
            item["description"] = tbl["description"]
        out.append(item)
    return out


def generic_coverage_gap(question: str, profile: dict[str, Any]) -> dict[str, Any] | None:
    """Detect explicit ISO date ranges completely outside all temporal columns in the workspace."""
    coverage = profile.get("temporal_coverage") or {}
    extents = [
        (field_name, bounds)
        for field_name, bounds in coverage.items()
        if isinstance(bounds, list) and len(bounds) == 2 and all(isinstance(b, str) and len(b) >= 10 for b in bounds)
    ]
    if not extents:
        return None
    dates = re.findall(r"(?<!\d)(\d{4}-\d{2}-\d{2})(?!\d)", question)
    if len(dates) < 2:
        return None
    try:
        start = min(date.fromisoformat(d) for d in dates)
        end = max(date.fromisoformat(d) for d in dates)
    except ValueError:
        return None
    global_min = min(b[0][:10] for _, b in extents)
    global_max = max(b[1][:10] for _, b in extents)
    if end.isoformat() < global_min or start.isoformat() > global_max:
        return {
            "kind": "outside_coverage",
            "requested": [str(start), str(end)],
            "observed_global": [global_min, global_max],
            "observed_fields": {k: v for k, v in extents},
        }
    return None


def generic_refusal_evidence(
    question: str,
    refusal_reason: str,
    profile: dict[str, Any],
    available_metric_ids: set[str],
) -> dict[str, Any] | None:
    """Require deterministic evidence anchored in the question before accepting a refusal."""
    schema_tokens = {
        s.casefold()
        for tbl in profile.get("tables", [])
        for s in (tbl["table"], *(c["name"] for c in tbl.get("columns", [])))
    }
    metric_tokens = {m.casefold() for m in available_metric_ids}

    # 1. Missing technical identifier (snake_case or ALLCAPS) cited in both refusal and question.
    names = re.findall(r"[A-Za-z][A-Za-z_0-9]*", refusal_reason)
    missing_ids = sorted(
        {
            n
            for n in names
            if n.casefold() in question.casefold()
            and n.casefold() not in schema_tokens
            and n.casefold() not in metric_tokens
            and ("_" in n or (n.isupper() and len(n) >= 3))
        }
    )
    if missing_ids:
        return {
            "kind": "missing_identifier",
            "requested": missing_ids,
            "available_tables": {
                tbl["table"]: [c["name"] for c in tbl.get("columns", [])]
                for tbl in profile.get("tables", [])
            },
        }

    # 2. Out-of-range year or date mentioned in refusal and question.
    coverage = profile.get("temporal_coverage") or {}
    extents = [b for b in coverage.values() if isinstance(b, list) and len(b) == 2 and all(b)]
    if extents:
        global_min_year = min(int(str(b[0])[:4]) for b in extents)
        global_max_year = max(int(str(b[1])[:4]) for b in extents)
        years = [int(y) for y in re.findall(r"\b(19\d{2}|20\d{2})\b", refusal_reason) if y in question]
        outside_years = [y for y in years if y < global_min_year or y > global_max_year]
        if outside_years:
            return {
                "kind": "outside_coverage",
                "requested_years": sorted(set(outside_years)),
                "observed_year_range": [global_min_year, global_max_year],
                "observed_fields": coverage,
            }

    # 3. Substantiated missing concept / business field explicitly quoted from the question.
    term = refusal_reason.removeprefix("UNSUPPORTED:").strip()
    if term and term.casefold() in question.casefold() and term.casefold() not in schema_tokens and term.casefold() not in metric_tokens:
        return {
            "kind": "missing_concept",
            "requested": term,
            "available_tables": {
                tbl["table"]: [c["name"] for c in tbl.get("columns", [])]
                for tbl in profile.get("tables", [])
            },
        }
    return None


def _bounded_final_messages(
    question: str,
    sql_result: dict[str, Any],
    targets: list[str],
    *,
    result_shape: str,
    resolved_metrics: list[dict[str, Any]],
    count_tokens: Callable[[list[dict[str, str]]], int],
) -> list[dict[str, str]]:
    rows = sql_result.get("rows", [])
    size = min(20, len(rows))
    while True:
        preview = {**sql_result, "rows": rows[:size], "truncated": sql_result.get("truncated", False) or size < len(rows)}
        messages = generic_final_answer_messages(
            question,
            preview,
            targets,
            result_shape=result_shape,
            resolved_metrics=resolved_metrics or None,
        )
        if count_tokens(messages) + 32 + 256 <= WINDOW:
            return messages
        if size <= 1:
            return messages
        size //= 2


class GenericSampleRunner:
    """Dataset-agnostic verifiable sampler for any Workspace."""

    def __init__(
        self,
        workspace: Workspace,
        client: Any,
        *,
        timeout: float = 5.0,
        max_repairs: int = 2,
    ) -> None:
        self.workspace = workspace
        self.client = client
        self.db = EvidenceDB(workspace.database_path, timeout=timeout)
        self.profile = workspace.load_profile()
        self.metric_store = workspace.metric_store()
        self.max_repairs = max_repairs
        self._count_tokens = getattr(client, "count_tokens", conservative_tokens)

    @property
    def detail_tables(self) -> list[str]:
        return list(self.profile.get("detail_tables", []))

    def sample(self, question: str, number: int, handoff: list[dict[str, Any]] | None = None) -> dict[str, Any]:
        c: dict[str, Any] = {
            "sample": number,
            "sql": None,
            "result": None,
            "repairs": 0,
            "metric_ids": [],
            "attempts": [],
            "stages": [],
            "status": "failed",
        }

        def generate(stage: str, messages: list[dict[str, str]], schema: Any) -> dict[str, Any]:
            reply = self.client.generate_json(messages, schema, max_attempts=1)
            c["stages"].append(
                {
                    "stage": stage,
                    "prompt_tokens": reply.prompt_tokens,
                    "completion_tokens": reply.completion_tokens,
                    "error": reply.error,
                }
            )
            if not reply.ok:
                raise ValueError(reply.error or f"{stage} failed")
            return reply.data

        try:
            gap = generic_coverage_gap(question, self.profile)
            if gap:
                return {**c, "status": "gap", "gap": gap}

            available_metrics = self.metric_store.list_metrics()
            compact_metrics = [
                {
                    "metric_id": m["metric_id"],
                    "display_name": m["display_name"],
                    "definition": m["definition"],
                    "required_tables": m["required_tables"],
                }
                for m in available_metrics
            ]
            metric_knowledge = (
                self.metric_store.search_knowledge(question, top_k=3)
                if available_metrics
                else None
            )
            compact_profiles = _compact_table_profiles(self.profile, summary_only=True)
            messages = generic_analysis_messages(
                question,
                compact_profiles,
                relationships=self.profile.get("relationships", []),
                temporal_coverage=self.profile.get("temporal_coverage", {}),
                available_metrics=compact_metrics or None,
                metric_knowledge=metric_knowledge,
                mode=self.workspace.mode,
                handoff=handoff,
            )
            analysis = generate("analysis", messages, GenericAnalysis)
            c["analysis"] = analysis
            c["result_shape"] = analysis["result_shape"]

            available_metric_ids = {m["metric_id"] for m in available_metrics}
            if analysis["status"] == "unsupported":
                reason = analysis["refusal_reason"] or analysis["analysis"]
                gap = generic_refusal_evidence(question, reason, self.profile, available_metric_ids)
                if gap:
                    return {**c, "status": "gap", "gap": gap}
                raise ValueError("Unsubstantiated refusal: " + reason)

            # Resolve optional metric contracts.
            resolved_metrics: list[dict[str, Any]] = []
            count_columns: set[str] = set()
            for mid in analysis.get("metric_ids", []):
                lookup = self.metric_store.lookup(mid)
                if lookup.ok:
                    resolved_metrics.append(lookup.result)
                    c["metric_ids"].append(lookup.result["metric_id"])
                    if lookup.result.get("is_count"):
                        count_columns.add(lookup.result["metric_id"])
                elif self.workspace.mode == "contracted":
                    gap = generic_refusal_evidence(question, mid, self.profile, available_metric_ids)
                    if gap:
                        return {**c, "status": "gap", "gap": gap}
                    raise ValueError("Unknown contracted metric: " + mid)

            targets = analysis["target_columns"]
            result_shape = analysis["result_shape"]
            c["target_columns"] = targets

            valid_table_names = set(self.db.schema.keys())
            needed_tables = {t for t in analysis["needed_tables"] if t in valid_table_names}
            for m in resolved_metrics:
                needed_tables.update(t for t in m.get("required_tables", []) if t in valid_table_names)
            if not needed_tables:
                needed_tables = valid_table_names

            selected_schemas = _compact_table_profiles(self.profile, selected_tables=needed_tables)
            relevant_rels = [
                r
                for r in self.profile.get("relationships", [])
                if r["left_table"] in needed_tables and r["right_table"] in needed_tables
            ]

            sql_messages = generic_sql_generation_messages(
                question,
                selected_schemas,
                targets,
                result_shape=result_shape,
                relationships=relevant_rels,
                resolved_metrics=resolved_metrics or None,
            )

            result: dict[str, Any] | None = None
            for attempt in range(self.max_repairs + 1):
                c["repairs"] = attempt
                generated = generate("sql_repair" if attempt else "sql_generation", sql_messages, SQLGeneration)
                query = generated["sql"]
                c.update(sql=query, result=None, execution_error=None)
                entry: dict[str, Any] = {"sql": query}
                c["attempts"].append(entry)
                try:
                    result = self.db.execute(query)
                    c["result"] = entry["result"] = result
                    if sorted(result["columns"]) != sorted(targets):
                        raise ValueError("Expected exact output columns " + json.dumps(targets))
                    if result_shape == "scalar":
                        if len(result["rows"]) != 1:
                            raise ValueError(f"Expected 1 aggregate row for scalar query, got {len(result['rows'])}")
                        if all(v is None for v in result["rows"][0]):
                            raise ValueError("Query returned NULL aggregates. Check filters, aliases and join conditions.")
                    else:
                        if not result["rows"]:
                            raise ValueError("Query returned zero rows. Check filters and join conditions.")
                        if all(all(v is None for v in row) for row in result["rows"]):
                            raise ValueError("Query returned all-NULL rows.")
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
                    sql_messages = generic_sql_repair_messages(
                        question,
                        selected_schemas,
                        targets,
                        query,
                        diagnostic,
                        result_shape=result_shape,
                        relationships=relevant_rels,
                        resolved_metrics=resolved_metrics or None,
                        hints=hints,
                    )

            assert result is not None
            ans_messages = _bounded_final_messages(
                question,
                result,
                targets,
                result_shape=result_shape,
                resolved_metrics=resolved_metrics,
                count_tokens=self._count_tokens,
            )
            final_answer = generate("final_answer", ans_messages, FinalAnswer)
            verified = verify_structured_answer(
                final_answer,
                result,
                targets,
                result_shape=result_shape,
                count_columns=count_columns,
            )
            c.update(status="verified", answer=verified)
        except ERRORS as exc:
            c["error"] = str(exc)
        return c


def _canonical_cell(value: Any, *, collapse_month_start: bool = False) -> list[Any]:
    if type(value) in (int, float, Decimal):
        num = Decimal(str(value)).quantize(Decimal("0.01"))
        exact = format(num, "f").rstrip("0").rstrip(".")
        return ["number", exact if num else "0"]
    if isinstance(value, str):
        text = value.strip()
        if collapse_month_start and re.fullmatch(r"\d{4}-\d{2}-01(?:[T ]00:00:00(?:\.0+)?)?", text):
            return ["value", text[:7]]
        return ["value", text]
    return ["value", value]


def _normalized_generic(candidate: dict[str, Any]) -> list[Any] | None:
    """Alias-agnostic result normalization for generic multi-row & scalar voting."""
    if candidate.get("status") == "gap" and candidate.get("gap"):
        return ["gap", candidate["gap"]]
    result = candidate.get("result")
    if result is None or result.get("truncated"):
        return None
    rows = result.get("rows") or []
    columns = result.get("columns") or []
    if not columns:
        return None
    # Detect columns where every non-null string is a month-start date (YYYY-MM-01) so they match YYYY-MM.
    month_cols = set()
    for col_idx in range(len(columns)):
        vals = [str(r[col_idx]).strip() for r in rows if col_idx < len(r) and r[col_idx] is not None]
        if vals and all(re.fullmatch(r"\d{4}-\d{2}-01(?:[T ]00:00:00(?:\.0+)?)?", v) for v in vals):
            month_cols.add(col_idx)
    norm_rows = [
        [_canonical_cell(row[i], collapse_month_start=(i in month_cols)) for i in range(len(columns))]
        for row in rows
    ]
    return ["result", len(columns), norm_rows]


def decide_generic(candidates: list[dict[str, Any]], threshold: int) -> dict[str, Any]:
    """Execution voting for generic workspaces (invariant to cosmetic column aliases and YYYY-MM vs YYYY-MM-01)."""
    n = len(candidates)
    if not 1 <= threshold <= n or len({c["sample"] for c in candidates}) != n:
        raise ValueError("Invalid vote threshold or duplicate samples")

    def _cluster(include_failed: bool) -> list[dict[str, Any]]:
        grouped: dict[str, dict[str, Any]] = {}
        for c in candidates:
            if not include_failed and c["status"] == "failed":
                continue
            val = _normalized_generic(c)
            if val is None:
                continue
            key = json.dumps(val, sort_keys=True, ensure_ascii=False)
            grp = grouped.setdefault(key, {"normalized": val, "samples": []})
            grp["samples"].append(c["sample"])
        return sorted(grouped.values(), key=lambda g: (-len(g["samples"]), g["samples"][0]))

    groups = _cluster(include_failed=False)
    votes = len(groups[0]["samples"]) if groups else 0
    winner = groups[0]["samples"][0] if groups else None
    decision = YELLOW
    if groups:
        kind = groups[0]["normalized"][0]
        if kind == "gap" and votes == n:
            decision = RED
        elif kind == "result" and votes >= threshold and (len(groups) == 1 or votes > len(groups[1]["samples"])):
            decision = GREEN

    executions = _cluster(include_failed=True)
    reps = {json.dumps(g["normalized"], sort_keys=True): g["samples"][0] for g in groups}
    top = [reps.get(json.dumps(g["normalized"], sort_keys=True), g["samples"][0]) for g in executions[:2]]
    seen = {c["sql"] for c in candidates if c["sample"] in top}
    for c in candidates:
        if len(top) == 2:
            break
        if c["status"] == "failed" and (not top or c["sql"] not in seen):
            top.append(c["sample"])
            seen.add(c["sql"])
    return {
        "decision": decision,
        "votes": votes,
        "total": n,
        "threshold": threshold,
        "winner": winner,
        "top2": top,
        "clusters": groups,
        "execution_clusters": executions,
        "ineligible": [c["sample"] for c in candidates if c["status"] == "failed"],
    }


def analyze_question(
    workspace: Workspace,
    client: Any,
    question: str,
    *,
    n_samples: int = 3,
    threshold: int | None = None,
    escalate_client: Any = None,
    timeout: float = 5.0,
    on_event: Callable[[dict[str, Any]], None] | None = None,
) -> dict[str, Any]:
    """Run end-to-end verifiable analysis (sampling + voting + audit receipt) on any Workspace."""
    if n_samples < 1:
        raise ValueError("n_samples must be >= 1")
    vote_threshold = threshold if threshold is not None else (n_samples // 2 + 1 if n_samples > 1 else 1)

    def emit(event_type: str, data: dict[str, Any]) -> None:
        if on_event is not None:
            on_event({"type": event_type, **data})

    sampler = GenericSampleRunner(workspace, client, timeout=timeout)
    emit("started", {"workspace_id": workspace.workspace_id, "question": question, "n_samples": n_samples})

    candidates: list[dict[str, Any]] = []
    for i in range(1, n_samples + 1):
        emit("sample_start", {"sample": i, "total": n_samples})
        cand = sampler.sample(question, i)
        candidates.append(cand)
        emit("sample_done", {"sample": i, "status": cand["status"], "repairs": cand["repairs"]})

    route = decide_generic(candidates, vote_threshold)
    by_id = {c["sample"]: c for c in candidates}
    top = [by_id[i] for i in route["top2"]]
    primary = by_id[route["winner"]] if route["winner"] else (top or candidates)[0]

    receipt = build_receipt(
        primary,
        sampler.db,
        decision=route["decision"],
        votes=route["votes"],
        total=len(candidates),
        alternatives=top if route["decision"] == YELLOW else [],
        detail_tables=sampler.detail_tables,
    )
    delivery: dict[str, Any] = {"source": "primary", "decision": route["decision"]}
    answer = primary.get("answer") if route["decision"] == GREEN else None
    escalation = None

    if escalate_client is not None and route["decision"] == YELLOW:
        emit("escalation_start", {"candidates": route["top2"]})
        handoff = [
            {
                "sql": c.get("sql"),
                "result_columns": (c.get("result") or {}).get("columns"),
                "first_row": ((c.get("result") or {}).get("rows") or [])[:1],
                "error": c.get("error"),
            }
            for c in top
        ]
        expert_sampler = GenericSampleRunner(workspace, escalate_client, timeout=timeout)
        expert = expert_sampler.sample(question, 1, handoff=handoff)
        reviewed = decide([expert], 1)
        delivery = {"source": "escalation", "decision": reviewed["decision"]}
        answer = expert.get("answer") if reviewed["decision"] == GREEN else None
        escalation = {
            "candidate": expert,
            "receipt": build_receipt(
                expert,
                sampler.db,
                decision=reviewed["decision"],
                votes=reviewed["votes"],
                total=1,
                detail_tables=sampler.detail_tables,
            ),
        }
        emit("escalation_done", {"decision": reviewed["decision"]})

    output: dict[str, Any] = {
        "workspace_id": workspace.workspace_id,
        "question": question,
        "route": route,
        "delivery": delivery,
        "answer": answer,
        "receipt": receipt,
        "receipt_markdown": render_markdown(receipt),
        "candidates": candidates,
    }
    if escalation is not None:
        output["escalation"] = escalation
    emit("completed", {"decision": delivery["decision"], "votes": route["votes"], "total": n_samples})
    return output
