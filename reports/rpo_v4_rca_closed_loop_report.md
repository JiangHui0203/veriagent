# RPO-v4（RCA 靶向高难合成 + 100% On-Policy + NLL 锚定）闭环后训练实证报告

> **研究定位**：接续 [DPO-v3 阴性诊断报告](dpo_v3_onpolicy_empirical_report.md) 暴露的两个根因——① 旧 420 题训练池已被 `SFT-v2` 高度饱和（83.4% 题目在 `n=8, T=0.8` 下零失误）、② 纯 Sigmoid DPO 缺失 NLL 锚定项导致 `chosen` 似然漂移（`-0.87`）——本轮实卡实验严格执行完整的 **Plane 3「RCA 聚类 → 定向无泄漏合成 → 100% On-Policy 采样 → 6 门禁入池 → RPO 训练 → 跨版本统一重评 → ExperimentRegistry 门禁」** 闭环，检验能否真正突破 `SFT-v2` 天花板（`v1: 50.0% / v2: 53.4%`）。

---

## 1. RCA 驱动的高难靶向数据合成（零泄漏验证）

使用已通过 50 题基准校验（Held-out TEST 93.55%）的 [ast_diff_rca.py](../governance/ast_diff_rca.py) 对 `qwen3-8b-sft-v2` 在 `v2` 口径下剩余 41 道错题聚类，前 6 大结构性故障簇占总错题的 **75.6%（31/41）**：

- `filter_predicate_mismatch` (9) + `missing_status_filter` (5)：混口径全状态 `order_count` + `delivered`/分州条件聚合、支付资格 `IN (SELECT ...)` 子查询；
- `grain_aggregation_error` (6) + `join_fanout` (5)：单行两期对比、`order_items × order_payments` 同步预聚合、单表 `HAVING COUNT(*) >= K`；
- `output_column_mismatch` (3) + `time_boundary_mismatch` (3)：两期比值/差值精确列名与半开区间 `< next_day`。

核查原 420 题合成脚本 [synthesis.py](../post_training/synthesis.py) 后发现，其 6 条基础模板**从未覆盖上述混口径与两期单行对比结构**。据此编写 [build_rca_hard_v4_tasks.py](../scripts/post_training/build_rca_hard_v4_tasks.py) 生成 **260 道高难训练题**（显式排除冻结集全部日期窗口，逐题通过 **7 集防污染过滤（主动拦截 8 条相似候选）**、只读 DuckDB 单行非零执行检验及 **`VerificationPipeline` L1–L3 零失败校验**）。

---

## 2. 100% On-Policy 采样与 6 道硬准入门槛

在 `A100-2` 双卡上使用 `qwen3-8b-sft-v2`（`n=8, T=0.8`）对 260 道新题采样 **2,080 路**（脚本 [harvest_rpo_v4_onpolicy.py](../scripts/post_training/harvest_rpo_v4_onpolicy.py)）：

| 维度 | 旧池 `DPO-v3`（337 题） | **新池 `RPO-v4`（260 题 + v3 合并）** |
|---|---:|---:|
| 产生真实 on-policy 错例的题目占比 | `56 / 337` (**16.6%**, 已饱和) | **`238 / 260` (91.5%**, 难负例富集 5.5×) |
| 真实语义口径错候选（`onpolicy_semantic_wrong`） | `58` | **`788`**（+13.6×） |
| 最终入池同前缀偏好对 | `89` 对 | **`548` 对**（459 新难例 + 89 v3，**100% on-policy**） |
| 6 大 RCA 族覆盖 | 无显式覆盖 | `F1 混状态:100 · F2 混州状态:80 · F3 HAVING:75 · F4 两期单行:62 · F5 支付资格:56 · F6 多明细预聚合:86` |
| **6/6 入池硬门槛（`PostTrainingRunner.run_admission()`）** | PASS (`ds_05caa84106c8`) | **PASS（`DatasetManifest = ds_5df9638378fc`，7 集 0 污染，548 AST+DuckDB 复验，`max=2278 tokens`，100% on-policy）** |

---

## 3. RPO 训练动力学：彻底消除 DPO 似然漂移

在 [train_dpo_lora_pytorch.py](../scripts/post_training/train_dpo_lora_pytorch.py) 中实现 RPO 目标（$\mathcal{L}_{\text{RPO}} = \mathcal{L}_{\text{DPO}}(\beta=0.1) + \lambda \cdot \text{NLL}_{\text{token}}(y_w)$，$\lambda=0.25, \text{lr}=1\times 10^{-5}, \text{epochs}=2.0, \text{grad\_accum}=8$），于 `A100-2` GPU 0 训练 `23m31s`（493 训练 / 55 验证）：

