"""4-Step Verifiable What -> Why DiagnosticWorkflow protected by L1-L4 VerificationPipeline.

Workflow stages:
  Step 0 (Scope & Coverage Guard): Resolve target MetricContract, half-open comparison periods,
         zero-fanout dimensions, and verify both periods overlap DB temporal coverage (else RED).
  Step 1 (Baseline Verification): Execute pre-aggregated two-period SQL, verify via L1-L3
         VerificationPipeline, and issue Step 1 AuditReceipt.
  Step 2 (Deterministic Factor Decomposition): Exact LMDI-I (Volume x Avg) for additive metrics
         or Kitagawa-Shapley (Rate + Mix) for average metrics — zero LLM arithmetic, zero residual.
  Step 3 (Guarded Multi-Dimension Drill-Down): Execute fanout-safe grouped two-period SQL for
         each discovered dimension, verify every query through L1-L3 + AuditReceipt, and check
         exact additive reconciliation against Step 1.
  Step 4 (Evidence-Locked Report + L4 Grounding): Generate concise executive attribution narrative
         (deterministic by default, or LLM-polished) and mandatorily verify prose numeric grounding
         via L4 VerificationPipeline (auto-falling back to deterministic narrative on any mismatch).
"""

from __future__ import annotations

from dataclasses import dataclass
from datetime import date, datetime, timedelta
import json
import re
import time
from typing import Any, Optional

from ...core.ids import new_receipt_id, new_run_id, new_trace_id
from ..harness.audit_receipt import build_receipt
from ..harness.database import EvidenceDB
from ..harness.routing import GREEN, RED, YELLOW
from ..verification.pipeline import VerificationPipeline
from ..workspace import Workspace
from .decomposition import (
    decompose_average_rate_vs_mix,
    decompose_volume_times_avg,
    rank_dimension_slices,
)
from .models import (
    DiagnosticReport,
    DimensionBreakdown,
    FactorDecomposition,
    PeriodSpec,
)


_CHINESE_QUARTER = {"一": 1, "二": 2, "三": 3, "四": 4, "1": 1, "2": 2, "3": 3, "4": 4}
_COMPARE_SPLIT_RE = re.compile(r"\s*(?:vs\.?|versus|对比|相比|比较|较|比|与|和)\s*", re.IGNORECASE)
_ISO_DATE_RE = re.compile(r"(?<!\d)(\d{4}-\d{2}-\d{2})(?!\d)")
_YM_RE = re.compile(r"(?<!\d)(\d{4})\s*(?:[-/]|年)\s*(\d{1,2})\s*月?(?!\d)")
_QUARTER_FULL_RE = re.compile(r"(?:(\d{4})\s*年?\s*)?(?:Q([1-4])|第([一二三四1-4])季度)", re.IGNORECASE)
_HALF_FULL_RE = re.compile(r"(?:(\d{4})\s*年?\s*)?(?:H([12])|([上下])半年)", re.IGNORECASE)
_YEAR_RE = re.compile(r"(?<!\d)(19\d{2}|20\d{2})(?!\d)")


def _next_day_iso(d_str: str) -> str:
    d = date.fromisoformat(d_str)
    return (d + timedelta(days=1)).isoformat()


def _quarter_bounds(year: int, q: int) -> PeriodSpec:
    start_m = (q - 1) * 3 + 1
    end_y = year + (1 if q == 4 else 0)
    end_m = 1 if q == 4 else start_m + 3
    return PeriodSpec(label=f"{year}-Q{q}", start=f"{year:04d}-{start_m:02d}-01", end=f"{end_y:04d}-{end_m:02d}-01")


def _half_bounds(year: int, h: int) -> PeriodSpec:
    if h == 1:
        return PeriodSpec(label=f"{year}-H1", start=f"{year:04d}-01-01", end=f"{year:04d}-07-01")
    return PeriodSpec(label=f"{year}-H2", start=f"{year:04d}-07-01", end=f"{year + 1:04d}-01-01")


def _month_bounds(year: int, month: int) -> PeriodSpec:
    end_y = year + (1 if month == 12 else 0)
    end_m = 1 if month == 12 else month + 1
    return PeriodSpec(label=f"{year:04d}-{month:02d}", start=f"{year:04d}-{month:02d}-01", end=f"{end_y:04d}-{end_m:02d}-01")


def _year_bounds(year: int) -> PeriodSpec:
    return PeriodSpec(label=f"{year}", start=f"{year:04d}-01-01", end=f"{year + 1:04d}-01-01")


def parse_comparison_periods(question: str) -> Optional[tuple[PeriodSpec, PeriodSpec]]:
    """Parse two comparison periods from Chinese/English business questions in chronological order."""
    text = (question or "").strip()
    if not text:
        return None

    # 1. Four explicit ISO dates -> two [start, end] pairs
    iso_dates = _ISO_DATE_RE.findall(text)
    if len(iso_dates) >= 4:
        p1_s, p1_e = iso_dates[0], iso_dates[1]
        p2_s, p2_e = iso_dates[2], iso_dates[3]
        # Convert inclusive month/period end dates (e.g. 2017-09-30) to half-open if day > 1
        end1 = _next_day_iso(p1_e) if int(p1_e[8:10]) > 1 else p1_e
        end2 = _next_day_iso(p2_e) if int(p2_e[8:10]) > 1 else p2_e
        ps = sorted(
            [PeriodSpec(label=f"{p1_s}..{p1_e}", start=p1_s, end=end1), PeriodSpec(label=f"{p2_s}..{p2_e}", start=p2_s, end=end2)],
            key=lambda p: p.start,
        )
        return ps[0], ps[1]

    # 2. Quarter mentions (e.g. "2017年Q4比Q3", "2018 Q1 vs 2017 Q4", "2024年第四季度与第三季度")
    q_matches = list(_QUARTER_FULL_RE.finditer(text))
    if len(q_matches) >= 2:
        last_yr: Optional[int] = None
        # First scan all matches to inherit year forward or backward
        years_found = [int(m.group(1)) if m.group(1) else None for m in q_matches[:2]]
        if years_found[0] is None and years_found[1] is not None:
            years_found[0] = years_found[1]
        elif years_found[1] is None and years_found[0] is not None:
            years_found[1] = years_found[0]
        if years_found[0] is not None and years_found[1] is not None:
            specs: list[PeriodSpec] = []
            for m, yr in zip(q_matches[:2], years_found):
                q_num = int(m.group(2)) if m.group(2) else _CHINESE_QUARTER[m.group(3)]
                specs.append(_quarter_bounds(yr, q_num))
            if specs[0] != specs[1]:
                specs.sort(key=lambda p: p.start)
                return specs[0], specs[1]

    # 3. Half-year mentions (e.g. "2017年下半年 vs 上半年", "2018 H1 vs 2017 H2")
    h_matches = list(_HALF_FULL_RE.finditer(text))
    if len(h_matches) >= 2:
        years_found = [int(m.group(1)) if m.group(1) else None for m in h_matches[:2]]
        if years_found[0] is None and years_found[1] is not None:
            years_found[0] = years_found[1]
        elif years_found[1] is None and years_found[0] is not None:
            years_found[1] = years_found[0]
        if years_found[0] is not None and years_found[1] is not None:
            specs = []
            for m, yr in zip(h_matches[:2], years_found):
                h_num = int(m.group(2)) if m.group(2) else (1 if m.group(3) == "上" else 2)
                specs.append(_half_bounds(yr, h_num))
            if specs[0] != specs[1]:
                specs.sort(key=lambda p: p.start)
                return specs[0], specs[1]

    # 4. Month mentions (e.g. "2017年11月 vs 2017年10月", "2017-11 vs 2017-10", "2017年11月比10月")
    ym_matches = list(_YM_RE.finditer(text))
    if len(ym_matches) >= 2:
        specs = []
        for m in ym_matches[:2]:
            yr, mo = int(m.group(1)), int(m.group(2))
            if 1 <= mo <= 12:
                specs.append(_month_bounds(yr, mo))
        if len(specs) == 2 and specs[0] != specs[1]:
            specs.sort(key=lambda p: p.start)
            return specs[0], specs[1]
    elif len(ym_matches) == 1:
        yr, mo1 = int(ym_matches[0].group(1)), int(ym_matches[0].group(2))
        tail = text[ym_matches[0].end():]
        m2 = re.search(r"(?<!\d)(\d{1,2})\s*月", tail)
        if m2 and 1 <= mo1 <= 12 and 1 <= int(m2.group(1)) <= 12 and int(m2.group(1)) != mo1:
            specs = sorted([_month_bounds(yr, mo1), _month_bounds(yr, int(m2.group(1)))], key=lambda p: p.start)
            return specs[0], specs[1]

    # 5. Two distinct full years (e.g. "2025年比2024年", "2025 vs 2024")
    years = []
    for y in _YEAR_RE.findall(text):
        yi = int(y)
        if yi not in years:
            years.append(yi)
    if len(years) >= 2:
        specs = sorted([_year_bounds(years[0]), _year_bounds(years[1])], key=lambda p: p.start)
        return specs[0], specs[1]

    return None


