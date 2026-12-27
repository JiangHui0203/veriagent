"""Deterministic pre-SQL AmbiguityDetector for business-facing Data Agent conversations.

Checks three high-precision, domain-agnostic ambiguity classes using ONLY the workspace's
profile (schema, enums, temporal_coverage) and registered MetricContracts:
  1. Multi-metric ambiguity: broad money/volume term matches >=2 registered contracts without
     an explicit disambiguating qualifier.
  2. Relative/drifting time ambiguity: vague relative phrasing ("最近"/"去年"/"last year")
     without an explicit year/date when the workspace has concrete historical coverage.
  3. Status-scope ambiguity: open-ended transactional query omitting lifecycle status scope
     when the primary table exposes both positive (e.g. delivered/paid) and negative
     (e.g. canceled/void) enum states and no single contract locks the default scope.

Zero-false-positive design:
  - Never flags questions that already specify an exact contract, explicit date/year,
    explicit status, or inherit them from `active_context`.
  - Never flags out-of-coverage years or missing schema identifiers so genuine RED refusals
    proceed directly to STOP_WITH_DATA_GAP.
  - Never flags meta/verification/table-lookup follow-ups ("SQL是什么", "哪个最高").
"""

from __future__ import annotations

from dataclasses import asdict, dataclass, field
from datetime import date
import re
from typing import Any, Literal

from ..workspace import Workspace
from .models import AnalysisContext


AmbiguityKind = Literal[
    "metric_ambiguity",
    "relative_time_ambiguity",
    "status_scope_ambiguity",
]


@dataclass(frozen=True)
class ClarificationOption:
    option_id: str
    kind: AmbiguityKind
    label: str
    constraint: str
    metric_ids: list[str] = field(default_factory=list)
    resolved_question: str = ""

    def to_dict(self) -> dict[str, Any]:
        return asdict(self)


@dataclass(frozen=True)
class AmbiguityFinding:
    kind: AmbiguityKind
    summary: str
    question: str
    options: list[ClarificationOption] = field(default_factory=list)

    def to_dict(self) -> dict[str, Any]:
        return {
            "kind": self.kind,
            "summary": self.summary,
            "question": self.question,
            "options": [opt.to_dict() for opt in self.options],
        }


@dataclass(frozen=True)
class AmbiguityReport:
    is_ambiguous: bool
    findings: list[AmbiguityFinding] = field(default_factory=list)
    clarification_question: str = ""
    options: list[ClarificationOption] = field(default_factory=list)
    skipped_reason: str | None = None

    def to_dict(self) -> dict[str, Any]:
        return {
            "is_ambiguous": self.is_ambiguous,
            "findings": [f.to_dict() for f in self.findings],
            "clarification_question": self.clarification_question,
            "options": [opt.to_dict() for opt in self.options],
            "skipped_reason": self.skipped_reason,
        }