| 训练动力学对比 | `DPO-v2`（6.5% on-policy） | `DPO-v3`（100% on-policy, 无 NLL） | **`RPO-v4`（100% on-policy, 548 难对, `λ=0.25`）** |
|---|---:|---:|---:|
| `eval_loss`（最佳） | `0.0470`（过拟合） | `0.3933` | **`0.1296`**（`dpo=0.0452, nll: 0.592→0.337`） |
| `eval_accuracy` | `1.00` (22/22) | `1.00` (9/9) | **`0.982` (54/55)**（Epoch 1: `1.00`） |
| **`eval_chosen_lp_delta`** | `-1.90`（负向漂移） | `-0.87`（负向漂移） | **`+62.29`（强正向锚定，彻底治愈似然漂移）** |
| **`eval_rejected_lp_delta`** | `-78.86`（过度压制） | `-8.90` | **`-34.57`（精准压低真实语义错例）** |

---

## 4. Olist 88 题冻结基准完整五代演进（严格统一重评）

所有 5 组模型均通过统一重评脚本在 **`olist_extended_v1`** 与 **`olist_extended_v2`** 双口径下逐题对齐（0 缓存错配）：

| 演进代际 | `v1` E2E（冻结基线） | `v2` E2E（修正半开） | SQL 报错率（/70） | 应拒（/18） | `v2` 分题型（`DI / GT / TW / UA`） | `v2` 相对 `SFT-v2` |
|---|---:|---:|---:|---:|---|---:|
| `1. Qwen3-8B Base` | `28/88` (31.82%) | `26/88` (29.55%) | `27.1%` (19) | `13/18` | `4/20 · 4/25 · 5/25 · 13/18` | `-21` |
| `2. Qwen3-8B SFT-v2` | `44/88` (50.00%) | `47/88` (53.41%) | **`5.7%` (4)** | **`15/18`** | `8/20 · 11/25 · 13/25 · 15/18` | 基线 |
| `3. Qwen3-8B DPO-v2` (6.5% on-policy) | `41/88` (46.59%) | `44/88` (50.00%) | `10.0%` (7) | `15/18` | `8/20 · 11/25 · 10/25 · 15/18` | `-3` (`p=0.607`) |
| `4. Qwen3-8B DPO-v3` (100% on-policy 旧池) | `44/88` (50.00%) | `46/88` (52.27%) | `7.1%` (5) | `15/18` | `10/20 · 11/25 · 10/25 · 15/18` | `-1` (`p=1.000`) |
| **`5. Qwen3-8B RPO-v4` (RCA 难池 + NLL)** | **`46/88` (52.27%)** | **`49/88` (55.68%)** | `15.7%` (11) | `14/18` | **`12/20` · `12/25`** · `11/25 · 14/18` | **`+2` (`+10/-8`, `p=0.815`)** |

### 4.1 关键靶向突破与诚实代价分析

1. **RCA 靶向能力显著突破（创 8B 单路新高）**：
   - 双口径全面刷新 `Qwen3-8B` 单路最优记录：`v1` 达 **`46/88 (52.27%)`**（超 `SFT-v2` +2、超 `DPO-v2` +5、`Base → RPO-v4` 净增 `+18`, Holm `p=0.0036`）；`v2` 达 **`49/88 (55.68%)`**（超 `SFT-v2` +2、超 `DPO-v2` +5、超 `DPO-v3` +3、`Base → RPO-v4` 净增 **`+23`**, Holm **`p=0.0001`**，95% CI `[+14.8pp, +36.4pp]`）。
   - **干扰项（`DI`）大类跃升 +20.0 pp**（`8/20 → 12/20 = 60.0%`），一次性攻克 `DI03, DI04, DI07, DI10, DI14`；
   - **混口径与复杂粒度（`GT` / `TW`）突破**：单路贪心直接攻克 `SFT-v2` 原先 5/5 全票静默翻车的 **`TW06`、`GT08`**，以及 **`TW19`、`GT09`（支付资格子查询）、`GT11`（多明细预聚合）**，共修复 **10 道高难题**。