@dataclass(frozen=True)
class _MetricBinding:
    metric_id: str
    display_name: str
    metric_kind: str  # "additive" | "average" | "count"
    fact_table: str
    fact_pk: str
    time_col: str
    parent_where: str  # SQL predicate using alias `f` (or "")
    detail_table: Optional[str] = None
    detail_join_col: Optional[str] = None
    detail_where: str = ""  # SQL predicate using alias `d` (or "")
    value_expr: str = ""  # Expression using `f."col"` or `d."col"`
    entity_table: Optional[str] = None
    entity_join_col: Optional[str] = None
    entity_count_col: Optional[str] = None
    contract_dict: dict[str, Any] = None  # type: ignore[assignment]


@dataclass(frozen=True)
class _DimensionCandidate:
    dimension: str
    table: str
    column: str
    join_kind: str  # "fact" | "parent_fk" | "detail_same"
    fact_join_col: Optional[str] = None
    dim_join_col: Optional[str] = None
    distinct_count: int = 0


def _pick_pk(tbl: dict[str, Any]) -> Optional[str]:
    pks = tbl.get("primary_key_candidates") or []
    if pks:
        return str(pks[0])
    for col in tbl.get("columns", []):
        cname = str(col["name"])
        if cname.lower().endswith("_id") or cname.lower() == "id":
            return cname
    return None


def _resolve_metric_spec(workspace: Workspace, metric_id: Optional[str], question: str) -> dict[str, Any]:
    store = workspace.metric_store()
    metrics = store.list_metrics()
    if not metrics:
        raise ValueError(f"Workspace {workspace.workspace_id!r} has no registered metrics; run /metrics/draft first.")
    if metric_id:
        for m in metrics:
            if m["metric_id"] == metric_id:
                return m
        res = store.lookup(metric_id)
        if res.ok and isinstance(res.result, dict):
            return res.result
        raise ValueError(f"Unknown metric_id: {metric_id!r}")

    q_low = (question or "").lower()
    # 1. Exact substring match against metric_id, display_name, and aliases (longest match wins)
    best: Optional[tuple[float, dict[str, Any]]] = None
    for m in metrics:
        tokens = [m["metric_id"], m.get("display_name", ""), *(m.get("aliases") or ())]
        for tok in tokens:
            t = str(tok).strip()
            if len(t) >= 2 and t.lower() in q_low:
                score = float(len(t)) + (100.0 if t == m["metric_id"] else 0.0)
                if best is None or score > best[0]:
                    best = (score, m)
    if best is not None:
        return best[1]

    # 2. Natural Chinese/English business phrase scoring against metric metadata
    wants_avg = bool(re.search(r"客单价|单均|平均每|平均单|avg|average|per\s+(?:order|invoice)", q_low))
    wants_count = bool(re.search(r"订单量|订单数|发票数|账单数|客户数|独立客户|数量|count|unique", q_low))
    best_fuzzy: Optional[tuple[float, dict[str, Any]]] = None
    for m in metrics:
        mid = str(m["metric_id"]).lower()
        blob = " ".join(
            [mid, str(m.get("display_name") or ""), str(m.get("definition") or ""), *(str(a) for a in (m.get("aliases") or ()))]
        ).lower()
        m_is_avg = bool(re.search(r"\bavg\b|average|单均|平均", blob))
        m_is_count = bool(m.get("is_count") or re.search(r"count|unique_|订单数|客户数|发票数", mid))

        score = 0.0
        # Match 2-char Chinese bigrams and English word tokens from aliases & display_name
        for tok in [mid, str(m.get("display_name") or ""), *(str(a) for a in (m.get("aliases") or ()))]:
            for w in re.findall(r"[a-z]{3,}", tok.lower()):
                if w not in {"the", "and", "for", "per", "usd", "value"} and w in q_low:
                    score += 3.0
            zh_runs = re.findall(r"[\u4e00-\u9fff]{2,}", tok)
            for run in zh_runs:
                for i in range(len(run) - 1):
                    bg = run[i : i + 2]
                    if bg in q_low:
                        score += 2.5
        # Domain keyword affinity bonuses
        if ("支付" in q_low or "付款" in q_low or "gmv" in q_low) and ("payment" in mid or "支付" in blob):
            score += 4.0
        if ("运费" in q_low or "物流" in q_low) and "freight" in mid:
            score += 6.0
        if ("商品" in q_low or "销售" in q_low) and ("item" in mid or "revenue" in mid):
            score += 3.0
        if ("实收" in q_low or "现金" in q_low or "回款" in q_low) and ("cash" in mid or "collection" in mid):
            score += 4.0
        if ("增值" in q_low or "addon" in q_low) and "addon" in mid:
            score += 6.0
        if ("确认收入" in q_low or "营收" in q_low) and "recognized" in mid:
            score += 6.0
        if wants_avg and m_is_avg:
            score += 5.0
        if wants_count and m_is_count:
            score += 4.0
        if score > 0:
            if not wants_avg and m_is_avg:
                score -= 3.5
            if not wants_count and m_is_count:
                score -= 2.0
            if best_fuzzy is None or score > best_fuzzy[0]:
                best_fuzzy = (score, m)
    if best_fuzzy is not None and best_fuzzy[0] > 0:
        return best_fuzzy[1]

    # 3. Fallback: prefer primary additive monetary metric over average or count metrics
    for m in metrics:
        mid = str(m["metric_id"]).lower()
        if not m.get("is_count") and not mid.startswith("avg_"):
            return m
    for m in metrics:
        if not m.get("is_count"):
            return m
    return metrics[0]