_META_OR_LOOKUP_RE = re.compile(
    r"(?:刚才|上一轮|上轮|历史).{0,8}(?:sql|口径|表|条件|过滤|字段|定义)"
    r"|^(?:sql|口径|用了哪些表|哪个最高|哪个最低|哪个月最高|哪个季度最低|为什么|解释一下)"
    r"|\b(?:show\s+sql|which\s+(?:table|filter|sql)|explain\s+how)\b",
    re.IGNORECASE,
)
_EXPLICIT_YEAR_OR_DATE_RE = re.compile(
    r"(?<!\d)(?:19\d{2}|20\d{2})(?!\d)|\d{4}-\d{2}(?:-\d{2})?|\bQ[1-4]\b|第[一二三四1-4]季度|[上下]半年",
    re.IGNORECASE,
)
_RELATIVE_TIME_RE = re.compile(
    r"(?:最近|近期|近来|近一段|去年|今年|上个?月|上个?季度|本年|本月|目前|当前趋势)"
    r"|\b(?:recent|recently|lately|last\s+year|this\s+year|last\s+month|last\s+quarter|current\s+year)\b",
    re.IGNORECASE,
)
_EXPLICIT_STATUS_RE = re.compile(
    r"(?:已签收|签收|已送达|已支付|已付款|已结清|有效|活跃|取消|作废|退款|未支付|全部状态|所有状态|全量|不限状态|不过滤状态|不区分状态|无论状态|按状态|各状态|分状态|不同状态)"
    r"|\b(?:delivered|paid|completed|active|settled|canceled|cancelled|void|refunded|unpaid|open|all\s+status(?:es)?|by\s+status|regardless\s+of\s+status|unfiltered)\b",
    re.IGNORECASE,
)
_BROAD_MONEY_RE = re.compile(
    r"(?:销售额|营收|收入|金额|流水|营业额|业绩|总收入|创收|赚钱|卖了多少|表现怎么样|表现如何|情况怎么样)"
    r"|\b(?:revenue|sales|income|turnover|total\s+amount|performance|how\s+did\s+we\s+do)\b",
    re.IGNORECASE,
)
_NARROW_MONEY_QUALIFIER_RE = re.compile(
    r"(?:商品|实付|支付|付款|实收|现金|净收|确认收入|运费|客单价|单均|均值|平均|插件|增值|退款|均价|占比|比例|增长率|环比|同比)"
    r"|\b(?:item|product|payment|collected|cash|recognized|freight|shipping|avg|average|mean|addon|refund|share|ratio)\b",
    re.IGNORECASE,
)
_MONEY_METRIC_HINT_RE = re.compile(
    r"(?:revenue|payment|cash|sales|amount|price|gmv|income|subtotal|usd|金额|收入|销售额|实收|流水)",
    re.IGNORECASE,
)
_AVG_OR_COUNT_METRIC_RE = re.compile(
    r"(?:^avg_|_avg$|average|mean|count|unique|客户数|订单数|账单数|账户数|单均|平均|均价)",
    re.IGNORECASE,
)
_POSITIVE_STATUS_VALS = frozenset({"delivered", "paid", "completed", "active", "settled", "approved", "fulfilled"})
_NEGATIVE_STATUS_VALS = frozenset({"canceled", "cancelled", "void", "failed", "refunded", "churned", "unavailable", "rejected"})
_EXPLICIT_TECH_IDENT_RE = re.compile(r"\b(?:[a-z][a-z0-9]*_[a-z0-9_]+|[A-Z]{3,})\b")
_UNSUPPORTED_CONCEPT_HINTS = (
    "评分", "满意度", "退款率", "复购", "留存", "物流时长", "税费", "毛利", "净利润", "获客成本", "配额",
    "review_score", "nps", "clv", "ltv", "nrr", "cac", "churn", "quota", "margin", "profit",
)


def _has_unsupported_signal(
    question: str,
    profile: dict[str, Any],
    metrics: list[dict[str, Any]],
) -> bool:
    """Return True if the question likely targets out-of-coverage dates or missing schema/metrics (RED path)."""
    q_low = question.lower()
    schema_tokens = {
        s.lower()
        for tbl in profile.get("tables", [])
        for s in (tbl["table"], *(c["name"] for c in tbl.get("columns", [])))
    }
    metric_tokens = {str(m.get("metric_id", "")).lower() for m in metrics}
    for m in metrics:
        for alias in m.get("aliases") or ():
            metric_tokens.add(str(alias).lower())

    # 1. Explicit year outside workspace temporal coverage -> let RED refusal handle it.
    coverage = profile.get("temporal_coverage") or {}
    extents = [b for b in coverage.values() if isinstance(b, list) and len(b) == 2 and all(b)]
    if extents:
        min_yr = min(int(str(b[0])[:4]) for b in extents)
        max_yr = max(int(str(b[1])[:4]) for b in extents)
        years = [int(y) for y in re.findall(r"(?<!\d)(19\d{2}|20\d{2})(?!\d)", question)]
        if years and any(y < min_yr or y > max_yr for y in years):
            return True

    # 2. Explicit technical identifier (snake_case or ALLCAPS) not in schema/metrics -> RED refusal.
    known_acronyms = {"SQL", "TOP", "USD", "BRL", "RMB", "CNY", "Q1", "Q2", "Q3", "Q4", "SP", "RJ", "MG", "RS", "PR", "SC", "BA", "B2B", "SMB", "ENT"}
    for tok in _EXPLICIT_TECH_IDENT_RE.findall(question):
        if tok.upper() in known_acronyms:
            continue
        if tok.lower() not in schema_tokens and tok.lower() not in metric_tokens:
            return True

    # 3. Known unsupported business concepts not present in any metric definition/alias or column name.
    all_metric_blob = " ".join(
        " ".join(
            [
                str(m.get("metric_id", "")),
                str(m.get("display_name", "")),
                str(m.get("definition", "")),
                " ".join(str(a) for a in (m.get("aliases") or ())),
            ]
        )
        for m in metrics
    ).lower()
    all_schema_blob = " ".join(schema_tokens)
    for hint in _UNSUPPORTED_CONCEPT_HINTS:
        if hint in q_low and hint not in all_metric_blob and hint not in all_schema_blob:
            return True
    return False


