# 支付资格与整单金额离线验证报告

2026-11-11。这个合同验证一个业务口径：用过 voucher 的订单才入选，入选后每笔支付记录计入总额一次。交付候选为 `olist_payment_qualification_v1_1`。验收包含公开开发、内部冻结回归和历史回归三个部分，模型 API 调用为 0。[验收计划](payment_qualification_contract_plan.md) · [离线复跑说明](payment_qualification_runbook.md)

## 合同验收

每套材料有 3 种问法、8 条 SQL、3 个数据实例，共 24 个组合。两套共涉及 1 个合同、6 个不同问题文本、16 条不同 SQL 和 6 份不同数据。第二套由同一实施方在开发前另写并封存，最终修订版也在这两套材料上复跑。按约定，两套结果均作内部证据。

| 核对项（每套分母） | 公开开发，冻结 v2 → 交付候选 | 内部冻结回归，冻结 v2 → 交付候选 |
|---|---|---|
| 正确 SQL（6） | 6 UNKNOWN → 6 PASS | 3 FAIL、3 UNKNOWN → 6 PASS |
| 错误 SQL 顶层判定（12） | 1 FAIL、11 UNKNOWN → 12 FAIL | 6 FAIL、6 UNKNOWN → 12 FAIL |
| 错误诊断码与实际 SQL 分支都命中（12） | 0/12 → 12/12 | 0/12 → 12/12 |
| 额外要求支付至少分三期（3） | 3 UNKNOWN → 3 UNKNOWN，均说明分期条件未验证 | 同左 |
| 只问券额（3） | v2 未提供路由 → 3 次明确本合同不适用 | 同左 |
| 候选满足该例全部要求 | **24/24** | **24/24** |

每套有 21 个组合进入合同三态统计，“只问券额”的 3 个组合另计路由。每个错误家族各有 3 个组合。两套均没有正确 SQL 被判 FAIL 或错误 SQL 被判 PASS。每套 12 个错误组合中有 6 个恰好算出参考金额，候选仍定位到了违反合同的 SQL 分支。[开发逐例评分](../results/payment_contract_20261111T074059_715603Z/revision_1_1/dev_run/score.json) · [内部冻结逐例评分](../results/payment_contract_20261111T074059_715603Z/revision_1_1/reserved_run/score.json) · [候选诊断与 SQL 位置](../results/payment_contract_20261111T074059_715603Z/revision_1_1/reserved_run/candidate.json)

v2 在公开材料的 1 个、内部材料的 3 个 F3 组合上已经提示连接倍增。表中的 0/12 只计本轮预定的具体诊断码和位置。内部材料中，v2 还把 3 个正确的 G2 判成了连接倍增，对 3 个 F4 也报了同一风险。候选验证了 G2 资格订单键的唯一性，并将 F4 定位到聚合外层的 `COALESCE`。[冻结 v2 的原始输出](../results/payment_contract_20261111T074059_715603Z/revision_1_1/reserved_run/baseline.json)

## 业务实例

| 混合支付实例 | 正确整单总额 | 只累计券款 | 漏掉用券资格 | 同一订单被多笔券重复匹配 |
|---|---:|---:|---:|---:|
| 公开开发 | 100.00 | 20.00 | 150.00 | 200.00 |
| 内部冻结 | 37.80 | 3.33 | 53.99 | 54.40 |

内部案例从支付表出发，将状态条件移至连接，并在一种写法中使用内联 `GROUP BY` 生成唯一订单键。数据包括两个合格订单、同额的不同支付记录、期外用券、未送达和无支付订单。第四种错误在混合实例中仍返回 37.80，在无合格订单的实例中会把应返回的一行 NULL 改成 0。合法零金额实例的参考值则为 0.00。每条单错 SQL 至少有一个可执行反例，Python Decimal 参考与独立 SQL 的形状和值均已核对。[开发材料明细](../results/payment_contract_20261111T074059_715603Z/materials/dev/cases.json) · [内部材料明细](../results/payment_contract_20261111T074059_715603Z/materials/reserved/cases.json)

## 冻结与修订记录

以下时间为 2026-11-11 北京时间。候选在隔离进程中只接收正常问题、SQL、指标及 schema/元数据入口。参考值、标签和预期诊断只供评测器使用。冻结协议固定了依赖、加载路径、源码哈希和每行须返回的版本号。

