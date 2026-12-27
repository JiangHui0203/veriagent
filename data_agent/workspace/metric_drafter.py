"""Deterministic + optional LLM-assisted MetricContract cold-start drafter with live L1/L2 DuckDB verification.

Given any Workspace (uploaded CSV/Parquet/DuckDB), inspects `profile.json` (tables, row counts,
PK candidates, FK relationships, 1:N detail_tables, enum values, temporal_coverage) to draft
ready-to-review MetricContracts, then executes and verifies EVERY draft's `sample_sql` through
`EvidenceDB` + `VerificationPipeline` (L1 + L2) before presenting it to the analyst.
"""

from __future__ import annotations

from dataclasses import asdict, dataclass, field
import re
from typing import Any, Optional

from ..harness.database import EvidenceDB
from ..verification.pipeline import VerificationPipeline
from .manager import Workspace


_MONEY_COL_RE = re.compile(
    r"(?:amount|revenue|value|price|payment|subtotal|total|fee|cost|freight|gmv|mrr|arr|usd|brl|cny|cash|charge)",
    re.IGNORECASE,
)
_EXCLUDE_NUM_COL_RE = re.compile(
    r"(?:^id$|_id$|_seq$|sequential|installment|zip|code|lat|lng|length|width|height|weight|qty|quantity|seats?|score|rating|rate|pct|percent|ratio|year|month|day|unit_price|list_price)",
    re.IGNORECASE,
)
_NUMERIC_TYPES = ("INT", "BIGINT", "SMALLINT", "TINYINT", "HUGEINT", "DOUBLE", "FLOAT", "REAL", "DECIMAL", "NUMERIC")
_TEMPORAL_TYPES = ("TIMESTAMP", "DATE", "DATETIME")
_PREFERRED_TIME_COL_RE = re.compile(r"(?:purchase|issued|created|order_date|invoice_date|paid|event|date|timestamp)", re.IGNORECASE)
_POSITIVE_STATUS_VALS = ("delivered", "paid", "completed", "active", "settled", "approved", "fulfilled")
_NEGATIVE_STATUS_VALS = ("canceled", "cancelled", "void", "failed", "refunded", "churned", "unavailable")
_DISCRIMINATOR_COL_RE = re.compile(r"(?:type|kind|category|plan|tier|channel)$", re.IGNORECASE)


@dataclass
class DraftedMetricContract:
    metric_id: str
    display_name: str
    definition: str
    grain: str
    time_field: Optional[str]
    default_scope: str
    required_tables: list[str]
    critical_rules: list[str] = field(default_factory=list)
    aliases: list[str] = field(default_factory=list)
    formula_hint: str = ""
    is_count: bool = False
    sample_sql: str = ""
    sample_value: Any = None
    verified: bool = False
    verification_checks: list[dict[str, Any]] = field(default_factory=list)
    trap_warnings: list[str] = field(default_factory=list)
    confidence: float = 0.85

    def to_upsert_payload(self) -> dict[str, Any]:
        return {
            "metric_id": self.metric_id,
            "display_name": self.display_name,
            "definition": self.definition,
            "grain": self.grain,
            "time_field": self.time_field,
            "default_scope": self.default_scope,
            "required_tables": list(self.required_tables),
            "critical_rules": list(self.critical_rules),
            "aliases": list(self.aliases),
            "formula_hint": self.formula_hint,
            "is_count": self.is_count,
        }

    def to_dict(self) -> dict[str, Any]:
        return asdict(self)


def _is_numeric_type(type_str: str) -> bool:
    t = str(type_str or "").upper()
    return any(tok in t for tok in _NUMERIC_TYPES)


def _is_temporal_type(type_str: str) -> bool:
    t = str(type_str or "").upper()
    return any(tok in t for tok in _TEMPORAL_TYPES)


def _singular(name: str) -> str:
    n = name.strip().lower()
    if n.endswith("ies") and len(n) > 4:
        return n[:-3] + "y"
    if n.endswith("ses") and len(n) > 4:
        return n[:-2]
    if n.endswith("s") and not n.endswith("ss") and len(n) > 3:
        return n[:-1]
    return n