def _parse_scope_predicates(
    default_scope: str,
    fact_table: str,
    fact_meta: dict[str, Any],
    detail_table: Optional[str],
    detail_meta: Optional[dict[str, Any]],
) -> tuple[str, str]:
    """Split a MetricContract `default_scope` string into safe SQL predicates for `f` (fact) and `d` (detail)."""
    scope = (default_scope or "").strip()
    if not scope or re.search(r"all\s+(?:placed\s+)?orders|all\s+rows|unfiltered", scope, re.I):
        return "", ""

    parent_preds: list[str] = []
    detail_preds: list[str] = []
    fact_cols = {str(c["name"]).lower(): str(c["name"]) for c in fact_meta.get("columns", [])}
    detail_cols = (
        {str(c["name"]).lower(): str(c["name"]) for c in detail_meta.get("columns", [])}
        if detail_meta
        else {}
    )

    # Handle explicit "table.col = 'val'" clauses separated by AND
    clauses = re.split(r"\s+AND\s+", scope, flags=re.IGNORECASE)
    for clause in clauses:
        cl = clause.strip()
        m = re.fullmatch(r"(?:([A-Za-z_][A-Za-z0-9_]*)\.)?([A-Za-z_][A-Za-z0-9_]*)\s*=\s*'([^']+)'", cl)
        if m:
            tbl_ref, col_ref, val = m.group(1), m.group(2), m.group(3)
            val_esc = val.replace("'", "''")
            if tbl_ref and tbl_ref.lower() == fact_table.lower() and col_ref.lower() in fact_cols:
                parent_preds.append(f'f."{fact_cols[col_ref.lower()]}" = \'{val_esc}\'')
            elif tbl_ref and detail_table and tbl_ref.lower() == detail_table.lower() and col_ref.lower() in detail_cols:
                detail_preds.append(f'd."{detail_cols[col_ref.lower()]}" = \'{val_esc}\'')
            elif col_ref.lower() in fact_cols:
                parent_preds.append(f'f."{fact_cols[col_ref.lower()]}" = \'{val_esc}\'')
            elif detail_table and col_ref.lower() in detail_cols:
                detail_preds.append(f'd."{detail_cols[col_ref.lower()]}" = \'{val_esc}\'')
            continue

        # Handle shorthand status value like default_scope="delivered" -> match against fact table *status enum!
        if re.fullmatch(r"[A-Za-z_][A-Za-z0-9_-]*", cl):
            for col in fact_meta.get("columns", []):
                cname = str(col["name"])
                if cname.lower() == "status" or cname.lower().endswith("_status"):
                    enums = {str(v).lower(): str(v) for v in (col.get("enum_values") or ()) if v is not None}
                    if cl.lower() in enums:
                        val_esc = enums[cl.lower()].replace("'", "''")
                        parent_preds.append(f'f."{cname}" = \'{val_esc}\'')
                        break

    return " AND ".join(parent_preds), " AND ".join(detail_preds)


def _find_join_cols(
    left_table: str,
    right_table: str,
    relationships: list[dict[str, Any]],
) -> Optional[tuple[str, str]]:
    """Return (left_col, right_col) from profile relationships."""
    for rel in relationships:
        lt, lc = str(rel["left_table"]), str(rel["left_column"])
        rt, rc = str(rel["right_table"]), str(rel["right_column"])
        if lt == left_table and rt == right_table:
            return lc, rc
        if rt == left_table and lt == right_table:
            return rc, lc
    return None


def _build_metric_binding(workspace: Workspace, spec: dict[str, Any]) -> _MetricBinding:
    profile = workspace.load_profile()
    tables_by_name = {str(t["table"]): t for t in (profile.get("tables") or ())}
    relationships = profile.get("relationships") or []
    req_tables = [str(t) for t in (spec.get("required_tables") or ()) if str(t) in tables_by_name]
    if not req_tables:
        raise ValueError(f"Metric {spec['metric_id']!r} has no resolvable required_tables in workspace profile.")

    # Resolve time_col and fact_table (the required table owning time_field!)
    raw_time = str(spec.get("time_field") or "").strip()
    time_tbl_hint = raw_time.split(".")[0] if "." in raw_time else None
    time_col = raw_time.split(".")[-1] if raw_time else ""

    fact_table: Optional[str] = None
    if time_tbl_hint and time_tbl_hint in tables_by_name:
        fact_table = time_tbl_hint
    else:
        for t in req_tables:
            cols = {str(c["name"]).lower(): str(c["name"]) for c in tables_by_name[t].get("columns", [])}
            if time_col and time_col.lower() in cols:
                fact_table = t
                time_col = cols[time_col.lower()]
                break
    if fact_table is None:
        fact_table = req_tables[0]
        if not time_col:
            for c in tables_by_name[fact_table].get("columns", []):
                if any(k in str(c.get("type", "")).upper() for k in ("TIMESTAMP", "DATE")):
                    time_col = str(c["name"])
                    break

    fact_meta = tables_by_name[fact_table]
    fact_pk = _pick_pk(fact_meta) or str(fact_meta["columns"][0]["name"])
    other_tables = [t for t in req_tables if t != fact_table]

    mid = str(spec["metric_id"])
    formula = str(spec.get("formula_hint") or spec.get("formula") or "")
    defn = str(spec.get("definition") or "")
    rules_blob = " ".join(str(r) for r in (spec.get("critical_rules") or ()))
    meta_blob = f"{mid} {formula} {defn} {rules_blob}"

    is_avg = bool(re.search(r"\bavg\b|average|per\s+(?:order|invoice)|单均|平均每", meta_blob, re.I))
    is_count = bool(
        spec.get("is_count")
        or (not is_avg and re.search(r"count\s*\(|_count$|^unique_|独立客户|订单数|发票数|付费客户数", meta_blob, re.I))
    )

    # 1. Count metrics
    if is_count:
        parent_where, _ = _parse_scope_predicates(
            str(spec.get("default_scope") or ""), fact_table, fact_meta, None, None
        )
        # Check COUNT(DISTINCT table.col) in formula/rules
        ent_table: Optional[str] = None
        ent_join: Optional[str] = None
        ent_col: Optional[str] = None
        count_col_match = re.search(r"COUNT\s*\(\s*DISTINCT\s+(?:([A-Za-z_][A-Za-z0-9_]*)\.)?([A-Za-z_][A-Za-z0-9_]*)\s*\)", meta_blob, re.I)
        if count_col_match:
            ctbl, ccol = count_col_match.group(1), count_col_match.group(2)
            fact_cols = {str(c["name"]).lower(): str(c["name"]) for c in fact_meta.get("columns", [])}
            if ctbl and ctbl in other_tables:
                jc = _find_join_cols(fact_table, ctbl, relationships)
                if jc:
                    ent_table, ent_join, ent_col = ctbl, jc[0], ccol
            elif ccol.lower() in fact_cols:
                ent_col = fact_cols[ccol.lower()]
            elif other_tables:
                for ot in other_tables:
                    ocols = {str(c["name"]).lower(): str(c["name"]) for c in tables_by_name[ot].get("columns", [])}
                    if ccol.lower() in ocols:
                        jc = _find_join_cols(fact_table, ot, relationships)
                        if jc:
                            ent_table, ent_join, ent_col = ot, jc[0], ocols[ccol.lower()]
                            break
        # Fallback: when required_tables includes an entity table (e.g. `customers` for `unique_customers`),
        # resolve the explicitly named identifier column (e.g. `customer_unique_id`) from definition/rules.
        if ent_table is None and other_tables:
            for ot in other_tables:
                jc = _find_join_cols(fact_table, ot, relationships)
                if not jc:
                    continue
                ocols = [str(c["name"]) for c in tables_by_name[ot].get("columns", [])]
                matched_col = next(
                    (
                        c
                        for c in sorted(ocols, key=len, reverse=True)
                        if re.search(rf"(?<![A-Za-z0-9_]){re.escape(c)}(?![A-Za-z0-9_])", meta_blob, re.I)
                    ),
                    None,
                )
                if matched_col is None:
                    matched_col = next(
                        (c for c in ocols if "unique_id" in c.lower()),
                        _pick_pk(tables_by_name[ot]),
                    )
                if matched_col:
                    ent_table, ent_join, ent_col = ot, jc[0], matched_col
                    break
        return _MetricBinding(
            metric_id=mid,
            display_name=str(spec.get("display_name") or mid),
            metric_kind="count",
            fact_table=fact_table,
            fact_pk=fact_pk,
            time_col=time_col,
            parent_where=parent_where,
            entity_table=ent_table,
            entity_join_col=ent_join,
            entity_count_col=ent_col or fact_pk,
            contract_dict=spec,
        )

    # 2. Additive or Average monetary metrics (either on fact_table or on a 1:N detail_table)
    detail_table = other_tables[0] if other_tables else None
    detail_meta = tables_by_name.get(detail_table) if detail_table else None
    detail_join_col: Optional[str] = None
    if detail_table:
        jc = _find_join_cols(fact_table, detail_table, relationships)
        if jc is None:
            raise ValueError(f"No FK join relationship between {fact_table!r} and {detail_table!r}")
        fact_pk = jc[0]
        detail_join_col = jc[1]

    parent_where, detail_where = _parse_scope_predicates(
        str(spec.get("default_scope") or ""), fact_table, fact_meta, detail_table, detail_meta
    )

    # Resolve numeric expression on detail_table (if present) or fact_table
    target_tbl = detail_table or fact_table
    target_meta = detail_meta or fact_meta
    alias = "d" if detail_table else "f"
    target_num_cols = [
        str(c["name"])
        for c in target_meta.get("columns", [])
        if any(k in str(c.get("type", "")).upper() for k in ("INT", "DOUBLE", "FLOAT", "DECIMAL", "NUMERIC", "REAL"))
    ]

    value_expr = ""
    # Check formula for arithmetic difference like "amount_usd - refund_amount_usd"
    diff_m = re.search(
        r"(?:[A-Za-z_][A-Za-z0-9_]*\.)?([A-Za-z_][A-Za-z0-9_]*)\s*-\s*(?:[A-Za-z_][A-Za-z0-9_]*\.)?([A-Za-z_][A-Za-z0-9_]*)",
        f"{formula} {defn}",
    )
    if diff_m:
        c1, c2 = diff_m.group(1), diff_m.group(2)
        low_map = {c.lower(): c for c in target_num_cols}
        if c1.lower() in low_map and c2.lower() in low_map:
            value_expr = f'({alias}."{low_map[c1.lower()]}" - {alias}."{low_map[c2.lower()]}")'

    if not value_expr:
        # Match explicit column name in strict priority order: formula -> definition -> metric_id -> rules
        for text_src in (formula, defn, mid, rules_blob):
            for col in sorted(target_num_cols, key=len, reverse=True):
                if re.search(rf"(?<![A-Za-z0-9_]){re.escape(col)}(?![A-Za-z0-9_])", text_src, re.I):
                    value_expr = f'{alias}."{col}"'
                    break
            if value_expr:
                break

    if not value_expr and target_num_cols:
        # Heuristic fallback: pick monetary value column while excluding sequence/installment/count/id integers
        non_seq_cols = [
            c
            for c in target_num_cols
            if not re.search(r"sequential|installment|index|\bseq\b|_seq$|_num$|count|_id$|^id$", c, re.I)
        ]
        search_pool = non_seq_cols or target_num_cols
        for col in search_pool:
            if re.search(r"value|amount|subtotal|total|price|revenue|freight|payment", col, re.I):
                value_expr = f'{alias}."{col}"'
                break
        if not value_expr:
            value_expr = f'{alias}."{search_pool[0]}"'

    # Handle special case: average metric referencing a net-cash detail table with refund_amount_usd
    if is_avg and detail_table and not diff_m:
        low_map = {c.lower(): c for c in target_num_cols}
        if "amount_usd" in low_map and "refund_amount_usd" in low_map and re.search(r"net|净", meta_blob, re.I):
            value_expr = f'({alias}."{low_map["amount_usd"]}" - {alias}."{low_map["refund_amount_usd"]}")'

    return _MetricBinding(
        metric_id=mid,
        display_name=str(spec.get("display_name") or mid),
        metric_kind="average" if is_avg else "additive",
        fact_table=fact_table,
        fact_pk=fact_pk,
        time_col=time_col,
        parent_where=parent_where,
        detail_table=detail_table,
        detail_join_col=detail_join_col,
        detail_where=detail_where,
        value_expr=value_expr,
        contract_dict=spec,
    )


