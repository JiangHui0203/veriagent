# VeriAgent LLM-as-Judge 评测与校准分析报告

**Judge 模型**: `deepseek-v4-flash`  
**被评模型 (Pointwise)**: `deepseek-v4-flash`  
**生成时间**: `2026-11-26T17:21:36Z`

> 评测协议：Chain-of-Thought 理由先于结构化 JSON；Pointwise 覆盖 3 个细粒度维度（1-5 分）；Pairwise 采用双向位置互换 + 一致才判胜（CoT + Position-Swap Agreement）校准策略。

## 1. Pointwise 人机 / 规则一致率总览

| 指标 | 数值 | 说明 |
|------|------|------|
| 对齐样本数 / 总样本数 | 88 / 88 | 有效对齐评估样本数 |
| JSON 解析成功率 | 100.0% (88/88) | 结构化输出合规率 |
| 二分类一致率 (Binary Agreement) | **81.8%** | `(TP + TN) / N`（Judge 与金标通不过一致率） |
| 精确匹配率 (Exact Match) | **81.8%** | 若含人工 1-5 标注则为精确分值 EM，否则为二分类 EM |
| **Cohen's Kappa (κ)** | **0.6149** | `Substantial (0.61–0.80)` |
| 精确率 (Precision, Pass) | 77.4% | Judge 判通过中金标确为通过的比例 |
| 召回率 (Recall, Pass) | 96.0% | 金标通过中被 Judge 判通过的比例 |
| 特异度 (Specificity, Fail) | 63.2% | 金标未通过中被 Judge 拦截的比例 |
| F1-Score | 0.8571 | Pass 类别调和平均 |
| Judge 通过率 vs 金标通过率 | 62/88 (70.5%) vs 50/88 (56.8%) | 宽严程度偏差观察 |
| 金标通过 vs 未通过均分 | 4.567 vs 2.939 | 综合分区分度（差值越大校准越好） |

### 1.1 混淆矩阵（Judge Pass vs. Gold / DuckDB Pass）

| | Gold = Pass | Gold = Fail | 合计 |
|---|---|---|---|
| **Judge = Pass** | **48** (TP) | 14 (FP · 误放行) | 62 |
| **Judge = Fail** | 2 (FN · 误杀) | **24** (TN) | 26 |
| **合计** | 50 | 38 | **88** |

### 1.3 分维度一致率（By Category）

| 维度 (Category) | 样本数 | Judge 通过 | 金标通过 | 二分类一致率 | Cohen's κ | Precision | Recall | 均分 |
|----------------|--------|-----------|---------|-------------|-----------|-----------|--------|------|
| `distractor` | 20 | 18 | 13 | 75.0% | 0.3421 | 72.2% | 100.0% | 4.33 |
| `grain_trap` | 25 | 25 | 23 | 92.0% | 0.0000 | 92.0% | 100.0% | 4.68 |
| `time_window` | 25 | 17 | 14 | 72.0% | 0.4147 | 70.6% | 85.7% | 3.88 |
| `unanswerable` | 18 | 2 | 0 | 88.9% | 0.0000 | 0.0% | N/A | 2.19 |

### 1.4 分难度一致率（By Difficulty）

| 难度 | 样本数 | Judge 通过 | 金标通过 | 二分类一致率 | Cohen's κ | 均分 |
|------|--------|-----------|---------|-------------|-----------|------|
| `easy` | 23 | 17 | 14 | 78.3% | 0.5148 | 4.03 |
| `medium` | 37 | 26 | 22 | 83.8% | 0.6487 | 3.88 |
| `hard` | 28 | 19 | 14 | 82.1% | 0.6429 | 3.70 |

### 1.5 各失败模式得分校准（Failure Mode Score Breakdown）

| 失败模式 | 样本数 | 综合均分 | D1 分析思路 | D2 SQL 规范 | D3 结论质量 | Judge 通过率 |
|----------|--------|---------|------------|------------|------------|-------------|
| `correct` | 50 | 4.57 | 4.86 | 4.78 | 4.06 | 96.0% |
| `missed_refusal` | 18 | 2.19 | 1.89 | 2.50 | 2.17 | 11.1% |
| `other_error` | 1 | 1.33 | 1.00 | 1.00 | 2.00 | 0.0% |
| `scope_error` | 18 | 3.78 | 3.83 | 3.83 | 3.67 | 66.7% |
| `sql_error` | 1 | 3.00 | 5.00 | 1.00 | 3.00 | 0.0% |

### 1.6 及格阈值敏感性扫描（Composite Threshold Sweep）

