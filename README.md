# VeriAgent

**让数据分析有据可依。**

Verifiable Data Agent · Deterministic Evaluation · Eval-Driven Post-Training

[![Offline Tests](https://github.com/JiangHui0203/veriagent/actions/workflows/tests.yml/badge.svg)](https://github.com/JiangHui0203/veriagent/actions/workflows/tests.yml)
[![Python 3.10+](https://img.shields.io/badge/python-3.10%2B-blue.svg)](pyproject.toml)
[![Vue 3](https://img.shields.io/badge/Vue-3-42b883.svg)](frontend/package.json)
[![License: MIT](https://img.shields.io/badge/license-MIT-green.svg)](LICENSE)

VeriAgent 是一个面向业务数据的**可验证分析 Agent 与质量工程框架**。它从自然语言问数、多轮分析和指标归因出发，在交付时提供独立校验与证据追溯，并将真实错误反馈转化为评测、工程修复与模型后训练的依据。

> **SQL 执行成功 ≠ 业务答案正确；模型高置信度 ≠ 可验证事实。**

[快速开始](#快速开始) · [核心能力](#核心能力) · [代表性实验](#代表性实验) · [系统架构](#系统架构) · [完整实验报告](reports/README.md)

不想先看技术名词？欢迎读一读 [小姜做该项目的故事](docs/story.md)，这是项目早期的探索记录，讲讲我为什么做这个项目，以及一开始踩了哪些坑。

---

## 从问数到可验证分析

VeriAgent Studio 提供基于 FastAPI、Vue 3 和 DuckDB 的本地分析工作台。用户可以导入 CSV、Excel、Parquet 或 DuckDB 数据，审阅自动生成的指标契约草案，然后以自然语言进行单轮问数、多轮分析及指标归因。

| 业务需求 | 系统如何处理 |
|---|---|
| 初次接入一份数据 | 自动画像、发现表结构与候选关系，草拟指标契约并执行校验，供用户确认 |
| 查询某个业务指标 | 识别意图、锁定业务口径，生成并只读执行 SQL |
| 继续追问、更改条件 | 继承确认过的业务约束，区分新增、修改、移除与历史证据复用 |
| 分析指标为什么发生变化 | 核实基线，分解变化贡献，受控维度下钻并核对加总 |
| 核查分析是否可靠 | 查看 SQL、结果、校验项、审核回执，以及必要的人工复核或拒答提示 |
| 发现错误 | 提交反馈，记录 Bad Case，根据根因划分修复目标 |

### 一个可复现的连续分析案例

以下为仓库中小型 DuckDB 测试夹具的七轮对话节选，并非真实生产业绩。完整用例见 [多轮 E2E 测试](tests/test_multi_turn_e2e.py)。

| 用户提问 | 系统行为 |
|---|---|
| 统计 2017 年各季度已签收订单的支付金额 | 返回 Q1=150、Q2=200、Q3=300、Q4=1,600 |
| 哪个季度最高？ | 从已确认结果直接取最大值，无需重新查库 |
| 排除 SP 州之后重新计算 | 保留时间及订单状态，新增地区过滤 |
| 把第四季度按照月份拆开 | 保留上轮约束，下钻至月粒度 |
| 为什么 12 月份的金额比较高？ | 查询订单量与单均支付金额，进行贡献分析 |
| 你这个数字是怎么计算的？ | 展示历史 SQL、使用的数据表、筛选条件与探针回执 |
| 现在分析 2018 年的全部订单 | 识别新任务，避免误继承上一轮过滤条件 |

有关界面、交互和在线反馈的设计与实际试用改进，参见 [Studio 产品笔记](docs/studio_product_notes.md) 与 [多轮对话架构](docs/multi_turn_conversation.md)。

---

## 核心能力

### 1. Agent 工程 · 从业务意图到数据执行

- **异构数据接入与指标理解**：持久化 Workspace、自动 Schema 画像、指标契约草案、BM25 与字符二元组余弦混合检索。
- **任务编排与工具调用**：统一 AgentRuntime 入口，支持 fixed-stage、MCP tool-loop 和 voting harness 三种模式；提供只读工具注册、异常恢复与调用预算。
- **多轮状态管理**：结构化意图路由、上下文继承、前置歧义澄清、数据/指标指纹失效检测，避免未经验证的历史结论污染后续分析。

### 2. 评测体系 · 用确定性信号衡量真实任务效果

- **版本化冻结基准**：Olist 88 题覆盖时间窗口、聚合粒度、干扰项和应拒答场景；扩展独立 SaaS 业务数据集、多轮对话及归因专项。
- **确定性与模型裁判互补**：基于 DuckDB 参考 SQL、精确数值/多行结果比对、三维 Rubric、LLM-as-a-Judge 校准与人工标注。
- **可审计回归**：逐题 Trace、样本级 Diff、McNemar 精确检验、Holm 多重比较校正、簇 Bootstrap，并记录成本、P95 延迟和回归门禁。

### 3. 可验证交付 · 让答案附带证据

在线 Harness 的 VerificationPipeline 将生成结果与独立的四级校验分离：

| 层级 | 校验目标 | 典型机制 |
|---|---|---|
| L1 | 执行安全 | AST 只读沙箱、外部访问限制、超时与内存约束 |
| L2 | 查询结构 | JOIN 扇出、中间基数、聚合粒度、预聚合 |
| L3 | 业务语义 | 指标契约、时间边界、混口径与数据覆盖 |
| L4 | 结果交付 | 数值证据、末答正文核对、执行结果共识 |

多路候选经过独立校验、自修复和执行聚类后进行风险分流：

- 🟢 **绿灯**：符合已实现的校验与共识条件，可自动交付。
- 🟡 **黄灯**：证据不足或结果分歧，提供候选及回执，等待复核或升级。
- 🔴 **红灯**：满足拒答证据与门槛，明确数据缺口并安全停止。

校验通过不等于已经证明所有业务语义正确，三态机制的目的在于暴露风险及证据，而不是承诺所有答案绝对正确。

### 4. 质量治理与以评促训 · 错在哪里，就修哪里

不是所有模型错误都需要重新训练模型。系统利用 TraceAnalyzer、SQL AST-Diff、FixRouter 与 BadCaseStore，将离线失败样本和在线用户反馈映射到具体修复目标：

| 根因 | 修复目标 |
|---|---|
| 金标或评测口径有误 | 评测目录与参考 SQL |
| 指标契约未召回 | 知识库、指标契约与 RAG |
| JSON、API、执行接口异常 | 运行时工程 |
| JOIN 扇出、拒答边界 | Prompt 与独立校验策略 |
| 合法口径下的 SQL 推理能力不足 | 定向训练数据、SFT/DPO/RPO |

对训练数据执行 Schema、污染、执行与语义、去重平衡、长度截断、偏好来源六类准入检查，签发 DatasetManifest。后训练实验通过 ExperimentRegistry 记录结果，并由配对回归门禁裁决是否晋级，而不是以训练 loss 或偏好准确率单独作为依据。

---

## 代表性实验

### 从可执行到正确、从单轮到持续分析

Olist 主基准共 88 题：25 道时间窗口、25 道粒度陷阱、20 道干扰项、18 道应拒答。历史冻结 v1 完整保留；v2 修正 11 道时间题的日末零点边界后，仅使用既有 Trace 重评。以下主基准准确率统一采用 v2 口径，其他专项实验注明各自的样本范围。

| 能力 | 代表性结果 | 实验范围与证据 |
|---|---|---|
| 确定性评测与 Agent 优化 | **60.2% → 89.8%**（53/88 → 79/88） | DeepSeek-v4-flash 同题流程对比；[历史回归](reports/benchmark_v1_to_v2_regression.md) · [v2 对账](reports/catalog_v1_vs_v2_reconciliation.md) |
| 模型后训练 | **29.5% → 53.4%**（26/88 → 47/88） | Qwen3-8B Base → SFT-v2；70 道可答题 SQL 报错率 27.1% → 5.7%；[实卡报告](reports/rpo_v4_rca_closed_loop_report.md) |
| 独立校验与自修复 | **Pass@5 59.1% → 69.3%**（52/88 → 61/88） | 同一 SFT-v2 权重，Harness v3 → v4；Pass@5 为候选上限，非最终自动交付率；[双卡实证](reports/harness_v4_verifier_loop_empirical_report.md) |
| 自动错误归因 | **48.4% → 93.5%**（15/31 → 29/31） | 50 题人工金标，19 DEV / 31 TEST；FixRouter 31/31；[RCA 留出测试](reports/rca_ast_diff_benchmark_report.md) |
| 多轮对话 | **21.7% → 52.2%**（10/46 → 24/46） | 12 组独立对话、46 轮、30 项数值金标；无状态 → ConversationEngine；[实卡报告](reports/multi_turn_live_empirical_report.md) |
| What → Why 归因 | **12/12 主因切片匹配；48/48 数字攻击拦截** | 15 道跨领域题（12 可答、3 越界）；4 类数字幻觉攻击；[归因专项](reports/stage_b_diagnostic_attribution_report.md) |

更多实证：MCP 10 题专项中 **48/48** 工具调用成功、0 参数幻觉；57 条指标知识库在 20 题 RAG 专项上 Recall@5 达 **93.75%**；Judge 单点校准 Cohen's κ 从 **0.615 → 0.726**。分别见 [MCP](docs/tool_calling_smoke.md)、[RAG](docs/metric_rag_evaluation.md) 与 [Judge](reports/judge_pointwise_calibration.md)。

<details>
<summary><b>展开：后训练、风险分流、泛化与多轮实验图表</b></summary>

![Post-training evolution](assets/post_training_evolution.png)
![Harness v3 risk-routing trade-off](assets/harness_v3_pareto.png)
![Cross-domain and multi-turn evaluation](assets/cross_domain_and_multiturn.png)

图中历史版本与具体指标口径见对应专项报告；历史 v1 数据与修正 v2 结果分别记录。

</details>

完整的 15 组实验、历史版本、统计对照、阴性结果与逐题案例见 [详细实验总览](reports/experiment_overview.md) 和 [全部报告索引](reports/README.md)。

---

## 系统架构

统一 Kernel + 三张工程平面，将在线分析、离线评测、问题治理彼此解耦，通过共享契约及 ID/Trace 建立可回溯的质量闭环。图中回流箭头表示治理与实验流程，并非代码反向依赖。

```mermaid
flowchart TD
    UI["VeriAgent Studio / API / MCP"] --> RT

    subgraph P1["Plane 1 · 在线执行与可验证交付"]
        RT["AgentRuntime / ConversationEngine"] --> TOOLS["指标契约 / RAG / 只读 SQL"]
        RT --> VERIFY["VerificationPipeline L1–L4"]
        TOOLS --> VERIFY
        VERIFY --> RECEIPT["审核回执 / 绿黄红风险分流"]
        RT --> DIAG["DiagnosticWorkflow · What → Why"]
        DIAG --> VERIFY
    end

    subgraph P2["Plane 2 · 离线评测与校准"]
        EVAL["冻结 Benchmark / 确定性评分"] --> REG["Judge / 统计检验 / 回归门禁"]
    end

    subgraph P3["Plane 3 · 治理与以评促训"]
        RCA["Trace / BadCase / AST-Diff RCA"] --> FIX["FixRouter · 根因分流"]
        FIX --> TRAIN["数据准入 / SFT-DPO-RPO / 实验裁决"]
    end

    RECEIPT -->|"用户反馈"| RCA
    REG -->|"失败样本"| RCA
    TRAIN -.->|"回归复测"| EVAL
    FIX -.->|"契约、策略与适配器迭代"| RT

    P1 --> K
    P2 --> K
    P3 --> K
    K["Kernel · 数据契约 / ID / Trace / 安全沙箱 / 原子存储 / 防污染"]
```

详细依赖关系：[系统架构](docs/architecture.md) · [工程地图](docs/veriagent-map.md) · [冻结与遗留模块](docs/legacy_modules.md)。Kernel 与在线执行模块的依赖边界通过 [静态 AST 测试](tests/test_architecture_boundaries.py) 守卫。

---

## 三个技术案例

### 案例一：SQL 跑通了，为什么账还是错的？

Olist GT17 要求统计 2017 年使用信用卡分期 ≥3 期的 MG 州已签收订单的平均每单支付金额。

| 做法 | 结果 |
|---|---:|
| 直接筛选满足分期条件的付款流水，再聚合 | 200.58（错） |
| 先筛选满足条件的订单，再汇总这些订单的所有付款流水 | 202.02（对） |

这类错误无法通过语法或 SQL 执行状态发现。指标契约、聚合粒度、资格筛选和中间基数才是验证业务口径的关键。完整 SQL 与审核回执示例见 [技术案例与实验复盘](reports/experiment_overview.md)。

### 案例二：从指标增长到可验证的贡献分解

在 Olist 归因专项 D01 中，支付金额从 2017 年 Q3 的 **1,913,574.53** 增至 Q4 的 **2,747,867.49**，增长 **43.60%**。

DiagnosticWorkflow 先通过只读 DuckDB 核实变化，再利用 LMDI-I / Kitagawa 类零残差数学分解区分数量、单均值及结构变化贡献，最后对地区等维度进行受控下钻和加总对账。该题主要变化贡献来自数量因素，地区分布中 SP 州为主要贡献切片。

每个步骤生成审核回执；LLM 可用于解释，不负责算术。数值润色校验触发时可回退到确定性叙事。这里刻画的是**可加总的变化贡献，不等同于因果证明**。

[查看 15 题跨领域归因评测及 48 路对抗测试](reports/stage_b_diagnostic_attribution_report.md)

### 案例三：为什么偏好数据越多，模型反而退步？

早期 SFT-v2 后的 214 对 DPO 样本中，93.5% 来自旧 Base 模型负例。即使验证偏好准确率达到 22/22，冻结基准仍回落三题（v2：47 → 44）。

后续使用 RCA 定向构建 260 道独立难题，从学生实际失败轨迹中筛选并合并产生 **548 对 100% on-policy 偏好数据**，通过六道准入门禁，再探索 NLL 锚定与多阶段 SFT 回放。RPO-v4 单路达到 49/88，但相对 SFT-v2 的净增两题不显著，且存在稳定性退化；项目没有仅凭最高准确率自动晋级模型。

这也是使用以评促训闭环的原因：找到真实缺口、生产对症数据、审计训练成效，并保留不成功的实验。

[六代后训练实证与负结果复盘](reports/rpo_v4_rca_closed_loop_report.md)

---

## 快速开始

### 离线体验（不需要 API Key 或完整业务数据集）

```bash
git clone https://github.com/JiangHui0203/veriagent.git
cd veriagent
python3 -m venv .venv
.venv/bin/python -m pip install -e ".[dev,studio]"

# 离线确定性恢复演示：使用自带小型 DuckDB 夹具
.venv/bin/veriagent-recovery-demo --output /tmp/veriagent-recovery-demo

# SQL 语义反例校验
.venv/bin/veriagent-semantic-eval smoke --output /tmp/veriagent-semantic-smoke

# 全部离线测试
.venv/bin/python -B -m pytest -c pytest.ini -q -p no:cacheprovider tests
```

### 本地启动 VeriAgent Studio

完成上面的环境安装后，配置本机 `.env`，按 [.env.example](.env.example) 填写模型端点和 API Key。请勿提交密钥；实际模型调用需要相应服务可用并产生用量。

```bash
# 构建前端（需要 Node.js 与 npm）
cd frontend && npm ci && npm run build && cd ..

# 后端同时托管前端
.venv/bin/python -m veriagent.api --host 127.0.0.1 --port 8088
```

浏览器打开 [http://127.0.0.1:8088](http://127.0.0.1:8088)，上传自己的数据文件即可开始。操作说明见 [Studio 与多轮对话](docs/multi_turn_conversation.md)、[产品笔记](docs/studio_product_notes.md)。若需接入已有 MCP Host，参考 [MCP 工具调用](docs/tool_calling_smoke.md)；模型配置见 [本机 API 说明](docs/local_api_quickstart.md)。

---

## 实验边界与开源复现

- **准确率与覆盖率同时看**：Pass@k 是候选上限；绿灯静默错误为零的结果仅适用于报告中的有限样本和配置，不代表任意输入。多路采样增加推理成本，减少专家调用比例也不直接等于节约总体成本。
- **泛化仍需更大样本**：目前有独立 SaaS 24 题、多轮 46 轮及归因 15 题的专项实证；Olist 主集反复用于研发，仍需全新验收集与更丰富现实数据。
- **不回避负结果**：自主工具循环在当前 8B 设置下不如固定流程；早期外部经验记忆、Schema Recovery、Semantic Verifier 经消融后默认关闭或仅作诊断。
- **当前为开源研究型、本地使用系统**，并非规模化企业 SaaS。已有完整离线测试和公开精选报告；原始 GPU Trace、完整 DuckDB 数据及 LoRA 权重未全部随仓库发布。

---

## 仓库结构与深入阅读

```text
veriagent/
├── core/             # Kernel：契约、SQL 沙箱、存储、Trace、防污染
├── data_agent/       # Runtime、会话、归因、Workspace、校验和工具
├── api/ & frontend/  # FastAPI + Vue 3 Studio
├── mcp_server/       # 独立只读 MCP Server
├── evaluation/       # Benchmark、确定性评分、统计与回归
├── llm_judge/        # 裁判与校准
├── governance/      # RCA、FixRouter、BadCase 与实验治理
├── post_training/   # 数据准入、SFT/DPO/RPO 数据与训练流程
├── configs/ & scripts/  # 实验配置与执行脚本
├── reports/ & docs/  # 实验报告、架构与历史记录
└── tests/            # 离线及模块边界测试
```

| 想了解什么 | 阅读入口 |
|---|---|
| 项目为什么做、最初踩了哪些坑 | [小姜的项目故事](docs/story.md) |
| 系统设计与模块调用关系 | [架构设计](docs/architecture.md) · [工程地图](docs/veriagent-map.md) |
| Studio、对话和业务接入 | [产品笔记](docs/studio_product_notes.md) · [多轮对话](docs/multi_turn_conversation.md) |
| 实验方法、数据与历史结果 | [实验总览](reports/experiment_overview.md) · [专项报告清单](reports/README.md) |
| 后训练及风险分流机制 | [Post-training 报告](docs/post_training_report.md) · [Harness 手册](docs/harness_v3.md) |

## License

[MIT License](LICENSE).