def discover_dimensions(
    workspace: Workspace,
    binding: _MetricBinding,
    *,
    requested_dimensions: Optional[list[str]] = None,
    max_dimensions: int = 3,
) -> list[_DimensionCandidate]:
    """Discover zero-fanout categorical business dimensions reachable from the metric's fact table."""
    profile = workspace.load_profile()
    tables_by_name = {str(t["table"]): t for t in (profile.get("tables") or ())}
    relationships = profile.get("relationships") or []

    # Columns already pinned to a single constant by default_scope shouldn't be drilled down
    pinned_cols = {
        m.group(1).lower()
        for m in re.finditer(r'"([A-Za-z_][A-Za-z0-9_]*)"\s*=', f"{binding.parent_where} {binding.detail_where}")
    }

    candidates: list[_DimensionCandidate] = []
    seen_cols: set[tuple[str, str]] = set()

    def _is_good_dim_col(col: dict[str, Any]) -> bool:
        cname = str(col["name"])
        clow = cname.lower()
        if clow in pinned_cols:
            return False
        if clow.endswith("_id") or clow == "id" or "zip" in clow or "name" == clow or "company_name" in clow:
            return False
        ctype = str(col.get("type") or "").upper()
        if not any(k in ctype for k in ("VARCHAR", "TEXT", "CHAR", "STRING")):
            return False
        dist = int(col.get("distinct_count") or 0)
        return 2 <= dist <= 40

    # 1. 1-hop N:1 or 1:1 FK join to parent/dimension tables whose join key is a PK (ZERO fanout!)
    for rel in relationships:
        lt, lc = str(rel["left_table"]), str(rel["left_column"])
        rt, rc = str(rel["right_table"]), str(rel["right_column"])
        if lt == binding.fact_table and rt in tables_by_name:
            dim_tbl, f_col, d_col = rt, lc, rc
        elif rt == binding.fact_table and lt in tables_by_name:
            dim_tbl, f_col, d_col = lt, rc, lc
        else:
            continue
        dim_meta = tables_by_name[dim_tbl]
        dim_pks = {str(k).lower() for k in (dim_meta.get("primary_key_candidates") or ())}
        if d_col.lower() not in dim_pks:
            continue  # Strictly enforce 1:1 / N:1 uniqueness on the dimension join key (zero fanout!)
        for col in dim_meta.get("columns", []):
            if _is_good_dim_col(col) and (dim_tbl, str(col["name"])) not in seen_cols:
                seen_cols.add((dim_tbl, str(col["name"])))
                candidates.append(
                    _DimensionCandidate(
                        dimension=f"{dim_tbl}.{col['name']}",
                        table=dim_tbl,
                        column=str(col["name"]),
                        join_kind="parent_fk",
                        fact_join_col=f_col,
                        dim_join_col=d_col,
                        distinct_count=int(col.get("distinct_count") or 0),
                    )
                )

    # 2. Direct detail-table categorical columns when metric is an additive sum directly on that detail table
    if binding.detail_table and binding.metric_kind == "additive" and binding.detail_table in tables_by_name:
        d_meta = tables_by_name[binding.detail_table]
        for col in d_meta.get("columns", []):
            if _is_good_dim_col(col) and (binding.detail_table, str(col["name"])) not in seen_cols:
                seen_cols.add((binding.detail_table, str(col["name"])))
                candidates.append(
                    _DimensionCandidate(
                        dimension=f"{binding.detail_table}.{col['name']}",
                        table=binding.detail_table,
                        column=str(col["name"]),
                        join_kind="detail_same",
                        distinct_count=int(col.get("distinct_count") or 0),
                    )
                )

    # 3. Direct 0-hop categorical columns on fact_table itself (e.g. order_status when all statuses included)
    f_meta = tables_by_name[binding.fact_table]
    for col in f_meta.get("columns", []):
        if _is_good_dim_col(col) and (binding.fact_table, str(col["name"])) not in seen_cols:
            seen_cols.add((binding.fact_table, str(col["name"])))
            candidates.append(
                _DimensionCandidate(
                    dimension=f"{binding.fact_table}.{col['name']}",
                    table=binding.fact_table,
                    column=str(col["name"]),
                    join_kind="fact",
                    distinct_count=int(col.get("distinct_count") or 0),
                )
            )

    if requested_dimensions:
        req_low = {r.lower() for r in requested_dimensions}
        filtered = [
            c
            for c in candidates
            if c.dimension.lower() in req_low or c.column.lower() in req_low
        ]
        if filtered:
            return filtered[:max_dimensions]

    # Prefer business-meaningful segmentation columns first, then compact cardinality
    def _dim_rank(c: _DimensionCandidate) -> tuple[int, int, str]:
        prefer = 0 if re.search(r"state|region|segment|tier|plan|industry|category|payment_type|payment_method|channel", c.column, re.I) else 1
        kind_ord = 0 if c.join_kind == "parent_fk" else (1 if c.join_kind == "detail_same" else 2)
        return (prefer, kind_ord, c.dimension)

    candidates.sort(key=_dim_rank)
    return candidates[:max_dimensions]