| 时间 | 可复核的记录 |
|---|---|
| 15:41:01 | 封存两套材料、六个数据库、计划原件、独立参考、判分程序和全部组合 ID。材料 SHA256 为 `84e028db7e06a3bac4abce46fb4bc075c72161c9538e4f914acd2f78f7fb50a6`。[材料清单](../results/payment_contract_20261111T074059_715603Z/materials/seal.json) |
| 17:29:47 | 首版 `olist_payment_qualification_v1` 冻结。对照组从上一轮真实 v2 候选快照加载 `olist_semantics_v2_candidate`。首版在两套材料各 24/24，历史 384 个组合的顶层判定变化为 0。[首版协议](../results/payment_contract_20261111T074059_715603Z/protocol/protocol.json) · [首版审计](../results/payment_contract_20261111T074059_715603Z/final_audit.json) |
| 17:40:22 | 对照合同逐项复核时，从公开 G1 另做列名检查。首版将 `AS Payment_Value` 误判为 PASS，DuckDB 实际返回的列名却与约定不符。修订版改为精确匹配输出列名，并以新版本号和新协议重新冻结。SHA256 为 `100343f3ab6cd1cb3d799a7684f70da9d9ad207a01db7da0e161a038cf21c4fa`。[修订版协议](../results/payment_contract_20261111T074059_715603Z/revision_1_1/protocol/protocol.json) · [列名复核记录](../results/payment_contract_20261111T074059_715603Z/revision_1_1/supplemental_checks.json) |

对 `AS payment_value` 和 `AS "payment_value"`，修订版均给 PASS。对 `AS Payment_Value` 和 `AS "PAYMENT_VALUE"`，修订版均给 UNKNOWN。此次修正来自公开开发样例的输出形状检查。两次运行使用相同的材料、数据库、评分规则与对照组。补测在冻结分母外单列，首版结果保存在原目录。[候选实现](../data_agent/tools/payment_contract.py) · [守卫测试](../tests/test_payment_contract.py)

## 历史回归与审计

修订版重跑上轮 v2 的 384 个组合，按原 ID 与已归档的 v2 结果对照。384 个顶层状态均一致，原错误检出率仍为 72/128。[逐 ID 评分](../results/payment_contract_20261111T074059_715603Z/revision_1_1/history_run/score.json)

| 历史门槛 | 修订版实测 |
|---|---|
| 256 个正确组合无新增 FAIL | 256/256，整题仍均为 UNKNOWN |
| 保留等值订单键修正 | 48/48 继续局部 PASS，均无 `GRAIN_MISMATCH`，这 48 个属于上行的 256 个 |
| 已检出错误的诊断逐例保留 | 72/72 仍为顶层 FAIL，且保留原目标诊断码 |
| 其余错误不误放行 | 56/56 仍为 UNKNOWN |

历史支付资格家族的 16 个错误组合仍全部 UNKNOWN。该家族的两种问题分别得到“适用性未确定”和“本合同不适用”。这解释了新合同两套样例达标时，旧题集上的检出数仍为 0/16。[历史原始结果](../results/payment_contract_20261111T074059_715603Z/revision_1_1/history_run/candidate.json)

三组成绩均从原始输出复算通过。全部分配 ID 齐全，每条冷/热缓存语义一致。修订前后三份评分文件的哈希分别相同，程序版本及原始输出分开保存。229 项本地回归通过，其中包含 35 项合同专项测试。另有 6 项数据基础测试在临时目录重建数据库、生成剖析结果并通过，合计 235 项。远端 CI 未运行。[最终审计](../results/payment_contract_20261111T074059_715603Z/revision_1_1/final_audit.json) · [运行与复核命令](payment_qualification_runbook.md)

## 本地业务库适用条件

候选识别明确的时间、状态和金额问法，以及关联 EXISTS 和唯一资格键连接两种路径，并要求数据库声明订单和支付行的键及相应列类型。对本地 `datasets/olistbr/ecommerce.duckdb` 的只读检查显示，`orders` 和 `order_payments` 都没有声明主键。标准正确 SQL 在该库返回 UNKNOWN，原因为 `unproved order or payment identity`。[本地实测记录](../results/payment_contract_20261111T074059_715603Z/revision_1_1/supplemental_checks.json)

默认运行时继续使用 **v1 shadow**。这次验收评估上述离线合同。独立外部题集、端到端 Agent 正确率，以及运行时对 NULL、合法零值和工具失败的呈现均未测试。原始运行文件保存在本机 Git 忽略的 `results/payment_contract_20261111T074059_715603Z/`。
