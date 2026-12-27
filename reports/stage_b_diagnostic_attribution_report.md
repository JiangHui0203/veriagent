# Stage B：可验证 What → Why 四步归因工作流（DiagnosticWorkflow）实证报告

> **阶段定位**：在 Stage A 完成「低门槛业务接入」（Harness v4 接线、前置 `AmbiguityDetector` 与冷启动 `MetricContract` 草案器）后，Stage B 将 VeriAgent 从「高精度单问取数验证引擎」升级为**业务团队真正高频使用的可验证归因分析 Agent（What → Why）**。
> **核心铁律**：**0 次 LLM 算术**（全部基线对比、因子分解与维度下钻由只读 DuckDB + 精确零残差数学公式完成），**每步强制签发 L1–L3 `AuditReceipt`**，**Step 4 正文强制过 L4 数字落地校验（`verify_answer_prose`）并在捕获 LLM 幻觉时硬回退至 100% 落地确定性结论**。

---

## 1. 四步可验证归因架构（`data_agent/diagnostics/`）

| 步骤 | 模块 / 方法 | 确定性保障机制 |
|---|---|---|
| **Step 0 · 口径与覆盖守卫** | `_resolve_metric_spec` · `parse_comparison_periods` · `_check_periods_within_coverage` | 自动解析中英双语对比窗口（季度/半年/月份/年度/ISO）并转半开区间 `[start, end)`；若任一窗口完全越出数据库覆盖区间，直接熔断为 `STOP_WITH_DATA_GAP`（RED） |
| **Step 1 · 现象核实（What）** | `_build_baseline_sql` + `VerificationPipeline` (L1–L3) | 强制先对 1:N 明细表按父主键 CTE 预聚合后再与主表关联；输出基期/对比期绝对值、净变化、涨跌幅，签发 `step_1_baseline` `AuditReceipt` |
| **Step 2 · 零残差因子分解** | `decompose_volume_times_avg` (**LMDI-I** / Shapley-Exact) · `decompose_average_rate_vs_mix` (**Kitagawa-Shapley**) | 加总型指标（GMV/收入/运费）按 LMDI-I 精确分解为 `Volume + Avg per Unit`（$\text{residual} = 0$）；均值型指标（客单价/单均实收）按 Kitagawa-Shapley 精确分解为 `Within-Group Rate + Mix Shift`（$\text{residual} = 0$）；零值边界自动切换精确 Shapley 中点 |
| **Step 3 · 受控多维下钻与对账** | `discover_dimensions` · `_build_dimension_sql` · `rank_dimension_slices` | 仅沿主键唯一 N:1/1:1 外键与同明细表发现零扇出维度，逐维执行 L1–L3 校验并签发独立 `AuditReceipt`；对每个维度校验 **加总/加权对账（`reconciled == True`）**，区分主因切片与反向对冲切片 |
| **Step 4 · 证据锁定报告 + L4 核验** | `_render_deterministic_summary` + `VerificationPipeline.verify_answer_prose` | 默认生成 100% 证据锁定 Markdown 归因结论；若启用 LLM 润色（`polish_narrative=True`），强制对全文数字执行 L4 正文核验（含带千分位负数、正负号反转与非格式化大整数拦截），任一未落地数字即硬回退至确定性结论并标注 `deterministic_fallback_after_l4_catch` |

同步集成入口：
- **REST API**：`POST /api/workspaces/{workspace_id}/diagnose`（[api/server.py](../api/server.py)），支持题面自动解析时间窗或显式传入 `base_start`/`base_end`/`comp_start`/`comp_end`、指定 `metric_id`/`dimensions` 与可选 `polish_narrative`。
- **多轮对话引擎**：`ConversationEngine.submit_turn()` 的 `explain_verified` 路径（[data_agent/conversation/engine.py](../data_agent/conversation/engine.py)）自动识别含双对比周期的归因追问，直接调度 `DiagnosticWorkflow`（0 次额外 SQL LLM 调用），并将 Step 1 `AuditReceipt` 注入会话上下文以支持后续 `VERIFY` 证据复用轮次。