def _build_baseline_sql(b: _MetricBinding, base_p: PeriodSpec, comp_p: PeriodSpec) -> str:
    """Build fanout-safe, half-open two-period baseline SQL returning [base_vol, base_val, comp_vol, comp_val]."""
    ts = f'f."{b.time_col}"'
    b_cond = f"{ts} >= '{base_p.start}' AND {ts} < '{base_p.end}'"
    c_cond = f"{ts} >= '{comp_p.start}' AND {ts} < '{comp_p.end}'"
    span_cond = f"(({b_cond}) OR ({c_cond}))"
    where_parts = [span_cond]
    if b.parent_where:
        where_parts.append(b.parent_where)
    where_sql = " AND ".join(where_parts)

    if b.metric_kind == "count":
        if b.entity_table and b.entity_join_col and b.entity_count_col:
            count_target = f'e."{b.entity_count_col}"'
            join_sql = f'JOIN "{b.entity_table}" e ON f."{b.entity_join_col}" = e."{b.entity_join_col}"'
        else:
            count_target = f'f."{b.entity_count_col or b.fact_pk}"'
            join_sql = ""
        return (
            f"SELECT "
            f"COUNT(DISTINCT CASE WHEN {b_cond} THEN {count_target} END) AS base_volume, "
            f"COUNT(DISTINCT CASE WHEN {b_cond} THEN {count_target} END) AS base_metric, "
            f"COUNT(DISTINCT CASE WHEN {c_cond} THEN {count_target} END) AS comp_volume, "
            f"COUNT(DISTINCT CASE WHEN {c_cond} THEN {count_target} END) AS comp_metric "
            f'FROM "{b.fact_table}" f {join_sql} WHERE {where_sql}'
        ).strip()

    if b.detail_table and b.detail_join_col:
        d_where = f"WHERE {b.detail_where}" if b.detail_where else ""
        agg_fn = "AVG" if b.metric_kind == "average" else "SUM"
        return (
            f"WITH detail_agg AS ("
            f'SELECT d."{b.detail_join_col}" AS jk, SUM({b.value_expr}) AS per_parent_val '
            f'FROM "{b.detail_table}" d {d_where} GROUP BY d."{b.detail_join_col}") '
            f"SELECT "
            f'COUNT(DISTINCT CASE WHEN {b_cond} THEN f."{b.fact_pk}" END) AS base_volume, '
            f"COALESCE({agg_fn}(CASE WHEN {b_cond} THEN detail_agg.per_parent_val END), 0.0) AS base_metric, "
            f'COUNT(DISTINCT CASE WHEN {c_cond} THEN f."{b.fact_pk}" END) AS comp_volume, '
            f"COALESCE({agg_fn}(CASE WHEN {c_cond} THEN detail_agg.per_parent_val END), 0.0) AS comp_metric "
            f'FROM "{b.fact_table}" f '
            f'JOIN detail_agg ON f."{b.fact_pk}" = detail_agg.jk '
            f"WHERE {where_sql}"
        )

    agg_fn = "AVG" if b.metric_kind == "average" else "SUM"
    return (
        f"SELECT "
        f'COUNT(DISTINCT CASE WHEN {b_cond} THEN f."{b.fact_pk}" END) AS base_volume, '
        f"COALESCE({agg_fn}(CASE WHEN {b_cond} THEN {b.value_expr} END), 0.0) AS base_metric, "
        f'COUNT(DISTINCT CASE WHEN {c_cond} THEN f."{b.fact_pk}" END) AS comp_volume, '
        f"COALESCE({agg_fn}(CASE WHEN {c_cond} THEN {b.value_expr} END), 0.0) AS comp_metric "
        f'FROM "{b.fact_table}" f WHERE {where_sql}'
    )


