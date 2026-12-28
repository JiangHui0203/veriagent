# VeriAgent

**面向数据分析 Agent 的确定性评测、以评促训（Post-training）与可验证交付框架。**

[![Offline Tests](https://github.com/JiangHui0203/veriagent/actions/workflows/tests.yml/badge.svg)](https://github.com/JiangHui0203/veriagent/actions/workflows/tests.yml)
[![Python 3.10+](https://img.shields.io/badge/python-3.10%2B-blue.svg)](pyproject.toml)
[![License: MIT](https://img.shields.io/badge/license-MIT-green.svg)](LICENSE)

> **不想看技术黑话和指标表？** 请直接跳转 **[小姜做该项目的故事（docs/story.md）](docs/story.md)** 我来像日常聊天一样，向您介绍一下这个项目，聊一下为啥要做这个、踩了哪些坑。

> **核心原则**：在数据分析场景里，**SQL 执行成功 ≠ 业务答案正确**，**模型高置信度 ≠ 可验证事实**。Agent 不应只输出一个数字，而应暴露可被程序机械校验的证据、清晰的拒答边界与完整的逐题 Trace，并让同一套确定性信号反哺模型后训练与交付风控。

---

## 核心实验总览

全部核心结果基于 **Olist 冻结 88 题基准**（25 时间窗口 / 25 粒度陷阱 / 20 干扰项 / 18 应拒答；题面、参考 SQL 执行金标与只读 DuckDB 均做 SHA-256 指纹校验）：

| 模块 | 实验设置与对比单位 | 已验证结论 | 公开报告 |
|---|---|---|---|
| **1. 冻结主回归** | `deepseek-v4-flash`，88 题 × 2 套 Agent 流程（`v1` vs `v2`） | 端到端通过率 **50/88（56.8%）→ 75/88（85.2%）**，修复 25 / 退化 0（精确 McNemar `p=5.96e-8`），应拒召回 0/18 → **18/18** | [逐题 Diff 报告](reports/benchmark_v1_to_v2_regression.md) |
| **2. LLM-as-a-Judge 校准** | CoT-First 三维单点评分 + 88 对 × 双向换序（A/B & B/A） | 单点阈值 3.5 → 4.5 时 Cohen's κ **`0.615 → 0.726`**；成对换序位置敏感率 **10.2%**（9/88），对称裁决消除顺序摆动 | [单点校准](reports/judge_pointwise_calibration.md) · [成对换序](reports/judge_pairwise_calibration.md) |
| **3. MCP 原生工具调用** | 独立 stdio MCP Server（4 常驻只读工具），10 题子集 | 工具调用成功率 **48/48**、参数幻觉 **0/48**、应拒 **2/2**，端到端通过 7/10 | [10 题对比](docs/tool_calling_smoke.md) |
| **4. 本地混合 RAG 归因** | 57 条指标知识库（BM25 + 字符二元组余弦），20 题子集 | 首次 **Recall@5 = 93.75%**，端到端 14/20；将失败明确拆分为检索缺口（2）与召回齐全后生成失败（4） | [RAG 评测](docs/metric_rag_evaluation.md) |
| **5. 二期以评促训（A100）** | `Qwen3-8B` LoRA SFT + DPO，420 道独立去污染题蒸馏，冻结 88 题同轮配对 | v1：Base 28 → SFT 36 → DPO 40；v2 定稿 `SFT-v2`：**28/88（31.8%）→ 44/88（50.0%）**，SQL 报错率 27.1% → **5.7%**（Holm `p=0.0046`）；DPO-v2 41/88（−3，`p=0.607`） | [v2 榜单](reports/post_training_v2_leaderboard.md) · [完整复盘](docs/post_training_report.md) |
| **6. Harness v3 → v4 可验证交付** | `sqlglot` AST + L1–L4 `VerificationPipeline` + L2/L3 自修复 + 独立红灯 + 异构 8B 集成（双卡 A100 880 路） | v4 纯工程升级将同权重 `SFT-v2` `Pass@5` 推高 **`59.1% → 69.3%`**（`RED 6→11`），**仅用 51.1% 专家追平 DeepSeek-v2（89.8%, `p=4.66e-10`）**；补齐 `DATE_TRUNC` L3 守卫后 `SFT-v2`/`RPO-v4` `5/5` **双双 0.00% 静默错**；异构 `5×SFT+5×RPO (6/10)` 以 **55.7% 专家、0.00% 静默错达 `80/88 (90.91%)` 反超全量 DeepSeek-v2** | [v3 实卡](reports/harness_v3_a100_n5_empirical_report.md) · [v4 双卡实证](reports/harness_v4_verifier_loop_empirical_report.md) |
| **7. v1 vs v2 双口径对账** | 修正 11 道 `TW*` 题日末零点截断（`<=` → `< next_day`），0 次新模型调用重评 5 组历史 Trace | DeepSeek-v2 `85.2% → 89.8%`（+4）；Qwen3 Base `31.8% → 29.5%` → SFT-v2 `50.0% → 53.4%`（净升 **+23.9pp**）；DPO-v2 `46.6% → 50.0%`（仍落后 SFT-v2 3 题），排序结论 100% 不变 | [双口径对账](reports/catalog_v1_vs_v2_reconciliation.md) |
| **8. RCA AST-Diff 归因基准** | 50 题多模型真实错题人工金标（`dev=19 / test=31`，13 类细粒度子型） | 盲测基线暴露细粒度 `sub_type` 仅 `48.0%`；完成 5 项通用 AST 语义升级后 Held-out TEST 跃升至 **`93.55%`**（Macro-F1 `0.975`），`FixRouter` 达 **100%** | [RCA 基准报告](reports/rca_ast_diff_benchmark_report.md) |
| **9. DPO-v3 → RPO-v4/v5 闭环** | A100 六代受控演进：旧池 89 对 vs RCA 定向 260 难例（548 对 100% on-policy，6/6 门禁），对比纯 DPO / RPO（`+NLL`） / RPO+多阶段回放 | `DPO-v3` 消除 `DPO-v2` 坍塌；**`RPO-v4`** 治愈似然漂移并刷新 8B 单路新高 **`v1: 52.3% / v2: 55.7%`**（干扰项 `40%→60%`）；**`RPO-v5`** 加 360 条多阶段 SFT 回放 + `lr=5e-6` 将 SQL 报错腰斩（`15.7%→7.1%`）、挽回 5 题退化并恢复多轮/SaaS `Pass@3`（`50%`），两轮均经 `ExperimentRegistry` 零退化门禁诚实裁决 | [DPO-v3](reports/dpo_v3_onpolicy_empirical_report.md) · [RPO-v4/v5 闭环](reports/rpo_v4_rca_closed_loop_report.md) |
| **10. 第二业务数据集泛化** | 独立 B2B SaaS 库 `saas_revops_v1`（5 表 16,566 行 / 6 契约 / 24 题，纳入 7 集防污染隔离，严格 zero-shot） | 通用工程栈 0 修改即插即用（L2/L3 零误报）；`Base → SFT-v2 → RPO-v4` 零样本单路 E2E **`16.7% → 37.5% → 41.7%`**，`RPO-v4 n=1` 静默翻车压至 **`4.2%`**（L2/L3 零样本拦截 2 题），`n=3` 达 **`0.0%`** | [跨领域实证](reports/saas_revops_cross_domain_report.md) |
| **11. 统一 Runtime 三模式** | 同一 `AgentRuntime` + `qwen3-8b-sft-v2` 在 Olist 88 题 `v2` 上横评 `fixed_stage` / `tool_loop`（真实 stdio MCP）/ `voting_harness` | `fixed_stage` 复现 **`53.4%`**（`2.8k tok`）；自主 `tool_loop` 发起 413 次 MCP 调用（`91.8%` 有效）但在 8B 上因缺阶段护栏跌至 `2.3%`（`0/18` 拒答、`6.0k tok`）；`voting_harness` 静默错降 61% | [三模式对照](reports/runtime_3modes_empirical_report.md) |
| **12. Multi-Turn 实卡评测** | 独立 12 组对话 / 46 轮 / 30 项 DuckDB 确定性数值金标，`baseline_a` / `baseline_b` vs `ConversationEngine (proposed)` | 修复实卡 `IntentRoute` 容错后，`SFT-v2` 轮次 E2E 由 `21.7%`（无状态）/ `28.3%`（朴素拼接）跃升至 **`52.2%`**（意图 **`84.8%`**、无效 SQL 降 45.5 pp、无依据复用 **`0.0%`**） | [多轮实证](reports/multi_turn_live_empirical_report.md) |
| **13. Stage A 业务接入与冷启动** | Harness v4 全量接线 API/多轮 + 前置 `AmbiguityDetector`（14 歧义 + 124 明确题）+ 雪花 Schema 冷启动 `MetricContract` 草案器 | 歧义澄清召回 **`14/14 (100%)`**、零误打扰 **`0/124 (0.0%)`**；冷启动指标草案实跑 L1/L2 验证通过 **`8/8 (SaaS)`** 与 **`6/6 (Olist)`** | [API 与工作流测试](tests/test_stage_a_business_onboarding.py) |
| **14. Stage B 可验证归因工作流** | `DiagnosticWorkflow`（LMDI-I / Kitagawa-Mix + 零扇出下钻 + L1–L4 核验），跨领域 15 题基准（Olist 9 + SaaS 6）+ 48 路对抗幻觉压测 | 基线匹配 **`12/12`**、零残差主因子 **`12/12`**、Top-1 主因切片 **`12/12 (100%)`**、维度对账 **`25/25`**、越界 `RED` **`3/3`**、37 份步骤回执 **0 违规**、L4 对抗拦截 **`48/48 (100%)`**（护栏后幻觉 **`0.0%`**） | [Stage B 实证](reports/stage_b_diagnostic_attribution_report.md) |
| **15. Stage C Studio 产品闭环** | Vue 3 工作台接入一键澄清选项 / 冷启动指标草案弹窗 / 四步归因卡片 + `POST /feedback` → 实时 AST-Diff RCA → `BadCaseStore` 治理队列 | `vue-tsc` + `vite build` 0 错构建；在线报错直通 Plane 3 `BadCaseStore` + `FixRouter` 分流与 `OPEN→TRIAGED→FIXED→VERIFIED` 状态流转，工作区严格隔离 | [Stage C 闭环测试](tests/test_stage_c_feedback_governance.py) |

---

## 系统闭环架构

VeriAgent 采用 **Kernel（L0 `core/`）+ 三张正交工程平面** 架构（在线执行与独立校验 / 离线评测与校准 / 问题治理与以评促训），并通过静态 AST 单向依赖测试持续守卫架构边界（详见 [docs/architecture.md](docs/architecture.md)）：

```mermaid
flowchart LR
    subgraph K0["Kernel (L0) · core/"]
        direction TB
        K1["统一 ID / 7 大契约 / flock 原子存储<br/>sqlglot 只读 SQL 沙箱 · 7 集防污染卫士"]
    end

    subgraph P1["Plane 1 · 在线执行与独立校验"]
        direction TB
        R1["AgentRuntime 状态机 · ConversationEngine<br/>WorkspaceManager · ToolRegistry ↔ MCP"]
        R2["VerificationPipeline (L1–L4) · ConsensusRouter<br/>AuditReceipt 绿/黄/红三态可验证交付"]
        R1 --> R2
    end

    subgraph P2["Plane 2 · 离线评测与校准"]
        direction TB
        E1["BenchmarkRegistry (v1 冻结 / v2 修正 / 多轮 30 金标)<br/>benchmark_runner (--resume / 成本 / Pass@k)"]
        E2["精确 McNemar · Holm-Bonferroni · 簇 Bootstrap<br/>领域无关 llm_judge · ECE/Brier · 4 态决策器"]
        E1 --> E2
    end

    subgraph P3["Plane 3 · 问题治理与以评促训"]
        direction TB
        G1["governance/: 两级故障分类 · SQL AST-Diff RCA<br/>FixRouter · BadCaseStore · ExperimentRegistry"]
        G2["post_training/: 6 道硬入池门槛 (DatasetManifest)<br/>声明式 Runner · 回归门禁自动 PROMOTED / REJECTED"]
        G1 --> G2
    end

    P1 --> K0
    P2 --> K0
    P3 --> K0
    P2 -->|"失败 Trace & 指标"| P3
    P3 -. "策略 / 契约 / 适配器回流验证" .-> P2
```

---

## 核心实验结果与可视化

### 1. 二期以评促训：Qwen3-8B 从 31.8% 到 50.0%

使用独立 420 题（AST 模板去污染检出 0 命中）导出阶段级纯教师 SFT（970 条，`lr=3e-5`）与同前缀 SQL 偏好对（214 对，`lr=5e-6, β=0.1`）。SFT-v2 将 SQL 报错率从 **27.1% 压至 5.7%**，在粒度陷阱（16% → 44%）和干扰项（20% → 40%）上增幅最大，同时将拒答精确率提升至 **100%**。

![Post-Training Evolution](assets/post_training_evolution.png)

> **为什么定稿 SFT-v2 而非 DPO-v2？**
> SFT-v2 在 420 道训练题上自采通过率已达 90.7%，导致最终 214 对 DPO 中 **93.5%（200 对）为更新前的 Base 负例**。第 1 轮验证偏好即判对 22/22，第 2 轮 train loss 降至 `0.000146`，chosen/rejected 对数似然同步下移，呈现明显的 off-policy 偏好过优化，冻结集反而回落 3 题（44 → 41，`p=0.607`）。完整诊断与同题对照见 [Post-Training 实验报告](docs/post_training_report.md)。

### 2. Harness v3：审核回执与离线路由帕累托前沿

SFT-v2 达到 50.0% 后，剩余错题高度集中于 33 道“可执行但口径错误”的 `scope_error`。Harness v3 不信任模型自述，而是通过 `sqlglot` AST 与只读 DuckDB 独立子进程探针（单查 2s、整批 4s 硬上限）生成四段式审核回执，再按执行结果簇投票分流为绿 / 黄 / 红三态。

![Harness v3 Pareto](assets/harness_v3_pareto.png)

- **已验证（离线回放 + A100 实卡 `n=5` + L1–L3 v2 混口径与越界守卫）**：
  - 离线回放（`n=1`）：SFT-v2 全量 88 份结构化回执 `sqlglot` 解析成功率 **72/73（98.63%）**，但单路绿灯静默翻车率高达 **29.55%（26/88）**（`v2` 口径 `26.14%`, 23/88）。
  - **A100-40GB 实卡多路径投票（`n=5, T=0.6`，440 路采样）+ L2/L3 v1 门禁**：将绿灯静默翻车率压降至 **10.23% (`v1`) / 7.95% (`v2`, 7/88)**，黄灯 Top-2 命中率提升 9.3 倍（`4.00% → 37.25%`）。
  - **叠加 L3 确定性混口径与时间越界守卫（v3 回放，Olist 70 金标 + SaaS 18 金标 0 误报）**：440 路回放将 `v2` `5/5 + VP` 静默翻车率压降至 **`0.00% (0/88)`**、绿灯准确率达 **`100.00% (23/23)`**、`+ DeepSeek-v2` 路由 E2E 达 **`89.77% (79/88)`**（以 67.0% 专家调用成本追平全量 DeepSeek-v2，精确 McNemar `p=4.07e-9`）。详见 [v3 A100 实卡报告](reports/harness_v3_a100_n5_empirical_report.md)。
  - **Harness v4 推理闭环与异构 8B 集成（L2/L3 自修复 + 独立红灯 `R3` + `DATE_TRUNC` L3 守卫，双卡 A100 880 路实测）**：同权重 `SFT-v2` `Pass@5` 从 `59.1%` 跃升至 **`69.3%`（+10.2 pp）**，L2/L3 自修复直接将 11 道难错题修出精确金标，安全拒答由 `6 → 11` 题；`4/5 R3 + VP` 仅以 **`51.1% (45/88)` 专家调用率**即在 `v1`/`v2` 双口径追平全量 DeepSeek-v2（`85.2%` / `89.8%`，`p=4.66e-10`）；补齐 `DATE_TRUNC`/`EXTRACT` L3 越界守卫（Olist 0/70、SaaS 0/18 误报）后，`SFT-v2` 与 `RPO-v4` 在 `5/5 R3 + VP` 下**双双达成 `0.00% (0/88)` 静默错与 `100.0%` 绿灯准确率**；进一步将双模型异构混合（`3×SFT + 2×RPO` `3/5` 静默降 65.5%，`5×SFT + 5×RPO` `6/10 R6 + VP` `Pass@10 = 83.0%`），以 **`55.7%` 专家调用与 `0.00%` 静默错误达到 `80/88 (90.91%, p=2.33e-10)` 首次反超全量 DeepSeek-v2**。详见 [v4 双卡实证报告](reports/harness_v4_verifier_loop_empirical_report.md)。

### 3. 跨领域零样本泛化（B2B SaaS）与多轮对话实卡验证

![Cross-Domain and Multi-Turn](assets/cross_domain_and_multiturn.png)

- **第二独立业务数据集（`saas_revops_v1`，5 表 / 6 契约 / 24 题，严格 zero-shot）**：通用执行与校验栈 0 代码改造接入；`Base → SFT-v2 → RPO-v4` 单路自动通过率 **`16.7% → 37.5% → 41.7%`**，`RPO-v4 (n=1)` 静默翻车压至 `4.2%`（L2/L3 零样本拦截 `SR_GT01`/`SR_GT02`），`n=3` 达 **`0.0%`** 严格静默错误。详见 [跨领域实证](reports/saas_revops_cross_domain_report.md)。
- **多轮 12 组对话（46 轮 / 30 项 DuckDB 数值金标）**：`ConversationEngine (proposed)` 在 `qwen3-8b-sft-v2` 上将含数值真值断言的轮次端到端通过率从 `baseline_a (21.7%)` / `baseline_b (28.3%)` 提升至 **`52.2%`**，意图准确率 **`84.8%`**，无效重复查库降 45.5 pp，无依据复用 `0.0%`。详见 [多轮实证](reports/multi_turn_live_empirical_report.md)。

---

## 两个直观案例：为什么需要确定性评测与审核回执

<details>
<summary><b>案例 1 · GT17：两条都能成功执行的 SQL，为什么结果差了 1.44？（点击展开）</b></summary>

> **题目**：统计 2017 年使用信用卡分期 ≥ 3 期的 MG 州已签收订单的「平均每单支付金额」。

```diff
- AND p.payment_type = 'credit_card' AND p.payment_installments >= 3 GROUP BY o.order_id
+ WITH qualifying_orders AS (
+   SELECT DISTINCT order_id FROM order_payments
+   WHERE payment_type = 'credit_card' AND payment_installments >= 3
+ )
+ AND o.order_id IN (SELECT order_id FROM qualifying_orders) GROUP BY p.order_id
```

- **v1（错）**：只汇总符合分期条件的那几条支付流水，执行成功并返回 **200.58**。
- **v2（对）**：先筛出合格订单，再汇总这些订单的全部付款流水，返回 **202.02**，与冻结金标一致。
- **结论**：语法检查和执行状态都无法发现这类口径错误，必须依赖确定性金标对照或结构化审核证据。

</details>

<details>
<summary><b>案例 2 · TW06 & TW15：Harness v3 审核回执直接暴露全局 WHERE 泄漏与日末边界分歧（点击展开）</b></summary>

节选自真实生成的 [88 题离线审核回执预览](reports/harness_v3_offline_receipt_preview.md)：

- **`TW06`（作用域泄漏）**：题面要求「全部状态订单数 + `delivered` 订单支付金额」。回执的「口径与范围」与「防放大与中间基数」直接标出：
  - `主查询 · 全局 WHERE`：`o.order_status = 'delivered' AND ...`（`delivered` 误入全局，把全部状态订单数 2,538 错压成 2,477）
  - `主查询 关联 p (o.order_id = p.order_id)`：`未识别到按本次关联键预聚合的输入`、`WHERE 后中间基数 2,604`
- **`TW15`（金标口径审查）**：题面写「2018-01-01 含 至 2018-03-31 含」。回执标出候选 SQL 上界为 `['2018-01-01', '2018-04-01')`（含 3 月 31 日全天，得 `153.48`），而冻结金标截止 `<= TIMESTAMP '2018-03-31'`（零点，得 `153.33`），直接提示人工复核评测口径卫生。

</details>

---

## 关键工程发现与反直觉复盘

项目在迭代过程中保留了所有可证伪的阴性实验，而不是只报喜不报忧：

1. **训推输入分布对齐先于放量采样**：旧单轮导出样本中位数仅 248 tokens，缺失 Schema 与 JSON 协议；改用 `agent_stage` 逐阶段导出真实请求并用 `mask_history` 屏蔽错误上文后才启动 420 题蒸馏。
2. **Off-policy 偏好数据会触发 DPO 过优化**：当 SFT 已覆盖 90.7% 训练题时，用 93.5% 旧 Base 负例做 DPO 虽让验证集偏好准确率拉满（22/22），实际业务通过率反而回落（44 → 41）。
3. **推理窗口与训练截断必须解耦**：训练保持 4096 截断，但推理服务误沿用 4096 会导致多行查询回填末答报 HTTP 400；v2 核对 8192 服务窗口，v3 进一步引入本地 tokenizer 动态 `completion_budget` 预留生成预算。
4. **严格证据门控揭示单路静默翻车**：历史 `n=1` 接入严格拒答证据与末答校验后，绿灯静默翻车率暴露为 29.55%，且 6 道未在题面锚定缺失词的历史拒答转入黄灯，促使 v3 在提示词中显式要求 `UNSUPPORTED` 原样引用题面缺失词并转向多路投票。
5. **经对照实验主动关闭的三项组件**：
   - [外部经验记忆](docs/archive/challenge_evaluation.md)：保留集 36 次对照 29 → 30，13 次失败全在注入前，主回归默认关闭；
   - [Schema Recovery v0](docs/archive/schema_recovery_v0_evaluation.md)：提供真实物理表目录后 216 次运行自然触发非法表 0 次，降为可选开关；
   - [Semantic Verifier v2](docs/archive/semantic_verifier_v2_evaluation.md)：保守规则在 384 组合中返回 312 个 `UNKNOWN`，仅作 shadow 诊断而非硬拦截。

---

## 快速开始（1 分钟离线体验，无需 API Key 与大数据集）

```bash
git clone https://github.com/JiangHui0203/veriagent.git
cd veriagent
python3 -m venv .venv
.venv/bin/python -m pip install -e ".[dev,studio]"

# 1. 运行全部离线单元测试（385 项，覆盖 Kernel 沙箱/契约、Runtime 状态机、L1–L4 校验与 Verifier-in-the-Loop 自修复、独立红灯门限、前置歧义澄清与冷启动指标草案、What→Why 四步可验证归因、在线反馈直通 BadCaseStore 治理闭环、评测/Holm-Bonferroni、Judge ECE 校准、AST-Diff 50 题归因门禁、6 门禁入池、多轮对话与跨领域 SaaS 基准）
.venv/bin/python -B -m pytest -c pytest.ini -q -p no:cacheprovider tests

# 2. 运行自带小型 DuckDB 夹具的离线确定性恢复演示
.venv/bin/veriagent-recovery-demo --output /tmp/veriagent-recovery-demo

# 3. 运行离线 SQL 语义反例校验冒烟
.venv/bin/veriagent-semantic-eval smoke --output /tmp/veriagent-semantic-smoke
```

### 可选：启动只读 MCP Server（stdio）

准备好本地 DuckDB 后（参见 [本地 API 快速上手](docs/local_api_quickstart.md)），可直接接入任意 MCP Host：

```python
import asyncio
from veriagent.mcp_server.client import connect_stdio

async def main():
    async with connect_stdio() as client:
        print([t.name for t in (await client.list_tools()).tools])
        reply = await client.call_tool("execute_readonly_sql", {"sql": "SELECT count(*) FROM orders"})
        print(reply.structuredContent)

asyncio.run(main())
```

---

## 仓库结构与文档索引

```text
veriagent/
├── core/                  # Kernel L0：ID/哈希/版本、7 大契约、AST SQL 沙箱、flock 存储、Trace、7 集防污染
├── data_agent/            # Plane 1：在线执行与独立可验证交付
│   ├── runtime/           # AgentRuntime 状态机、RecoveryManager、ContextAssembler
│   ├── verification/      # VerificationPipeline (L1–L4)、L2/L3 校验器、ConsensusRouter
│   ├── conversation/      # 多轮意图路由、前置歧义澄清、证据复用、会话持久化与变更追踪
│   ├── diagnostics/       # What → Why 四步可验证归因引擎（LMDI-I / Kitagawa-Mix + 受控下钻 + L4 护栏）
│   ├── workspace/         # 异构数据接入（CSV/XLSX/Parquet/DuckDB）、画像缓存、冷启动指标草案与指标契约库
│   ├── harness/           # Harness v3：AST 审核回执、子进程基数探针、通用运行时与离线评测
│   ├── runner/            # minimal_runner、原生 tool_calling 与增强末答（含多行/正文）校验
│   ├── tools/             # ToolRegistry (版本/权限)、指标检索、只读 SQL 与关联检查
│   ├── llm/               # OpenAI 兼容客户端（重试/generate_text/成本估算）与结构化提示词
│   └── memory/            # [FROZEN] 历史经验记忆消融对照模块（默认关闭）
├── api/ & frontend/       # VeriAgent Studio：加固 FastAPI SSE/归因/反馈治理 API 与 Vue 交互工作台（一键澄清 / 指标草案 / 四步归因 / BadCase 治理面板）
├── mcp_server/            # 独立只读 stdio MCP Server（支持 --enable-rag 与 --workspace-id）
├── evaluation/            # Plane 2：evaluation/core 统计底座、BenchmarkRegistry、v1/v2 基准、多轮 30 金标与回归 Diff
├── llm_judge/             # CoT-First 领域无关裁判、换序位置校准、ECE/Brier 校准与 4 态决策器
├── governance/            # Plane 3：两级故障分类、TraceAnalyzer、SQL AST-Diff RCA、FixRouter、BadCaseStore、ExperimentRegistry
├── post_training/         # 6 道硬入池门槛（admission.py）、声明式 Runner（runner.py）、AST 去污染与历史 v1/v2 流水线
├── configs/               # 模型端点/单价/默认运行配置与 4090 / A100 LoRA 训练配置
├── scripts/data_agent/    # 基准评测（--resume）、回归门禁（--fail-on-regression）、裁判与上卡脚本
├── reports/               # 精选公开实验报告与 v1/v2 双口径对账报告
├── assets/                # 论文级实验可视化图表
├── docs/                  # Kernel+3-Plane 架构说明、冻结模块清单、Post-training 复盘与 Harness v3 手册
└── tests/                 # 385 项离线单元测试与架构边界静态校验（GitHub Actions 持续验证）
```

### 延伸阅读

- [VeriAgent Studio 异构数据工作台与多轮对话架构（docs/multi_turn_conversation.md）](docs/multi_turn_conversation.md)
- [产品定位、用户试用反馈与演进备忘（docs/studio_product_notes.md）](docs/studio_product_notes.md)

- **项目故事与架构**：[人话版项目故事](docs/story.md) · [Kernel + 三平面系统架构](docs/architecture.md) · [冻结/遗留模块治理清单](docs/legacy_modules.md) · [工程流程图](docs/veriagent-map.md) · [本地 API 与环境配置](docs/local_api_quickstart.md)
- **核心实验报告**：[公开实验报告汇总目录](reports/README.md) · [v1 vs v2 双口径对账](reports/catalog_v1_vs_v2_reconciliation.md) · [二期 Post-Training 完整复盘](docs/post_training_report.md) · [Harness v3 可验证交付手册](docs/harness_v3.md)
- **专项评测与消融**：[MCP 原生工具对比](docs/tool_calling_smoke.md) · [本地混合 RAG 归因](docs/metric_rag_evaluation.md) · [外部经验记忆专项](docs/archive/challenge_evaluation.md) · [Schema Recovery 评测](docs/archive/schema_recovery_v0_evaluation.md) · [Semantic Verifier v2 评测](docs/archive/semantic_verifier_v2_evaluation.md) · [支付资格契约评测](docs/archive/payment_qualification_contract_evaluation.md)

---

## License

本项目采用 [MIT License](LICENSE) 开源。