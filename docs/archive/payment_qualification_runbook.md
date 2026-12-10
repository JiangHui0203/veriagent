# 支付资格合同：离线复跑

从仓库根目录使用安装了 `requirements-dev.txt` 的 Python。开发检查只需源码及内置的合成数据，模型 API 预算为 0。现有 Data Agent 默认入口不变。正式的历史比较还需要原实验的三个归档目录；不要用当前工作树冒充旧 v2。

## 生成材料与开发检查

```bash
set -eu
run_root=$(mktemp -d)
py=.venv/bin/python
cli=scripts/data_agent/run_payment_contract.py

material_sha=$("$py" -B "$cli" materials --output "$run_root/materials")
"$py" -B "$cli" develop --materials "$run_root/materials" \
  --material-sha "$material_sha" --output "$run_root/development"
```

`materials` 在空目录中生成六个 DuckDB 文件、两份含逐例参考/反例/证据位置的清单，以及评测材料源码与计划副本。它只运行 SQL 和独立参考，不运行 verifier。`develop` 只对公开的 dev 输入调用候选。两套材料同一作者，另行构造并在候选开发前封存的 reserved 仅作**内部冻结回归**。重建时输出目录、冻结时间与数据库文件哈希可以不同，始终保存本次输出的 seal 哈希。

## 冻结程序、比较与复算

将以下已有证据目录置于同一个归档根目录（这台机器上为仓库的 `results/`）：

- `semantic_v2_protocol_20261107T040303_898458Z/`，包括协议及其 **candidate** 源快照；
- `semantic_v2_catalog_20261107T034450_929564Z/`，包括原 384 组合对应的题集与数据库；
- `semantic_v2_test_20261107/`，包括原始 `score.json`。

```bash
protocol_sha=$("$py" -B "$cli" freeze --materials "$run_root/materials" \
  --material-sha "$material_sha" --archive results --output "$run_root/protocol")
protocol_file="$run_root/protocol/protocol.json"

for split in dev reserved history; do
  "$py" -B "$cli" compare --protocol "$protocol_file" --protocol-sha "$protocol_sha" \
    --split "$split" --output "$run_root/${split}_run"
  "$py" -B "$cli" audit --protocol "$protocol_file" --protocol-sha "$protocol_sha" \
    --split "$split" --output "$run_root/${split}_run"
done
```

`freeze` 校验两次冻结的顺序、材料/评分源码、锚定的旧协议和评分哈希，保存独立候选快照。之后不要变更驱动、依赖或任一份输入。dev 与 reserved 各在两个隔离进程上比较 v2 和候选，冷/热各运行一次。history 使用冻结候选重跑全部历史输入，并按原组合 ID 对照哈希固定的历史评分。独立运行各 split 时使用不同的新输出目录，无需覆盖旧结果。

每个完成的目录包含 `run.json`、各实际运行组的逐例输出和 `score.json`。合同比较的 `pairs` 记录顶层状态、路由、证明和诊断位置，历史评分的 `records` 给出每个 ID 的门槛及结果。若实现未达标，比较仍保存成绩，命令返回非零。可以单独运行相同参数的 `audit` 重算。协议记录绝对路径，原样复核需要本机的归档目录和对应依赖。普通克隆可以重新生成合成材料。

## 复核本次归档

首版与列名修订版各有一份冻结驱动。以下命令从各自的源码快照复算已有结果，材料封存清单及历史基线在两次运行中相同。复核当前交付版时使用 `revision_1_1` 目录。

```bash
py=.venv/bin/python
archive=results/payment_contract_20261111T074059_715603Z

audit_runs() {
  archived_run=$1
  pinned_protocol=$2
  frozen_cli="$archived_run/protocol/candidate/source/veriagent/scripts/data_agent/run_payment_contract.py"
  for split in dev reserved history; do
    "$py" -B "$frozen_cli" audit --protocol "$archived_run/protocol/protocol.json" \
      --protocol-sha "$pinned_protocol" --split "$split" --output "$archived_run/${split}_run" || return 1
  done
}

audit_runs "$archive" 7d4616abd250ce8975390bb145db0f58a07bcb6a564e6bcf23c536977f860ec5
audit_runs "$archive/revision_1_1" 100343f3ab6cd1cb3d799a7684f70da9d9ad207a01db7da0e161a038cf21c4fa
```

## 本地测试

下列命令先复跑 35 项合同专项，再运行包含这些专项在内的 229 项回归。第二条命令还使用本地项目外层的 `../tests`。

```bash
.venv/bin/python -B -m pytest -c pytest.ini -q -p no:cacheprovider \
  tests/test_payment_contract.py tests/test_payment_contract_evaluation.py
.venv/bin/python -B -m pytest -c pytest.ini -q -p no:cacheprovider \
  tests ../tests --ignore=../tests/test_olist_data_foundation.py
```

其余 6 项属于 `../tests/test_olist_data_foundation.py`，会在指定数据目录重建数据库和剖析输出。本次在临时目录按原相对路径放置该文件、`build_olist_duckdb.py`、`profile_olist.py` 和 `olist_common.py`，将输入 CSV 链接到临时数据目录后单独运行该测试文件。
