# Schema Recovery v0：实施与评估结果

更新：2026-11-07（Asia/Shanghai）。对应 [实施计划](schema_recovery_v0_plan.md) 与 [使用说明](schema_recovery_v0.md)。

本轮已完成受限表选择恢复实现、冻结实验和本地可复现交付。完整保留测试运行了 216 次，三组正确完成数分别为 71/72、72/72、72/72；没有出现目标 `INVALID_TABLE` 错误，因此**无法识别具体诊断相对于普通重试的增量收益**。恢复默认继续为 `off`，语义验证器继续为 shadow。

工程验收完成不等于研究假设成立。本轮不据此默认启用恢复，也不将偶发 SQL 执行失败扩展为新的自动修复路径。

## 1. 实验范围与冻结条件

开发集 12 题，每组重复 2 次；保留测试 24 题、24 个场景簇，每组重复 3 次。划分按业务条件组合进行，排除 22 个历史条件簇；日期、州值或措辞变化本身不构成独立场景。参考数值经过独立 SQL 与 Python 交叉核对。

三组共用表目录 grounding、初始提示、数据库、指标合同、答案校验和 shadow verifier。经验记忆关闭；执行顺序按预先固定的场景轮换。A=`off`，B=`generic_retry`，C=`diagnostic_repair`。

| 配置 | 冻结值 |
|---|---|
| 模型 | `deepseek-v4-flash`，`thinking=disabled` |
| 生成参数 | temperature=0，max_tokens=1024，单请求超时 90 秒 |
| 请求预算 | 单任务最多 7 次；表选择恢复最多 1 次；测试最多 1,512 次 |
| JSON repair | 正常阶段开启；表选择恢复请求关闭 |
| 评分与区间 | 每题通过率差；按场景簇配对 bootstrap 10,000 次，seed=20261106，95% percentile 区间 |
| 冻结协议时间 | 2026-11-07 00:01:07 +08:00，在原首次保留测试调用之前 |
| 完整重跑时间 | 2026-11-07 01:57:32 至 02:15:08 +08:00 |

本轮完成的是同一冻结保留测试的完整重跑。原轮外部中断后的处理见第 5 节；没有把重跑包装成另一批首次独立样本，也没有根据已见结果改提示、题目、策略或评分。

## 2. 完整端到端结果

| 条件 | 正确完成 | 错误答案放行 | 恢复机会 / 实际恢复请求 | 总请求 | 服务商报告 Token |
|---|---:|---:|---:|---:|---:|
| A：off | 71/72（98.61%） | 0 | 0 / 0 | 215 | 184,650 |
| B：generic_retry | 72/72（100%） | 0 | 0 / 0 | 216 | 185,359 |
| C：diagnostic_repair | 72/72（100%） | 0 | 0 / 0 | 216 | 184,845 |

总计 216/216 个任务运行、647 次请求、554,854 Token；未报告用量的请求数为 0。错误答案放行依据冻结参考与数值评分判定，不表示已经证明所有 SQL 在任意数据上都语义正确。

唯一失败为 A 组 `SR_JO06_r02`：SQL 在 `eligible_orders` 中引用了当前作用域不存在的 `oi.order_item_id`，DuckDB 返回 `SQL_EXECUTION_ERROR`。该任务没有触发表选择恢复。所有其他运行均正确完成；三次重复全部通过的题数为 A 组 23/24，B/C 各 24/24。

| 比较 | 每题平均差（百分点） | 95% 配对区间（百分点） | 解释 |
|---|---:|---:|---|
| C−B，主比较 | 0.00 | [0.00, 0.00] | 两组全部通过且没有恢复机会，无法评估诊断增量 |
| C−A，次比较 | +1.39 | [0.00, +4.17] | 差异来自一次非目标 SQL 错误，不能归因于恢复 |

C−B 的退化区间不构成等效性证明。重复请求即使 temperature=0 也不能视为必然产生相同远程输出；在没有任何实际恢复的情况下，不将组间数值和成本波动解释成恢复效果。本轮也没有独立的无 grounding 对照，不能从零次非法表错误推算 grounding 的因果收益。

| 条件 | 每次正确完成请求数 | 每次正确完成 Token | 总任务耗时 / 正确完成数（秒） | 单任务耗时 p50 / p95（秒） |
|---|---:|---:|---:|---:|
| A | 3.028 | 2,600.70 | 4.909 | 4.815 / 5.787 |
| B | 3.000 | 2,574.43 | 4.911 | 4.872 / 5.765 |
| C | 3.000 | 2,567.29 | 4.854 | 4.767 / 5.739 |

