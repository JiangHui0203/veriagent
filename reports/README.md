# 实验报告归档（公开精选）

本目录收录 VeriAgent 各阶段冻结评测、Judge 校准、Post-training 与 Harness v3 离线回放的轻量级 Markdown 报告，方便在 GitHub 上直接查阅与核验。完整原始 JSONL Trace、DuckDB 数据文件与 LoRA 权重不随仓库上传（见 `.gitignore`）。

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