def _pick_time_col(tbl: dict[str, Any]) -> Optional[str]:
    temporal_cols = [
        str(c["name"])
        for c in tbl.get("columns", [])
        if _is_temporal_type(str(c.get("type") or ""))
    ]
    if not temporal_cols:
        return None
    for c in temporal_cols:
        if _PREFERRED_TIME_COL_RE.search(c):
            return c
    return temporal_cols[0]


def _detect_status_info(tbl: dict[str, Any]) -> Optional[tuple[str, str, list[str]]]:
    """Return (status_col, positive_value, negative_values) if table has a lifecycle status enum."""
    for col in tbl.get("columns", []):
        cname = str(col.get("name") or "")
        if not (cname.lower() == "status" or cname.lower().endswith("_status")):
            continue
        enums = [str(v) for v in (col.get("enum_values") or ()) if v is not None]
        enum_map = {v.lower(): v for v in enums}
        pos = next((enum_map[p] for p in _POSITIVE_STATUS_VALS if p in enum_map), None)
        negs = [enum_map[n] for n in _NEGATIVE_STATUS_VALS if n in enum_map]
        if pos:
            return cname, pos, negs
    return None


def _pick_pk(tbl: dict[str, Any]) -> Optional[str]:
    pks = tbl.get("primary_key_candidates") or []
    if pks:
        return str(pks[0])
    t_sing = _singular(str(tbl.get("table", "")))
    for col in tbl.get("columns", []):
        cname = str(col.get("name", ""))
        if cname.lower() in {f"{t_sing}_id", "id"}:
            return cname
    return None


def _find_parent_join(
    detail_table: str,
    parent_tables: dict[str, dict[str, Any]],
    relationships: list[dict[str, Any]],
) -> Optional[tuple[str, str, str]]:
    """Return (parent_table, parent_col, detail_col) for a 1:N detail table."""
    for rel in relationships:
        lt, lc = str(rel["left_table"]), str(rel["left_column"])
        rt, rc = str(rel["right_table"]), str(rel["right_column"])
        if lt == detail_table and rt in parent_tables:
            return rt, rc, lc
        if rt == detail_table and lt in parent_tables:
            return lt, lc, rc
    return None


def _verify_draft(
    draft: DraftedMetricContract,
    db: EvidenceDB,
    vp: VerificationPipeline,
) -> DraftedMetricContract:
    if not draft.sample_sql:
        return draft
    try:
        res = db.execute(draft.sample_sql)
        rows = res.get("rows") or []
        val = rows[0][0] if (rows and rows[0]) else None
        checks = vp.verify_sql_candidate(
            draft.sample_sql,
            res,
            metric_ids=[draft.metric_id],
            resolved_metrics=[draft.to_upsert_payload()],
        )
        check_dicts = [c.to_dict() for c in checks]
        has_fail = any(c.status == "FAIL" for c in checks)
        draft.sample_value = val
        draft.verification_checks = check_dicts
        draft.verified = (val is not None) and (not has_fail)
    except Exception as exc:
        draft.verified = False
        draft.verification_checks = [
            {
                "level": "L1_EXEC",
                "check_id": "draft_sample_sql_execution",
                "status": "FAIL",
                "message": str(exc),
            }
        ]
    return draft


