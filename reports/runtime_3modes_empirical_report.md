# 统一 `AgentRuntime` 三种执行策略实卡对照报告（Olist 88 题 `v2`）

> **实验目的**：在同一统一执行入口 [AgentRuntime](../data_agent/runtime/engine.py) 与同一 `TaskContract` 下，以同一本地 8B 权重（`qwen3-8b-sft-v2`，`A100-40GB` + `vLLM 0.25.1` + `hermes` 工具解析器）横评 `fixed_stage`、`tool_loop`（真实 stdio MCP）与 `voting_harness` 三种执行范式，并对照领域原生 `Harness v3 (n=5 + VP L1–L3 v2)`，用真实数据回答“Data Agent 应该采用固定阶段工作流、自由工具循环还是可验证投票编排？”。

---

## 1. 88 题全量实测总表（`olist_extended_v2` 口径，产物 `results/runtime_3modes/`）

评测脚本：[eval_runtime_3modes.py](../scripts/data_agent/eval_runtime_3modes.py)（全部经由 `AgentRuntime.execute()` 调度，含 `StateMachineTracker` 状态记录）。

| 执行模式 | Prompt / 编排形态 | `G / Y / R / F` | E2E 通过率（/88） | Auto E2E（/88） | **绿灯静默翻车率** | 应拒召回（/18） | 平均 Token / 题 | 平均 / P95 延迟 |
|---|---|---|---:|---:|---:|---:|---:|---:|
| **`fixed_stage`**（`profile=v2, n=1`） | 确定性三阶段（分析→契约→SQL→验数） | `53 / 0 / 15 / 20` | **`47/88` (53.4%)** | **`45/88` (51.1%)** | `23/88` (26.1%) | **`83.3%` (15/18)** | **`2,773`** | **`8.8s` / `16.2s`** |
| **`tool_loop`**（真实 stdio MCP，`max_turns=6`） | 自主 ReAct Function Calling（5 只读工具） | `37 / 0 / 0 / 51` | `2/88` (2.3%) | `2/88` (2.3%) | `35/88` (39.8%) | `0.0%` (0/18) | `6,034`（2.2×） | `9.8s` / `32.1s` |
| **`voting_harness`（通用 Open Prompt，`n=3, th=3`）** | 通用跨库 Prompt + 3 路共识 + L1–L3 v2 门禁 | `15 / 69 / 4 / 0` | `13/88` (14.8%) | `10/88` (11.4%) | **`9/88` (10.2%)** | `22.2%` (4/18) | `15,008`（5.4×） | `25.3s` / `52.5s` |
| **对照：领域原生 Harness v3（`5/5 + VP L1–L3 v2`）** | Olist 原生 `profile=v2` 分布 + 5 路共识 + 升级 | `23 / 59 / 6 / 0` | **`79/88` (89.8% 路由)** | `29/88` (33.0% 绿+红) | **`0/88` (0.0%)** | `100%`（含升级） | `~14k`（5 路） | — |

---

## 2. 三大核心工程洞见

### 2.1 小模型不要盲目追求“自由 ReAct / Tool Loop”

- 在 88 题实测中，`tool_loop` 经由真实 stdio MCP Server 累计发起 **413 次工具调用**（均每题 `4.7` 次），其中 **91.77%（379/413）** 工具调用参数合法有效、参数幻觉率仅 `8.23%`——说明 `Qwen3-8B + hermes` 具备基本工具调用语法能力。
- 但一旦撤除 `fixed_stage` 的确定性阶段门禁与契约强注入，8B 模型立刻暴露三大致命短板：
  1. **拒答机制归零（`0/18`）**：`SFT-v2` 仅训练过确定性 `analysis` JSON 拒答，从未学过自主调用 `stop_with_data_gap` 工具，18 道不可答题全部滑向硬写 SQL；
  2. **多轮探索耗尽预算（`51/88 FAILED`）**：23 次字段幻觉 + 12 次 SQL 语法错在 6 轮内无法收敛；
  3. **高静默错误与高成本**：Token 消耗翻倍（`2,773 → 6,034`），静默错误反而由 `26.1%` 恶化至 **`39.8%`（35/88）**。
- 与前期前沿模型（`deepseek-v4-flash` 在 10 题 MCP 冒烟中达 `70%`、`48/48` 有效、`2/2` 拒答）对比，实验清晰划出一条工程边界：**自主 `tool_loop` 适合强推理大模型做开放探索；面向 8B 级私有化小模型，确定性阶段状态机（`fixed_stage`）才是兼顾精度、拒答与成本的主力底座**。

### 2.2 训推 Prompt 分布对齐对微调模型同样是硬约束

- 通用 `voting_harness`（底层调用跨库通用 `GenericSampleRunner`）虽成功将静默翻车率相对 `fixed_stage` 压降 **61%**（`26.1% → 10.2%`，且 L2/L3 守卫在线拦截降级 5 题），但由于通用 Prompt 结构与 `SFT-v2` 训练时的 Olist `profile=v2` 分布存在显著差异，69/88 题因候选分歧落入 `YELLOW`。
- 当在**保持训练分布对齐**的前提下叠加多路投票与 L1–L3 v2 确定性守卫（`Harness v3 5/5 + VP`），绿灯准确率直达 **100%（23/23）**、静默翻车压至 **0/88**、路由 E2E 达 **89.8%**。

### 2.3 实测捕获并修复的底层并发工程缺陷

在多线程并发（`workers=4`）压测统一 `AgentRuntime` 时，暴露 `data_agent/db.py` 与 `workspace/profiler.py` 打开只读 DuckDB 的 `config` 参数与 Kernel L0 `core/sql_sandbox.py` 不一致，导致同进程并发触发 DuckDB `ConnectionException`。已将全仓只读连接统一收敛至 `sandbox_connection()`，彻底消除并发隐患并实现 `fixed_stage` 与历史单线程基准 **47/88 (53.4%) 逐题 100% 复现**。
