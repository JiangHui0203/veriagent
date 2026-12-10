# 语义验证器 v2 离线评测

本轮实现对应 [实施计划](semantic_verifier_v2_plan.md)，本地执行与交付已完成，详见[最终评测报告](semantic_verifier_v2_evaluation.md)。它提供可生成的小型数据库、独立 Python/SQL 参考、正确 SQL 改写、可执行错误 SQL，以及两版 verifier 的隔离比较。模型 API 请求预算为 0。

默认 Data Agent 继续调用 v1 的 shadow 入口。候选 v2 位于 `data_agent/tools/sql_semantic_verifier_v2.py`，由新评测器显式选择；它没有被接入自动阻断、重试或修复。

## 安装与快速验证

```bash
python -m venv .venv
.venv/bin/python -m pip install -e '.[dev]'
.venv/bin/python -B -m pytest -c pytest.ini -q -p no:cacheprovider tests
.venv/bin/veriagent-semantic-eval smoke --output /tmp/semantic-smoke
```

输出目录必须是新的目录。smoke 只使用一个开发场景，生成 4 个数据实例，对 6 条 SQL 分别运行两个入口；每个入口检查 24 个组合，并额外测量冷/热缓存。它验证可安装和可运行，不作为独立效果实验。

无需 API key、Olist 原始数据、父目录测试或历史实验目录。worker 禁止联网，并检查导入位置；评测器和 verifier 使用相同的只读数据库设置。

## 完整流程

以下命令使用当前源码中的 v1 默认入口与 v2 候选入口建立一轮新的复跑。原实验的精确源码依据是当时保存的快照和协议；更新过代码后重新 snapshot 会形成新版本。

```bash
# 保存基线源码，随后不再修改该快照。
veriagent-semantic-eval snapshot --output /tmp/semantic-v1

# 只生成数据、执行候选 SQL、交叉验证标签；不运行 verifier。
veriagent-semantic-eval build-catalog --output /tmp/semantic-catalog

# 只查看开发集的 verifier 结果。
veriagent-semantic-eval evaluate \
  --catalog /tmp/semantic-catalog \
  --baseline-source /tmp/semantic-v1/source/veriagent \
  --split dev --output /tmp/semantic-dev

# 完成开发后冻结候选源码、数据、worker、评分程序和配对清单。
veriagent-semantic-eval freeze \
  --catalog /tmp/semantic-catalog \
  --baseline-source /tmp/semantic-v1/source/veriagent \
  --output /tmp/semantic-protocol

# 两版均从冻结快照运行；缺少协议、文件变化或配对缺失会被拒绝。
veriagent-semantic-eval evaluate \
  --catalog /tmp/semantic-catalog \
  --baseline-source /tmp/semantic-v1/source/veriagent \
  --split test --protocol /tmp/semantic-protocol/protocol.json \
  --output /tmp/semantic-test
```

仓库内也可使用 `.venv/bin/python -B scripts/data_agent/run_semantic_evaluation.py` 作为同一入口。既有 `evaluate_sql_semantics.py` 继续用于旧语义回归。

本轮评测完成后，这套题就属于已见材料。后续修改 verifier 并复跑它只能用于回归；新独立结论需要新的场景划分和冻结方案。

## 数据与判分

默认 8 个开发场景、16 个保留场景；每场景 4 个正确 SQL 槽位、2 条单错误 SQL、4 个数据库实例。开发集每版 192 个组合，保留集每版 384 个组合。当前生成器在部分条件下生成重复正确 SQL，实际开发/保留分别有 45/93 条不同 SQL；96 个数据库文件只有 8 种不同内容。共有 8 个构造家族；场景共享生成机制和数据，因此报告按家族聚类，不把 SQL 或数据库变体当成独立的新题。原评分及评测后的去重分析分别保留，详见最终报告。

`semantic_history.py` 保存 49 类已见条件结构的排除清单，不包含真实业务数据或答案。新场景的日期、字面值和指标变化本身不能创造独立条件结构。

Python 参考从原始行执行集合筛选和 Decimal 聚合，与参考 SQL 交叉核对；候选 SQL 由独立评测路径执行。正确标签还附有等价理由，每条错误 SQL 至少有一个合法数据库反例。没有结果时，计数为 0，SUM/AVG 为 NULL；平均值仅包含有支付记录的订单。金额/计数精确比较，均值绝对容差为 `1e-9`。

错误 SQL 在部分实例上可能得到与参考相同的结果；评测分别保留场景级标签和每个实例的结果，不把这种偶合改标为语义正确。有限实例上的一致也不构成普遍等价性证明。

## 候选 v2 的证据与覆盖

候选 v2 对直接列投影、CTE 列改名及必要的内连接等值关系传播订单键证据；保留 v1 的其他规则。错误连接键、OR 条件、可选外连接分支、未使用 CTE、类型转换和算术表达式不能提供这条新增证明。

两种状态分别保存：

- `observed_semantics.coverage.supported_checks_status`：已有规则及新增键证明的结果。
- 顶层 `status`：加入未验证业务条件警告后的总状态。有确定错误时仍为 FAIL；已有规则通过但存在已识别覆盖缺口时为 UNKNOWN。

客户州、支付资格/分期、合格订单的全部支付、消费者资格范围、精确子表数量阈值及显式空集合同等缺口通过 `UNVERIFIED_BUSINESS_CONSTRAINT` 披露。这些警告说明尚未验证，不代表 SQL 一定错误。该提示识别器也是有限语法，未发出警告不能视为任意问题已获完整证明。

降低错误 PASS 但增加 UNKNOWN，属于减少无依据放行；不能自动写成检出率或 Agent 正确率提升。评测同时报告正确 SQL 的 PASS 覆盖及已有规则的结果，揭示这类取舍。

## 产物与复现边界

| 文件 | 内容 |
|---|---|
| catalog 的 `manifest.json`、`cases.json` | 场景来源、模板、SQL、标签、参考、反例与数据库哈希 |
| baseline 的 `baseline.json` 或 `snapshot.json` | 基线实际源码和依赖依据 |
| `protocol.json` | 两版源码、驱动程序、统计方案和全部保留组合 |
| `worker_inputs.json` | 公共接口输入；不含标签、参考答案、参考 SQL或 mutation 字段 |
| `v1_results.json`、`v2_results.json` | 每次检查的错误、警告、证据、冷/热缓存计时和元数据查询数 |
| `evaluation_manifest.json`、`score.json`、`score.md` | 状态、完整配对、来源哈希及分层指标 |

worker 的 ID 仅用于关联返回结果，不传给 verifier。候选 SQL 本身是正常接口输入，参考只由评测器读取。错误诊断是否命中实际缺陷另行计数；无关的 FAIL 不记为有效诊断。

主比较先按场景汇总，再进行 10,000 次家族配对 bootstrap，seed=20261107；报告 95% percentile 区间与实际簇数。主指标是正确 SQL 误报率差，配套指标包括正确 PASS、错误 PASS、漏检、相关诊断、UNKNOWN、异常及检查成本。

原始产物位于 Git 忽略的 `results/`。正常克隆包含生成器、测试和使用说明，不包含历史快照和原实验数据库文件；精确审计需要另外保存该轮产物。跨目录重建应形成新 manifest/协议并记录来源，不能把路径变化后的产物冒充原始字节副本。

CI 配置为 Python 3.10/3.12 的仓库测试、既有恢复 demo 以及新的语义 smoke；远端运行状态与本地验证分别报告。