def _build_dimension_sql(
    b: _MetricBinding,
    dim: _DimensionCandidate,
    base_p: PeriodSpec,
    comp_p: PeriodSpec,
) -> str:
    """Build fanout-safe two-period grouped SQL returning [dim_value, base_vol, base_val, comp_vol, comp_val]."""
    ts = f'f."{b.time_col}"'
    b_cond = f"{ts} >= '{base_p.start}' AND {ts} < '{base_p.end}'"
    c_cond = f"{ts} >= '{comp_p.start}' AND {ts} < '{comp_p.end}'"
    span_cond = f"(({b_cond}) OR ({c_cond}))"
    where_parts = [span_cond]
    if b.parent_where:
        where_parts.append(b.parent_where)
    where_sql = " AND ".join(where_parts)

    if dim.join_kind == "detail_same" and b.detail_table and b.detail_join_col:
        # Join directly against the PK-unique fact table (zero fanout because f.<fact_pk> is unique)
        # so L2 recognizes `f` as a unique parent and `d` as the sole detail table.
        dim_expr = f'COALESCE(CAST(d."{dim.column}" AS VARCHAR), \'(NULL)\')'
        d_where_clause = f" AND ({b.detail_where})" if b.detail_where else ""
        return (
            f"SELECT {dim_expr} AS dim_value, "
            f'COUNT(DISTINCT CASE WHEN {b_cond} THEN f."{b.fact_pk}" END) AS base_volume, '
            f"COALESCE(SUM(CASE WHEN {b_cond} THEN {b.value_expr} END), 0.0) AS base_metric, "
            f'COUNT(DISTINCT CASE WHEN {c_cond} THEN f."{b.fact_pk}" END) AS comp_volume, '
            f"COALESCE(SUM(CASE WHEN {c_cond} THEN {b.value_expr} END), 0.0) AS comp_metric "
            f'FROM "{b.fact_table}" f '
            f'JOIN "{b.detail_table}" d ON f."{b.fact_pk}" = d."{b.detail_join_col}" '
            f"WHERE {where_sql}{d_where_clause} "
            f"GROUP BY {dim_expr} ORDER BY dim_value"
        )

    dim_join_sql = ""
    if dim.join_kind == "parent_fk" and dim.fact_join_col and dim.dim_join_col:
        dim_join_sql = f'LEFT JOIN "{dim.table}" dim_t ON f."{dim.fact_join_col}" = dim_t."{dim.dim_join_col}"'
        dim_expr = f'COALESCE(CAST(dim_t."{dim.column}" AS VARCHAR), \'(NULL)\')'
    else:
        dim_expr = f'COALESCE(CAST(f."{dim.column}" AS VARCHAR), \'(NULL)\')'

    if b.metric_kind == "count":
        ent_join = ""
        if b.entity_table and b.entity_join_col and b.entity_count_col:
            if b.entity_table == dim.table and dim.join_kind == "parent_fk":
                count_target = f'dim_t."{b.entity_count_col}"'
            else:
                ent_join = f'JOIN "{b.entity_table}" e ON f."{b.entity_join_col}" = e."{b.entity_join_col}"'
                count_target = f'e."{b.entity_count_col}"'
        else:
            count_target = f'f."{b.entity_count_col or b.fact_pk}"'
        return (
            f"SELECT {dim_expr} AS dim_value, "
            f"COUNT(DISTINCT CASE WHEN {b_cond} THEN {count_target} END) AS base_volume, "
            f"COUNT(DISTINCT CASE WHEN {b_cond} THEN {count_target} END) AS base_metric, "
            f"COUNT(DISTINCT CASE WHEN {c_cond} THEN {count_target} END) AS comp_volume, "
            f"COUNT(DISTINCT CASE WHEN {c_cond} THEN {count_target} END) AS comp_metric "
            f'FROM "{b.fact_table}" f {dim_join_sql} {ent_join} '
            f"WHERE {where_sql} GROUP BY {dim_expr} ORDER BY dim_value"
        )

    agg_fn = "AVG" if b.metric_kind == "average" else "SUM"
    if b.detail_table and b.detail_join_col:
        d_where = f"WHERE {b.detail_where}" if b.detail_where else ""
        return (
            f"WITH detail_agg AS ("
            f'SELECT d."{b.detail_join_col}" AS jk, SUM({b.value_expr}) AS per_parent_val '
            f'FROM "{b.detail_table}" d {d_where} GROUP BY d."{b.detail_join_col}") '
            f"SELECT {dim_expr} AS dim_value, "
            f'COUNT(DISTINCT CASE WHEN {b_cond} THEN f."{b.fact_pk}" END) AS base_volume, '
            f"COALESCE({agg_fn}(CASE WHEN {b_cond} THEN detail_agg.per_parent_val END), 0.0) AS base_metric, "
            f'COUNT(DISTINCT CASE WHEN {c_cond} THEN f."{b.fact_pk}" END) AS comp_volume, '
            f"COALESCE({agg_fn}(CASE WHEN {c_cond} THEN detail_agg.per_parent_val END), 0.0) AS comp_metric "
            f'FROM "{b.fact_table}" f '
            f'JOIN detail_agg ON f."{b.fact_pk}" = detail_agg.jk '
            f"{dim_join_sql} "
            f"WHERE {where_sql} GROUP BY {dim_expr} ORDER BY dim_value"
        )

    return (
        f"SELECT {dim_expr} AS dim_value, "
        f'COUNT(DISTINCT CASE WHEN {b_cond} THEN f."{b.fact_pk}" END) AS base_volume, '
        f"COALESCE({agg_fn}(CASE WHEN {b_cond} THEN {b.value_expr} END), 0.0) AS base_metric, "
        f'COUNT(DISTINCT CASE WHEN {c_cond} THEN f."{b.fact_pk}" END) AS comp_volume, '
        f"COALESCE({agg_fn}(CASE WHEN {c_cond} THEN {b.value_expr} END), 0.0) AS comp_metric "
        f'FROM "{b.fact_table}" f {dim_join_sql} '
        f"WHERE {where_sql} GROUP BY {dim_expr} ORDER BY dim_value"
    )


def _check_periods_within_coverage(
    db: EvidenceDB,
    fact_table: str,
    time_col: str,
    base_p: PeriodSpec,
    comp_p: PeriodSpec,
) -> Optional[dict[str, Any]]:
    """Return a structured coverage gap dict if either comparison period is completely outside DB coverage."""
    probe = db.execute(
        f'SELECT CAST(MIN("{time_col}") AS VARCHAR), CAST(MAX("{time_col}") AS VARCHAR) FROM "{fact_table}"'
    )
    rows = probe.get("rows") or []
    if not rows or rows[0][0] is None or rows[0][1] is None:
        return {"kind": "empty_table", "field": f"{fact_table}.{time_col}"}
    db_min_s, db_max_s = str(rows[0][0])[:10], str(rows[0][1])[:10]
    db_min = date.fromisoformat(db_min_s)
    db_max = date.fromisoformat(db_max_s)

    for p in (base_p, comp_p):
        ps = date.fromisoformat(p.start)
        pe = date.fromisoformat(p.end)
        if pe <= db_min or ps > db_max:
            return {
                "kind": "outside_coverage",
                "field": f"{fact_table}.{time_col}",
                "out_of_range_period": p.to_dict(),
                "observed_coverage": [db_min_s, db_max_s],
            }
    return None


def _build_evidence_result_for_l4(report: DiagnosticReport) -> dict[str, Any]:
    """Assemble a consolidated SQL-grounded numeric table covering every verified Step 1-3 figure."""
    rows: list[list[Any]] = []
    if report.baseline_value is not None and report.comparison_value is not None:
        rows.append(
            [
                "baseline",
                report.baseline_value,
                report.comparison_value,
                report.absolute_delta,
                report.pct_change,
            ]
        )
    if report.factor_decomposition is not None:
        for f in report.factor_decomposition.factors:
            rows.append([f.factor, f.base_value, f.comp_value, f.contribution_value, f.contribution_share])
            if f.pct_change is not None:
                rows.append([f"{f.factor}_pct", f.delta, f.pct_change, 0.0, 0.0])
    for bd in report.dimension_breakdowns:
        if not bd.reconciled:
            rows.append([f"{bd.dimension}_gap", bd.reconciliation_gap, bd.total_base, bd.total_comp, bd.total_delta])
        seen_s = set()
        candidates_s = ([bd.primary_driver] if bd.primary_driver else []) + [*bd.top_positive_drivers[:3], *bd.top_negative_drags[:3]]
        for sl in candidates_s:
            if sl.value in seen_s:
                continue
            seen_s.add(sl.value)
            rows.append([sl.value, sl.base_value, sl.comp_value, sl.delta, sl.share_of_total_delta])
            if sl.pct_change is not None:
                rows.append([f"{sl.value}_pct", sl.pct_change, sl.base_volume, sl.comp_volume, 0.0])
    return {
        "columns": ["item", "v1", "v2", "v3", "v4"],
        "rows": rows,
        "returned_rows": len(rows),
        "truncated": False,
    }


