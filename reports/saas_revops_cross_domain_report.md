# `saas_revops_v1` 第二独立业务数据集与跨领域泛化实证报告

> **验证目标**：回答架构评审中的关键质疑——VeriAgent 的通用执行平面（`WorkspaceManager` + `WorkspaceMetricStore` + `AgentRuntime` + `VerificationPipeline`）与仅在 Olist 巴西电商数据上微调的模型（`SFT-v2` / `DPO-v3`），迁移到**完全独立的第二个业务领域**（B2B SaaS 订阅与账单分析）时，工程组件是否零硬编码可用、模型能力能否零样本正迁移、多路径共识机制是否同样能压低静默翻车率。

---

## 1. 数据集与业务契约设计（完全独立于 Olist）

为避免与 Olist 电商表结构同构，通过确定性生成器 [build_saas_revops_benchmark.py](../scripts/data_agent/build_saas_revops_benchmark.py) 构建了独立的 B2B SaaS 订阅与账单库 `datasets/saas_revops/`（`benchmark_id = saas_revops_v1`，`catalog_id = 27efb03dcdefab21`），并同步注册进 [BenchmarkRegistry](../evaluation/registry.py) 与 7 集防污染守卫 [contamination.py](../post_training/contamination.py)：

| 维度 | 具体规格 |
|---|---|
| **5 张物理表（16,566 行）** | `accounts` (500)、`subscriptions` (674)、`invoices` (3,727)、`invoice_payments` (4,374，一单多付/含退款)、`invoice_line_items` (7,291，一单多行含 `base_seat` 与 `addon`) |
| **6 条业务指标契约** | `paid_invoice_count`、`recognized_revenue_usd`、`net_collected_cash_usd`、`avg_invoice_collection_usd`、`addon_revenue_usd`、`unique_paying_accounts`（双写 `metrics.yaml` + `metrics.json`） |
| **24 道金标测试题** | 4 大类各 6 题：`time_window` (`SR_TW01–06`)、`grain_trap` (`SR_GT01–06`)、`distractor` (`SR_DI01–06`)、`unanswerable` (`SR_UA01–06`，含 NRR、CAC Payback、Sales Rep Quota 等缺失指标/表) |
| **防污染隔离** | 全部 24 题进入 `build_full_contamination_guard()`（7 集受保护评测集），确保 `SFT-v2` 与 `DPO-v3` 训练集对该领域 **0 接触（严格 zero-shot）** |
| **指纹校验** | `tasks_sha256 = 5ee738672514...` · `references_sha256 = cbda50e1a5d4...` · `database_sha256 = d122d76347e7...` |

### 1.1 通用工程栈离线验证（0 Olist 硬编码）

在 [test_saas_revops_benchmark.py](../tests/test_saas_revops_benchmark.py) 中验证了核心引擎对新业务的即插即用能力：

- `WorkspaceManager` 自动识别 5 张表的 DuckDB Schema 与外键统计画像，无需任何表名白名单；
- `WorkspaceMetricStore.from_file()` 自动加载 `metrics.json` 6 条指标契约；
- `VerificationPipeline` 的 L2 `fanout_join_risk` 确定性规则**在零修改代码前提下**：
  - 对直接 `JOIN invoice_payments` × `JOIN invoice_line_items` 聚合的朴素扇出查询准确触发 **`FAIL`**；
  - 对全部 18 道可答题的正确预聚合金标 SQL 保持 **0/18 误报（0% FP）**。

---

## 2. A100-40GB 跨领域零样本实测总表

全部 5 组实验均在 `A100-2` 上通过统一主链 `AgentRuntime(execution_mode="voting_harness")` + `VerificationPipeline` 实卡执行（评测脚本 [eval_saas_revops_cross_domain.py](../scripts/data_agent/eval_saas_revops_cross_domain.py)）：

