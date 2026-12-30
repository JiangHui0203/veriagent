# 实验报告归档（公开精选）

本目录收录 VeriAgent 冻结评测、Judge 校准、后训练、可验证交付、跨领域泛化、多轮分析以及质量治理的公开精选报告，方便在 GitHub 上直接查阅与核验。完整原始 JSONL Trace、DuckDB 数据文件与 LoRA 权重不随仓库上传（见 [`.gitignore`](../.gitignore)）。

[返回项目主页](../README.md) · **[详细 15 组实验总览、图表与案例复盘](experiment_overview.md)**

主 README 中 Olist 核心通过率采用修正后的 v2 评测口径；此索引保留历史各报告的原始口径。Pass@k 不等同于最终自动交付率，专家调用比例不等同于总体推理成本。

| 阶段 | 报告文件 | 核心结论 |
|---|---|---|
| 主评测回归 | [benchmark_v1_to_v2_regression.md](benchmark_v1_to_v2_regression.md) | `deepseek-v4-flash` 在冻结 88 题上 50/88 → **75/88**（+25 / −0，精确 McNemar `p=5.96e-8`） |
| Judge 校准（单点） | [judge_pointwise_calibration.md](judge_pointwise_calibration.md) | CoT-First 三维打分对确定性金标的一致性，阈值 3.5 → 4.5 时 Cohen's κ 由 `0.6149` 升至 `0.7256` |
| Judge 校准（成对） | [judge_pairwise_calibration.md](judge_pairwise_calibration.md) | 88 对 × 双向换序（A/B 与 B/A），位置敏感率 `10.2%`（9/88），双向一致净胜率 4/34/50 |
| Post-training v1 | [post_training_v1_leaderboard.md](post_training_v1_leaderboard.md) | Qwen3-8B 首轮实卡：Base 28/88 → SFT 36/88 → DPO 40/88（45.5%） |
| Post-training v2 榜单 | [post_training_v2_leaderboard.md](post_training_v2_leaderboard.md) | Qwen3-8B 二轮实卡：Base 28/88（31.8%）→ **SFT-v2 44/88（50.0%，SQL 报错率 5.7%）** → DPO-v2 41/88 |
| Post-training v2 配对 | [Base→SFT](post_training_v2_base_to_sft.md) · [SFT→DPO](post_training_v2_sft_to_dpo.md) · [Base→DPO](post_training_v2_base_to_dpo.md) | Base→SFT-v2 净增 16 题（Holm `p=0.0046`）；SFT-v2→DPO-v2 净降 3 题（`p=0.6072`） |
| Harness v3 离线回执 | [harness_v3_offline_receipt_preview.md](harness_v3_offline_receipt_preview.md) | SFT-v2 冻结 88 题 `sqlglot` AST 解析成功 72/73（98.63%），含 5 份带中间基数的审核回执样例 |
| Harness v3 历史回放 | [harness_v3_historical_n1_evaluation.md](harness_v3_historical_n1_evaluation.md) | `n=1` 绿/黄/红 54/25/9；25 道黄灯（28.41%）离线升级 DeepSeek-v2 达 **59/88（67.05%，`p=6.10e-5`）** |
| v1 vs v2 双口径对账 | [catalog_v1_vs_v2_reconciliation.md](catalog_v1_vs_v2_reconciliation.md) | 修正 11 道 `TW*` 午夜截断后重评 5 组历史 Trace：DeepSeek-v2 `85.2% → 89.8%`，Qwen3 SFT-v2 `50.0% → 53.4%`，排序结论 100% 不变 |
| Harness v3 A100 实卡 | [harness_v3_a100_n5_empirical_report.md](harness_v3_a100_n5_empirical_report.md) | A100 单卡 `n=5, T=0.6`（440 路实测）：叠加 L1–L3 v2 混口径与越界守卫后，`v2` 静默翻车由 `26.14% → 0.00% (0/88)`、绿灯准确率 **100% (23/23)**、`+ DeepSeek-v2` 路由达 **89.77% (`p=4.07e-9`)** |
| **Harness v4 自修复 + 异构集成** | [harness_v4_verifier_loop_empirical_report.md](harness_v4_verifier_loop_empirical_report.md) | 双卡 A100 880 路（L2/L3 自修复 + `R3` 独立红灯 + `DATE_TRUNC` L3 补丁）：同权重 `SFT-v2` `Pass@5` 跃升 **+10.2 pp (`59.1%→69.3%`)**、`4/5 R3+VP` 仅用 **51.1% 专家追平 89.8%**；`SFT-v2` 与 `RPO-v4` 在 `5/5` 下**双双 0.00% 静默错**；异构 `5×SFT+5×RPO (6/10)` 以 **55.7% 专家调用、0.00% 静默错达到 80/88 (`90.91%`)**（离线集成回放，较全量 DeepSeek-v2 多 1 题） |
| RCA AST-Diff 归因基准 | [rca_ast_diff_benchmark_report.md](rca_ast_diff_benchmark_report.md) | 50 题人工审阅金标（`dev=19 / test=31`，13 类细粒度子型）：Held-out TEST 细粒度归因由 `48.39% → 93.55%`（Macro-F1 `0.975`），`FixRouter` 达 **100%** |
| DPO-v3（100% On-Policy） | [dpo_v3_onpolicy_empirical_report.md](dpo_v3_onpolicy_empirical_report.md) | 2,696 路实卡采样筛出 89 对 100% on-policy（6/6 硬门禁通过，`ds_05caa84106c8`）；消除 `DPO-v2` 坍塌并挽回退化（`v1: 46.6%→50.0%`，`v2: 50.0%→52.3%`），但仍持平 `SFT-v2`（`-1, p=1.0`）被门禁诚实 `REJECTED` |
| RPO-v4 → RPO-v5 闭环与回放消融 | [rpo_v4_rca_closed_loop_report.md](rpo_v4_rca_closed_loop_report.md) | RCA 合成 260 难例采出 548 对 100% on-policy（6/6 硬门禁）：**`RPO-v4`** 治愈似然漂移并刷新 8B 单路新高 **`v1: 52.3% / v2: 55.7%`**（干扰项 `40%→60%`）；**`RPO-v5`** 受控加入 360 条多阶段 SFT 回放 + `lr=5e-6` 将 SQL 报错腰斩（`15.7%→7.1%`）、挽回 5 题退化并恢复多轮/SaaS `Pass@3`（`50%`），清晰揭示 8B 单路可塑性–稳定性边界 |
| 第二业务数据集跨领域评测 | [saas_revops_cross_domain_report.md](saas_revops_cross_domain_report.md) | 独立 B2B SaaS 库（5 表 / 6 契约 / 24 金标题，7 集防污染）：`Base→SFT-v2→RPO-v4` 零样本单路通过率 `16.7%→37.5%→41.7%`（`RPO-v4 n=1` 静默 `4.2%`、`n=3` 达 `0.0%`）；`RPO-v5` 将 `n=1` 修复降至 `1` 次并恢复 `Pass@3 = 50.0%` |
| 统一 AgentRuntime 三模式对照 | [runtime_3modes_empirical_report.md](runtime_3modes_empirical_report.md) | 同一 8B 权重在 Olist 88 题 `v2` 上横评：`fixed_stage` `53.4%` (`2.8k tok`) vs 自由 stdio MCP `tool_loop` `2.3%` (`413` 次调用、`91.8%` 有效但 `0/18` 拒答、`6.0k tok`) vs `voting_harness` 静默降 61% |
| Multi-Turn 12 组对话实卡 | [multi_turn_live_empirical_report.md](multi_turn_live_empirical_report.md) | 独立 12 组对话 / 46 轮 / 30 项 DuckDB 数值金标：`SFT-v2` 达 **`52.2%`**（`baseline_a 21.7% → baseline_b 28.3% → proposed 52.2%`）；`RPO-v5` 混入多阶段回放使多轮 E2E 较 `RPO-v4` 反弹 `+6.5 pp`（`39.1% → 45.7%`） |
| **Stage B 可验证归因工作流** | [stage_b_diagnostic_attribution_report.md](stage_b_diagnostic_attribution_report.md) | 跨领域 15 题归因基准（Olist 9 + SaaS 6）+ 48 路对抗 LLM 幻觉压测：基线精确匹配 **12/12**、零残差主因子 **12/12**、Top-1 主因切片 **12/12 (100%)**、维度对账 **25/25**、越界 `RED` **3/3**、37 份步骤回执 **0 L1–L3 违规**、L4 拦截 **48/48 (100%)**（护栏后幻觉率 **0.0%**） |
| MCP 原生工具调用 | [10 题专项](../docs/tool_calling_smoke.md) | 48/48 调用成功、0 参数幻觉，端到端 7/10 |
| 混合 RAG | [指标检索评测](../docs/metric_rag_evaluation.md) | 57 条指标知识库、20 题 Recall@5 为 93.75%，端到端 14/20 |
| Stage A 业务接入 | [业务接入测试](../tests/test_stage_a_business_onboarding.py) | 14 道歧义题全部召回、124 道明确题 0 误打扰，SaaS 8/8 与 Olist 6/6 指标草案经 L1/L2 实跑验证 |
| Stage C 产品闭环 | [反馈治理测试](../tests/test_stage_c_feedback_governance.py) · [产品笔记](../docs/studio_product_notes.md) | Studio 一键澄清、指标草案、四步归因及用户反馈直通 BadCaseStore；前端构建与治理状态流转测试 |

## 方法与复现入口

- [系统架构](../docs/architecture.md) · [后训练完整复盘](../docs/post_training_report.md) · [Harness 手册](../docs/harness_v3.md)
- [旧组件与消融结果](../docs/legacy_modules.md) · [本机 API 指南](../docs/local_api_quickstart.md)
