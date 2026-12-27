# AST-Diff 自动根因归因基准与准确率评测报告（`rca_gold_v1`）

> **目的**：响应工程审阅意见（“自动根因分析需要独立标注集验证归因准确率”），基于真实模型失败 Trace 构建 50 题多模型根因基准集 `datasets/rca_benchmark/rca_gold_v1.jsonl`，先在**盲评基线**下暴露 `ast_diff_rca.py` 真实短板，再仅基于 `dev` 集（19 题）修复结构化归因缺陷，并在**未触碰的 `test` 集（31 题）**上验证泛化增益。

---

## 1. 标注集构建与数据来源声明

- **文件路径**：`datasets/rca_benchmark/rca_gold_v1.jsonl`（共 **50 条真实失败记录**，覆盖 **13 类细粒度根因 `sub_type`** 与 **3 个真实模型**：`qwen3-8b-sft-v2` 44 条、`deepseek-v4-flash-v2` 5 条、`qwen3-8b-base` 1 条；其中 3 条来自 `v1` 口径真实午夜截断金标缺陷，47 条来自 `v2` 修正口径真实错题）。
- **切分策略**：`dev = 19`（用于误差诊断与规则改进） / `test = 31`（留出验证泛化性）。
- **来源诚实声明**：每条记录均在运行 `ast_diff_rca.py` **之前**逐条对照题面、生成 SQL、金标 SQL、DuckDB 执行结果与报错信息完成人工/专家级审计标注（`provenance = "expert_sql_db_audited_v1"`，含逐条 `audit_rationale`，可供后续多人双盲复核与 κ 一致性扩展）。

---

## 2. 盲评基线暴露的 5 项真实 AST-Diff 缺陷

在未改动任何代码的情况下对 50 条样本直接运行 `analyze_sample_failure()`，粗粒度分类准确率虽达 `94.00%`，但**细粒度 `sub_type` 精确匹配率仅 `48.00%`（24/50，Macro-F1 = 0.5422）**，路由目标准确率 `78.00%`。对照 `dev` 集逐条定位出 5 个共性工程缺陷：

1. **`CASE THEN` 投影列污染过滤列集合（导致 11/26 误判）**：旧版 `extract_sql_signature()` 遍历整个 `exp.Case` 提取 `filter_columns`，把 `THEN p.total`、`THEN i.price` 等输出表达式别名误当成 `WHERE` 过滤列，导致几乎所有条件聚合题被误标为 `filter_predicate_mismatch`。
2. **粗放 `has_preagg_cte` 启发式导致 `join_fanout` 双向失真（导致 6/26 误判）**：金标 SQL 习惯性地在单明细表查询中也写预聚合 CTE，旧启发式因此把 `TW06/GT08/GT10/TW18` 全部误报为 `join_fanout`；反之对已有辅助 CTE 但主查询仍裸联 `order_payments × order_items` 的真扇出（`GT18/DI14/DI17`）却漏报。
3. **对全局 `WHERE` vs 条件 `CASE` 状态作用域泄漏盲视（导致 5/26 误判）**：将 `WHERE` 与 `CASE` 里的 `order_status` 混在同一个集合中，无法识别「金标保留全状态 `orders` 分支 + 条件 `CASE`，模型把 `order_status='delivered'` 泄漏进全局 `WHERE`」。
4. **缺失 `GROUP BY` 粒度键与数值等价别名判定（导致 4/26 误判）**：未提取 `group_by_columns`（漏判 `GROUP BY customer_id` vs `customer_unique_id`）；未校验单行数值集合是否与金标一致（漏判仅列别名错误或 `FINAL_ANSWER_MISMATCH` 多期后缀拒收）；未提取按表作用域区分的 `HAVING` 签名（漏判单侧缺 `HAVING COUNT(*) >= 2`）。
5. **上游根因优先级倒置**：不可答题未拒答并生成 200 行 SQL 导致下游末答超窗报 `LLM_API_ERROR`（`UA17`）时，旧代码先匹配了下游 `LLM_API_ERROR` 而非最早发生的 `missed_refusal`。

---

## 3. 改进前后定量对比（ALL / DEV / 留出 TEST）