def _render_deterministic_summary(report: DiagnosticReport) -> str:
    """Render a crisp, 100%-grounded attribution report directly from verified Step 1-3 outputs."""
    bp, cp = report.base_period, report.comp_period
    assert bp is not None and cp is not None
    dir_cn = "上升" if report.direction == "increase" else ("下降" if report.direction == "decrease" else "持平")
    pct_str = f"（{report.pct_change:+.2f}%）" if report.pct_change is not None else ""
    lines = [
        f"### 1. 现象核实（{report.metric_display_name} / `{report.metric_id}`）",
        f"- **{bp.label} → {cp.label}**：由 **{report.baseline_value:,.2f}** 变为 **{report.comparison_value:,.2f}**，净变化 **{report.absolute_delta:+,.2f}**{pct_str}，整体呈**{dir_cn}**趋势。",
    ]

    if report.factor_decomposition and report.factor_decomposition.factors:
        fd = report.factor_decomposition
        lines.append(f"\n### 2. 确定性因子分解（`{fd.method}`，残差 `{fd.residual}`）")
        for f in fd.factors:
            sh = f"（贡献占比 {f.contribution_share:+.2f}%）" if f.contribution_share is not None else ""
            lines.append(
                f"- **{f.label}**：{f.base_value:,.2f} → {f.comp_value:,.2f}，对总变化贡献 **{f.contribution_value:+,.2f}**{sh}。"
            )

    if report.dimension_breakdowns:
        lines.append("\n### 3. 受控维度下钻（L1–L3 校验 + 加总对账）")
        for bd in report.dimension_breakdowns:
            rec_tag = "对账一致" if bd.reconciled else f"存在差额 {bd.reconciliation_gap:,.2f}"
            lines.append(f"- **维度 `{bd.dimension}`**（{rec_tag}，回执 `{bd.receipt_id}`）：")
            if bd.primary_driver is not None:
                pd = bd.primary_driver
                sh = f"（占总变化 {pd.share_of_total_delta:+.2f}%）" if pd.share_of_total_delta is not None else ""
                lines.append(
                    f"  - 主因切片 **`{pd.value}`**：{pd.base_value:,.2f} → {pd.comp_value:,.2f}，贡献 **{pd.delta:+,.2f}**{sh}。"
                )
            # Show opposite-direction counter-driver if present
            counters = bd.top_negative_drags if report.direction == "increase" else bd.top_positive_drivers
            if counters:
                cd = counters[0]
                lines.append(
                    f"  - 主要反向对冲 **`{cd.value}`**：{cd.base_value:,.2f} → {cd.comp_value:,.2f}（{cd.delta:+,.2f}）。"
                )

    lines.append(
        "\n> **可验证声明**：以上现象核实、因子分解与维度下钻均基于只读 DuckDB 实算与 L1–L4 确定性核验，仅陈述数据支持的统计分解贡献，不直接断言外部业务因果。"
    )
    return "\n".join(lines)