成本包含失败任务消耗；耗时来自该次运行，受本机与远端服务影响。Token 为服务商报告用量，不是费用账单；本节总量不包含开发、历史重放或中断轮次。

## 3. 开发与冻结失败重放

开发实验 72/72 次完成，A/B/C 分别正确完成 23/24、24/24、24/24，均无目标恢复机会、无错误答案放行。三组请求数分别为 71、72、72，Token 分别为 60,285、61,062、61,296；A 组一次失败为 SQL 执行错误。开发结果不计入保留测试成绩。

历史重放使用 5 道旧题的 7 个真实失败前缀，来源明确标为 `historical`。它们是已知开发/回归材料；产物中的 `split=test` 指旧题集划分，不代表本轮新增独立自然错误。

| 条件 | schema 修复成功 | 最终正确完成 | 分支新增请求 | 分支 Token | 后续 SQL 执行失败 |
|---|---:|---:|---:|---:|---:|
| A | 未尝试 | 0/7 | 0 | 0 | 0 |
| B | 7/7 | 6/7 | 20 | 16,341 | 1 |
| C | 7/7 | 5/7 | 19 | 16,466 | 2 |

两种重试都能修复这些已知非法表选择，但合法表选择不保证后续 SQL 正确。按题等权计算，C−B 为 −10.00 个百分点，95% 区间 [−30.00, 0.00]；5 道题的前缀数量不等，因此该数值不同于直接比较 5/7 与 6/7。小规模历史材料不支持诊断优于普通重试的结论。

共享前缀为 7 次请求、3,063 Token。将其加回每组，虚拟完整成本为 A 组 7 次/3,063 Token、B 组 27 次/19,404 Token、C 组 26 次/19,529 Token；这些不等于此次重放实际新增的服务商请求。

完整新测试结束后，已按冻结规则提取 A 组全部自然 `INVALID_TABLE` 失败：**0 个前缀、0 次重放请求**。自然错误重放流程已完成，结果为“无观察、不可估计”，不能将 0/0 写成 100% 修复成功。

## 4. Shadow verifier 的附带观察

216 次 SQL 语义检查共 206 次 PASS、10 次 FAIL、0 次 UNKNOWN。全部保持 shadow，没有阻断或触发恢复。

- 9 次 `GRAIN_MISMATCH` 集中于 `SR_TI05`，即同一题的三组 × 三次重复，只有两种 SQL 文本变体。数值评分均正确，代码复核也确认：`multi_payment_orders` 先与已筛选订单连接，再按 `order_id` 分组；最终 `COUNT(DISTINCT mpo.order_id)` 正确计算符合条件的订单数。verifier 的来源检查未沿等值连接认可支付表订单键与订单主键的等价关系，产生了重复误报。
- 另 1 次 `INVALID_COLUMN_OR_ALIAS_REFERENCE` 为 `off/SR_JO06_r02`，对应上文真实的 SQL 别名错误与执行失败。

这提供了一个具体的正确 SQL 等价写法回归案例，不能把 9 次重复算成 9 个独立缺陷，也不据此估计通用误报率。本轮仅保存 [复核记录](../results/schema_recovery_completion_20261106T175633_984301Z/semantic_shadow_review.json)，没有用保留测试结果修改冻结 verifier。后续应在独立冻结的正确 SQL 等价写法与反例上验证后，再决定是否启用任何语义阻断或修复。

## 5. 中断、重跑与轨迹审计

原 `results/schema_recovery_test_20261106/` 在 111 个任务终态后外部中断，另留 1 条未完成轨迹。原 manifest 原样备份为 `evaluation_manifest.interrupted_original.json`，保留 112 条轨迹哈希及 [中断审计](../results/schema_recovery_test_20261106/interruption_audit.json)，状态从残留的 RUNNING 更正为 ABORTED。已记录完成事件对应至少 332 次请求尝试；最后一个待响应请求的实际消耗未知，不能给出准确账单。

该轮没有生成正式比较成绩，也没有挑选部分结果与新轮拼接。完整重跑的运行实现、生成配置、题目、场景划分、参考、执行分配、统计方法与预算均保持原冻结版本。另一个无 `_network` 后缀的尝试因沙箱拒绝联网而中断，保留了 1 次失败请求尝试，同样不计入正式比较。

[最终实验审计](../results/schema_recovery_completion_20261106T175633_984301Z/final_audit.json) 已通过：

