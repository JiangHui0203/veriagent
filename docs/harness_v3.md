# Harness v3 可验证交付

## 本地回执与历史单路实验

从仓库根目录执行。预览重放全部冻结题的最终 SQL，使用原始指标检索事件和 SQL 修复事件。数据集、题目及参考答案须通过原目录的 SHA-256 校验。

```bash
.venv/bin/python scripts/data_agent/harness_v3.py preview
.venv/bin/python scripts/data_agent/harness_v3.py historical
```

五个样例在 `results/harness_v3/offline_receipt_preview.md`，全部 88 份 JSON 回执在同目录的 `offline_receipts.jsonl`。历史 n=1 报告见 `historical_n1_evaluation.md`。它使用 SFT-v2 已落盘的末答、实际执行结果和拒答依据，以本地 DeepSeek v2 轨迹模拟黄灯转交。

## 单卡 A100 运行冻结 88 题

沿用已经完成 SFT-v2 评测的 OpenPAI 共享目录，其中应有原 88 题、DuckDB、最佳适配器以及同次 SFT-v2 评测的 `inputs.json`。在能同时访问本地仓库和共享盘的机器上，从 v3 分支根目录同步新增入口。

```bash
dest=/path/to/veriagent-v2-handoff/veriagent
rsync -aR --exclude='__pycache__' data_agent/harness \
  scripts/data_agent/harness_v3.py scripts/data_agent/run_harness_v3_a100.sh "$dest/"
```

OpenPAI 作业选择单卡 A100 80 GB，挂载上述共享盘和基座权重，执行以下命令。

```bash
cd /path/to/veriagent-v2-handoff/veriagent
export QWEN3_MODEL=/path/to/models/Qwen3-8B
bash scripts/data_agent/run_harness_v3_a100.sh --n-samples 5 --temperature 0.6 --threshold 4
```

启动器核对适配器、基座分片索引及冻结目录的指纹，再启动 vLLM 的 SFT-v2 路由，并以 `/v1/models` 核对 8192 服务窗口。默认端口 8013。新容器会按需安装运行依赖，需要能访问软件源。已有运行环境可指定 `VERIAGENT_PYTHON` 和 `VLLM_BIN`，前者须有项目依赖、tokenizers 和 Jinja2。可单独运行 `python scripts/data_agent/harness_v3.py preflight` 核对数据库、题集和适配器。

默认输出目录为 `results/harness_v3/a100_n5`。作业中断后，原命令追加 `--resume`，继续同一配置的已保存采样。另开 n=1 消融时使用独立目录。

```bash
HARNESS_RUN_DIR=results/harness_v3/a100_n1 \
  bash scripts/data_agent/run_harness_v3_a100.sh --n-samples 1 --temperature 0.6 --threshold 1
```

每题的 `tasks/<task_id>.json` 保存全部候选、每次 SQL/修复的结果或错误、末答校验、实算簇和票数。人读回执在 `receipts/<task_id>.md`。自动交付要求一个通过末答校验的数值簇独占最高票并达到阈值。同证据拒答全票才出红灯。票数分母始终是全部采样数，执行失败、未证实的拒答和末答失败都不能为自动交付投票。黄灯依实算簇的票数选两个代表，平票时取先采样者，执行证据不足时展示可用诊断。每次审核最多取 12 个中间计数，DuckDB 单查询默认 2 秒，计数子进程整批硬上限 4 秒。静态关联报告列出可从等值键和分组键证明的预聚合，复杂派生关系允许保留为未证明。

可选参数 `--escalate-model NAME --escalate-base-url URL` 在黄灯时把问题和候选摘要提交给指定的兼容服务。独立服务的密钥取自 `HARNESS_ESCALATE_API_KEY`。保存原始黄灯移交卡、升级模型的 SQL 和校验结果，以及最终交付状态。报告分别列出该部署阈值下的实际升级效果和历史 DeepSeek 轨迹的离线估计。

## 本地离线扫描

在本地仓库根目录执行，示例沿用上文可访问的共享盘。如经网关取回产物，将 rsync 源前缀换为相应的 SSH 路径。

```bash
src=/path/to/veriagent-v2-handoff/veriagent/results/harness_v3
mkdir -p results/harness_v3/a100_n5
rsync -a "$src/a100_n5/" results/harness_v3/a100_n5/
.venv/bin/python scripts/data_agent/harness_v3.py analyze \
  --run-dir results/harness_v3/a100_n5 --thresholds 5 4 3
```

分析仅需采样文件、冻结题集和本地历史轨迹。输出为运行目录下的 `evaluation.md` 和 `evaluation.json`。Pass@k 与 Exec-Maj@k 对均匀 k 子集精确计数，后者要求正确实算簇取得严格过半票。绿灯准确率以绿灯数为分母。绿灯覆盖率与静默翻车率以 88 题为分母。移交命中按两个候选的实算值或拒答证据判定，以全部黄灯为分母。没有对应颜色时，条件比率记为空值。离线帕累托表以专家调用题数和全题准确率为两个维度。

各阈值另导出原回归工具可读的 `thresholds/<票数>of<N>/trace.jsonl`。例如对 4/5 自动交付策略做同题比较：

```bash
.venv/bin/python scripts/data_agent/regression_report.py \
  results/post_training/policy_v2/benchmark/qwen3-8b-sft-v2 \
  results/harness_v3/a100_n5/thresholds/4of5 --catalog results/extended_catalog_v1 \
  --output results/harness_v3/a100_n5/thresholds/4of5/regression_report.md
```