def draft_metric_contracts(
    workspace: Workspace,
    *,
    max_metrics: int = 8,
    timeout: float = 5.0,
) -> dict[str, Any]:
    """Deterministically draft and L1/L2-verify cold-start MetricContracts for any Workspace."""
    profile = workspace.load_profile()
    tables = profile.get("tables") or []
    relationships = profile.get("relationships") or []
    detail_table_set = {str(t) for t in (profile.get("detail_tables") or ())}
    tables_by_name = {str(t["table"]): t for t in tables}

    db = EvidenceDB(workspace.database_path, timeout=timeout)
    unique_parents = {
        str(t["table"]).lower(): {str(k).lower() for k in (t.get("primary_key_candidates") or ())}
        for t in tables
        if t.get("primary_key_candidates")
    }
    vp = VerificationPipeline(
        db,
        mode="generic",
        detail_tables=sorted(detail_table_set),
        unique_parent_tables=unique_parents or None,
    )

    # 1. Identify transactional fact parent tables across arbitrary multi-level snowflake schemas.
    #    A table can be a child of an entity dimension (e.g. accounts -> invoices) AND simultaneously
    #    the primary transactional fact parent of leaf detail tables (invoices -> invoice_payments,
    #    invoice_line_items). Detect parent->child FK edges pointing to each table's PK.
    pk_by_table: dict[str, Optional[str]] = {str(t["table"]): _pick_pk(t) for t in tables}
    children_by_parent: dict[str, set[str]] = {str(t["table"]): set() for t in tables}
    for rel in relationships:
        lt, lc = str(rel["left_table"]), str(rel["left_column"])
        rt, rc = str(rel["right_table"]), str(rel["right_column"])
        # Edge points from child (FK) -> parent (PK)
        if pk_by_table.get(rt) and rc.lower() == str(pk_by_table[rt]).lower() and lt != rt:
            # Confirm child side is non-unique or higher row count than parent
            if int(tables_by_name[lt].get("row_count") or 0) >= int(tables_by_name[rt].get("row_count") or 0):
                children_by_parent[rt].add(lt)
        elif pk_by_table.get(lt) and lc.lower() == str(pk_by_table[lt]).lower() and lt != rt:
            if int(tables_by_name[rt].get("row_count") or 0) >= int(tables_by_name[lt].get("row_count") or 0):
                children_by_parent[lt].add(rt)

    # Leaf detail tables are detail tables that do not themselves act as parents of further detail tables.
    leaf_detail_tables: set[str] = {
        t for t in detail_table_set if not children_by_parent.get(t)
    }

    # Candidate fact parents: non-leaf tables with PK + temporal column, ranked by:
    #   (has_leaf_children, has_lifecycle_status, row_count)
    # so `invoices` (3,727 rows, status='paid', 2 leaf detail children) outranks `accounts` (500 rows)
    # in a multi-level snowflake schema, and `orders` (99,441 rows, status='delivered', 2 leaf detail children)
    # wins cleanly on Olist!
    parent_tables: dict[str, dict[str, Any]] = {}
    for tbl in tables:
        tname = str(tbl["table"])
        if tname in leaf_detail_tables:
            continue
        if pk_by_table.get(tname) and _pick_time_col(tbl):
            parent_tables[tname] = tbl
    if not parent_tables:
        for tbl in sorted(tables, key=lambda x: -int(x.get("row_count") or 0)):
            tname = str(tbl["table"])
            if tname not in leaf_detail_tables and pk_by_table.get(tname):
                parent_tables[tname] = tbl
                break

    def _parent_rank(tbl: dict[str, Any]) -> tuple[int, int, int, int]:
        tname = str(tbl["table"])
        n_leaf_children = len(children_by_parent.get(tname, set()) & leaf_detail_tables)
        has_status = 1 if _detect_status_info(tbl) is not None else 0
        has_money = 1 if any(
            _is_numeric_type(str(c.get("type") or ""))
            and _MONEY_COL_RE.search(str(c["name"]))
            and not _EXCLUDE_NUM_COL_RE.search(str(c["name"]))
            for c in tbl.get("columns", [])
        ) else 0
        return (-n_leaf_children, -has_status, -has_money, -int(tbl.get("row_count") or 0))

    ordered_parents = sorted(parent_tables.values(), key=_parent_rank)
    primary_parent_name = str(ordered_parents[0]["table"]) if ordered_parents else None
    primary_parent_map = {primary_parent_name: ordered_parents[0]} if primary_parent_name else parent_tables

    drafts: list[DraftedMetricContract] = []
    seen_ids: set[str] = set()
    global_trap_warnings: list[str] = []

    def _add_draft(d: DraftedMetricContract) -> None:
        if d.metric_id in seen_ids or len(drafts) >= max_metrics:
            return
        verified = _verify_draft(d, db, vp)
        seen_ids.add(verified.metric_id)
        drafts.append(verified)

    # 2. Draft metrics for the top transactional fact parent table.
    for parent in ordered_parents[:1]:
        pname = str(parent["table"])
        psing = _singular(pname)
        pk = _pick_pk(parent)
        time_col = _pick_time_col(parent)
        status_info = _detect_status_info(parent)

        where_clause = ""
        default_scope = "all rows"
        scope_prefix = ""
        if status_info is not None:
            scol, pos_val, negs = status_info
            where_clause = f"WHERE p.\"{scol}\" = '{pos_val}'"
            default_scope = f"{pname}.{scol} = '{pos_val}'"
            scope_prefix = f"{pos_val}_"
            if negs:
                global_trap_warnings.append(
                    f"Table '{pname}' has lifecycle status '{scol}' including negative states {negs}; "
                    f"default metrics filter {scol} = '{pos_val}' unless the user explicitly asks for all statuses."
                )

        # 2a. Parent volume count metric (e.g. paid_invoice_count / delivered_order_count)
        if pk:
            mid = f"{scope_prefix}{psing}_count"
            sql = f'SELECT COUNT(DISTINCT p."{pk}") AS "{mid}" FROM "{pname}" p {where_clause}'.strip()
            _add_draft(
                DraftedMetricContract(
                    metric_id=mid,
                    display_name=f"{pos_val.title() if status_info else 'Total'} {psing.replace('_', ' ').title()} Count",
                    definition=f"Distinct count of {pname}.{pk}" + (f" where {default_scope}." if status_info else "."),
                    grain=f"1 row per {psing} ({pname}.{pk})",
                    time_field=time_col,
                    default_scope=default_scope,
                    required_tables=[pname],
                    critical_rules=[
                        f"Use COUNT(DISTINCT {pname}.{pk}) to prevent duplicate counting when joining 1:N detail tables."
                    ],
                    aliases=[f"{psing} count", f"{psing}_count", "订单数" if "order" in psing else f"{psing}数"],
                    formula_hint=f"COUNT(DISTINCT {pname}.{pk})",
                    is_count=True,
                    sample_sql=sql,
                    confidence=0.95,
                )
            )

        # 2b. Parent primary monetary column(s) (prefer subtotal/revenue/amount/value over tax)
        parent_money_cols = [
            str(col["name"])
            for col in parent.get("columns", [])
            if _is_numeric_type(str(col.get("type") or ""))
            and _MONEY_COL_RE.search(str(col["name"]))
            and not _EXCLUDE_NUM_COL_RE.search(str(col["name"]))
            and "tax" not in str(col["name"]).lower()
        ]
        parent_money_cols.sort(
            key=lambda c: (0 if re.search(r"subtotal|revenue|amount|value|payment|gmv", c, re.I) else 1, c)
        )
        for cname in parent_money_cols[:1]:
            mid = f"{psing}_{cname}" if not cname.startswith(psing) else cname
            sql = f'SELECT ROUND(SUM(p."{cname}"), 2) AS "{mid}" FROM "{pname}" p {where_clause}'.strip()
            _add_draft(
                DraftedMetricContract(
                    metric_id=mid,
                    display_name=f"{psing.replace('_', ' ').title()} {cname.replace('_', ' ').title()}",
                    definition=f"Sum of {pname}.{cname}" + (f" for {default_scope}." if status_info else "."),
                    grain=f"1 row per {psing} ({pname}.{pk})",
                    time_field=time_col,
                    default_scope=default_scope,
                    required_tables=[pname],
                    critical_rules=[
                        f"Aggregate {pname}.{cname} at the {pname} grain before joining any 1:N detail tables."
                    ],
                    aliases=[cname, mid, f"total {cname}"],
                    formula_hint=f"SUM({pname}.{cname})",
                    is_count=False,
                    sample_sql=sql,
                    confidence=0.90,
                )
            )

        # 2c. Unique entity count via FK from parent -> dimension/entity table (e.g. unique_customers, unique_accounts)
        for rel in relationships:
            if str(rel["left_table"]) == pname and str(rel["right_table"]) not in leaf_detail_tables:
                ent_tbl = str(rel["right_table"])
                fk_col = str(rel["left_column"])
                ent_pk = str(rel["right_column"])
            elif str(rel["right_table"]) == pname and str(rel["left_table"]) not in leaf_detail_tables:
                ent_tbl = str(rel["left_table"])
                fk_col = str(rel["right_column"])
                ent_pk = str(rel["left_column"])
            else:
                continue
            ent_meta = tables_by_name.get(ent_tbl)
            if ent_meta is None or ent_tbl in children_by_parent.get(pname, set()):
                continue
            # Prefer a *_unique_id column on entity table if present (e.g. customers.customer_unique_id)
            unique_col = next(
                (str(c["name"]) for c in ent_meta.get("columns", []) if "unique_id" in str(c["name"]).lower()),
                None,
            )
            if unique_col:
                mid = f"unique_{ent_tbl}"
                sql = (
                    f'SELECT COUNT(DISTINCT e."{unique_col}") AS "{mid}" '
                    f'FROM "{pname}" p JOIN "{ent_tbl}" e ON p."{fk_col}" = e."{ent_pk}" {where_clause}'
                ).strip()
                req_tables = [pname, ent_tbl]
                formula = f"COUNT(DISTINCT {ent_tbl}.{unique_col})"
            else:
                mid = f"unique_{ent_tbl}"
                sql = f'SELECT COUNT(DISTINCT p."{fk_col}") AS "{mid}" FROM "{pname}" p {where_clause}'.strip()
                req_tables = [pname]
                formula = f"COUNT(DISTINCT {pname}.{fk_col})"
            _add_draft(
                DraftedMetricContract(
                    metric_id=mid,
                    display_name=f"Unique {ent_tbl.replace('_', ' ').title()}",
                    definition=f"Distinct {ent_tbl} count linked to {pname}" + (f" where {default_scope}." if status_info else "."),
                    grain=f"1 row per unique entity ({unique_col or fk_col})",
                    time_field=time_col,
                    default_scope=default_scope,
                    required_tables=req_tables,
                    critical_rules=[f"Count distinct {unique_col or fk_col} rather than raw {pname} rows."],
                    aliases=[f"unique {ent_tbl}", f"distinct {ent_tbl}", mid],
                    formula_hint=formula,
                    is_count=True,
                    sample_sql=sql,
                    confidence=0.90,
                )
            )
            break

    # 3. Draft pre-aggregated, fanout-safe metrics for every leaf 1:N detail table linked to primary parent!
    for dt_name in sorted(leaf_detail_tables):
        dt = tables_by_name.get(dt_name)
        if dt is None:
            continue
        link = _find_parent_join(dt_name, primary_parent_map, relationships) or _find_parent_join(
            dt_name, parent_tables, relationships
        )
        if link is None:
            continue
        pname, p_join_col, d_join_col = link
        parent = parent_tables[pname]
        psing = _singular(pname)
        time_col = _pick_time_col(parent)
        status_info = _detect_status_info(parent)
        where_clause = f"WHERE p.\"{status_info[0]}\" = '{status_info[1]}'" if status_info else ""
        default_scope = f"{pname}.{status_info[0]} = '{status_info[1]}'" if status_info else "all rows"

        fanout_warn = (
            f"1:N detail table '{dt_name}' joins to '{pname}' on {d_join_col}: "
            f"ALWAYS pre-aggregate '{dt_name}' by {d_join_col} in a CTE before joining with '{pname}' or other detail tables."
        )
        global_trap_warnings.append(fanout_warn)

        # Inspect discriminator enum columns on the detail table (e.g. payment_type='refund', item_type='addon')
        disc_col: Optional[str] = None
        disc_enums: list[str] = []
        has_refund_enum = False
        for col in dt.get("columns", []):
            cname = str(col["name"])
            enums = [str(v) for v in (col.get("enum_values") or ()) if v is not None]
            if enums and _DISCRIMINATOR_COL_RE.search(cname):
                disc_col = cname
                disc_enums = enums
                if any("refund" in e.lower() for e in enums):
                    has_refund_enum = True
                break

        money_cols = [
            str(col["name"])
            for col in dt.get("columns", [])
            if _is_numeric_type(str(col.get("type") or ""))
            and _MONEY_COL_RE.search(str(col["name"]))
            and not _EXCLUDE_NUM_COL_RE.search(str(col["name"]))
        ]
        # Prefer primary additive revenue/payment/price columns before freight/shipping/tax; keep 1 primary per detail table
        # so all 1:N detail tables get represented cleanly within max_metrics.
        money_cols.sort(
            key=lambda c: (
                1 if re.search(r"freight|shipping|tax|fee|cost", c, re.I) else 0,
                0 if re.search(r"payment|amount|revenue|price|subtotal|gmv", c, re.I) else 1,
                c,
            )
        )

        for mcol in money_cols[:1]:
            d_sing = _singular(dt_name)
            mid = f"{d_sing}_{mcol}" if not mcol.startswith(d_sing) else mcol
            traps = [fanout_warn]
            rules = [f"Pre-aggregate {dt_name} by {d_join_col} before joining {pname} to avoid multi-detail fanout."]
            agg_expr = f'SUM(d."{mcol}")'
            defn_note = ""
            if has_refund_enum and disc_col:
                refund_val = next(e for e in disc_enums if "refund" in e.lower())
                traps.append(
                    f"Detail table '{dt_name}.{disc_col}' contains '{refund_val}': verify whether refunds are stored as positive amounts requiring subtraction or signed values."
                )
                rules.append(f"Check sign convention for {dt_name}.{disc_col} = '{refund_val}' when computing net cash.")
                defn_note = f" (inspect {disc_col}='{refund_val}' sign convention)"

            sql = (
                f'WITH d_agg AS (SELECT d."{d_join_col}" AS jk, {agg_expr} AS agg_val '
                f'FROM "{dt_name}" d GROUP BY d."{d_join_col}") '
                f'SELECT ROUND(SUM(d_agg.agg_val), 2) AS "{mid}" '
                f'FROM "{pname}" p JOIN d_agg ON p."{p_join_col}" = d_agg.jk {where_clause}'
            ).strip()
            _add_draft(
                DraftedMetricContract(
                    metric_id=mid,
                    display_name=f"{dt_name.replace('_', ' ').title()} {mcol.replace('_', ' ').title()}",
                    definition=f"Pre-aggregated sum of {dt_name}.{mcol} per {pname}.{p_join_col} ({default_scope}){defn_note}.",
                    grain=f"Pre-aggregated to {pname}.{p_join_col} before summing",
                    time_field=time_col,
                    default_scope=default_scope,
                    required_tables=[pname, dt_name],
                    critical_rules=rules,
                    aliases=[mcol, mid, f"{dt_name} {mcol}"],
                    formula_hint=f"SUM(pre-aggregated {dt_name}.{mcol} GROUP BY {d_join_col})",
                    is_count=False,
                    sample_sql=sql,
                    trap_warnings=traps,
                    confidence=0.88,
                )
            )

            # Also draft a grain-safe per-parent average metric (e.g. avg_order_payment / avg_invoice_payment_amount)!
            avg_mid = f"avg_{psing}_{mcol}"
            if avg_mid in seen_ids:
                avg_mid = f"avg_{d_sing}_{mcol}"
            avg_sql = (
                f'WITH d_agg AS (SELECT d."{d_join_col}" AS jk, {agg_expr} AS agg_val '
                f'FROM "{dt_name}" d GROUP BY d."{d_join_col}") '
                f'SELECT ROUND(AVG(d_agg.agg_val), 2) AS "{avg_mid}" '
                f'FROM "{pname}" p JOIN d_agg ON p."{p_join_col}" = d_agg.jk {where_clause}'
            ).strip()
            _add_draft(
                DraftedMetricContract(
                    metric_id=avg_mid,
                    display_name=f"Average {psing.replace('_', ' ').title()} {mcol.replace('_', ' ').title()}",
                    definition=f"Average {mcol} per {psing} (first summed per {d_join_col}, then averaged across {pname}).",
                    grain=f"1 row per {psing} ({pname}.{p_join_col}); NEVER raw AVG on {dt_name} rows",
                    time_field=time_col,
                    default_scope=default_scope,
                    required_tables=[pname, dt_name],
                    critical_rules=[
                        f"First SUM({dt_name}.{mcol}) GROUP BY {d_join_col}, then take AVG() at the {pname} grain.",
                        "Never run raw AVG() directly over multi-row detail table rows.",
                    ],
                    aliases=[f"avg {psing} {mcol}", avg_mid],
                    formula_hint=f"AVG(SUM({dt_name}.{mcol}) per {d_join_col})",
                    is_count=False,
                    sample_sql=avg_sql,
                    trap_warnings=[
                        f"Grain trap: raw AVG({dt_name}.{mcol}) undercounts per-{psing} average when a {psing} has multiple {dt_name} rows."
                    ],
                    confidence=0.86,
                )
            )

            # If detail table has a non-refund subset discriminator (e.g. item_type='addon'), draft subset metric too!
            if disc_col and not has_refund_enum:
                for val in disc_enums:
                    if val.lower() in {"addon", "add_on", "upsell", "shipping", "freight", "service"}:
                        sub_mid = f"{val.lower()}_{mcol}"
                        sub_sql = (
                            f'WITH d_agg AS (SELECT d."{d_join_col}" AS jk, SUM(d."{mcol}") AS agg_val '
                            f'FROM "{dt_name}" d WHERE d."{disc_col}" = \'{val}\' GROUP BY d."{d_join_col}") '
                            f'SELECT ROUND(SUM(d_agg.agg_val), 2) AS "{sub_mid}" '
                            f'FROM "{pname}" p JOIN d_agg ON p."{p_join_col}" = d_agg.jk {where_clause}'
                        ).strip()
                        _add_draft(
                            DraftedMetricContract(
                                metric_id=sub_mid,
                                display_name=f"{val.title()} {mcol.replace('_', ' ').title()}",
                                definition=f"Pre-aggregated {dt_name}.{mcol} filtered to {disc_col} = '{val}' ({default_scope}).",
                                grain=f"Pre-aggregated to {pname}.{p_join_col}",
                                time_field=time_col,
                                default_scope=f"{default_scope} AND {dt_name}.{disc_col} = '{val}'" if status_info else f"{dt_name}.{disc_col} = '{val}'",
                                required_tables=[pname, dt_name],
                                critical_rules=[
                                    f"Filter {dt_name}.{disc_col} = '{val}' inside the pre-aggregation CTE.",
                                    fanout_warn,
                                ],
                                aliases=[f"{val} {mcol}", sub_mid],
                                formula_hint=f"SUM({dt_name}.{mcol}) WHERE {disc_col} = '{val}'",
                                is_count=False,
                                sample_sql=sub_sql,
                                trap_warnings=[fanout_warn],
                                confidence=0.85,
                            )
                        )
                        break

    verified_count = sum(1 for d in drafts if d.verified)
    return {
        "workspace_id": workspace.workspace_id,
        "readonly_workspace": workspace.is_olist(),
        "draft_count": len(drafts),
        "verified_count": verified_count,
        "trap_warnings": list(dict.fromkeys(global_trap_warnings)),
        "drafts": [d.to_dict() for d in drafts],
    }