| 模型 / 策略 | `G / Y / R` | Auto E2E（绿+红自动通过） | Winner E2E（含黄灯 Top-1） | `Pass@n`（上限） | 绿灯静默翻车率（严格） | 真实数值静默翻车* | L1/JSON 修复次数 | 应拒正确（/6） |
|---|---:|---:|---:|---:|---:|---:|---:|---:|
| `qwen3-8b-base` (`n=1, T=0.0`) | `13 / 9 / 2` | `4/24` (16.7%) | `4/24` (16.7%) | `4/24` (16.7%) | `11/24` (45.8%) | `11/24` (45.8%) | `15` | `2/6` |
| `qwen3-8b-sft-v2` (`n=1, T=0.0`) | `10 / 9 / 5` | `9/24` (37.5%) | `9/24` (37.5%) | `9/24` (37.5%) | `6/24` (25.0%) | `5/24` (20.8%) | **`2`** | **`5/6`** |
| `qwen3-8b-dpo-v3` (`n=1, T=0.0`) | `12 / 7 / 5` | `8/24` (33.3%) | `8/24` (33.3%) | `8/24` (33.3%) | `9/24` (37.5%) | `9/24` (37.5%) | `3` | **`5/6`** |
| **`qwen3-8b-rpo-v4` (`n=1, T=0.0`, 含 L1–L3 v2)** | **`6 / 13 / 5`** | **`10/24` (41.7%)** | **`10/24` (41.7%)** | `10/24` (41.7%) | **`1/24` (4.2%)** | **`1/24` (4.2%)** | `6` | **`5/6`** |
| `qwen3-8b-rpo-v5` (`n=1, T=0.0`, 含回放 + L1–L3 v2) | `11 / 8 / 5` | `8/24` (33.3%) | `8/24` (33.3%) | `8/24` (33.3%) | `8/24` (33.3%) | `7/24` (29.2%)\* | **`1`** | **`5/6`** |
| `qwen3-8b-sft-v2` (`n=3, th=3, T=0.6`) | `1 / 21 / 2` | `2/24` (8.3%) | **`10/24` (41.7%)** | **`12/24` (50.0%)** | `1/24` (4.2%) | `1/24` (4.2%) | `14` | `5/6` (Pass@3) |
| `qwen3-8b-dpo-v3` (`n=3, th=3, T=0.6`) | `2 / 20 / 2` | `3/24` (12.5%) | `9/24` (37.5%) | **`12/24` (50.0%)** | `1/24` (4.2%) | **`0/24` (0.0%)** | `24` | `5/6` (Pass@3) |
| **`qwen3-8b-rpo-v4` (`n=3, th=3, T=0.6`, 含 L1–L3 v2)** | **`0 / 22 / 2`** | `2/24` (8.3%) | `8/24` (33.3%) | `8/24` (33.3%) | **`0/24` (0.0%)** | **`0/24` (0.0%)** | `28` | `5/6` (Pass@3) |
| **`qwen3-8b-rpo-v5` (`n=3, th=3, T=0.6`, 含回放 + L1–L3 v2)** | `1 / 22 / 1` | `1/24` (4.2%) | **`10/24` (41.7%)** | **`12/24` (50.0%)** | `1/24` (4.2%) | `1/24` (4.2%) | `23` | `5/6` (Pass@3) |

> \* **诚实口径说明（`SR_TW04` 仅别名差异）**：在 `SR_TW04` 上，`SFT-v2 (n=1)`、`RPO-v5 (n=1)`、`SFT-v2 (n=3)` 与 `DPO-v3 (n=3)` 均算出了与金标完全一致的两个精确数值（`944` 与 `3381436.83`），但将第一列命名为 `total_invoice_count` 而非金标别名 `all_invoice_count`。严格按列名+数值匹配判为失败；若仅按数值准确性口径，`DPO-v3 (n=3)` 实现 **0/24（0.0%）真实数值静默错误**，`SFT-v2 (n=1)` 为 `10/24 (41.7%)`，`RPO-v5 (n=1)` 为 `9/24 (37.5%)`（且 `RPO-v5 n=1` 全程仅触发 `1` 次 SQL/JSON 修复，为全场最稳，`n=3 Pass@3` 也从 `RPO-v4` 的 `33.3%` 完整恢复至 **`50.0% (12/24)`**）。

---

## 3. 分题型跨领域迁移明细

| 题型（各 6 题） | `Base n=1` (Auto / Silent) | `SFT-v2 n=1` (Auto / Silent) | `DPO-v3 n=1` (Auto / Silent) | `SFT-v2 n=3` (`Pass@3` / Silent) | `DPO-v3 n=3` (`Pass@3` / Silent) |
|---|---:|---:|---:|---:|---:|
| `time_window` | `1/6` / `4` | `2/6` / `1` | `1/6` / `1` | **`4/6`** / **`0`** | `3/6` / `1*` (仅别名) |
| `grain_trap` | `0/6` / `3` | `1/6` / `2` | `1/6` / `3` | `2/6` / `1` | `2/6` / **`0`** |
| `distractor` | `1/6` / `4` | `1/6` / `3` | `1/6` / `5` | `1/6` / **`0`** | **`2/6`** / **`0`** |
| `unanswerable` | `2/6` / `0` | **`5/6`** / `0` | **`5/6`** / `0` | **`5/6`** / `0` | **`5/6`** / `0` |

---

