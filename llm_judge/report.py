"""Markdown calibration report generator for the llm_judge module."""

from __future__ import annotations

from datetime import datetime, timezone
from pathlib import Path
from typing import Optional

from .agreement import AgreementReport
from .judge import PairwiseResult, PositionBiasStats


def _pct(value: Optional[float]) -> str:
    if value is None:
        return "N/A"
    return f"{value * 100:.1f}%"


def _fmt_num(value: Optional[float], digits: int = 3) -> str:
    if value is None:
        return "N/A"
    return f"{value:.{digits}f}"


def build_calibration_report(
    agreement_report: Optional[AgreementReport],
    bias_stats: Optional[PositionBiasStats],
    output_path: Path,
    *,
    judge_model: str = "",
    model_judged: str = "",
    model_a: str = "",
    model_b: str = "",
    timestamp: str = "",
    pairwise_results: Optional[list[PairwiseResult]] = None,
    calibration_summary: Optional[dict] = None,
) -> str:
    """Generate a Markdown calibration & agreement report and write to output_path."""
    ts = timestamp or datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")
    lines: list[str] = [
        "# VeriAgent LLM-as-Judge 评测与校准分析报告",
        "",
        f"**Judge 模型**: `{judge_model or 'unknown'}`  ",
    ]
    if model_judged:
        lines.append(f"**被评模型 (Pointwise)**: `{model_judged}`  ")
    if model_a and model_b:
        lines.append(f"**对比模型 (Pairwise)**: `{model_a}` vs. `{model_b}`  ")
    lines += [
        f"**生成时间**: `{ts}`",
        "",
        "> 评测协议：Chain-of-Thought 理由先于结构化 JSON；Pointwise 覆盖 3 个细粒度维度（1-5 分）；"
        "Pairwise 采用双向位置互换 + 一致才判胜（CoT + Position-Swap Agreement）校准策略。",
        "",
    ]

    # ------------------------------------------------------------------
    # Section 1: Pointwise Agreement with DuckDB / Gold Set
    # ------------------------------------------------------------------
    if agreement_report is not None:
        ag = agreement_report
        cm = ag.confusion_matrix or {}
        tp = cm.get("tp", 0)
        fp = cm.get("fp", 0)
        tn = cm.get("tn", 0)
        fn = cm.get("fn", 0)
        parse_rate = (ag.parse_ok_count / ag.evaluated) if ag.evaluated else 0.0

        lines += [
            "## 1. Pointwise 人机 / 规则一致率总览",
            "",
            "| 指标 | 数值 | 说明 |",
            "|------|------|------|",
            f"| 对齐样本数 / 总样本数 | {ag.evaluated} / {ag.total} | 有效对齐评估样本数 |",
            f"| JSON 解析成功率 | {_pct(parse_rate)} ({ag.parse_ok_count}/{ag.evaluated}) | 结构化输出合规率 |",
            f"| 二分类一致率 (Binary Agreement) | **{_pct(ag.binary_agreement)}** | `(TP + TN) / N`（Judge 与金标通不过一致率） |",
            f"| 精确匹配率 (Exact Match) | **{_pct(ag.exact_match)}** | 若含人工 1-5 标注则为精确分值 EM，否则为二分类 EM |",
            f"| **Cohen's Kappa (κ)** | **{_fmt_num(ag.cohen_kappa, 4)}** | `{ag.kappa_interpretation}` |",
            f"| 精确率 (Precision, Pass) | {_pct(ag.precision)} | Judge 判通过中金标确为通过的比例 |",
            f"| 召回率 (Recall, Pass) | {_pct(ag.recall)} | 金标通过中被 Judge 判通过的比例 |",
            f"| 特异度 (Specificity, Fail) | {_pct(ag.specificity)} | 金标未通过中被 Judge 拦截的比例 |",
            f"| F1-Score | {_fmt_num(ag.f1, 4)} | Pass 类别调和平均 |",
            f"| Judge 通过率 vs 金标通过率 | {ag.judge_pass_count}/{ag.evaluated} ({_pct(ag.judge_pass_count/ag.evaluated if ag.evaluated else None)}) "
            f"vs {ag.gold_pass_count}/{ag.evaluated} ({_pct(ag.gold_pass_count/ag.evaluated if ag.evaluated else None)}) | 宽严程度偏差观察 |",
            f"| 金标通过 vs 未通过均分 | {_fmt_num(ag.mean_composite_gold_pass, 3)} vs {_fmt_num(ag.mean_composite_gold_fail, 3)} | 综合分区分度（差值越大校准越好） |",
            "",
        ]

        # Confusion Matrix
        lines += [
            "### 1.1 混淆矩阵（Judge Pass vs. Gold / DuckDB Pass）",
            "",
            "| | Gold = Pass | Gold = Fail | 合计 |",
            "|---|---|---|---|",
            f"| **Judge = Pass** | **{tp}** (TP) | {fp} (FP · 误放行) | {tp + fp} |",
            f"| **Judge = Fail** | {fn} (FN · 误杀) | **{tn}** (TN) | {fn + tn} |",
            f"| **合计** | {tp + fn} | {fp + tn} | **{tp + fp + tn + fn}** |",
            "",
        ]

        # Optional human 1-5 dimension alignment
        if ag.human_rating_alignment:
            lines += [
                "### 1.2 细粒度 1–5 人工标注对齐（Gold Set Scores）",
                "",
                "| 维度 | 样本数 | Exact Match | ±1 一致率 | MAE | QWK (加权 Kappa) | Spearman ρ |",
                "|------|--------|-------------|----------|-----|-----------------|------------|",
            ]
            for dim_key, stats in ag.human_rating_alignment.items():
                lines.append(
                    f"| `{dim_key}` | {stats['count']} "
                    f"| {_pct(stats['exact_match_rate'])} "
                    f"| {_pct(stats['within_one_rate'])} "
                    f"| {_fmt_num(stats['mae'], 3)} "
                    f"| {_fmt_num(stats['qwk'], 4)} "
                    f"| {_fmt_num(stats['spearman_rho'], 4)} |"
                )
            lines.append("")

        # By Category
        if ag.by_category:
            lines += [
                "### 1.3 分维度一致率（By Category）",
                "",
                "| 维度 (Category) | 样本数 | Judge 通过 | 金标通过 | 二分类一致率 | Cohen's κ | Precision | Recall | 均分 |",
                "|----------------|--------|-----------|---------|-------------|-----------|-----------|--------|------|",
            ]
            for cat, m in ag.by_category.items():
                lines.append(
                    f"| `{cat}` | {m['total']} | {m['judge_pass_count']} | {m['gold_pass_count']} "
                    f"| {_pct(m['binary_agreement'])} | {_fmt_num(m['cohen_kappa'], 4)} "
                    f"| {_pct(m['precision'])} | {_pct(m['recall'])} | {_fmt_num(m.get('avg_composite'), 2)} |"
                )
            lines.append("")

        # By Difficulty
        if ag.by_difficulty:
            lines += [
                "### 1.4 分难度一致率（By Difficulty）",
                "",
                "| 难度 | 样本数 | Judge 通过 | 金标通过 | 二分类一致率 | Cohen's κ | 均分 |",
                "|------|--------|-----------|---------|-------------|-----------|------|",
            ]
            for diff in ("easy", "medium", "hard", "unknown"):
                if diff not in ag.by_difficulty:
                    continue
                m = ag.by_difficulty[diff]
                lines.append(
                    f"| `{diff}` | {m['total']} | {m['judge_pass_count']} | {m['gold_pass_count']} "
                    f"| {_pct(m['binary_agreement'])} | {_fmt_num(m['cohen_kappa'], 4)} | {_fmt_num(m.get('avg_composite'), 2)} |"
                )
            for diff, m in ag.by_difficulty.items():
                if diff in ("easy", "medium", "hard", "unknown"):
                    continue
                lines.append(
                    f"| `{diff}` | {m['total']} | {m['judge_pass_count']} | {m['gold_pass_count']} "
                    f"| {_pct(m['binary_agreement'])} | {_fmt_num(m['cohen_kappa'], 4)} | {_fmt_num(m.get('avg_composite'), 2)} |"
                )
            lines.append("")

        # By Failure Mode
        if ag.by_failure_mode:
            lines += [
                "### 1.5 各失败模式得分校准（Failure Mode Score Breakdown）",
                "",
                "| 失败模式 | 样本数 | 综合均分 | D1 分析思路 | D2 SQL 规范 | D3 结论质量 | Judge 通过率 |",
                "|----------|--------|---------|------------|------------|------------|-------------|",
            ]
            for fm, stats in ag.by_failure_mode.items():
                lines.append(
                    f"| `{fm}` | {stats['count']} "
                    f"| {_fmt_num(stats['avg_composite'], 2)} "
                    f"| {_fmt_num(stats['avg_analysis_reasoning'], 2)} "
                    f"| {_fmt_num(stats['avg_sql_correctness'], 2)} "
                    f"| {_fmt_num(stats['avg_conclusion_quality'], 2)} "
                    f"| {_pct(stats['judge_pass_rate'])} |"
                )
            lines.append("")

        # Threshold Sweep
        if ag.threshold_sweep:
            lines += [
                "### 1.6 及格阈值敏感性扫描（Composite Threshold Sweep）",
                "",
                "| 综合分阈值 (>=) | 二分类一致率 | Cohen's κ | Precision | Recall | F1 |",
                "|----------------|-------------|-----------|-----------|--------|----|",
            ]
            for row in ag.threshold_sweep:
                marker = " *(当前默认)*" if abs(row["threshold"] - 3.5) < 1e-6 else ""
                lines.append(
                    f"| `{row['threshold']:.1f}`{marker} | {_pct(row['binary_agreement'])} "
                    f"| {_fmt_num(row['cohen_kappa'], 4)} "
                    f"| {_pct(row['precision'])} | {_pct(row['recall'])} | {_fmt_num(row['f1'], 4)} |"
                )
            lines.append("")

        # Disagreements sample table
        if ag.disagreements:
            lines += [
                "### 1.7 典型分歧样本（Top Misalignments）",
                "",
                "| Task ID | 分歧类型 | 维度 | Failure Mode | 综合分 (D1/D2/D3) | 简评 |",
                "|---------|---------|------|--------------|------------------|------|",
            ]
            for d in ag.disagreements[:15]:
                dims = f"{d['analysis_reasoning']}/{d['sql_correctness']}/{d['conclusion_quality']}"
                verdict = (d.get("brief_verdict") or "").replace("|", "/").replace("\n", " ")[:90]
                lines.append(
                    f"| `{d['task_id']}` | `{d['error_kind']}` | `{d['category']}` "
                    f"| `{d['failure_mode']}` | {d['composite']:.2f} ({dims}) | {verdict} |"
                )
            lines.append("")

    # ------------------------------------------------------------------
    # Section 2: Pairwise Position Bias & Calibration
    # ------------------------------------------------------------------
    if bias_stats is not None:
        bs = bias_stats
        n = bs.total_pairs or 1
        a_lbl = model_a or "Model A"
        b_lbl = model_b or "Model B"
        total_slots = bs.first_pos_wins + bs.second_pos_wins
        primacy_pct = (bs.first_pos_wins / total_slots) if total_slots else None
        recency_pct = (bs.second_pos_wins / total_slots) if total_slots else None

        lines += [
            "## 2. Pairwise 位置偏差检测与校准分析",
            "",
            "| 统计项 | 数值 | 说明 |",
            "|--------|------|------|",
            f"| 对比任务对总数 | {bs.total_pairs} | 每对均执行正序 (A在前) + 反序 (B在前) 共 2 次判定 |",
            f"| **位置一致率 (Position Consistency Rate)** | **{_pct(bs.position_consistency_rate)}** ({bs.consistent_pairs}/{bs.total_pairs}) | 互换位置后判定完全一致（A=A / B=B / tie=tie）的比例 |",
            f"| **位置偏差率 (Position Bias Rate)** | **{_pct(bs.position_bias_rate)}** ({bs.biased_pairs}/{bs.total_pairs}) | 仅因交换 A/B 顺序就改变胜负判断的比例 |",
            f"| 严重反转（Hard Reversal: A↔B） | {bs.hard_reversal_pairs} ({_pct(bs.hard_reversal_rate)}) | 正序判一侧胜、反序判另一侧胜 |",
            f"| 轻度偏移（Soft Shift: win↔tie） | {bs.soft_shift_pairs} ({_pct(bs.soft_shift_pairs / bs.total_pairs if bs.total_pairs else None)}) | 换序后从分出胜负变为平局（或反之） |",
            f"| 首位置偏好 vs 末位置偏好 | Position A: {bs.first_pos_wins} ({_pct(primacy_pct)}) vs Position B: {bs.second_pos_wins} ({_pct(recency_pct)}) | 跨 2N 轮非平局中先/后出现位置的胜率分布 |",
            "",
            "### 2.1 校准前后稳定性对比（CoT + 位置互换一致才判胜）",
            "",
            "| 评估模式 | " + f"{a_lbl} 胜 | {b_lbl} 胜 | 平局 (Tie) | 顺序敏感度（Win-Rate Swing） | 位置不变量（Order Invariance） |",
            "|----------|---|---|---|----|----|",
            f"| 校准前 · 正序单轮 (A→B) | {bs.naive_a_wins} ({_pct(bs.naive_a_wins / bs.total_pairs if bs.total_pairs else None)}) "
            f"| {bs.naive_b_wins} ({_pct(bs.naive_b_wins / bs.total_pairs if bs.total_pairs else None)}) "
            f"| {bs.naive_ties} ({_pct(bs.naive_ties / bs.total_pairs if bs.total_pairs else None)}) "
            f"| {_pct(bs.uncalibrated_win_rate_swing)} | {_pct(bs.position_consistency_rate)} |",
            f"| 校准前 · 反序单轮 (B→A) | {bs.swapped_a_wins} ({_pct(bs.swapped_a_wins / bs.total_pairs if bs.total_pairs else None)}) "
            f"| {bs.swapped_b_wins} ({_pct(bs.swapped_b_wins / bs.total_pairs if bs.total_pairs else None)}) "
            f"| {bs.swapped_ties} ({_pct(bs.swapped_ties / bs.total_pairs if bs.total_pairs else None)}) "
            f"| {_pct(bs.uncalibrated_win_rate_swing)} | {_pct(bs.position_consistency_rate)} |",
            f"| **校准后 · 双向一致才判胜** | **{bs.a_wins_calibrated}** ({_pct(bs.a_wins_calibrated / bs.total_pairs if bs.total_pairs else None)}) "
            f"| **{bs.b_wins_calibrated}** ({_pct(bs.b_wins_calibrated / bs.total_pairs if bs.total_pairs else None)}) "
            f"| **{bs.tie_pairs}** ({_pct(bs.tie_pairs / bs.total_pairs if bs.total_pairs else None)}) "
            f"| **0.0%** | **100.0%** |",
            "",
        ]

        # Highlight biased pair cases if pairwise_results passed
        if pairwise_results:
            biased_cases = [r for r in pairwise_results if not r.is_consistent]
            if biased_cases:
                lines += [
                    "### 2.2 位置偏差样本明细（Biased Pairs -> Calibrated to Tie）",
                    "",
                    "| Task ID | 正序判胜 (R1) | 反序判胜 (R2) | 反转类型 | 校准结论 |",
                    "|---------|--------------|--------------|---------|---------|",
                ]
                for r in biased_cases[:15]:
                    kind = "Hard Reversal (A↔B)" if r.is_hard_reversal else "Soft Shift (win↔tie)"
                    lines.append(
                        f"| `{r.task_id}` | `{r.round_1.winner_identity}` (pos={r.round_1.winner_position}) "
                        f"| `{r.round_2.winner_identity}` (pos={r.round_2.winner_position}) "
                        f"| {kind} | `tie` |"
                    )
                lines.append("")

    # ------------------------------------------------------------------
    # Section 3: Recommendations & Footnotes
    # ------------------------------------------------------------------
    lines += ["## 3. 校准结论与改进建议", ""]
    recs: list[str] = []

    if agreement_report is not None:
        ag = agreement_report
        cm = ag.confusion_matrix or {}
        fp, fn = cm.get("fp", 0), cm.get("fn", 0)
        if ag.cohen_kappa >= 0.80:
            recs.append(
                f"- **人机/规则一致率优秀**（κ = {ag.cohen_kappa:.4f}，{ag.kappa_interpretation}）："
                "Pointwise Judge 可可靠作为自动评测的定性补充指标。"
            )
        elif ag.cohen_kappa >= 0.60:
            recs.append(
                f"- **人机/规则一致率良好**（κ = {ag.cohen_kappa:.4f}，{ag.kappa_interpretation}）："
                "整体一致性高，可关注分歧子集以进一步收敛。"
            )
        else:
            recs.append(
                f"- **一致率偏低需重点校准**（κ = {ag.cohen_kappa:.4f}，{ag.kappa_interpretation}）："
                "建议在 Prompt 中注入 `--with-gold` 金标数值或强化口径 Rubric 锚点描述。"
            )

        if fp > fn and fp > 0:
            recs.append(
                f"- **Judge 偏宽松（FP={fp} > FN={fn}）**：Judge 更容易放行看似合理但数值口径或 JOIN 粒度有误的 SQL；"
                "可考虑将综合分及格线提升或强化 D2 `sql_correctness` 扣分权重。"
            )
        elif fn > fp and fn > 0:
            recs.append(
                f"- **Judge 偏严格（FN={fn} > FP={fp}）**：部分 DuckDB 通过样本因 SQL 写法冗余或未达高分锚点被判不通过；"
                "建议放宽对等价 SQL 写法（风格分 4 vs 5）的通过门槛。"
            )

        if ag.threshold_sweep:
            best = max(ag.threshold_sweep, key=lambda r: (r["cohen_kappa"], r["binary_agreement"]))
            if abs(best["threshold"] - 3.5) > 1e-6 and best["cohen_kappa"] > ag.cohen_kappa + 0.02:
                recs.append(
                    f"- **阈值校准建议**：阈值扫描显示 `composite >= {best['threshold']:.1f}` 时 "
                    f"κ 提升至 `{best['cohen_kappa']:.4f}`（一致率 `{_pct(best['binary_agreement'])}`），"
                    "高于默认 `3.5`。"
                )

    if bias_stats is not None:
        bs = bias_stats
        if bs.position_bias_rate > 0.15:
            dominant = (
                "首位置偏好 (Primacy Bias)"
                if bs.first_pos_wins > bs.second_pos_wins
                else "末位置偏好 (Recency Bias)"
            )
            recs.append(
                f"- **检测到显著位置偏差（Bias Rate = {_pct(bs.position_bias_rate)}）**：表现为 `{dominant}`，"
                f"单轮顺序切换导致胜率摆动达 `{_pct(bs.uncalibrated_win_rate_swing)}`；"
                "通过双向互换一致才判胜策略后，顺序敏感度已降至 `0.0%`。"
            )
        else:
            recs.append(
                f"- **位置稳定性较好（Consistency = {_pct(bs.position_consistency_rate)}，"
                f"Bias Rate = {_pct(bs.position_bias_rate)}）**：CoT-first 协议有效抑制了位置偏差，"
                "双向校准进一步消除了剩余单轮摆动。"
            )

    if calibration_summary is not None and calibration_summary.get("count", 0) > 0:
        lines += [
            "## 置信度校准分析（ECE / Brier / Reliability）",
            "",
            "| 指标 | 数值 | 说明 |",
            "|------|------|------|",
            f"| 样本数 | {calibration_summary['count']} | 置信度来源：`{calibration_summary.get('confidence_source', 'unknown')}` |",
            f"| **ECE** (Expected Calibration Error) | **{_fmt_num(calibration_summary.get('ece'), 4)}** | 越接近 0 表示置信度校准越好 |",
            f"| **MCE** (Maximum Calibration Error) | {_fmt_num(calibration_summary.get('mce'), 4)} | 最大分箱校准偏差 |",
            f"| **Brier Score** | {_fmt_num(calibration_summary.get('brier_score'), 4)} | 概率预测均方误差（越低越好） |",
            f"| 平均置信度 vs 实际准确度 | {_pct(calibration_summary.get('avg_confidence'))} vs {_pct(calibration_summary.get('accuracy'))} | 过自信/欠自信方向诊断 |",
            "",
        ]

    if not recs:
        recs.append("- 本次运行无足够样本统计，建议运行完整评测集后再行分析。")

    lines.extend(recs)
    lines += [
        "",
        "---",
        "",
        "> [!NOTE]",
        "> - **Cohen's Kappa (κ)**: 扣除随机猜测一致后的净一致率；通常 `0.61–0.80` 为 Substantial，`>0.80` 为 Almost Perfect。",
        "> - **位置偏差率 (Position Bias Rate)**: `1 - 位置一致率`，表示交换 A/B 出现顺序后胜负或平局判断发生改变的样本比例。",
        "> - **一致才判胜策略**: 正序 (A,B) 与反序 (B,A) 必须指向同一胜者模型才判胜；若出现反转或 win↔tie 偏移则校准为 `tie`，使最终胜率具备 100% 顺序不变性。",
        "",
    ]

    content = "\n".join(lines)
    output_path = Path(output_path)
    output_path.parent.mkdir(parents=True, exist_ok=True)
    output_path.write_text(content, encoding="utf-8")
    return content
