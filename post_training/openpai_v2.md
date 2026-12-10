# OpenPAI 单卡 A100 的 v2 后训练

使用共享存储中的独立 v2 目录和已挂载的 Qwen3-8B 权重。归档内有 420 题、120 题增量、冻结 88 题、DuckDB、420 条教师轨迹、原 300 条 Base 轨迹、已验证的教师 SFT 和运行代码。逐文件清单在 `payload.sha256`。线上教师采样已完成，GPU 作业只使用挂载的模型权重和本机 vLLM。

## 上传与解包

在可访问共享盘的机器上执行。若通过 SSH 网关传输，将 rsync 目标换成网关上的相同目录。

```bash
set -e
dest=/path/to/veriagent-v2-handoff
mkdir -p "$dest"
rsync -av --checksum results/post_training/a100_handoff_v2/{veriagent-v2.tar.gz,SHA256SUMS} "$dest/"
cd "$dest"
sha256sum -c SHA256SUMS
tar -xzf veriagent-v2.tar.gz
cd veriagent
sha256sum --quiet -c results/post_training/a100_handoff_v2/payload.sha256
```

## OpenPAI 运行命令

在门户选择单卡 A100 80 GB，挂载上述共享盘，在作业命令栏填写下面三行。每次提交都从镜像重新准备所需依赖，产物写回共享盘。环境变量 `QWEN3_MODEL` 指向含分片、索引和 tokenizer 的本地模型目录。

```bash
cd /path/to/veriagent-v2-handoff/veriagent
export QWEN3_MODEL=/path/to/models/Qwen3-8B
bash scripts/data_agent/run_openpai_post_training_v2.sh check prepare_sft train_sft sample_onpolicy merge_dpo train_dpo eval
```

分作业时，每次使用相同的 `cd` 和 `export`，把最后一行的阶段列表换成本次阶段。

| 阶段 | 检查或产物 |
|---|---|
| `check` | 验证包内 SHA-256、题目覆盖、模型分片和上下文配置，打印 GPU 与训练器信息，启动 vLLM 实测 `/v1/models` 公告的 8192 |
| `prepare_sft` | 逐条复核 420 题教师轨迹与已交付的 `train_v2/sft_train.json` |
| `train_sft` | 按验证集 `eval_loss` 选出 `policy_v2/sft_v2_adapter` |
| `sample_onpolicy` | SFT-v2 采全部 420 题，Base 采新增 120 题，均运行 minimal/v2 一轮 |
| `merge_dpo` | 教师原始 prompt 配对学生失败回复，每个正例最多保留一个去重负例，优先 SFT-v2。输出 `train_v2/dpo_train.json`、匹配统计和两侧完整序列长度 |
| `train_dpo` | 策略与冻结参考均从最佳 SFT-v2 adapter 初始化，输出 `policy_v2/dpo_v2_adapter` |
| `eval` | 在同一 8192 窗口对三个模型评测冻结 88 题，各完成一轮，三组 McNemar 的 Markdown 与 JSON 位于 `policy_v2/benchmark/reports/` |

上述路径均相对于 `results/post_training/`。训练 cutoff 为 4096。采样与评测在启动前检查模型支持的长度，在服务就绪后校验实际值。v1 的 OpenPAI 入口在 Base 采样时显式传入 4096，A100 回归入口又把 SFT 的 `cutoff_len` 传给服务，覆盖了 `serve_vllm.sh` 的 8192 默认值。

若镜像已有 GPU 工具，可用 `VLLM_BIN` 和 `LLAMAFACTORY_CLI` 指向其可执行文件。脚本按需安装 vLLM 0.14.1 与 LLaMA-Factory 0.9.5 到本次容器的独立环境，运行时也安装 DuckDB 和 tokenizer 依赖。安装需要镜像内可用的 Python 3、pip 和可达的软件源。已有完整环境可直接调用 `bash scripts/data_agent/run_post_training_v2.sh 阶段名`。
