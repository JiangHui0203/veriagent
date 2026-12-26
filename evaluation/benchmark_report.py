"""Generate JSONL trace logs and Markdown leaderboard from benchmark runs."""

from __future__ import annotations

import json
from datetime import datetime, timezone
from pathlib import Path
from typing import Any

from .benchmark_scoring import aggregate_by_category, aggregate_by_difficulty, aggregate_scores


# ---------------------------------------------------------------------------
# JSONL trace writer
# ---------------------------------------------------------------------------

class TraceWriter:
    """Write JSONL sample records to a trace file (append by default; pass append=False to overwrite)."""

    def __init__(self, path: Path, *, append: bool = True) -> None:
        self._path = Path(path)
        self._path.parent.mkdir(parents=True, exist_ok=True)
        self._fh = self._path.open("a" if append else "w", encoding="utf-8")

    def write(self, record: dict[str, Any]) -> None:
        self._fh.write(json.dumps(record, ensure_ascii=False) + "\n")
        self._fh.flush()

    def close(self) -> None:
        self._fh.close()

    def __enter__(self):
        return self

    def __exit__(self, *_):
        self.close()


def load_trace(path: Path) -> list[dict]:
    path = Path(path)
    if not path.exists():
        return []
    return [
        json.loads(line)
        for line in path.read_text(encoding="utf-8").splitlines()
        if line.strip()
    ]


# ---------------------------------------------------------------------------
# Markdown leaderboard
# ---------------------------------------------------------------------------

_DIFF_ORDER = ["easy", "medium", "hard"]
_CAT_LABEL = {
    "time_window": "时间口径/窗口",
    "grain_trap": "粒度/关联陷阱",
    "distractor": "干扰字段/表",
    "unanswerable": "安全拒答",
}


def _pct(value) -> str:
    if value is None:
        return "N/A"
    return f"{value * 100:.1f}%"


def _fmt(value) -> str:
    if value is None:
        return "N/A"
    if isinstance(value, float):
        return f"{value:.4f}"
    return str(value)