2. **为什么严格生产门禁仍诚实裁决 `REJECTED`？（可解释的单一阶段偏移代价）**：
   - 执行 `PostTrainingRunner.evaluate_and_gate()`（产物 `results/post_training/rpo_v4/experiments.jsonl`）：
     - `provenance_verified = True`（`ds_5df9638378fc` 磁盘 SHA-256 与入池记录逐字节一致）；
     - 指标净增 `+2`（`+2.27 pp`）满足 `min_net_gain >= 1` 与 `max_e2e_drop = 0.0`；
     - **但触发 `regressed=8 > max_regressed=0`**（`DI18, GT20, GT23, TW04, TW10, TW22, TW24, UA04`），同时 SQL 报错率由 `5.7%` 升至 `15.7%`，精确 McNemar `p=0.8145`（95% CI `[-6.8pp, +11.4pp]`）尚未达统计显著，因此自动裁决 **`REJECTED`**。
   - **明确根因**：`train_v4` 仅包含 `sql_generation` 阶段样本（0 条 `analysis` 拒答样本，未混入 `train_v2` 的多阶段 SFT 回放），以 `lr=1e-5` 强推 6 类复杂多 CTE 模板时引发了 6 次列名幻觉退化与 1 次拒答回退（`UA04`）。下一代 `RPO-v5` 的清晰解法是：**混入分层多阶段 `SFT-v2` 回放（`analysis` + `sql_generation` + `final_answer`）并降低学习率至 `5e-6`**，验证能否在保住低 `sql_error` 与跨任务稳定性的同时守住高难修复。

---

## 5. `RPO-v5` 受控消融实验：多阶段 SFT 回放的因果验证与 8B 可塑性–稳定性边界

为严格检验第 4.1 节提出的归因假设，我们在 [train_dpo_lora_pytorch.py](../scripts/post_training/train_dpo_lora_pytorch.py) 中新增交错式多阶段 SFT 回放目标（`--sft-replay-dataset` + `--sft-replay-weight`）：

$$\mathcal{L}_{\text{RPO-v5}} = \mathcal{L}_{\text{DPO}}(\beta=0.1) + 0.15 \cdot \text{NLL}_{\text{token}}(y_w) + 0.50 \cdot \text{NLL}_{\text{replay}}(\mathcal{D}_{\text{SFT-v2}})$$

通过 [prepare_rpo_v5_datasets.py](../scripts/post_training/prepare_rpo_v5_datasets.py) 保持完全相同的 **548 对 100% on-policy RCA 难负例**（6/6 硬门禁通过，`DatasetManifest = ds_4ed0c03efe27`），同时分层抽取 **360 条 `SFT-v2` 多阶段回放**（`120 analysis` 覆盖全部 30 条不可答拒答样本 + `140 sql_generation` + `100 final_answer`，5/5 SFT 门禁通过，`DatasetManifest = ds_5023cb947a60`，7 集 0 污染）。于 `A100-2` GPU 0 以 `lr=5e-6, epochs=2.0, grad_accum=8` 训练 `28m05s`：

- **训练动力学教科书级收敛**：Epoch 2 验证偏好准确率 **`1.000`（55/55，无退化）**、`eval_dpo_loss = 0.0738`、`eval_nll_loss: 0.592 → 0.403`、`eval_chosen_lp_delta = +46.30`、`eval_rejected_lp_delta = -16.94`，且 **`eval_replay_nll` 仅微漂 `+0.023`（`0.1773 → 0.1999`）**。

### 5.1 完整六代统一重评对比（Olist `v1` & `v2` + 跨领域 + 多轮）