def _matched_explicit_metrics(question: str, metrics: list[dict[str, Any]]) -> list[dict[str, Any]]:
    q_low = question.lower()
    matched: list[dict[str, Any]] = []
    for m in metrics:
        mid = str(m.get("metric_id", "")).strip()
        disp = str(m.get("display_name", "")).strip()
        aliases = [str(a).strip() for a in (m.get("aliases") or ()) if str(a).strip()]
        candidates = [mid, disp, *aliases]
        if any(len(c) >= 2 and c.lower() in q_low for c in candidates):
            matched.append(m)
    return matched


def _detect_metric_ambiguity(
    question: str,
    metrics: list[dict[str, Any]],
    active_context: AnalysisContext | None,
) -> AmbiguityFinding | None:
    if len(metrics) < 2:
        return None
    if active_context is not None and active_context.metric_ids:
        return None
    explicit = _matched_explicit_metrics(question, metrics)
    if explicit:
        return None
    if not _BROAD_MONEY_RE.search(question) or _NARROW_MONEY_QUALIFIER_RE.search(question):
        return None

    money_metrics = [
        m
        for m in metrics
        if not m.get("is_count")
        and _MONEY_METRIC_HINT_RE.search(
            f"{m.get('metric_id', '')} {m.get('display_name', '')} {m.get('definition', '')}"
        )
        and not _AVG_OR_COUNT_METRIC_RE.search(f"{m.get('metric_id', '')} {m.get('display_name', '')}")
    ]
    if len(money_metrics) < 2:
        return None

    options: list[ClarificationOption] = []
    for idx, m in enumerate(money_metrics[:3], start=1):
        mid = str(m["metric_id"])
        disp = str(m.get("display_name") or mid)
        defn = str(m.get("definition") or "").strip()
        label = f"{disp}（{mid}）" if disp != mid else mid
        if defn:
            short_def = defn[:48] + ("…" if len(defn) > 48 else "")
            label = f"{label} — {short_def}"
        options.append(
            ClarificationOption(
                option_id=f"metric_{idx}_{mid}",
                kind="metric_ambiguity",
                label=label,
                constraint=f"metric: {mid} ({disp})",
                metric_ids=[mid],
                resolved_question=f"{question.rstrip('？?。.')}（按指标「{disp}」/{mid} 统计）",
            )
        )
    names_str = " / ".join(str(m.get("display_name") or m["metric_id"]) for m in money_metrics[:3])
    return AmbiguityFinding(
        kind="metric_ambiguity",
        summary=f"当前工作区存在多个相似金额/收入指标（{names_str}），题面未明确口径。",
        question=f"请问您希望按哪个指标口径统计？（候选：{names_str}）",
        options=options,
    )


