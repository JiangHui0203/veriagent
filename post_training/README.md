# Olist 后训练数据构建

在 VeriAgent 项目根目录运行。两个模式都会校验 88 道冻结题及其参考 SQL 的文件摘要，并记录按题号、题面 N-gram 和 SQL 模板命中的过滤数量。加上 `--dry-run` 可以执行相同的筛选和 DuckDB 校验，只在终端打印统计。

## 生成训练题

```bash
.venv/bin/python -m post_training.build_dataset --mode template_synth \
  --num-samples 30 --seed 42 --output-dir results/post_training/catalog
```

`--database` 默认为本地 Olist DuckDB。脚本从库中读取下单日期边界、州和英文类目。不可回答题按总数的 20% 四舍五入，其余题覆盖时间窗口、粒度陷阱和干扰项。每道可回答题的 SQL 都须在只读执行器中产生一行非空数值。题面写入 `tasks.jsonl`，参考 SQL、数值和拒答依据写入 `references.json`。

正式 300 题中有 40 道配送时长题和 40 道自然日题。时长题在已签收订单上，以非负的下单至送达耗时的 P25、P50、P75、P90 选整天阈值。自然日题统计实际送达日期晚于承诺日期的去重买家。每道新题均在相同州、下单窗口和状态下复算移除时间条件后的答案，自然日题还复算直接比较时间戳的答案。每个对照结果都须与金标有差异。对照 SQL 和结果保存在参考文件，不进入 Agent 输入。

要复现正式题库，可向新目录执行下面的命令。旧版归档提供原始顺序、题号和参考值。生成器保留其余 220 个位置的原题，逐一校验数据库结果与防泄漏条件。

```bash
.venv/bin/python -m post_training.build_dataset --mode template_synth --seed 42 --num-samples 300 \
  --revise-catalog results/post_training/catalog_300_approval_v1 \
  --output-dir results/post_training/catalog_300_replay
```

## 从重复采样导出 SFT 和 DPO

已有训练题轨迹时可直接运行导出命令。要采集新轨迹，可使用现有 runner，按本地配置选择模型。下面的采样示例使用配置中的 `local-vllm` 端点。

```bash
.venv/bin/python scripts/data_agent/benchmark_runner.py \
  --catalog results/post_training/catalog --models local-vllm --repeats 3 \
  --agent-mode minimal --profile v2 \
  --output-root results/post_training/benchmark

.venv/bin/python -m post_training.build_dataset --mode format_from_traces \
  --trace-format agent_stage --catalog results/post_training/catalog --traces results/post_training/benchmark \
  --output-dir results/post_training/train
```

`--traces` 接受一个或多个模型级 `trace.jsonl`、模型目录或 benchmark 输出根目录。`--num-samples` 在此模式中限制题数，并保留选中题目的各次采样。

可回答的正例需通过 runner 评分、最终状态和语义检查。导出器只读重跑 SQL，与轨迹中已评分的数值逐列核对。传入 `--catalog` 还会核对数据库摘要、训练题面、可回答性和独立参考结果。不可回答的正例需有显式拒答状态及实际拒答文本。

新的 `minimal/v2` 轨迹在 `stage_calls` 中逐次保留阶段名、API 请求的有序 messages、原始助手 content 和校验结果，包括 JSON 修复重试。SFT 使用通过轨迹的实际阶段请求及符合该阶段 schema 的原始 JSON 回复，保留 system、指标、schema 和该次工具观测。SQL 正例取通过复验的最终 SQL，最终答复的 key_values 须与该次 SQL 结果一致。无模型调用的拒答产生零条样本。SFT 使用 `mask_history: true`，修复重试中的旧回复只作上下文。JSON 及工具观测按推理时的消息角色保留，空思考块由 Qwen3 模板生成。

DPO 配对时将消息内的项目绝对路径映射为项目相对路径。新轨迹记录采样机的项目根目录，旧轨迹可从指标合约的路径识别根目录。教师与学生可使用不同的部署目录。除项目路径外，题号、阶段、消息角色、次序与文本均须一致，包括指标、schema 和 SQL 结果。跨目录配对写入共同的相对路径前缀，两侧原本逐字一致时保留原始前缀。SFT 始终保留实际输入。

过度拒答只归因到做出拒答的分析，错误 SQL 只归因到对应的 SQL 阶段，网络失败跳过。格式错误的实际回复仅可作为原请求的 DPO rejected。成功修复的回复在重试的完整上下文上训练，原失败回复所在的历史轮由 SFT 的 `mask_history` 屏蔽。只有另一次调用在相同输入上答对时才能组成偏好对。

`--trace-format agent_stage` 要求所有输入都有新版阶段记录。`auto` 可兼容历史单轮格式，也会识别模型目录中标明 minimal/v2 但缺少原文的旧试采，提示重采。显式 `legacy` 可复现旧格式。正式阶段训练使用上面示例中的 `agent_stage`。

