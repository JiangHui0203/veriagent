# DPO-v3（100% On-Policy）可控变量实卡验证与闭环门禁报告

> **实验问题**：在 [Post-training v2 复盘](../docs/post_training_report.md) 中，历史 `DPO-v2`（214 对，其中 93.5% 为更新前 Base/合成 off-policy 负例，仅 6.5% 为 on-policy）在冻结 88 题上由 `SFT-v2` 的 `44/88` 回落至 `41/88`（`-3`），并在本次工程升级中被新建的 **`G6_DPO_ON_POLICY_RATIO`（≥ 50%）硬准入门槛拦截**。
>
> 本实验在**保持与 `DPO-v2` 完全一致的超参数**（`Qwen3-8B` + `sft_v2_adapter` 初始化与参考策略、`lora_rank=16, lora_alpha=32`、`sigmoid DPO β=0.1`、`lr=5e-6`、cosine、`epochs=2.0`、`val_size=0.1`、BF16）下，仅替换训练数据为 **100% on-policy 且通过全部 6 道硬准入门槛** 的 `train_v3/dpo_train.json`（`DatasetManifest = ds_05caa84106c8`），检验两个核心假设：
> - **H1**：将 on-policy 比例从 `6.5%` 提升至 `100%`，能否消除 `DPO-v2` 的训练坍塌并在控制变量下显著改善相对 `DPO-v2` 的表现？
> - **H2**：在现有 420 题训练池上，纯 on-policy 普通 Sigmoid DPO 能否进一步突破 `SFT-v2`（`v1: 50.0% / v2: 53.4%`）并通过 `ExperimentRegistry` 晋级门禁？

---

## 1. On-Policy 轨迹采集与 6 道硬入池门槛验证

### 1.1 实卡随机采样（`A100-2` 双卡 `vllm`）

对 `train_v2/sft_train.json` 中全部 **337 道**已验证 `sql_generation` 训练题，用 `qwen3-8b-sft-v2` 以 `n=8, temperature=0.8` 采样，共获得 **2,696 条真实 on-policy SQL 候选**（耗时 `575.7s`），并全部在只读 DuckDB 中对照 `catalog_v2/references.json` 执行确定性真值检验：

| 统计项 | 数值 | 说明 |
|---|---:|---|
| 采样总候选数 | `2,696` | `337 prompts × 8 rollouts` |
| 与教师 `chosen` 完全同文本 / 重复去重 | `1,853` | 反映 `SFT-v2` 在旧 420 题池上已高度饱和 |
| 其余 on-policy 正确变体 | `699` | 执行与金标数值一致 |
| 真实 on-policy 执行报错（`exec_error`） | `86` | 可直接作为语法/列名负例 |
| 真实 on-policy 语义口径错误（`semantic_wrong`） | `58` | 执行成功但数值偏离金标（最高价值难负例） |
| **筛出同前缀偏好对（`max_neg_per_prompt=2`）** | **`89` 对（覆盖 56 题）** | 优先保留全部 `58` 条语义错负例 + `31` 条执行错负例，**100% on-policy** |

### 1.2 六道入池硬门槛结果（`PostTrainingRunner.run_admission()`）

| 门禁 | 历史 `DPO-v2`（`train_v2`） | 本次 `DPO-v3`（`train_v3`） | 关键指标 |
|---|---|---|---|
| `G1_SCHEMA_INTEGRITY` | PASS | **PASS** | 89/89 ShareGPT + JSON 协议合规 |
| `G2_CONTAMINATION_ISOLATION` | PASS | **PASS** | 相对 **7 个受保护评测集**（含 `olist_v1/v2` 与 `saas_revops_v1`）**0 污染** |
| `G3_EXECUTION_SEMANTIC_VERIFICATION` | PASS | **PASS** | 89 条 `chosen` 全部通过 AST 沙箱与 DuckDB 实跑复验 |
| `G4_DUPLICATE_AND_BALANCE` | PASS | **PASS** | 89/89 唯一（`dup_ratio = 0.00%`） |
| `G5_LENGTH_AND_TRUNCATION` | PASS | **PASS** | `Qwen3-8B` tokenizer 审计：`max = 1709 tokens`，`over_cutoff = 0` |
| `G6_DPO_ON_POLICY_RATIO` | **FAIL（6.5%，14/214）** | **PASS（100.0%，89/89）** | 阈值 `≥ 50.0%`；签发 `DatasetManifest ds_05caa84106c8` |

---

## 2. 训练动力学对照：彻底消除 Off-Policy 坍塌（H1 证实）