def _detect_relative_time_ambiguity(
    question: str,
    profile: dict[str, Any],
    active_context: AnalysisContext | None,
) -> AmbiguityFinding | None:
    if _EXPLICIT_YEAR_OR_DATE_RE.search(question):
        return None
    if active_context is not None and active_context.time_range:
        return None
    if not _RELATIVE_TIME_RE.search(question):
        return None

    coverage = profile.get("temporal_coverage") or {}
    extents = [
        (field_name, bounds)
        for field_name, bounds in coverage.items()
        if isinstance(bounds, list) and len(bounds) == 2 and all(isinstance(b, str) and len(b) >= 10 for b in bounds)
    ]
    if not extents:
        return None

    global_min = min(b[0][:10] for _, b in extents)
    global_max = max(b[1][:10] for _, b in extents)
    try:
        min_d = date.fromisoformat(global_min)
        max_d = date.fromisoformat(global_max)
    except ValueError:
        return None

    options: list[ClarificationOption] = []
    # Option 1: latest year in dataset (up to max_d)
    latest_start = f"{max_d.year}-01-01"
    options.append(
        ClarificationOption(
            option_id=f"time_latest_year_{max_d.year}",
            kind="relative_time_ambiguity",
            label=f"数据最新年度：{latest_start} 至 {global_max}",
            constraint=f"time_range: {latest_start} to {global_max}",
            resolved_question=f"{question.rstrip('？?。.')}（时间范围：{latest_start} 至 {global_max}）",
        )
    )
    # Option 2: previous full calendar year if coverage spans > 1 year
    if max_d.year - 1 >= min_d.year:
        prev_y = max_d.year - 1
        options.append(
            ClarificationOption(
                option_id=f"time_prev_full_year_{prev_y}",
                kind="relative_time_ambiguity",
                label=f"最近完整自然年：{prev_y}-01-01 至 {prev_y}-12-31",
                constraint=f"time_range: {prev_y}-01-01 to {prev_y}-12-31",
                resolved_question=f"{question.rstrip('？?。.')}（时间范围：{prev_y}-01-01 至 {prev_y}-12-31）",
            )
        )
    # Option 3: full observed coverage
    options.append(
        ClarificationOption(
            option_id="time_full_coverage",
            kind="relative_time_ambiguity",
            label=f"全量数据覆盖区间：{global_min} 至 {global_max}",
            constraint=f"time_range: {global_min} to {global_max}",
            resolved_question=f"{question.rstrip('？?。.')}（时间范围：{global_min} 至 {global_max}）",
        )
    )
    return AmbiguityFinding(
        kind="relative_time_ambiguity",
        summary=f"题面使用了相对时间词，当前数据集实际时间覆盖为 {global_min} 至 {global_max}。",
        question=f"当前数据集覆盖区间为 {global_min} 至 {global_max}，请问您指的具体时间范围是？",
        options=options,
    )


def _detect_status_scope_ambiguity(
    question: str,
    profile: dict[str, Any],
    metrics: list[dict[str, Any]],
    active_context: AnalysisContext | None,
) -> AmbiguityFinding | None:
    if _EXPLICIT_STATUS_RE.search(question):
        return None
    if active_context is not None and any(
        _EXPLICIT_STATUS_RE.search(f) or "status" in f.lower() or "状态" in f
        for f in active_context.filters
    ):
        return None
    if active_context is not None and active_context.last_sql and re.search(
        r"\b[a-z0-9_]*status\b\s*(?:=|!=|<>|\bIN\b|\bNOT\s+IN\b)",
        active_context.last_sql,
        re.IGNORECASE,
    ):
        return None
    # If the question unambiguously matches registered metric(s) that already declare a default_scope,
    # do NOT annoy the user — contracts already lock the default status scope!
    explicit_metrics = _matched_explicit_metrics(question, metrics)
    if explicit_metrics and all(str(m.get("default_scope") or "").strip() for m in explicit_metrics):
        return None

    # Find the primary transactional table with both positive and negative status enum values.
    best_status: tuple[str, str, str, list[str]] | None = None
    best_rows = -1
    for tbl in profile.get("tables", []):
        row_count = int(tbl.get("row_count") or 0)
        for col in tbl.get("columns", []):
            cname = str(col.get("name") or "")
            if not (cname.lower() == "status" or cname.lower().endswith("_status")):
                continue
            enums = [str(v) for v in (col.get("enum_values") or ()) if v is not None]
            enum_low = {v.lower(): v for v in enums}
            pos = next((enum_low[v] for v in _POSITIVE_STATUS_VALS if v in enum_low), None)
            neg = [enum_low[v] for v in _NEGATIVE_STATUS_VALS if v in enum_low]
            if pos and neg and row_count > best_rows:
                best_rows = row_count
                best_status = (str(tbl["table"]), cname, pos, neg)

    if best_status is None:
        return None

    # Only flag when the question is genuinely open-ended (either open workspace without contracts,
    # or no explicit contracted metric was matched).
    if metrics and explicit_metrics:
        return None

    tbl_name, col_name, pos_val, neg_vals = best_status
    neg_preview = "/".join(neg_vals[:2])
    options = [
        ClarificationOption(
            option_id=f"status_only_{pos_val}",
            kind="status_scope_ambiguity",
            label=f"仅统计有效/完成记录（{tbl_name}.{col_name} = '{pos_val}'）",
            constraint=f"{tbl_name}.{col_name} = '{pos_val}'",
            resolved_question=f"{question.rstrip('？?。.')}（仅统计 {col_name} = '{pos_val}'）",
        ),
        ClarificationOption(
            option_id="status_all",
            kind="status_scope_ambiguity",
            label=f"统计全部状态（包含 {neg_preview} 等记录）",
            constraint=f"all {tbl_name}.{col_name} statuses",
            resolved_question=f"{question.rstrip('？?。.')}（包含全部状态）",
        ),
    ]
    return AmbiguityFinding(
        kind="status_scope_ambiguity",
        summary=f"主表 {tbl_name}.{col_name} 包含有效（{pos_val}）与取消/异常（{neg_preview}）多种状态，题面未指定过滤口径。",
        question=f"表 `{tbl_name}` 包含 `{pos_val}` 与 `{neg_preview}` 等多种状态，请问是否仅统计 `{pos_val}` 状态？",
        options=options,
    )