---

## 2. 跨领域 15 题归因基准设计（`diag_bench_v1.jsonl`）

基准文件：[datasets/diagnostics_benchmark/diag_bench_v1.jsonl](../datasets/diagnostics_benchmark/diag_bench_v1.jsonl) · 评测脚本：[scripts/data_agent/eval_diagnostics_benchmark.py](../scripts/data_agent/eval_diagnostics_benchmark.py)

- **双独立业务域覆盖**：
  - **Olist 跨境电商（9 题，`D01–D09`）**：7 道可答归因（覆盖 `payment_value`、`item_revenue` 黑五暴涨、`freight_value`、`order_count`、`avg_order_payment`、`unique_customers` 实体去重、跨季度支付波动）+ 2 道超覆盖 `RED` 守卫（`2020 Q4 vs Q3`、`2015 H2 vs H1`）。
  - **SaaS B2B RevOps（6 题，`D10–D15`）**：5 道可答归因（覆盖 `recognized_revenue_usd`、`net_collected_cash_usd` 扣退款净额、`addon_revenue_usd` 明细行过滤、`paid_invoice_count`、`avg_invoice_collection_usd`）+ 1 道超覆盖 `RED` 守卫（`2020 vs 2019`）。
- **独立真值与非循环验证**：每道可答题均由**独立手写 DuckDB 参考 SQL**（不复用 `DiagnosticWorkflow` 任何 SQL 模板）直接计算基准值、对比值、精确主因子与目标维度 Top-1 主因切片。
- **48 路对抗性 LLM 幻觉压测**：对全部 12 道可答题注入 4 类典型 LLM 文本幻觉攻击（伪造绝对值 `+999,888.77`、伪造百分比 `+88.88%`、净变化正负号反转、对对比期值施加 `10%` 隐蔽漂移），检验 L4 正文门禁拦截率与回退后最终输出幻觉率。

---

## 3. 核心实证结果汇总

| 评测指标 | Stage B 验收门槛 | 实测结果 | 达标 |
|---|---|---|---|
| 指标契约解析准确率 | — | **15/15 (100.0%)** | PASS |
| 对比时间窗解析准确率 | — | **15/15 (100.0%)** | PASS |
| 三态分流决策准确率（12 GREEN / 3 RED） | 0 误杀 / 100% 越界拦截 | **15/15 (100.0%)** | PASS |
| 基线与对比期 DuckDB 精确一致率（`tol ≤ 0.05`） | 100% | **12/12 (100.0%)** | PASS |
| 零残差主导因子识别率（LMDI-I / Kitagawa-Mix） | — | **12/12 (100.0%)**（全题残差 `0.0`） | PASS |
| **Top-1 主因维度切片准确率** | **≥ 85.0%** | **12/12 (100.0%)** | **PASS** |
| 全维度加总/加权对账一致率 | 100% | **25/25 (100.0%)** | PASS |
| 逐步骤 `AuditReceipt` 签发与 L1–L3 违规数 | 0 违规 | **37 份回执 · 0 次 L1–L3 FAIL** | PASS |
| 确定性叙事 L4 正文落地通过率 | 100% | **12/12 (100.0%)** | PASS |
| **对抗 LLM 幻觉 L4 拦截率（4 攻击 × 12 题）** | — | **48/48 (100.0%)** | PASS |
| **护栏后最终正文数字幻觉率** | **0.0%** | **0/48 (0.0%)** | **PASS** |

---

## 4. 逐题实证明细（15 题）