| 演进代际 | Olist `v1` | Olist `v2` | SQL 报错（/70） | 应拒（/18） | `v2` 分题型（`DI / GT / TW / UA`） | `v2` Holm `p` (vs Base) | SaaS `n=1` / `Pass@3` | Multi-Turn E2E |
|---|---:|---:|---:|---:|---|---:|---:|---:|
| `1. Base` | `28/88` (31.8%) | `26/88` (29.5%) | `27.1%` (19) | `13/18` | `4/20 · 4/25 · 5/25 · 13/18` | — | `16.7%` / — | `39.1%` |
| `2. SFT-v2` | `44/88` (50.0%) | `47/88` (53.4%) | **`5.7%` (4)** | **`15/18`** | `8/20 · 11/25 · 13/25 · 15/18` | `6.1e-5` | `37.5%` / **`50.0%`** | **`52.2%`** |
| `3. DPO-v2` (6.5% on-pol) | `41/88` (46.6%) | `44/88` (50.0%) | `10.0%` (7) | **`15/18`** | `8/20 · 11/25 · 10/25 · 15/18` | `1.2e-4` | — | — |
| `4. DPO-v3` (旧池 89 对) | `44/88` (50.0%) | `46/88` (52.3%) | `7.1%` (5) | **`15/18`** | `10/20 · 11/25 · 10/25 · 15/18` | `7.2e-5` | `33.3%` / **`50.0%`** | — |
| `5. RPO-v4` (`lr=1e-5`, 无回放) | **`46/88` (52.3%)** | **`49/88` (55.7%)** | `15.7%` (11) | `14/18` | **`12/20 · 12/25`** · `11/25 · 14/18` | `6.1e-5` | **`41.7%`** / `33.3%` | `39.1%` |
| **`6. RPO-v5` (`lr=5e-6` + 多阶段回放)** | `45/88` (51.1%) | `47/88` (53.4%) | **`7.1%` (5)** | `14/18` | **`12/20`** · `11/25 · 10/25 · 14/18` | **`2.9e-5`** | `33.3%`\* / **`50.0%`** | `45.7%` |

> \* `RPO-v5` 在 `saas_revops_v1 (n=1)` 上 SQL/JSON 修复次数降至全场最低（`1` 次），且在 `SR_TW04` 上同样算出了与金标完全一致的精确数值（仅列别名差异，按数值口径为 `9/24 = 37.5%`）。

### 5.2 受控消融的因果结论与系统启示

1. **归因假设获因果证实（回放 + 低学习率彻底治愈副作用）**：
   - **`SQL 报错率腰斩以上`**：由 `RPO-v4` 的 `15.7% (11/70)` 压降至 **`7.1% (5/70)`**（`field_hallucination` 减半 `10 → 5`，`sql_error` 清零 `1 → 0`）；
   - **一次性挽回 `RPO-v4` 的 5/8 退化题**：`TW04 ✓, TW22 ✓, GT20 ✓, GT23 ✓, DI18 ✓` 全部恢复，同时**完整保留干扰项 `DI` +20 pp 突破（`12/20 = 60.0%`）与 `GT08` 修复**，且对 Base 仅退化 1 题（`+22/-1`，Holm `p=2.9e-5` 居全部 5 个后训练版本最低）；
   - **跨任务稳定性显著回升**：Multi-Turn `TurnE2E` 由 `39.1% → 45.7%`（`+6.5 pp`），未见 B2B SaaS `n=3` `Pass@3` 由 `33.3% → 50.0%`（`+16.7 pp`，重新追平 `SFT-v2`）。
2. **揭示 8B 单路 LoRA 的“可塑性–稳定性”权衡（`ExperimentRegistry` 诚实裁决）**：
   - 保守回放（`lr=5e-6, λ_replay=0.5`）在压降语法退化的同时，也将 `RPO-v4` 激进推出来的部分多 CTE 难例拉回（`TW06, TW19, GT09, GT11, DI04` 回落），使 `RPO-v5` 在 Olist `v2` 上以 `47/88 (53.41%, +5/-5, p=1.0)` 持平 `SFT-v2`（`v1` 为 `45/88 = 51.14%, +5/-4`）。
   - 执行 `PostTrainingRunner.evaluate_and_gate()`（产物 `results/post_training/rpo_v5/experiments.jsonl`）：**`provenance_verified = True`**（`ds_4ed0c03efe27` SHA-256 校验通过），因 `regressed=5 > 0` 且 `net_fix_gain=0 < 1` 再次诚实自动裁决 **`REJECTED`**。
3. **关键工程启示（为什么下一步优先级应转向工程侧 Harness 协同）**：
   - 五轮严格对照证明：单靠纯 8B 单路后训练，模型在 `53%–56%` 存在明显的可塑性–稳定性帕累托墙——要攻克极端多 CTE 语义（`RPO-v4: 55.7%`）就易伴随可机械捕获的语法/别名毛刺（`15.7%`），要绝对稳健（`RPO-v5: 7.1%`）又会回缩激进推理。
   - **最优系统解不是继续在单一模型侧硬挤 1–2 个点，而是将最高难推理能力（`RPO-v4`）与工程侧确定性护栏耦合**：通过 **Verifier-in-the-Loop（L1 语法 + L2 扇出 + L3 混口径/越界反馈自修复）** + **独立红灯（`RED`）多数票拒答门限**，在推理期零成本吃掉 `RPO-v4` 的机械报错并显著压低专家升级率。