输出目录须为新目录或空目录。`filter_stats.json` 保存构建统计。在 LLaMA-Factory 中将 `dataset_dir` 设为导出目录，SFT 使用 `dataset: sft_train`，DPO 使用 `dataset: dpo_train`。两个 JSON 数据文件及配套的 `dataset_info.json` 一同生成。[LLaMA-Factory 数据格式说明](https://llamafactory.readthedocs.io/en/latest/getting_started/data_preparation.html)

## OpenPAI A100 作业

本次交付使用自定义 GPU 容器镜像，作业挂载可写的共享目录，分配一张 A100 80 GB。在 OpenPAI 的任务命令中填写以下两行。

```bash
cd /path/to/veriagent
bash scripts/data_agent/run_openpai_post_training.sh all
```

`check` 在项目的 `.venv` 中验证 300 道训练题、300 条教师轨迹、冻结 88 题、A100 配置和已挂载的 Qwen3-8B 权重。镜像的系统 Python 3.10 可运行这一阶段。模型默认路径通过 `QWEN3_MODEL` 指定（如 `/path/to/models/Qwen3-8B`）。

`all` 依次执行基模采样、合并、SFT、DPO 和冻结集回归。也可以分别传 `sample`、`merge`、`train`。`setup-gpu` 单独准备 GPU 工具。有现成环境时可设置 `VLLM_BIN` 和 `LLAMAFACTORY_CLI`。首次缺少工具时，入口从软件源安装独立的 Python 3.11、vLLM 0.14.1 和 LLaMA-Factory 0.9.5 环境，默认保存在项目共享目录的 `.openpai-tools` 下。这一步需要访问 Python 发行版、Python 包和 PyTorch 软件源。已完成的环境可供同镜像、同挂载路径的后续作业复用。[vLLM 安装说明](https://docs.vllm.ai/en/v0.14.1/getting_started/installation/gpu/) · [LLaMA-Factory 版本要求](https://github.com/hiyouga/LlamaFactory/blob/v0.9.5/pyproject.toml)

学生轨迹、最终训练数据和回归分别保存在共享项目的 `results/post_training/qwen3_base_300_a100`、`results/post_training/train` 和 `results/post_training/runs`。

## 4090 与 A100 上的一键训练、部署和回归

本轮正式教师轨迹位于 `results/post_training/teacher_300/deepseek-v4-flash/trace.jsonl`，同目录的 `attempts` 保存各题评分和逐请求用量。采集器 `post_training.sample_teacher` 使用 benchmark runner 的评分入口，每题一轮，仅对可归因于网络中断的失败题补采一次。题库与教师轨迹通过 catalog ID 及全部 300 个题号关联。

在 A100 80 GB 服务器的项目根目录，按顺序执行以下命令。`sample` 以 4096 上下文启动本机 vLLM 并采集同一批 300 题。`merge` 从真实阶段和相同输入前缀生成 `results/post_training/train`。`train` 使用 A100 原生 BF16、4096 的 SFT 和 DPO 配置，并在冻结 88 题上跑三模型回归。训练目录须有至少一对有效偏好数据。

```bash
export CUDA_VISIBLE_DEVICES=0
bash scripts/data_agent/gpu_base_and_merge.sh check
bash scripts/data_agent/gpu_base_and_merge.sh sample
bash scripts/data_agent/gpu_base_and_merge.sh merge
bash scripts/data_agent/gpu_base_and_merge.sh train
```

在 GPU 节点准备可运行的 LLaMA-Factory、CUDA PyTorch 和支持 `vllm serve --default-chat-template-kwargs` 的 vLLM。4090 配置使用 bitsandbytes 加载 4-bit 底模。项目脚本及评测使用根目录的 `.venv/bin/python`。训练和推理工具可以位于不同的虚拟环境，分别通过 `LLAMAFACTORY_CLI`、`VLLM_BIN` 指定可执行文件的绝对路径，也可以将它们加入 `PATH`。[LLaMA-Factory 安装说明](https://llamafactory.readthedocs.io/en/latest/getting_started/installation.html) · [vLLM 服务参数](https://docs.vllm.ai/en/stable/cli/serve/)

将正式训练数据导出到 `results/post_training/train` 后，在项目根目录运行。默认使用 `4090` 配置。

```bash
scripts/data_agent/run_post_training.sh --gpus 0
```

A100 80 GB 使用原生 BF16 LoRA。SFT 和 DPO 的序列上限均为 4096 tokens，每卡微批量为 2，梯度累积 4 步。DPO 的策略模型和参考模型均加载 SFT Adapter。

```bash
scripts/data_agent/run_post_training.sh --profile a100 --gpus 0
```

双卡使用 `--gpus 0,1`。双卡训练使用 DDP，每张卡各自加载模型。两种配置每次完整梯度更新的有效批量均为单卡 8、双卡 16，DPO 按偏好对计。训练结束后，服务只使用所选的第一张卡。`--model` 可指定本地 Qwen3-8B 权重目录，默认使用 `Qwen/Qwen3-8B`。可用已有的小规模导出文件在 CPU 上核对配置和执行计划。

```bash
scripts/data_agent/run_post_training.sh --dry-run --gpus 0,1 \
  --dataset-dir results/post_training/smoke/dataset --limit 1
```

- 4090 的 SFT 采用 4-bit NF4 底模、BF16 计算和梯度检查点，序列上限为 4096。DPO 从 SFT Adapter 初始化策略模型，并加载同一个 Adapter 的冻结副本计算参考概率。DPO 每次需要同时处理 chosen 和 rejected，4090 配置将每条序列截到 1024 tokens，给单卡 24 GB 留出空间。模板和导出器使用同一份 ShareGPT 字段映射，注册文件位于 `configs/post_training/dataset_info.json`。[LLaMA-Factory 参考模型实现](https://github.com/hiyouga/LLaMA-Factory/blob/main/src/llamafactory/train/trainer_utils.py)
- 脚本在 `results/post_training/runs/<运行时间>/` 保存实际使用的 YAML、`sft_adapter/`、`dpo_adapter/` 和 `vllm.log`。`--run-dir` 可指定新的运行目录。同一 vLLM 服务提供 `qwen3-8b-base`、`qwen3-8b-sft`、`qwen3-8b-dpo`。三者均在 `/v1/models` 就绪后，脚本调用原有 runner 在冻结 88 题上依次评测，并在结束时关闭本次启动的服务。`--port` 会同步更新服务和本次评测配置。[vLLM LoRA 服务说明](https://docs.vllm.ai/en/stable/features/lora/)
- 回归结果位于运行目录的 `benchmark/leaderboard.md`、`benchmark/benchmark_summary.json` 和每个模型的 `trace.jsonl`。`--limit 1` 可用于单题冒烟，`--repeats` 可指定重复次数。
- 评测完成后，`benchmark/qwen3-8b-sft/` 保存 Base → SFT 对比，`benchmark/qwen3-8b-dpo/` 保存 SFT → DPO 对比。两处的 `regression_report.md` 和 `regression_summary.json` 都包含配对数、Fixed、Regressed、双侧精确 McNemar p 值及其在 0.05 水平下的结论。同题多轮可能相关，样本级检验以各对之间独立为前提。[精确条件 McNemar 检验](https://pmc.ncbi.nlm.nih.gov/articles/PMC3716987/)
- 多轮运行时，模型汇总的 `overall.sampling_at_k` 给出各个 k 的纳入题数、Pass@k 与 Maj@k。每题从 n 次结果中不放回抽取 k 次，Pass@k 为至少一次通过的概率，Maj@k 为端到端判定严格过半通过的概率（平票计 0）。每个 k 仅对 n ≥ k 的题等权平均，单轮汇总沿用原有字段。[Codex 论文，§2.1](https://arxiv.org/pdf/2107.03374)

需要单独部署时，以下命令可在同一端口注册底模和两个已训练的 Adapter。示例假设训练时指定了 `--run-dir results/post_training/runs/qwen3-exp01`。

```bash
run=results/post_training/runs/qwen3-exp01
scripts/data_agent/serve_vllm.sh --model Qwen/Qwen3-8B --port 8000 \
  --adapter "qwen3-8b-sft=$run/sft_adapter" \
  --adapter "qwen3-8b-dpo=$run/dpo_adapter"
```

## A100 v2 增量与 on-policy DPO

420 题的前 300 条沿用原题面、顺序和金标。增量与独立只读校验结果位于 `results/post_training/catalog_v2/{increment,validation.json}`。教师仅采增量，`post_training.artifacts_v2` 核对两个来源的逐题身份后合并。

```bash
.venv/bin/python -m post_training.build_dataset --mode format_from_traces --trace-format agent_stage \
  --catalog results/post_training/catalog_300 --sft-sources teacher --dry-run \
  --source-trace teacher results/post_training/teacher_300/deepseek-v4-flash/trace.jsonl \
  --source-trace base results/post_training/qwen3_base_300_a100/qwen3-8b-base/trace.jsonl
```

`--source-trace onpolicy PATH` 可追加 SFT-v2 的采样。DPO 的 prompt 始终使用教师原始消息。统计中 `literal` 表示原始消息逐字相同，`path_only` 只需归一化项目路径，`order_normalized` 还需要调整表摘要或指标列表的排列。`--max-negatives` 默认每个正例上限为 1，优先 on-policy。进入修复前的初始 SQL 需能对回执行诊断并复现失败。多周期教师轨迹仅因衍生列名触发末答校验时，导出器可单独保留经题面列名、教师执行结果与独立金标 SQL 双重复算的 SQL 阶段。

训练配置将验证集设为 10%，按每轮 `eval_loss` 选最佳 adapter。OpenPAI 的 `check`、采样、回归均使用 8192 服务窗口。上传、分步作业及结果路径见[单卡 A100 v2 运行说明](openpai_v2.md)。
