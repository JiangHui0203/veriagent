# SQL Semantic Verifier v1 评估

评估日期：2026-10-31（Asia/Shanghai）。本文件记录当前代码的最终评估结果。

[逐条结构化证据与实现哈希](../results/semantic_eval_20261031T052746_159735Z/semantic_verifier_evaluation.json) · [本次原始报告](../results/semantic_eval_20261031T052746_159735Z/semantic_verifier_evaluation.md)。运行产物保留在本机 `results/`，不会随 Git 克隆分发。

模式：Shadow；仅检测，继续原 SQL 执行。评估不调用模型、不更新经验、不修改历史轨迹。

## 1. 检查范围

基于 DuckDB 方言 AST、CTE/子查询列来源、指标机器规则及实际 JOIN 基数：

- 物理表、列、别名与作用域；schema 错误单列，不计作可执行语义错误的核心收益。
- 订单计数粒度、订单级支付均值、金额来源与聚合方式。
- 实际 JOIN 的行数放大；沿订单键关联图追踪分支，识别已按键聚合的安全分支。
- 真实消费者身份列与 customer_id 关联；支持先按身份去重再计数。
- 每个指标各自的状态和购买/签收半开区间；支持显式状态覆盖和条件聚合。
- 子表行数条件误放在唯一订单键分组上的历史错误。

## 2. Gold / mutation / 历史轨迹

| 样本 | 总数 | PASS | FAIL | UNKNOWN | 不同问题与 SQL 组合 |
|---|---:|---:|---:|---:|---:|
| gold | 24 | 24 | 0 | 0 | 24 |
| mutation | 24 | 0 | 24 | 0 | 24 |
| real_correct | 81 | 81 | 0 | 0 | 59 |
| real_semantic_failure | 1 | 0 | 1 | 0 | 1 |
| real_execution_failure | 1 | 0 | 1 | 0 | 1 |

Gold 与 mutation 在评估器中重新执行并对照冻结的独立参考，确认 mutation 是可执行但结果错误。Verifier 接口不接收参考答案，也不执行候选 SQL。

## 3. Mutation 家族检出

| 家族 | 检出 / 总数 |
|---|---:|
| customer_identity | 6 / 6 |
| join_fanout | 6 / 6 |
| payment_grain | 6 / 6 |
| time_scope | 6 / 6 |

## 4. Precision / Recall / False Positive Rate

正例＝语义错误，负例＝正确 SQL。UNKNOWN 单独报告，正例 UNKNOWN 计作漏检。

| 样本来源 | Precision | Recall | False positive rate |
|---|---:|---:|---:|
| synthetic_confusion | 100.0% | 100.0% | 0.0% |
| historical_semantic_confusion | 100.0% | 100.0% | 0.0% |

## 5. 真实 bad case

- without_memory/CJ01_r01（real_semantic_failure）：FAIL；CHILD_ROW_CONDITION_ON_PARENT_GRAIN
- without_memory/CJ03_r01（real_execution_failure）：FAIL；INVALID_COLUMN_OR_ALIAS_REFERENCE

没有生成 SQL 的上游失败等排除记录共 13 条；它们不是 verifier 已检出的 SQL 错误。

## 6. False positive 与漏检

正确 SQL 的 FAIL：0；已知语义正例未检出：0。具体 SQL、期望和观察证据保存在同目录 JSON。


## 7. 明确边界

- 已知题目与历史样本参与了实现和调试；这是回归验证，不是未见过的独立测试。
- 历史重复及等价 SQL 不是独立的新坏例；本轮真实可执行语义坏例只有 1 条。
- 尚未全面检查客户所在州、支付类型/分期资格、重复消费者的条件范围、合格订单的全部支付记录是否计入，以及子表数量阈值是否完全正确。
- 不能证明任意算术、NULL 等价性、UDF、复杂布尔谓词、窗口函数、递归 CTE 或集合运算的业务语义。明确识别的非支持结构返回 UNKNOWN，PASS 也只覆盖已实现规则。
- 自然语言时间/状态仅支持文档列出的语法；SQL 不支持所有等价改写。
- JOIN 基数依赖当前数据库；若某个额外筛选使子表变为唯一，结构风险检查仍可能误报。
- 没有执行拦截、retry、修复或新增模型调用；不以此声称最终回答准确率提升。