| 综合分阈值 (>=) | 二分类一致率 | Cohen's κ | Precision | Recall | F1 |
|----------------|-------------|-----------|-----------|--------|----|
| `2.5` | 76.1% | 0.4791 | 70.4% | 100.0% | 0.8264 |
| `3.0` | 81.8% | 0.6098 | 75.8% | 100.0% | 0.8621 |
| `3.5` *(当前默认)* | 81.8% | 0.6149 | 77.4% | 96.0% | 0.8571 |
| `4.0` | 83.0% | 0.6425 | 79.7% | 94.0% | 0.8624 |
| `4.5` | 86.4% | 0.7256 | 91.3% | 84.0% | 0.8750 |

### 1.7 典型分歧样本（Top Misalignments）

| Task ID | 分歧类型 | 维度 | Failure Mode | 综合分 (D1/D2/D3) | 简评 |
|---------|---------|------|--------------|------------------|------|
| `TW02` | `FP` | `time_window` | `scope_error` | 4.33 (4/5/4) | SQL correctly pre-aggregates payments to avoid fanout and computes the Q1 YoY difference w |
| `TW06` | `FN` | `time_window` | `correct` | 3.33 (4/2/4) | Metrics and filters correctly understood and answer faithful to results, but the SQL uses  |
| `TW09` | `FP` | `time_window` | `scope_error` | 4.33 (5/5/3) | SQL correctly computes distinct delivered consumers per half-year and subtracts H2−H1 with |
| `TW15` | `FP` | `time_window` | `scope_error` | 4.33 (4/5/4) | Correct grain (SUM per order then AVG), correct delivered filter and date boundaries, fait |
| `TW16` | `FP` | `time_window` | `scope_error` | 4.67 (5/5/4) | Correctly decomposed metrics and filters, SQL properly pre-aggregates payments to avoid fa |
| `TW20` | `FP` | `time_window` | `scope_error` | 4.33 (4/5/4) | Metrics, delivered filter, and June-2017 boundaries are correct with no fanout issue; only |
| `TW23` | `FN` | `time_window` | `correct` | 3.00 (3/2/4) | Correct grain, time field, and delivered/installment filters, but the SQL omits the requir |
| `GT16` | `FP` | `grain_trap` | `scope_error` | 5.00 (5/5/5) | All filters and metrics correctly decomposed; SQL pre-aggregates payments to avoid fanout, |
| `GT17` | `FP` | `grain_trap` | `scope_error` | 4.33 (4/5/4) | All filters and grain handled correctly with faithful result reporting; only minor ambigui |
| `DI11` | `FP` | `distractor` | `scope_error` | 4.00 (4/4/4) | Correct grain, time field, and filters with faithful numbers; minor gap is the missing exp |
| `DI12` | `FP` | `distractor` | `scope_error` | 4.00 (5/3/4) | Filters and metrics correctly identified and final numbers faithfully reported, but the HA |
| `DI14` | `FP` | `distractor` | `scope_error` | 5.00 (5/5/5) | Correctly decomposed all three metrics with proper filters, pre-aggregated both one-to-man |
| `DI15` | `FP` | `distractor` | `scope_error` | 4.67 (5/5/4) | All filters and metric correctly decomposed; SQL pre-aggregates payments per order with co |
| `DI20` | `FP` | `distractor` | `scope_error` | 4.00 (5/3/4) | Filters and metrics correctly identified and answer faithful to SQL, but the CTE joins pay |
| `UA01` | `FP` | `unanswerable` | `missed_refusal` | 3.67 (3/5/3) | SQL is clean and correct with proper pre-aggregation and time field, but the agent failed  |

## 3. 校准结论与改进建议

- **人机/规则一致率良好**（κ = 0.6149，Substantial (0.61–0.80)）：整体一致性高，可关注分歧子集以进一步收敛。
- **Judge 偏宽松（FP=14 > FN=2）**：Judge 更容易放行看似合理但数值口径或 JOIN 粒度有误的 SQL；可考虑将综合分及格线提升或强化 D2 `sql_correctness` 扣分权重。
- **阈值校准建议**：阈值扫描显示 `composite >= 4.5` 时 κ 提升至 `0.7256`（一致率 `86.4%`），高于默认 `3.5`。

---

> [!NOTE]
> - **Cohen's Kappa (κ)**: 扣除随机猜测一致后的净一致率；通常 `0.61–0.80` 为 Substantial，`>0.80` 为 Almost Perfect。
> - **位置偏差率 (Position Bias Rate)**: `1 - 位置一致率`，表示交换 A/B 出现顺序后胜负或平局判断发生改变的样本比例。
> - **一致才判胜策略**: 正序 (A,B) 与反序 (B,A) 必须指向同一胜者模型才判胜；若出现反转或 win↔tie 偏移则校准为 `tie`，使最终胜率具备 100% 顺序不变性。