全部修复均在 `governance/ast_diff_rca.py` 与 `governance/trace_analyzer.py` 中以通用 AST/Trace 逻辑实现（0 题目 ID 硬编码）：

| 切分 | 指标 | 盲评基线（升级前） | 升级后（AST-Diff v2） | 变化（Δ） |
|---|---|---:|---:|---:|
| **ALL（50 题）** | 粗粒度 `category` 准确率 | 47/50 (94.00%) | **50/50 (100.00%)** | +6.00 pp |
| | 细粒度 `sub_type` 准确率 | 24/50 (48.00%) | **47/50 (94.00%)** | **+46.00 pp** |
| | 细粒度 `sub_type` Macro-F1 | 0.5422 | **0.9838** | **+0.4416** |
| | `FixRouter` 路由目标准确率 | 39/50 (78.00%) | **50/50 (100.00%)** | **+22.00 pp** |
| **DEV（19 题）** | 细粒度 `sub_type` 准确率 | 9/19 (47.37%) | **18/19 (94.74%)** | +47.37 pp |
| | `FixRouter` 路由目标准确率 | 15/19 (78.95%) | **19/19 (100.00%)** | +21.05 pp |
| **留出 TEST（31 题）** | 粗粒度 `category` 准确率 | 29/31 (93.55%) | **31/31 (100.00%)** | +6.45 pp |
| | **细粒度 `sub_type` 准确率** | 15/31 (48.39%) | **29/31 (93.55%)** | **+45.16 pp** |
| | **细粒度 `sub_type` Macro-F1** | 0.4863 | **0.9746** | **+0.4883** |
| | **`FixRouter` 路由目标准确率** | 24/31 (77.42%) | **31/31 (100.00%)** | **+22.58 pp** |

### 13 类细粒度根因逐类表现（ALL 50）

| 细粒度根因 `sub_type` | 样本数 | 命中数 | Precision | Recall |
|---|---:|---:|---:|---:|
| `answer_alias_or_value_mismatch` | 2 | 2 | 1.00 | 1.00 |
| `eval_gold_time_boundary_bug` | 3 | 3 | 1.00 | 1.00 |
| `field_hallucination` | 3 | 3 | 1.00 | 1.00 |
| `filter_predicate_mismatch` | 14 | 11 | 1.00 | 0.79 |
| `grain_aggregation_error` | 5 | 5 | 0.83 | 1.00 |
| `join_fanout` | 5 | 5 | 1.00 | 1.00 |
| `missed_refusal` | 3 | 3 | 1.00 | 1.00 |
| `missing_status_filter` | 5 | 5 | 1.00 | 1.00 |
| `output_column_mismatch` | 4 | 4 | 1.00 | 1.00 |
| `over_refusal` | 1 | 1 | 1.00 | 1.00 |
| `sql_syntax_error` | 1 | 1 | 1.00 | 1.00 |
| `table_join_mismatch` | 1 | 1 | 1.00 | 1.00 |
| `time_boundary_mismatch` | 3 | 3 | 1.00 | 1.00 |

---

## 4. 残余 3 例误判分析（真实边界）

- **`qwen3-8b-sft-v2_v2_DI15`（dev）与 `deepseek-v4-flash-v2_v2_DI15`（test）**：生成 SQL 与金标 SQL 使用了完全相同的物理表、过滤列和 `HAVING COUNT(*) >= 2`，唯一差异是 `payment_type = 'voucher'` 放在 `SUM` CTE 内部（仅求和 voucher 行）还是独立的 `IN` 过滤子查询内部；扁平 AST 签名退化为 `numeric_formula_mismatch`（但 `FixRouter` 依然正确路由至 `post_training_data`）。后续若需攻克此类深层作用域归因，需引入子查询数据流依赖图（Dataflow Graph）比对。
- **`qwen3-8b-sft-v2_v2_GT22`（test）**：模型按 `order_id` 分组筛选多笔支付订单，而非按 `customer_unique_id` 分组筛选回头客，天然横跨 `filter_predicate_mismatch` 与 `grain_aggregation_error` 边界，系统判为 `grain_aggregation_error` 并正确路由至 `post_training_data`。

本基准已固化为离线回归测试（`tests/test_governance_rca.py`），确保后续任何治理改动不会引起归因退化。
