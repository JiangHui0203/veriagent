# Multi-Turn 12 组对话（46 轮 / 30 项 DuckDB 确定性数值金标）实卡评测报告

> **实验目的**：验证 VeriAgent 多轮对话引擎 [ConversationEngine](../data_agent/conversation/engine.py)（分层上下文记忆 + 意图路由 + 确定性执行护栏 + 历史证据安全复用）在**完全独立于 88 题单轮基准的 12 组多轮分析对话（共 46 轮，含 30 个 DuckDB 确定性数值断言）**上的真实 A100 表现，对照无记忆单轮（`baseline_a`）与朴素历史文本拼接（`baseline_b`）。

---

## 1. 上卡冒烟捕获并修复的真实生产 Bug

在首次将 `ConversationEngine` 接上真实 `A100-2` 8B 模型时，离线 6 项单测全绿的系统在第 2–5 轮追问上出现了 **100% 熔断**（`TurnE2E` 仅 `10.9%`）：

- **现象**：真实 8B 模型常将 `inherited_constraints` / `added_constraints` 输出为 JSON 对象（如 `{"time_range": "2017", "status": "delivered"}`）或字典列表（`[{"field": "state", "value": "SP"}]`），或将 `clarification_question` 输出为 `null`，触发原 `IntentRoute.from_dict()` 的严格 `isinstance(x, str)` 异常并阻断后续分析。
- **修复**：在 [models.py](../data_agent/conversation/models.py) 中为 `IntentRoute.from_dict()` 实现面向真实 LLM 输出的结构化容错归一化（对象/字典列表/标量安全转规范字符串列表，保留无效 `intent` 硬拒绝），并补充单测 [test_multi_turn_unit.py](../tests/test_multi_turn_unit.py)。修复后 `proposed` 轮次端到端通过率由 `10.9%` 跃升至 **`52.2%`**。

---

## 2. A100 实卡全量结果（产物 `results/multi_turn_eval/`）

评测脚本：[eval_multi_turn_live.py](../scripts/data_agent/eval_multi_turn_live.py)（严格启用 `enforce_numeric_in_e2e=True`，全部 30 个可计算轮次须逐行逐列通过 DuckDB 数值真值比对）。

| 模型 | 多轮方法 | **轮次端到端（含 30 项数值断言，/46）** | **数值真值准确率（/30）** | **意图识别准确率（/46）** | **无效重复执行 SQL 率** | 无依据历史复用率 | 平均 Token / 轮 | 平均延迟 / 轮 |
|---|---|---:|---:|---:|---:|---:|---:|---:|
| `qwen3-8b-sft-v2` | `baseline_a`（无上下文独立单轮） | `10/46` (21.7%) | `6/30` (20.0%) | `30.4%` | `100.0%` | `0.0%` | `3,179` | `4.7s` |
| `qwen3-8b-sft-v2` | `baseline_b`（朴素全量历史拼接） | `13/46` (28.3%) | `8/30` (26.7%) | `52.2%` | `100.0%` | `0.0%` | `4,192` | `6.5s` |
| **`qwen3-8b-sft-v2`** | **`proposed`（`ConversationEngine`）** | **`24/46` (52.2%)** | **`10/30` (33.3%)** | **`84.8%`** | **`54.5%`** | **`0.0%`** | `5,468` | `9.4s` |
| `qwen3-8b-base` | `proposed`（`ConversationEngine`） | `18/46` (39.1%) | `6/30` (20.0%) | **`84.8%`** | **`54.5%`** | `0.0%` | `5,082` | `7.5s` |
| `qwen3-8b-rpo-v4` | `proposed`（`ConversationEngine`） | `18/46` (39.1%) | `7/30` (23.3%) | `82.6%` | `54.5%` | `0.0%` | `5,571` | `9.6s` |
| `qwen3-8b-rpo-v5` | `proposed`（`ConversationEngine`，含多阶段回放） | **`21/46` (45.7%)** | `7/30` (23.3%) | `82.6%` | `54.5%` | `0.0%` | `5,386` | `9.4s` |

---

## 3. 核心实证结论与诚实边界

1. **架构增益显著（`ConversationEngine` vs 两个基线）**：
   - 在同一模型（`qwen3-8b-sft-v2`）下，`proposed` 将严格含数值校验的轮次端到端通过率从 `baseline_a` 的 `21.7%` 与 `baseline_b` 的 `28.3%` 提升至 **`52.2%`（+23.9 pp vs 朴素拼接、2.4× 无状态单轮）**；
   - 意图分类准确率达 **`84.8%`（39/46）**，通过确定性证据复用（`VERIFY` / 完整 `GREEN` 表 `EXPLAIN`）将**无需查库轮次的无效 SQL 重复执行率由 `100.0%` 压降至 `54.5%`**，且**无依据历史复用率保持 `0.0%`**（零幻觉复述）。
2. **模型对比（`Base` vs `SFT-v2` vs `RPO-v4` vs `RPO-v5`）**：
   - `SFT-v2` 相对 `Base` 带来显著正迁移（`TurnE2E: 39.1% → 52.2%`、`NumAcc: 20.0% → 33.3%`）；
   - `RPO-v4` 在多轮开放式 `series`/`table` 追问上回落至 `39.1%`（`18/46`），印证了单阶段标量 SQL 强化若不混入多阶段回放会在开放多行分析场景产生分布偏移；
   - **`RPO-v5` 混入 360 条多阶段 `SFT-v2` 回放并降至 `lr=5e-6` 后，多轮 E2E 立即反弹 `+6.5 pp`（`39.1% → 45.7%`，`decision_only` 达 `73.9%` 逼近 `SFT-v2` 的 `76.1%`）**，从反面和正面双重验证了多阶段回放对多轮对话能力的保护作用。
3. **当前瓶颈与改进方向**：
   - 30 项 DuckDB 数值真值最高为 `10/30 (33.3%)`，主要因为 8B 小模型在多轮连续改写（如 `MT01` 第 4 轮“按月拆分 Q4 非 SP 州”或 `MT05` 多条件叠加）时仍容易在 `GenericSampleRunner` 的开放多行 SQL 生成阶段漏掉继承约束；
   - 此外 `inheritance_accuracy` 基于中英文字符串子串重叠打分，对模型规范化后的英文槽位（如 `customer_state != 'SP'` vs 金标中文 `"排除SP州"`）存在低估，后续可升级为结构化槽位语义对齐评分器。