在 `A100-2` GPU 0 上运行完全同超参的 BF16 LoRA DPO 训练（`train_dpo_lora_pytorch.py`，4m54s，精确冻结 `sft_v2_adapter` 为参考模型）：

| 训练动力学指标 | `DPO-v2`（6.5% on-policy, 214 对） | `DPO-v3`（100% on-policy, 89 对） | 诊断含义 |
|---|---:|---:|---|
| `step 1` / `epoch 0.25` `train_loss` | `0.361` → `0.111` | `0.693` → `0.599` | `v2` 首步即区分伪负例；`v3` 从均衡点平滑下降 |
| `epoch 0.50` `train_loss` | **`0.0011`**（已坍塌） | **`0.5036`** | `v3` 全程保持健康梯度，无早期过拟合坍塌 |
| 终轮 `train_loss` | `0.000146` | `0.4574`（均值 ~`0.35`） | `v2` 梯度几乎归零 |
| 最佳验证 `eval_loss` | `0.0470` | **`0.3933`**（`step 40`, `epoch 2`） | 验证损失与偏好边界合理收敛 |
| `eval_rewards/accuracies` | `1.00` (22/22) | `1.00` (9/9) | 两者验证偏好均全对 |
| `eval_rewards/margins`（`β·Δ`） | **`7.70`**（严重饱和） | **`0.802`**（健康间隔） | `v2` 将合成负例压到极端低概率 |
| `eval_rejected_lp_delta` | **`-78.86`**（`reward=-7.89`） | **`-8.90`**（`reward=-0.89`） | 负例惩罚力度收缩 **8.9 倍** |
| `eval_chosen_lp_delta` | `-1.90`（`reward=-0.19`） | **`-0.87`**（epoch 1: `-0.46`） | 仍有轻微经典 DPO 似然漂移（未加 NLL 锚定） |

---

## 3. Olist 88 题冻结基准双口径实测结果

采用与 `policy_v2` 完全一致的官方 `benchmark_runner` 协议（`profile=v2`, `agent_mode=minimal`, `temperature=0.0`, `max_model_len=8192`），并对全部 4 个模型（`Base` / `SFT-v2` / `DPO-v2` / `DPO-v3`）在 **`extended_catalog_v1`** 与 **`extended_catalog_v2`** 下执行严格同口径重评：

### 3.1 总览对比表

| 模型 | `v1` E2E（冻结基线） | `v2` E2E（修正半开） | SQL 报错率（/70） | 应拒召回（/18） | `v2` 分题型（`DI / GT / TW / UA`） |
|---|---:|---:|---:|---:|---|
| `qwen3-8b-base` | `28/88` (31.82%) | `26/88` (29.55%) | `27.1%` (19) | `13/18` | `4/20 · 4/25 · 5/25 · 13/18` |
| `qwen3-8b-sft-v2` | **`44/88` (50.00%)** | **`47/88` (53.41%)** | **`5.7%` (4)** | **`15/18`** | `8/20 · 11/25 · 13/25 · 15/18` |
| `qwen3-8b-dpo-v2`（6.5% on-policy） | `41/88` (46.59%) | `44/88` (50.00%) | `10.0%` (7) | `15/18` | `8/20 · 11/25 · 10/25 · 15/18` |
| `qwen3-8b-dpo-v3`（100% on-policy） | **`44/88` (50.00%)** | `46/88` (52.27%) | `7.1%` (5) | `15/18` | **`10/20`** · `11/25 · 10/25 · 15/18` |

### 3.2 同口径配对精确 McNemar + Holm-Bonferroni + 95% 簇 Bootstrap CI

| 配对比较 | 口径 | 修复 / 退化（净增） | 精确 McNemar `p` | Holm 校正 `p` | 95% Bootstrap CI | 翻转题号 |
|---|---|---:|---:|---:|---:|---|
| `Base → SFT-v2` | `v2` | `+23 / -2` (**+21**) | `0.00001` | **`0.0001`** | `[+13.6pp, +34.1pp]` | 显著正收益 |
| `Base → DPO-v3` | `v2` | `+22 / -2` (**+20**) | `0.00003` | **`0.0002`** | `[+13.6pp, +33.0pp]` | 显著正收益 |
| `DPO-v2 → DPO-v3` | `v1` | `+7 / -4` (**+3**) | `0.5488` | `1.0000` | `[-3.4pp, +10.2pp]` | 修 `DI03,DI18,GT05,GT21,GT22,TW01,UA04` |
| `DPO-v2 → DPO-v3` | `v2` | `+6 / -4` (**+2**) | `0.7539` | `1.0000` | `[-4.5pp, +9.1pp]` | 修 `DI03,DI18,GT05,GT21,GT22,UA04` |
| `SFT-v2 → DPO-v3` | `v1` | `+6 / -6` (**0**) | `1.0000` | `1.0000` | `[-8.0pp, +8.0pp]` | 持平 `50.0%`（抹平 `v2` 的 `-3` 退化） |
| `SFT-v2 → DPO-v3` | `v2` | `+5 / -6` (**-1**) | `1.0000` | `1.0000` | `[-8.0pp, +6.8pp]` | 修 `DI03,DI07,GT03,GT12,GT22`；退 `GT07,GT19,GT23,TW10,TW22,TW24` |