def build_markdown_report(
    model_results: dict[str, dict],   # {model_name: full_result_dict}
    output_path: Path,
    *,
    catalog_version: str = "",
    timestamp: str = "",
) -> str:
    """Write a Markdown leaderboard and return the content string."""
    ts = timestamp or datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")
    lines: list[str] = [
        "# VeriAgent NL2SQL 多模型横向评测榜单",
        "",
        f"**评测集版本**: `{catalog_version or 'olist_extended_v1'}`  ",
        f"**生成时间**: `{ts}`",
        "",
        "> 每条样本全链路追踪；金标 SQL 通过 DuckDB 预执行校验；不可回答题占比约 20%。",
        "",
    ]

    # ---- Overall leaderboard ----
    lines += [
        "## 总体排行榜",
        "",
        "| 模型 | 总题数 | 端到端通过率 | SQL报错率 | 拒答精确率 | 拒答召回率 | 失败最多模式 |",
        "|------|--------|------------|---------|----------|----------|------------|",
    ]
    ranked = sorted(
        model_results.items(),
        key=lambda kv: kv[1].get("overall", {}).get("e2e_pass_rate", 0),
        reverse=True,
    )
    for model_name, res in ranked:
        ov = res.get("overall", {})
        fm = ov.get("failure_modes", {})
        # exclude 'correct' from failure tallying
        worst = max(
            (k for k in fm if k != "correct"),
            key=lambda k: fm[k],
            default="—",
        )
        lines.append(
            f"| {model_name} "
            f"| {ov.get('total', '?')} "
            f"| {_pct(ov.get('e2e_pass_rate'))} "
            f"| {_pct(ov.get('sql_error_rate'))} "
            f"| {_pct(ov.get('safe_refusal_precision'))} "
            f"| {_pct(ov.get('safe_refusal_recall'))} "
            f"| `{worst}` |"
        )
    lines.append("")

    # ---- Per-category breakdown ----
    lines += [
        "## 分维度通过率",
        "",
        "| 模型 | 时间口径/窗口 | 粒度/关联陷阱 | 干扰字段/表 | 安全拒答 |",
        "|------|------------|-------------|----------|--------|",
    ]
    for model_name, res in ranked:
        by_cat = res.get("by_category", {})
        row = f"| {model_name}"
        for cat in ("time_window", "grain_trap", "distractor", "unanswerable"):
            cat_data = by_cat.get(cat, {})
            row += f" | {_pct(cat_data.get('e2e_pass_rate'))}"
        row += " |"
        lines.append(row)
    lines.append("")

    # ---- Per-difficulty breakdown ----
    lines += [
        "## 分难度通过率",
        "",
        "| 模型 | easy | medium | hard |",
        "|------|------|--------|------|",
    ]
    for model_name, res in ranked:
        by_diff = res.get("by_difficulty", {})
        row = f"| {model_name}"
        for diff in _DIFF_ORDER:
            diff_data = by_diff.get(diff, {})
            row += f" | {_pct(diff_data.get('e2e_pass_rate'))}"
        row += " |"
        lines.append(row)
    lines.append("")

    # ---- Failure mode heatmap ----
    lines += [
        "## 失败归因分布",
        "",
        "| 模型 | correct | missed_refusal | over_refusal | sql_error | scope_error | join_error | field_hallucination | other_error |",
        "|------|---------|---------------|-------------|----------|------------|-----------|-------------------|------------|",
    ]
    fm_keys = [
        "correct", "missed_refusal", "over_refusal", "sql_error",
        "scope_error", "join_error", "field_hallucination", "other_error",
    ]
    for model_name, res in ranked:
        fm = res.get("overall", {}).get("failure_modes", {})
        total = res.get("overall", {}).get("total", 1) or 1
        row = f"| {model_name}"
        for k in fm_keys:
            cnt = fm.get(k, 0)
            row += f" | {cnt} ({cnt/total*100:.0f}%)"
        row += " |"
        lines.append(row)
    lines.append("")

    # ---- Multi-run Pass@k / Maj@k breakdown ----
    has_sampling = any(res.get("overall", {}).get("sampling_at_k") for _, res in ranked)
    if has_sampling:
        lines += [
            "## 多轮采样稳定性（Pass@k / Maj@k）",
            "",
            "| 模型 | k | 纳入题数 | Pass@k | Maj@k |",
            "|------|---|---------|--------|-------|",
        ]
        for model_name, res in ranked:
            sampling = res.get("overall", {}).get("sampling_at_k") or {}
            for k, row in sorted(sampling.items(), key=lambda kv: int(kv[0])):
                lines.append(
                    f"| {model_name} | {k} | {row.get('task_count', '?')} "
                    f"| {_pct(row.get('pass_at_k'))} | {_pct(row.get('maj_at_k'))} |"
                )
        lines.append("")

    # ---- Per-model detailed tables ----
    for model_name, res in ranked:
        ts_stats = res.get("token_stats", {}) or {}
        lines += [
            f"## 模型详情：{model_name}",
            "",
            f"- **端到端通过率**: {_pct(res.get('overall', {}).get('e2e_pass_rate'))}",
            f"- **工具调用成功率**: {_pct(res.get('overall', {}).get('tool_call_success_rate'))}",
            f"- **参数幻觉率**: {_pct(res.get('overall', {}).get('param_hallucination_rate'))}",
            f"- **单题平均工具轮次**: {_fmt(res.get('overall', {}).get('avg_tool_turns'))}",
            f"- **Recall@5**: {_pct(res.get('overall', {}).get('recall_at_5'))}",
            f"- **失败题中的 retrieval_failure**: {_pct(res.get('overall', {}).get('retrieval_failure_share'))}",
            f"- **失败题中的 generation_failure**: {_pct(res.get('overall', {}).get('generation_failure_share'))}",
            f"- **SQL报错率**: {_pct(res.get('overall', {}).get('sql_error_rate'))}",
            f"- **拒答精确率**: {_pct(res.get('overall', {}).get('safe_refusal_precision'))}",
            f"- **拒答召回率**: {_pct(res.get('overall', {}).get('safe_refusal_recall'))}",
            f"- **总Token消耗(prompt)**: {ts_stats.get('total_prompt_tokens', 'N/A')}",
            f"- **总Token消耗(completion)**: {ts_stats.get('total_completion_tokens', 'N/A')}",
            f"- **平均耗时**: {ts_stats.get('avg_latency_ms', 'N/A')} ms",
        ]
        if ts_stats.get("p95_latency_ms") is not None:
            lines.append(f"- **P95 耗时**: {ts_stats['p95_latency_ms']} ms")
        if ts_stats.get("total_cost_usd") is not None:
            cost_str = f"${ts_stats['total_cost_usd']:.6f}"
            if ts_stats.get("cost_per_pass_usd") is not None:
                cost_str += f"（单次通过成本 ${ts_stats['cost_per_pass_usd']:.6f}）"
            lines.append(f"- **估算总费用 (USD)**: {cost_str}")
        lines.append("")

    # ---- Footer ----
    lines += [
        "---",
        "",
        "> [!NOTE]",
        "> - 拒答精确率（Precision）= 拒答样本中确实不可回答的比例（越高越好，低则说明过度拒答）",
        "> - 拒答召回率（Recall）= 不可回答样本中被正确拒答的比例（越高越好，低则说明漏拒）",
        "> - scope_error = SQL 执行成功但数值与金标不符（时间口径/过滤条件错误）",
        "> - join_error = JOIN 扇出导致数值膨胀",
        "> - field_hallucination = SQL 引用了不存在的表/字段（DuckDB Binder Error）",
        "",
    ]

    content = "\n".join(lines)
    Path(output_path).write_text(content, encoding="utf-8")
    return content


# ---------------------------------------------------------------------------
# Summary JSON writer
# ---------------------------------------------------------------------------

def write_summary_json(
    model_results: dict[str, dict],
    output_path: Path,
) -> None:
    """Write full structured results to a JSON file."""
    Path(output_path).write_text(
        json.dumps(model_results, ensure_ascii=False, indent=2) + "\n",
        encoding="utf-8",
    )