| ID | 业务域 | 目标指标（类型） | 对比窗口 | 基期 → 对比期（净变化 / 涨幅） | 因子分解（主因 / 残差） | 目标维度 Top-1 主因 | 对账 / L1–L3 / L4 | 对抗拦截 |
|---|---|---|---|---|---|---|---|---|
| `D01` | Olist | `payment_value` (`additive`) | `2017-Q3 → 2017-Q4` | `1,913,574.53 → 2,747,867.49` (`+834,292.96`, `+43.60%`) | LMDI-I: `volume` (`0.0`) | `customer_state`: `SP` | `True` / `0` / `PASS` | `4/4` |
| `D02` | Olist | `item_revenue` (`additive`) | `2017-10 → 2017-11` | `648,247.65 → 987,765.37` (`+339,517.72`, `+52.37%`) | LMDI-I: `volume` (`+115.67%` 对冲单价 `-15.67%`) | `customer_state`: `SP` | `True` / `0` / `PASS` | `4/4` |
| `D03` | Olist | `freight_value` (`additive`) | `2017-H2 → 2018-H1` | `655,018.33 → 926,690.83` (`+271,672.50`, `+41.48%`) | LMDI-I: `volume` (`0.0`) | `customer_state`: `SP` | `True` / `0` / `PASS` | `4/4` |
| `D04` | Olist | `order_count` (`count`) | `2017-Q3 → 2017-Q4` | `12,642 → 17,848` (`+5,206`, `+41.18%`) | Volume-Only: `volume` (`0.0`) | `customer_state`: `SP` | `True` / `0` / `PASS` | `4/4` |
| `D05` | Olist | `avg_order_payment` (`average`) | `2017-H2 → 2018-H1` | `158.04 → 159.90` (`+1.86`, `+1.18%`) | Kitagawa-Mix: `rate_effect` (`0.0`) | `customer_state`: `SP` | `True` / `0` / `PASS` | `4/4` |
| `D06` | Olist | `unique_customers` (`count`) | `2017-Q4 → 2018-Q1` | `16,961 → 20,211` (`+3,250`, `+19.16%`) | Volume-Only: `volume` (`0.0`) | `customer_state`: `SP` | `True` / `0` / `PASS` | `4/4` |
| `D07` | Olist | `payment_value` (`additive`) | `2018-Q1 → 2018-Q2` | `3,165,795.74 → 3,273,861.32` (`+108,065.58`, `+3.41%`) | LMDI-I: `avg_per_unit` (`0.0`) | `payment_type`: `credit_card` | `True` / `0` / `PASS` | `4/4` |
| `D08` | Olist | `payment_value` (**RED**) | `2020-Q3 → 2020-Q4` | `STOP_WITH_DATA_GAP`（越出 `2016-09-04..2018-10-17`，23.2 ms） | — | — | `RED` 命中 | — |
| `D09` | Olist | `item_revenue` (**RED**) | `2015-H1 → 2015-H2` | `STOP_WITH_DATA_GAP`（越出 `2016-09-04..2018-10-17`，16.2 ms） | — | — | `RED` 命中 | — |
| `D10` | SaaS | `recognized_revenue_usd` (`additive`) | `2024 → 2025` | `5,714,364.89 → 6,706,101.42` (`+991,736.53`, `+17.36%`) | LMDI-I: `volume` (`0.0`) | `segment`: `Enterprise` | `True` / `0` / `PASS` | `4/4` |
| `D11` | SaaS | `net_collected_cash_usd` (`additive`) | `2024-Q3 → 2024-Q4` | `1,431,243.69 → 1,516,302.97` (`+85,059.28`, `+5.94%`) | LMDI-I: `avg_per_unit` (`0.0`) | `region`: `EMEA` | `True` / `0` / `PASS` | `4/4` |
| `D12` | SaaS | `addon_revenue_usd` (`additive`) | `2024-H2 → 2025-H1` | `261,643.00 → 281,065.00` (`+19,422.00`, `+7.42%`) | LMDI-I: `avg_per_unit` (`0.0`) | `region`: `NA` | `True` / `0` / `PASS` | `4/4` |
| `D13` | SaaS | `paid_invoice_count` (`count`) | `2024 → 2025` | `1,490 → 1,637` (`+147`, `+9.87%`) | Volume-Only: `volume` (`0.0`) | `segment`: `SMB` | `True` / `0` / `PASS` | `4/4` |
| `D14` | SaaS | `avg_invoice_collection_usd` (`average`) | `2024 → 2025` | `3,801.83 → 4,061.80` (`+259.97`, `+6.84%`) | Kitagawa-Mix: `rate_effect` (`0.0`) | `industry`: `FinTech` | `True` / `0` / `PASS` | `4/4` |
| `D15` | SaaS | `recognized_revenue_usd` (**RED**) | `2019 → 2020` | `STOP_WITH_DATA_GAP`（越出 `2024-01-01..2025-12-31`） | — | — | `RED` 命中 | — |