def detect_ambiguities(
    question: str,
    workspace: Workspace,
    active_context: AnalysisContext | None = None,
) -> AmbiguityReport:
    """Run deterministic pre-SQL ambiguity checks grounded in workspace profile & metric contracts."""
    text = (question or "").strip()
    if not text:
        return AmbiguityReport(is_ambiguous=False, skipped_reason="empty_question")

    # Never interrupt meta/audit/lookup follow-ups or short context refinements.
    if _META_OR_LOOKUP_RE.search(text):
        return AmbiguityReport(is_ambiguous=False, skipped_reason="meta_or_lookup_question")

    profile = workspace.load_profile()
    metrics = workspace.metric_store().list_metrics()

    # Never intercept likely out-of-scope/unsupported questions; let RED refusal handle them directly.
    if _has_unsupported_signal(text, profile, metrics):
        return AmbiguityReport(is_ambiguous=False, skipped_reason="unsupported_signal_defer_to_red")

    findings: list[AmbiguityFinding] = []
    metric_f = _detect_metric_ambiguity(text, metrics, active_context)
    if metric_f is not None:
        findings.append(metric_f)

    time_f = _detect_relative_time_ambiguity(text, profile, active_context)
    if time_f is not None:
        findings.append(time_f)

    # Emit status scope clarification when open-ended (no metric contract matched) or combined with another ambiguity,
    # keeping false clarification rate minimal on crisp single-intent queries.
    status_f = _detect_status_scope_ambiguity(text, profile, metrics, active_context)
    if status_f is not None:
        # Only add status clarification if no explicit metric contract matched AND either the workspace is open
        # or the question is genuinely underspecified (broad money/performance question or relative time).
        if not metrics or metric_f is not None or time_f is not None:
            findings.append(status_f)

    if not findings:
        return AmbiguityReport(is_ambiguous=False)

    # Combine up to 2 primary findings cleanly for user-facing clarification prompt.
    primary = findings[0]
    if len(findings) == 1:
        prompt = primary.question
    else:
        prompt = "为避免口径偏差，执行查询前请先确认以下 2 项：\n" + "\n".join(
            f"{i}. {f.question}" for i, f in enumerate(findings[:2], start=1)
        )

    all_options: list[ClarificationOption] = []
    for f in findings[:2]:
        all_options.extend(f.options)

    return AmbiguityReport(
        is_ambiguous=True,
        findings=findings,
        clarification_question=prompt,
        options=all_options,
    )


def apply_clarification_option(
    original_question: str,
    option: dict[str, Any],
) -> tuple[str, list[str], str]:
    """Merge a user-selected ClarificationOption back into an unambiguous standalone question."""
    resolved = str(option.get("resolved_question") or "").strip()
    constraint = str(option.get("constraint") or option.get("label") or "").strip()
    metric_ids = [str(m) for m in (option.get("metric_ids") or ()) if str(m).strip()]
    if not resolved:
        base = original_question.strip().rstrip("？?。.")
        resolved = f"{base}（已确认口径：{constraint}）" if constraint else original_question.strip()
    return resolved, metric_ids, constraint
