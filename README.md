# VeriAgent

**面向数据分析 Agent 的确定性评测、以评促训（Post-training）与可验证交付框架。**

[![Offline Tests](https://github.com/JiangHui0203/veriagent/actions/workflows/tests.yml/badge.svg)](https://github.com/JiangHui0203/veriagent/actions/workflows/tests.yml)
[![Python 3.10+](https://img.shields.io/badge/python-3.10%2B-blue.svg)](pyproject.toml)
[![License: MIT](https://img.shields.io/badge/license-MIT-green.svg)](LICENSE)

> **不想看技术黑话和指标表？** 请直接跳转 **[小姜做该项目的故事（docs/story.md）](docs/story.md)** 我来像日常聊天一样，向您介绍一下这个项目，聊一下为啥要做这个、踩了哪些坑。

> **核心原则**：在数据分析场景里，**SQL 执行成功 ≠ 业务答案正确**，**模型高置信度 ≠ 可验证事实**。Agent 不应只输出一个数字，而应暴露可被程序机械校验的证据、清晰的拒答边界与完整的逐题 Trace，并让同一套确定性信号反哺模型后训练与交付风控。

---

## 工程地图

从自然语言问数，到可核查的数据交付。上半张跟踪用户的一次查询，下半张展示离线评测和后训练如何迭代；冻结金标只用于离线评分。

![VeriAgent 工程地图：六个模块、用户运行与离线迭代，以及 GT17 贯穿案例](docs/veriagent-map.svg)

[打开总览 SVG](docs/veriagent-map.svg) · [获取完整可编辑地图（.drawio）](docs/veriagent-map.drawio)

完整地图含一张可缩放的大画布、六张模块详图和 GT17 走查。下载 `.drawio` 文件后用 [draw.io](https://app.diagrams.net/) 打开；功能框中的链接指向源码、测试或报告。图中的实现对应 [源码快照 `20b9c6b`](https://github.com/JiangHui0203/veriagent/commit/20b9c6bd6be8382b5eaeeebcfd9f6060eec6d6d7)。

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
| **6. Harness v3 可验证交付** | `sqlglot` AST + DuckDB 探针回执，SFT-v2 88 题离线回执与 `n=1` 路由回放 | 离线回执 AST 覆盖 **72/73** 有 SQL 题（98.63%）；历史 `1/1` 分流绿/黄/红 54/25/9，仅将 **25 道黄灯**（28.41%）离线升级 DeepSeek-v2 即达 **59/88（67.05%）**（+15/−0，`p=6.10e-5`） | [回执样例](reports/harness_v3_offline_receipt_preview.md) · [历史回放](reports/harness_v3_historical_n1_evaluation.md) |

---

## 系统闭环架构

VeriAgent 由一条贯穿 **评测 → 后训练 → 可验证交付** 的确定性证据主线构成（详细分层设计与四层架构图见 [docs/architecture.md](docs/architecture.md)）：

```mermaid
flowchart LR
    subgraph EVAL["1 · 确定性评测与观测"]
        direction TB
        E1["冻结 88 题基准<br/>SHA-256 题面 / 金标 / 只读 DuckDB"]
        E2["Agent 运行时<br/>minimal 固定流程 · MCP 原生工具 · 混合 RAG"]
        E3["多维验收与归因<br/>DuckDB 数值核对 · CoT-First Judge · 精确 McNemar"]
        E1 --> E2 --> E3
    end

    subgraph PT["2 · 以评促训（Post-Training）"]
        direction TB
        P1["独立 420 道合成题<br/>SQLGlot AST 去污染（0 命中）"]
        P2["agent_stage 阶段级蒸馏<br/>教师正例 + 学生同阶段负例"]
        P3["单卡 A100 LoRA SFT / DPO<br/>Qwen3-8B: 31.8% → 50.0%"]
        P1 --> P2 --> P3
    end

    subgraph HV3["3 · Harness v3 可验证交付"]
        direction TB
        H1["确定性审核回执<br/>sqlglot AST + 子进程 COUNT 探针"]
        H2["执行聚类投票与三态分流<br/>绿灯自动交付 · 红灯全票拒答 · 黄灯移交"]
        H3["专家升级 / 人工复核<br/>28.4% 专家 → 67.05% E2E"]
        H1 --> H2 --> H3
    end

    E3 -. "同套确定性验收信号" .-> P1
    P3 -->|"SFT-v2 权重（50.0%）"| H1
    E2 -. "只读指标契约与边界护栏" .-> H1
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

- **已验证（本地离线回放）**：SFT-v2 全量 88 份结构化回执 `sqlglot` 解析成功率 **72/73（98.63%）**；历史 `n=1` 分流下，将 25 道黄灯（28.41%）离线升级给同题历史 DeepSeek-v2 后全集 E2E 跃升至 **59/88（67.05%）**（修复 15 / 退化 0，McNemar `p=6.10e-5`），与 SFT-v2、DeepSeek-v2 共同构成帕累托前沿。
- **诚实边界（待实卡验证）**：单路 `n=1` 绿灯静默翻车率仍高达 29.55%（26/88）。单卡 A100 的 `n=5, T=0.6` 多路执行投票、5/5·4/5·3/5 阈值扫描及在线升级脚本（[`scripts/data_agent/run_harness_v3_a100.sh`](scripts/data_agent/run_harness_v3_a100.sh)）已完备并通过单测，待上卡跑完后补充多路投票对静默翻车率的实际压降数据。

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
.venv/bin/python -m pip install -e ".[dev]"

# 1. 运行全部离线单元测试（264 项，覆盖评测器、MCP、RAG、Post-training、Harness v3）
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
├── data_agent/            # Data Agent 核心运行时
│   ├── runner/            # minimal_runner、原生 tool_calling 与末答数值校验
│   ├── tools/             # 指标契约、混合检索、只读 SQL、关联与语义校验工具
│   ├── harness/           # Harness v3：AST 审核回执、子进程探针、执行聚类路由与离线评测
│   ├── llm/               # OpenAI 兼容客户端与结构化协议提示词
│   └── trace/             # 结构化 JSONL 全链路事件追踪
├── mcp_server/            # 独立只读 stdio MCP Server（支持 --enable-rag）
├── evaluation/            # 冻结 88 题基准、确定性评分、Pass@k / Maj@k 与精确 McNemar Diff
├── llm_judge/             # CoT-First Pointwise / 换序 Pairwise 裁判与 Cohen's κ 校准
├── post_training/         # 独立出题、SQLGlot AST 防污染、阶段蒸馏、偏好配对与 v2 流水线
├── configs/               # 模型配置与 A100 LoRA SFT / DPO 训练配置
├── scripts/data_agent/    # 基准评测、回归报告、OpenPAI 上卡与 Harness v3 入口脚本
├── reports/               # 精选公开实验报告（无大文件，GitHub 可直接阅读）
├── assets/                # 论文级实验可视化图表
├── docs/                  # 架构设计、Post-training 复盘、Harness v3 与专项消融文档
└── tests/                 # 264 项离线单元测试（GitHub Actions 持续验证）
```

### 延伸阅读

- **项目故事与架构**：[人话版项目故事](docs/story.md) · [四层系统架构说明](docs/architecture.md) · [本地 API 与环境配置](docs/local_api_quickstart.md)
- **核心实验报告**：[公开实验报告汇总目录](reports/README.md) · [二期 Post-Training 完整复盘](docs/post_training_report.md) · [Harness v3 可验证交付手册](docs/harness_v3.md)
- **专项评测与消融**：[MCP 原生工具对比](docs/tool_calling_smoke.md) · [本地混合 RAG 归因](docs/metric_rag_evaluation.md) · [外部经验记忆专项](docs/archive/challenge_evaluation.md) · [Schema Recovery 评测](docs/archive/schema_recovery_v0_evaluation.md) · [Semantic Verifier v2 评测](docs/archive/semantic_verifier_v2_evaluation.md) · [支付资格契约评测](docs/archive/payment_qualification_contract_evaluation.md)

---

## License

本项目采用 [MIT License](LICENSE) 开源。