---

## 5. 实测过程中暴露并修复的 4 项基础工程隐患

在独立基准与单元测试的真实反馈下，Stage B 同步修复了 4 项影响全框架可靠性的底层缺陷（而非仅修补归因脚本）：

1. **L4 `check_prose_numeric_grounding` 正则缺陷（[answer_validation.py](../data_agent/runner/answer_validation.py)）**：原正则 `(?<![A-Za-z0-9_.-])` 会截断带千分位的负数（如 `-1,044.09` 被误切为 `044.09` 触发误报），且放过了不带逗号的 4+ 位伪造整数（如 `999999`）与正负号反转（`+53,218.34` vs `-53,218.34`）。修复后支持完整带符号千分位、非格式化大整数拦截与中文期次（`2017年Q4`/`2024 → 2025`）精准掩码。
2. **L3 `contract_required_tables` 在 `D06` 捕获实体计数漏关联**：初版 `_build_metric_binding` 对 `unique_customers` 未从自然语言定义中识别 `customers.customer_unique_id`，误数 `orders.order_id`（`17,280` 而非 `16,961`），被 L3 校验直接拦截为 `NEEDS_HUMAN_REVIEW`。补齐跨表实体标识列解析后 `D06` 恢复精确金标且 `0` 违规。
3. **雪花模式同明细表维度下钻 L2 扇出识别**：当主表同时作为更高层维表的子表时，双 CTE 包装使 L2 无法识别主键唯一性；改为直接与主键唯一父表关联后，Olist、SaaS 与多层级自定义工作区均零扇出通过 L2。
4. **多轮会话 `AmbiguityDetector` 状态继承边界（[ambiguity.py](../data_agent/conversation/ambiguity.py)）**：修复多轮追问中若前序已确认 `active_context.last_sql` 含明确状态过滤（如 `order_status = 'delivered'`）仍误触状态追问的边缘问题，保证现有 7 轮多轮 E2E 回归零破坏。

---

## 6. 业务洞察样例与局限性说明

- **典型跨业务真实洞察**：
  - **Olist 黑五结构拆解（`D02`）**：`2017-10 → 2017-11` 商品销售额暴涨 `+52.37%`（`+339,517.72`），但 LMDI-I 显示真实结构是**订单量暴增贡献 `+392,736.06 (+115.67%)`**，而**黑五促销导致的客单价下滑反而对冲拖累 `-53,218.34 (-15.67%)`**。
  - **SaaS 收入与单量背离（`D10` vs `D13`）**：`2024 → 2025` 已支付账单增量主要由 **`SMB`** 驱动（`D13`），但确认收入增量（`+$991.7k`）的核心驱动却是 **`Enterprise`** 客群（`D10`），说明高客单企业客户是现金流增长引擎。
- **当前明确边界（留待后续演进）**：
  - 当前 `DiagnosticWorkflow` 面向**显式双周期对比**的统计结构分解（What → Factor → Dimension），不声称因果推断（所有报告尾部强制附带非因果统计声明）；
  - 仅沿主键唯一 N:1/1:1 外键与同明细表自动下钻，尚不支持跨多跳多对多桥接表（M:N）归因，以严格守住零扇出不变量。