支持的时间语法为“购买/实际签收时间从 YYYY-MM-DD（含）到 YYYY-MM-DD（不含）”；状态支持明确的全状态、状态为某值，以及订单数全状态/支付 delivered 的分指标表达。SQL 使用 AST，不用正则抽取 SQL。

## 8. 是否进入 enforcement

本轮不建议进入 enforcement。已知样本上的结果只能作为 v1 回归证据：真实可执行语义坏例数量很少，且实现使用了这些已知样本。应先增加未参与开发的正确等价写法、复杂条件与真实坏例，评估误报与 UNKNOWN 覆盖率。当前实现保持 shadow，不接 Controller、不重试、不修复，也不宣称 Agent 准确率提升。

解析器使用 [SQLGlot 的 AST 与作用域/列限定能力](https://sqlglot.com/)，版本固定于 requirements.txt。

## 交付与接口

| 交付 | 位置 |
|---|---|
| 确定性 SQL Verifier | [sql_semantic_verifier.py](../data_agent/tools/sql_semantic_verifier.py) |
| 机器可读指标规则 | [metric_rules.py](../data_agent/tools/metric_rules.py)，由指标查询结果的 `machine_rules` 字段公开 |
| 单元与集成测试 | [test_sql_semantic_verifier.py](../tests/test_sql_semantic_verifier.py) |
| Shadow Trace 接入 | [minimal_runner.py](../data_agent/runner/minimal_runner.py)，位于 SQL 生成后、安全检查与执行前 |
| 可复跑评估 | [evaluate_sql_semantics.py](../scripts/data_agent/evaluate_sql_semantics.py) 与本报告 |

```python
result = verify_sql_semantics(
    question=question,
    sql=sql,
    resolved_metrics=resolved_metrics,
    schemas=schemas,
    database_path=database_path,
)
# result.status: PASS / FAIL / UNKNOWN
# result.passed: 仅 PASS 为 True
# result.violations / warnings: code, metric_id, expected, observed, severity
# result.observed_semantics: tables, columns, aggregations, joins, group_by, metrics
```

`UNKNOWN` 表示无法完成受支持检查，不应解释为确定的业务错误。`PASS` 也不是任意 SQL 的完整正确性证明。每个风险记录保留机器可读错误码，不生成修复 SQL。

机器规则作为现有可读合同的独立、带版本 companion 保存，避免改变旧题集和记忆快照的合同哈希。指标查询同时返回两者；模型提示明确剔除新增机器字段，保留原输入。Verifier 只使用固定规则，不解析 `critical_rules` 的自然语言。

Trace 新增：

- `sql_semantic_validation_started`：shadow 模式与 SQL 哈希。
- `sql_semantic_validation_completed`：完整结果、`mode=shadow` 和 `enforced=false`。

FAIL 或 UNKNOWN 后仍调用原来的 `execute_sql`；verifier 异常记录为 UNKNOWN 后继续。只读/单语句/禁止写入检查仍由原执行工具负责，未放宽。额外数据库访问只用于 schema 和基数测量，不执行候选 SQL；JOIN 基数缓存以数据库路径、大小、修改时间和关联键为键。

## 复跑

```bash
.venv/bin/python -m pip install -r requirements.txt

.venv/bin/python scripts/data_agent/evaluate_sql_semantics.py \
  --catalog results/challenge_set_20261026T071641_710355Z \
  --run-dir results/challenge_eval_20261026T072815_498927Z \
  --run-dir results/challenge_eval_20261026T074807_799473Z

.venv/bin/python -B -m pytest -c pytest.ini -q -p no:cacheprovider \
  tests/test_sql_semantic_verifier.py

.venv/bin/python -B -m pytest -c pytest.ini -q -p no:cacheprovider \
  tests ../tests --ignore=../tests/test_olist_data_foundation.py
```

本轮新增验证测试 35 项通过，相关完整回归 145 项通过，依赖检查无冲突。测试使用另一套小型数据库验证 JOIN 放大、CTE/别名、粒度等价写法、显式 canceled、时间边界、无关 CTE、非支持结构、独立评估标签及 shadow 失败继续执行。没有通过额外真实模型调用来调整结果。

未运行会重建本机冻结数据库的 `test_olist_data_foundation.py`；本轮不修改数据基础层，原数据库与题集哈希保持不变。