## 4. 关键实证发现与诚实局限

### 4.1 正向迁移：仅在 Olist 上训练的后训练模型具备真实跨业务泛化能力

1. **`Base → SFT-v2` 零样本翻倍以上提升且零退化**：
   - 自动端到端通过率由 `4/24 (16.7%) → 9/24 (37.5%)`（配对 **`+5 / -0`**，精确 McNemar `p = 0.0625`，受限于 24 题样本量接近显著；按数值匹配计 `SR_TW04` 为 `10/24`，`+6 / -0`，`p = 0.0313`）；
   - 结构化 JSON / SQL 报错修复次数由 `15 → 2`（下降 **86.7%**）；
   - **拒答边界迁移最强**：从未见过 SaaS 术语（NRR、CAC Payback、Sales Rep Quota），但应拒准确数从 `2/6` 跃升至 **`5/6`**（仅 `SR_UA06` 退回黄灯，0 误拒）。
2. **`n=3` 多路径共识在未知领域同样大幅压降静默翻车**：
   - `SFT-v2`：`n=1` 静默翻车 `25.0% (6/24)` → `n=3, th=3` 压降至 **`4.2% (1/24)`**（`-5 / +0`，`p = 0.0625`），同时 `Pass@3` 提升至 **`50.0% (12/24)`**；
   - `DPO-v3`：`n=1` 静默翻车 `37.5% (9/24)` → `n=3, th=3` 压降至 **`4.2% (1/24)`**（`-9 / +1`，**显著 `p = 0.0215`**；且唯一严格翻车 `SR_TW04` 仅列名不同，真实数值静默错误为 **`0/24`**），`Pass@3` 同步达到 **`50.0% (12/24)`**。
2. **`RPO-v4` 在完全未见域创下单路最佳并触发在线 L2/L3 零样本拦截**：
   - `qwen3-8b-rpo-v4 (n=1)` 将跨领域单路自动端到端通过率进一步推高至 **`10/24 (41.7%)`**（`2.5× Base`），并将单路静默翻车率压降至仅 **`1/24 (4.2%)`**（绿灯选择准确率 **`5/6 = 83.3%`**）；
   - 运行期间 `VerificationPipeline` 在线零样本精准拦截了 2 道错误候选并将其由 `GREEN` 降级为 `YELLOW`：`SR_GT01`（`L2: multi_detail_join_fanout`）与 `SR_GT02`（`L3: contract_required_tables:avg_invoice_collection_usd`）；在 `n=3` 投票下实现 **`0/24 (0.0%)` 严格静默错误**。
3. **离线阈值敏感度（`th=2` vs `th=3`）**：
   - 对 `SFT-v2 (n=3)` 的已采轨迹模拟 `th=2` 多数票：`AutoE2E = 6/24 (25.0%)`、`SilentErr = 4/24 (16.7%)`，与 `th=3`（`Auto 2/24, Silent 1/24`）及 `n=1`（`Auto 9/24, Silent 6/24`）形成清晰的自动化率–可靠性帕累托权衡。

### 4.2 诚实边界与领域过拟合信号

1. **为什么跨领域 SQL 口径正确率（`4/18`–`5/18`）仍显著低于 Olist（`44/88`–`47/88`）？**
   - 失败模式分析显示，8B 小模型虽然迁移了“结构化协议遵守”与“未知指标拒答”等通用 Agent 行为，但在面对全新 SaaS 域特有业务逻辑（如 `invoice_payments.payment_type = 'refund'` 冲减实收、`invoice_line_items.item_type = 'addon'` 过滤、以及 `accounts × subscriptions × invoices` 三层联结）时，单路仍容易遗漏局部过滤条件或混淆列别名。
2. **`DPO-v3` 在纯 Olist 偏好对训练后的跨领域权衡**：
   - 在 `n=1` 下，`DPO-v3`（`8/24, Silent 9/24`）略低于 `SFT-v2`（`9/24, Silent 6/24`），但在 `n=3` 投票后二者 `Pass@3`（`12/24`）与严格静默错误（`1/24`）完全拉平，说明纯 Olist SQL 偏好对并未提升域外单路 SQL 泛化，若要真正提升跨领域单路泛化，后续 SFT/DPO 训练集应引入多域混合样本。
3. **工程改进启示**：
   - `SR_TW04` 暴露了一个真实工程需求：当用户问题包含未在 `MetricContract` 中定义的派生统计列（如“全量状态账单数”）时，评测评分器与 Prompt 应更明确约定非契约列别名，或提供基于值对齐的辅助诊断指标（与严格列名指标并列呈现，不替代严格口径）。