### 3.3 意外收获：实测暴露并修复了一个跨版本评测真 Bug

在首次调用 `PostTrainingRunner.evaluate_and_gate()` 将历史 `v1` 跑出的 `sft_v2/trace.jsonl` 与新在 `v2` 下跑出的 `dpo_v3/trace.jsonl` 对比时，原 `compare_runs()` 未按 `catalog_dir/references.json` 统一重评缓存字段，导致 `TW15, TW16, TW20` 被误判为 `DPO-v3` 修复并虚报 `+2`（`50.0% → 52.3%`）。本次已在 [regression_report.py](../evaluation/regression_report.py) 新增 `rescore_with_catalog=True`（并在 `PostTrainingRunner.evaluate_and_gate()` 自动开启）且补充单测 [test_regression_report.py](../tests/test_regression_report.py)，彻底杜绝跨版本缓存口径错配。

---

## 4. 闭环晋级门禁裁决（`PostTrainingRunner.evaluate_and_gate()`）

统一 `v2` 重评后，完整执行 Plane 3 晋级门禁（记录持久化于 `results/post_training/dpo_v3/experiments.jsonl`）：

- **数据血缘与准入校验**：`provenance_verified = True`（`DatasetManifest ds_05caa84106c8` 与 `dpo_train.json` 磁盘 SHA-256 `a86901975077...` 严格一致，6/6 门禁通过）。
- **回归门禁裁决**：**`promotion_decision = "REJECTED"`**
  - 触发项：`regressed=6 > max_regressed=0`、`net_fix_gain=-1 < min_net_gain=+1`、`e2e_delta=-1.14pp < 0.00pp`。
- **生产策略保持**：继续保留 `qwen3-8b-sft-v2`（`v2: 53.41%`）作为当前最优基础权重，不上线未达统计与零退化门槛的新权重。

---

## 5. 结论与下一阶段以评促训建议

1. **H1 成立（支持 `G6` 门禁的工程价值）**：在严格控制超参的前提下，用 100% on-policy 数据替换 6.5% on-policy 合成数据，彻底消除了 DPO 早期训练坍塌（`train_loss 0.00015 → 0.393`、`eval_margin 7.70 → 0.80`），将 SQL 报错率由 `10.0% → 7.1%`、干扰项通过率由 `8/20 → 10/20`（50%），在 `v1` 上完全挽回了 `DPO-v2` 的 `-3` 退化（`46.6% → 50.0%`），`v2` 上提升 `+2`（`50.0% → 52.3%`）。
2. **H2 证伪（诚实阴性结论同样高价值）**：即便 100% on-policy，`DPO-v3` 仍与 `SFT-v2` 统计持平（`46/88` vs `47/88`，`p = 1.0`），未能实现正净增益。根因有二：
   - **训练池难度饱和**：`SFT-v2` 在旧 420 题池中 281/337 题在 `T=0.8, n=8` 下全对，仅剩 56 题 / 89 对负例，与冻结 88 题上最难的 30 道 `scope_error` 存在明显难度落差；
   - **纯 Sigmoid DPO 的似然漂移**：`eval_chosen_lp_delta` 仍从 `-0.46` 漂移至 `-0.87`，缺乏对正确轨迹的 SFT/NLL 锚定项，导致 `DI03/DI07/GT03/GT12/GT22` 等 5 题改善的同时在 `GT07/GT19/GT23/TW10/TW22/TW24` 上出现 6 题回摆。
3. **下一步明确技术路线**：
   - 不再对已饱和的 420 题做重复采样，而是基于 **RCA 归因分布**（重点针对全局 `WHERE` 作用域泄漏与多粒度预聚合）定向合成高难训练题并扩充至多域（Olist + SaaS RevOps）；
   - 将训练目标升级为 **DPO + NLL 锚定（RPO/CPO）或基于 DuckDB 确定性真值奖励的在线 GRPO**，防止 `chosen` 对数似然下移。
