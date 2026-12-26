# VeriAgent 冻结 / 遗留与实验性模块治理清单

为防止历史阴性实验代码或哈希封印的专项验证代码被误接回主链路，同时保证所有历史公开报告 100% 可复现，本清单明确标注各冻结/遗留模块的状态、保留原因与主链路替代组件。

| 模块路径 | 当前状态 | 保留原因（不可随意删除/篡改） | 主链路当前替代方案 |
|---|---|---|---|
| `data_agent/memory/` (`store.py`, `learning.py`) | **FROZEN · 默认关闭** | 历史消融报告 [challenge_evaluation.md](archive/challenge_evaluation.md) 证实运行时外部经验注入在保留集上几乎无净收益（29→30），相关单测 `test_experience_memory.py` 与 `test_memory_metrics.py` 保留作阴性对照。 | 运行时默认关闭；问题治理统一通过 `governance/` 离线归因并路由至契约/验证器/数据优化。 |
| `data_agent/tools/payment_contract.py` | **HASH-SEALED · 专项冻结** | 被 `evaluation/payment_evaluation.py` 通过 SHA-256 哈希封印，用于复现 [payment_qualification_contract_evaluation.md](archive/payment_qualification_contract_evaluation.md) 中的有限形式化证明。 | 通用在线语义校验由 `data_agent/verification/l3_semantic.py` 与 `VerificationPipeline` 承担。 |
| `data_agent/tools/sql_semantic_verifier_v2.py` | **SHADOW-ONLY · 仅诊断** | [semantic_verifier_v2_evaluation.md](archive/semantic_verifier_v2_evaluation.md) 显示保守规则在 384 组合中返回 312 个 `UNKNOWN`，严禁设为在线硬拦截。 | 在线 L2/L3 校验由 `data_agent/verification/{l2_structural,l3_semantic,pipeline}.py` 分层执行，仅对确定性违规触发修复或降级。 |
| `evaluation/extended_tasks.py` & `results/extended_catalog_v1/` | **FROZEN BASELINE** | 历史 `85.2%` / `50.0%` / `κ=0.726` 全部公开基线绑定于 `catalog_id = 1e760359ffc2`，绝对禁止原地修改。 | 新评测与回归统一使用 `evaluation/extended_tasks_v2.py` 与 `results/extended_catalog_v2/`（`ee0d0c1eb02d`），双口径对账见 [catalog_v1_vs_v2_reconciliation.md](../reports/catalog_v1_vs_v2_reconciliation.md)。 |
| `post_training/pipeline.py` & `post_training/pipeline_v2.py` | **LEGACY · 兼容保留** | 保留用于复现 4090 (v1) 与 A100 (v2) 历史脚本及既有回归单测 `test_post_training_pipeline.py` / `test_post_training_v2.py`。 | 新训练任务统一通过声明式 `post_training/runner.py`（`TrainingSpec` + `PostTrainingRunner`）与 6 道硬入池门槛 `post_training/admission.py` 编排。 |
| `data_agent/harness/routing.py` (`decide`) | **COMPAT ADAPTER** | 保持既有 `harness/evaluation.py` 与 `test_harness_v3.py` 导入接口不变。 | 核心逻辑已合并至 `data_agent/verification/consensus_router.py`（`ConsensusRouter(mode="strict"|"generic")`）。 |

> **治理红线**：
> 1. 严禁修改 `data_agent/tools/payment_contract.py`、`evaluation/extended_tasks.py`、`results/extended_catalog_v1/` 或冻结 `METRICS` 字典哈希；
> 2. 严禁将 `data_agent/memory/` 经验注入重新设为线上默认开启；
> 3. 所有历史遗留模块仍受 `.github/workflows/tests.yml` 持续回归覆盖，确保可复现性不退化。