class DiagnosticWorkflow:
    """4-Step Verifiable What -> Why Diagnostic Attribution Engine."""

    def __init__(self, *, timeout: float = 5.0) -> None:
        self.timeout = timeout

    def run(
        self,
        workspace: Workspace,
        question: str,
        *,
        metric_id: Optional[str] = None,
        base_period: Optional[PeriodSpec] = None,
        comp_period: Optional[PeriodSpec] = None,
        dimensions: Optional[list[str]] = None,
        max_dimensions: int = 3,
        client: Any = None,
    ) -> DiagnosticReport:
        started = time.monotonic()
        run_id = new_run_id()
        trace_id = new_trace_id()

        profile = workspace.load_profile()
        db = EvidenceDB(workspace.database_path, timeout=self.timeout)
        unique_parents = {
            str(t["table"]).lower(): {str(k).lower() for k in (t.get("primary_key_candidates") or ())}
            for t in (profile.get("tables") or ())
            if t.get("primary_key_candidates")
        }
        vp = VerificationPipeline(
            db,
            mode="generic",
            detail_tables=list(profile.get("detail_tables") or ()),
            unique_parent_tables=unique_parents or None,
        )

        # Step 0: Resolve metric contract & comparison periods.
        spec = _resolve_metric_spec(workspace, metric_id, question)
        binding = _build_metric_binding(workspace, spec)

        if base_period is None or comp_period is None:
            parsed = parse_comparison_periods(question)
            if parsed is None:
                return DiagnosticReport(
                    workspace_id=workspace.workspace_id,
                    run_id=run_id,
                    trace_id=trace_id,
                    question=question,
                    decision=YELLOW,
                    metric_id=binding.metric_id,
                    metric_display_name=binding.display_name,
                    metric_kind=binding.metric_kind,
                    direction="unknown",
                    summary_markdown="未能从问题中解析出两个明确对比时间窗口（如 `2017年Q4 vs Q3` 或 `2025 vs 2024`），请补充基准期与对比期。",
                    limitations=["Missing two explicit comparison periods for attribution."],
                    elapsed_ms=round((time.monotonic() - started) * 1000, 1),
                )
            base_period, comp_period = parsed

        # Coverage Guard (L3 RED Gate): halt cleanly if either period lies outside observed data.
        cov_gap = _check_periods_within_coverage(db, binding.fact_table, binding.time_col, base_period, comp_period)
        if cov_gap is not None:
            return DiagnosticReport(
                workspace_id=workspace.workspace_id,
                run_id=run_id,
                trace_id=trace_id,
                question=question,
                decision=RED,
                metric_id=binding.metric_id,
                metric_display_name=binding.display_name,
                metric_kind=binding.metric_kind,
                base_period=base_period,
                comp_period=comp_period,
                direction="unknown",
                gap=cov_gap,
                summary_markdown=(
                    f"停止归因（`STOP_WITH_DATA_GAP`）：请求时间窗口 `{cov_gap['out_of_range_period']['label']}` "
                    f"超出 `{cov_gap['field']}` 的实际数据覆盖范围 `{cov_gap['observed_coverage']}`，无法进行有效归因。"
                ),
                limitations=[f"Requested period outside DB coverage: {cov_gap['observed_coverage']}"],
                elapsed_ms=round((time.monotonic() - started) * 1000, 1),
            )

        # Step 1: Execute & L1-L3 verify baseline two-period comparison.
        step_receipts: list[dict[str, Any]] = []
        base_sql = _build_baseline_sql(binding, base_period, comp_period)
        base_res = db.execute(base_sql)
        base_checks = vp.verify_sql_candidate(
            base_sql,
            base_res,
            metric_ids=[binding.metric_id],
            resolved_metrics=[binding.contract_dict],
        )
        base_fails = [c.check_id for c in base_checks if c.status == "FAIL"]
        base_rcp_id = new_receipt_id()
        base_receipt = build_receipt(
            {
                "sample": 1,
                "sql": base_sql,
                "result": base_res,
                "metric_ids": [binding.metric_id],
                "repairs": 0,
            },
            db,
            decision=YELLOW if base_fails else GREEN,
            votes=1,
            total=1,
            detail_tables=list(profile.get("detail_tables") or ()),
            receipt_id=base_rcp_id,
            run_id=run_id,
            trace_id=trace_id,
            task_id="step_1_baseline",
            checks=[c.to_dict() for c in base_checks],
        )
        base_receipt["diagnostic_step"] = "step_1_baseline"
        step_receipts.append(base_receipt)

        row0 = (base_res.get("rows") or [[0, 0, 0, 0]])[0]
        base_vol, base_val = float(row0[0] or 0.0), float(row0[1] or 0.0)
        comp_vol, comp_val = float(row0[2] or 0.0), float(row0[3] or 0.0)
        abs_delta = comp_val - base_val
        pct_change = round(abs_delta / abs(base_val) * 100.0, 2) if abs(base_val) > 1e-12 else None
        direction = "increase" if abs_delta > 1e-9 else ("decrease" if abs_delta < -1e-9 else "flat")

        if base_fails or (base_vol == 0.0 and comp_vol == 0.0):
            return DiagnosticReport(
                workspace_id=workspace.workspace_id,
                run_id=run_id,
                trace_id=trace_id,
                question=question,
                decision=YELLOW,
                metric_id=binding.metric_id,
                metric_display_name=binding.display_name,
                metric_kind=binding.metric_kind,
                base_period=base_period,
                comp_period=comp_period,
                baseline_value=round(base_val, 2),
                comparison_value=round(comp_val, 2),
                absolute_delta=round(abs_delta, 2),
                pct_change=pct_change,
                direction=direction,
                step_receipts=step_receipts,
                summary_markdown=f"Step 1 基线验证未通过（`{base_fails or 'zero_rows'}`），已中止归因并转人工复核。",
                limitations=[f"Baseline verification blocked: {base_fails or 'zero_rows'}"],
                elapsed_ms=round((time.monotonic() - started) * 1000, 1),
            )

        # Step 2: Deterministic Factor Decomposition (LMDI-I for additive; deferred Kitagawa-Mix for average)
        factor_decomp: Optional[FactorDecomposition] = None
        if binding.metric_kind == "additive":
            factor_decomp = decompose_volume_times_avg(base_vol, comp_vol, base_val, comp_val)
        elif binding.metric_kind == "count":
            factor_decomp = FactorDecomposition(
                method="Volume-Only",
                baseline_total=round(base_val, 2),
                comparison_total=round(comp_val, 2),
                total_delta=round(abs_delta, 2),
                residual=0.0,
                dominant_factor="volume",
                factors=[],
            )

        # Step 3: Guarded Multi-Dimension Drill-Down (L1-L3 + AuditReceipt + Additive Reconciliation)
        dim_candidates = discover_dimensions(
            workspace,
            binding,
            requested_dimensions=dimensions,
            max_dimensions=max_dimensions,
        )
        breakdowns: list[DimensionBreakdown] = []
        any_dim_fail = False
        first_dim_raw_slices: Optional[list[dict[str, Any]]] = None

        for dim in dim_candidates:
            dim_sql = _build_dimension_sql(binding, dim, base_period, comp_period)
            dim_res = db.execute(dim_sql)
            dim_checks = vp.verify_sql_candidate(
                dim_sql,
                dim_res,
                metric_ids=[binding.metric_id],
                resolved_metrics=[binding.contract_dict],
            )
            dim_fails = [c.check_id for c in dim_checks if c.status == "FAIL"]
            if dim_fails:
                any_dim_fail = True
            dim_rcp_id = new_receipt_id()
            dim_receipt = build_receipt(
                {
                    "sample": 1,
                    "sql": dim_sql,
                    "result": dim_res,
                    "metric_ids": [binding.metric_id],
                    "repairs": 0,
                },
                db,
                decision=YELLOW if dim_fails else GREEN,
                votes=1,
                total=1,
                detail_tables=list(profile.get("detail_tables") or ()),
                receipt_id=dim_rcp_id,
                run_id=run_id,
                trace_id=trace_id,
                task_id=f"step_3_dim_{dim.column}",
                checks=[c.to_dict() for c in dim_checks],
            )
            dim_receipt["diagnostic_step"] = f"step_3_dim_{dim.column}"
            step_receipts.append(dim_receipt)

            raw_slices = [
                {
                    "value": str(r[0]),
                    "base_volume": float(r[1] or 0.0),
                    "base_value": float(r[2] or 0.0),
                    "comp_volume": float(r[3] or 0.0),
                    "comp_value": float(r[4] or 0.0),
                }
                for r in (dim_res.get("rows") or ())
            ]
            if first_dim_raw_slices is None and raw_slices:
                first_dim_raw_slices = raw_slices

            bd = rank_dimension_slices(
                raw_slices,
                dimension=dim.dimension,
                table=dim.table,
                column=dim.column,
                metric_kind=binding.metric_kind,
                baseline_total=base_val,
                comparison_total=comp_val,
                top_k=5,
                receipt_id=dim_rcp_id,
                verification_status="FAIL" if dim_fails else "PASS",
            )
            breakdowns.append(bd)

        # For average metrics, compute exact Kitagawa-Shapley Rate vs Mix decomposition over the primary dimension!
        if binding.metric_kind == "average" and first_dim_raw_slices:
            factor_decomp = decompose_average_rate_vs_mix(first_dim_raw_slices, base_val, comp_val)

        # Select primary dimension driver (prefer reconciled dimensions with highest |share|)
        primary_dim_driver: Optional[dict[str, Any]] = None
        for bd in breakdowns:
            if bd.primary_driver is not None:
                primary_dim_driver = {
                    "dimension": bd.dimension,
                    "column": bd.column,
                    "slice": bd.primary_driver.value,
                    "base_value": bd.primary_driver.base_value,
                    "comp_value": bd.primary_driver.comp_value,
                    "delta": bd.primary_driver.delta,
                    "share_of_total_delta": bd.primary_driver.share_of_total_delta,
                    "reconciled": bd.reconciled,
                }
                break

        decision = YELLOW if any_dim_fail else GREEN
        report = DiagnosticReport(
            workspace_id=workspace.workspace_id,
            run_id=run_id,
            trace_id=trace_id,
            question=question,
            decision=decision,
            metric_id=binding.metric_id,
            metric_display_name=binding.display_name,
            metric_kind=binding.metric_kind,
            base_period=base_period,
            comp_period=comp_period,
            baseline_value=round(base_val, 2),
            comparison_value=round(comp_val, 2),
            absolute_delta=round(abs_delta, 2),
            pct_change=pct_change,
            direction=direction,
            factor_decomposition=factor_decomp,
            dimension_breakdowns=breakdowns,
            primary_factor=factor_decomp.dominant_factor if factor_decomp else None,
            primary_dimension_driver=primary_dim_driver,
            step_receipts=step_receipts,
            limitations=[
                "统计归因基于数据库实算分解，反映结构性贡献而非外部因果证明。"
            ],
        )

        # Step 4: Evidence-Locked Narrative + Mandatory L4 Prose Numeric Grounding!
        det_summary = _render_deterministic_summary(report)
        evidence_table = _build_evidence_result_for_l4(report)
        narrative = det_summary
        narrative_source = "deterministic"

        if client is not None and hasattr(client, "generate_text"):
            try:
                evidence_payload = {
                    "question": question,
                    "metric": f"{binding.display_name} ({binding.metric_id})",
                    "periods": [base_period.to_dict(), comp_period.to_dict()],
                    "baseline_value": report.baseline_value,
                    "comparison_value": report.comparison_value,
                    "absolute_delta": report.absolute_delta,
                    "pct_change": report.pct_change,
                    "factor_decomposition": factor_decomp.to_dict() if factor_decomp else None,
                    "top_dimension_drivers": [
                        {
                            "dimension": bd.dimension,
                            "primary_driver": bd.primary_driver.to_dict() if bd.primary_driver else None,
                        }
                        for bd in breakdowns
                    ],
                }
                msgs = [
                    {
                        "role": "system",
                        "content": (
                            "你是严谨的数据分析专家。只能使用给定 JSON 证据中的精确数字撰写简明中文归因结论，"
                            "严禁编造或自行估算 JSON 中不存在的任何数字或百分比。"
                        ),
                    },
                    {"role": "user", "content": json.dumps(evidence_payload, ensure_ascii=False)},
                ]
                reply = client.generate_text(msgs, temperature=0.0, max_tokens=512)
                candidate_prose = str(getattr(reply, "text", None) or getattr(reply, "content", None) or "").strip()
                if getattr(reply, "ok", False) and candidate_prose:
                    l4_llm = vp.verify_answer_prose(candidate_prose, evidence_table)
                    if l4_llm.status == "PASS":
                        narrative = candidate_prose
                        narrative_source = "llm_verified"
                        report.l4_grounding_check = l4_llm.to_dict()
                    else:
                        # L4 caught ungrounded LLM numbers -> hard fallback to 100%-grounded deterministic report!
                        narrative = det_summary
                        narrative_source = "deterministic_fallback_after_l4_catch"
                        report.l4_grounding_check = {
                            **l4_llm.to_dict(),
                            "fallback_applied": True,
                        }
            except Exception:
                narrative = det_summary
                narrative_source = "deterministic"

        if not report.l4_grounding_check:
            l4_det = vp.verify_answer_prose(narrative, evidence_table)
            report.l4_grounding_check = l4_det.to_dict()

        report.summary_markdown = narrative
        report.narrative_source = narrative_source
        report.elapsed_ms = round((time.monotonic() - started) * 1000, 1)
        return report