- 24 题 × 3 次重复 × 3 组全部存在，216 条完整轨迹及 216 份摘要与 manifest 哈希一致。
- 每次运行只有一个终态，事件编号连续、step 单调；记忆关闭，语义强制执行关闭。
- 同一道题跨条件及重复的初始提示哈希相同；analysis 216 次、SQL 216 次、final answer 215 次，合计 647 次请求；恢复请求为 0。
- 当前运行实现、题集和数据库与冻结协议相符；没有通过放宽限制制造恢复机会。

## 6. 可复现交付与验收边界

本机相关回归在前序核查中为 167 项通过，排除了会重建冻结数据库的数据基础测试。本轮没有改动被冻结的运行代码；重新验证了独立安装的 wheel：将测试复制到没有项目源码、私有数据和 `.env` 的临时目录，使用独立 Python 3.12 环境的 `-I` 模式运行，**113 项测试通过（56.33 秒），5 个离线 demo 场景均符合预期**。

wheel 中每个冻结运行文件均与正式协议匹配，安装包不包含真实数据、凭据、历史结果和经验库。检查记录见 [独立安装验证](../results/schema_recovery_completion_20261106T175633_984301Z/portable_validation.json)。安装命令、可生成 fixture 与完整 demo 入口见 [使用说明](schema_recovery_v0.md)，可直接阅读的轨迹见 [离线示例](examples/README.md)。

GitHub Actions 已配置 Python 3.10/3.12 的安装、测试及 demo；**尚未推送，远端 CI 未运行**。本地结果不能替代该远端状态。当前交付仍在工作树中；完成的是 M0–M4 和 M5 的本地交付验收。

## 7. 证据索引与决定

下列原始实验文件保存在本机被 Git 忽略的 `results/` 中，不随普通克隆分发。报告和离线示例属于仓库文档；真实模型复核还需要保留本地原始轨迹与数据库。

| 证据 | 入口 |
|---|---|
| 起点与工作树快照 | [baseline.json](../results/recovery_baseline_20261106T084853_640555Z/baseline.json) |
| 冻结题集 | [manifest.json](../results/recovery_catalog_20261106T085801_941269Z/manifest.json) |
| 首次调用前冻结协议 | [protocol.json](../results/schema_recovery_protocol_20261106T160107_659021Z/protocol.json) |
| 开发成绩 | [recovery_score.json](../results/schema_recovery_evaluate_20261106T125751_493813Z/recovery_score.json) |
| 历史失败重放 | [recovery_score.json](../results/schema_recovery_replay_20261106T160010_577186Z/recovery_score.json) |
| 完整测试 | [manifest](../results/schema_recovery_test_20261106T175633_984301Z_network/evaluation_manifest.json)、[成绩](../results/schema_recovery_test_20261106T175633_984301Z_network/recovery_score.json) |
| 自然失败提取与空重放 | [manifest](../results/schema_recovery_natural_replay_20261106T175633_984301Z_network/evaluation_manifest.json)、[成绩](../results/schema_recovery_natural_replay_20261106T175633_984301Z_network/recovery_score.json) |
| 本轮交付清单 | [completion_manifest.json](../results/schema_recovery_completion_20261106T175633_984301Z/completion_manifest.json) |

关键 SHA-256：

```text
implementation  de36b5d0fffc7bbcd3ff14332c7ef5048fd94b0b6e1c749891fa8093a6c5ea3a
protocol        87357656263facde141104f5b4ce3a12f6e7bdaabff3c652d995be226d6f1479
database        61740cfe97c8e1331b62d1804e36e811e1a5f38bfe4d8356f1a3eb429ae9227b
test_manifest   46a2c150443d4a148b937bba977838d5c339ba88915597e8e0e3537d9546eb13
test_score      18c0ed35b82b4c91023366799d0c68cdbcde65d81dc6c2ff0df1011d83f6acc9
wheel           378ec3816f111c0064fca4b92ab23c96d1f8f7864708e99d984ea6afd9be686b
```

本轮决定：保留 grounding 与显式恢复实验开关，默认恢复关闭、verifier 为 shadow；不将这批题继续用于调参后声称独立收益。下一阶段优先验证等价正确 SQL 的误报边界，再评估是否值得定义范围明确的 SQL 修复实验。该后续研究需要新的冻结方案，不属于本轮已完成测试的追加调优。

本结论限于 Olist、手工条件组合、已有单行指标合同和本次模型服务；同名远端模型别名不能保证服务端权重固定，零次错误放行也不能证明未来风险为零。
