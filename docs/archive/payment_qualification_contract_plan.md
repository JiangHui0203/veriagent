# 用过 voucher 的订单：整单支付金额验证计划

**截至 2026-11-11，离线验证计划已完成并通过全部预定门槛。** 交付版为 `olist_payment_qualification_v1_1`，比较基线为冻结 v2。第 1–6 节保留开发前的业务定义和验收门槛，第 7 节逐项对照实际产物与完成度。[评测报告](payment_qualification_contract_evaluation.md) · [复跑命令](payment_qualification_runbook.md)

## 业务问题与验收例

**在指定购买期间内，已送达且用过 voucher 的订单，客户一共支付了多少钱？** 这是现有 [Customer Payment Value 指标](../knowledge/metric_definitions.md) 的一种提问。voucher 决定订单是否入选，不改变已入选订单的金额口径。

| 订单 | 支付记录 | 对总额的贡献 |
|---|---|---:|
| A：期间内，已送达 | voucher 10、voucher 10、信用卡 80 | 100 |
| B：期间内，已送达 | 信用卡 50 | 不入选 |

正确结果是 100。只加券款会得到 20；漏掉用券资格会得到 150；把 A 的两条券记录分别连接到全部支付记录再求和会得到 200。如果没有合格订单，本合同约定返回一行、金额为 `NULL`；有合格记录且金额合计为零则返回 0。“券本身支付了多少”是另一个问题，这时不能强套本合同。

v2 [保留集结果](semantic_verifier_v2_evaluation.md)中，支付资格家族的错误检出为 0/16 个 SQL/实例组合。已有案例的参考额为 1,400.00，错误查询返回 300.00。它们是已见回归材料。新实验要检验：候选能否在不同 SQL 写法上指出哪条条件被违反，并对每项条件都可核查的正确查询给出整题 PASS。

## 1. 合同的适用条件与结果

首轮支持一个单指标合同，记作 **Q**。标准问法为：“购买时间从 2020-01-01（含）到 2020-02-01（不含）的已送达订单中，至少有一笔 voucher 支付的订单，全部支付记录合计多少？无合格订单时金额为 NULL。”日期可替换为明确的起止时间；使用 DuckDB 不带时区的 `TIMESTAMP`，不根据运行当天解释“本月”。

| 必须验证的条件 | 可检查的定义 |
|---|---|
| 订单范围 | `orders.order_status = 'delivered'`，且 `start <= order_purchase_timestamp < end`；批准、发货和签收时间不能代替购买时间。 |
| 订单资格 | 同一 `order_id` 至少存在一条 `order_payments.payment_type = 'voucher'` 的记录。一单有多笔券仍只入选一次。 |
| 金额来源与次数 | 对入选订单的**所有支付类型**求和。按 [fixture DDL](../evaluation/semantic_fixtures.py)，订单主键是 `order_id`，支付行主键是 `(order_id, payment_sequential)`，金额是非空 `DECIMAL(18,2)`。按行累加，不按金额去重；A 的两条 10 元记录用不同的序号。 |
| 输出 | 恰好一行一列，列名 `payment_value`；按十进制金额精确比较。无合格行时这一行的值为 `NULL`；有合格记录且总额为零则为 0。零行、缺列和执行失败都不是 `NULL`。 |

先判断**问题是否适用**，再判断 SQL。明确要求“只累计 voucher 支付记录的金额”（**Q券**）属于另一口径，记录本合同未触发，不强制通用 verifier 的最终状态。仍问整单金额、但要求“同一笔 voucher 支付还须至少分三期”（**Q+**），属于部分支持：资格与金额角色清楚，但分期条件未验证。例如只说“用券金额”而未说明是券额还是整单金额，记录适用性未确定，保留 UNKNOWN；不能用 SQL 作者的选法倒推用户意图。问题路由与 SQL 三态分别记录，不增加第四种 SQL 判定。

## 2. 三个开发实例：先固定参考值

下列实例相互独立。未另注的支付分期数均为 1；购买期间取 Q 的示例日期。三个实例都含两条防止日期/状态被忽略的对照订单：**C** 在 2 月 1 日零时购买且已送达，券付 60；**D** 在 1 月 15 日购买但已取消，券付 70。两单均不应入选。

| 实例 | 范围内的数据（除上述对照外） | Q 的参考值 | 区分什么 |
|---|---|---:|---|
| M 混合支付 | A 恰在起点购买，券 10、券 10、卡 80；B 在期间内，仅卡 50。两单均已送达。 | 100.00 | 区分选订单与选支付行、按金额去重、连接倍增。 |
| E 无合格订单 | 仅保留 B；数据库仍有支付和范围外的券记录。 | NULL | 区分空集与 0；也能暴露忘记按当前订单关联的资格判断。 |
| Z 合法零金额 | 在 E 上增加期间内已送达订单 Z1，只有一笔三期 voucher，金额为 0.00。 | 0.00 | 区分“找到一笔零金额支付”与“没有合格订单”。 |

独立参考从原始行按状态、时间筛订单，用集合保存合格订单 ID，再逐条读取支付，以 Decimal 求和，并单独记录是否有输入行。只有资格 ID 去重，金额明细不去重。参考 SQL 与 Python 均须核对结果形状及值；两者不一致时停止建集。每条单错 SQL 至少有一个合法反例；在另一实例上数值碰巧一致，不改变其 SQL 错误标签。

## 3. 从两种正确 SQL 出发

**G1：用关联 EXISTS 选择订单。** 外层的 p 提供金额，子查询的 v 只提供资格：

```sql
SELECT SUM(p.payment_value) AS payment_value
FROM orders AS o
JOIN order_payments AS p ON p.order_id = o.order_id
WHERE o.order_status = 'delivered'
  AND o.order_purchase_timestamp >= TIMESTAMP '2020-01-01'
  AND o.order_purchase_timestamp <  TIMESTAMP '2020-02-01'
  AND EXISTS (
    SELECT 1 FROM order_payments AS v
    WHERE v.order_id = o.order_id AND v.payment_type = 'voucher'
  );
```

**G2：先得到每个合格订单唯一的 ID，再关联全部支付。**

```sql
WITH eligible AS (
  SELECT DISTINCT order_id
  FROM order_payments
  WHERE payment_type = 'voucher'
)
SELECT SUM(p.payment_value) AS payment_value
FROM orders AS o
JOIN eligible AS e ON e.order_id = o.order_id
JOIN order_payments AS p ON p.order_id = o.order_id
WHERE o.order_status = 'delivered'
  AND o.order_purchase_timestamp >= TIMESTAMP '2020-01-01'
  AND o.order_purchase_timestamp <  TIMESTAMP '2020-02-01';
```

只采信从最终输出可追溯的数据流：G1 必须证明 v 与当前订单同键；G2 必须证明 e 对每个订单至多一行，不能只看到 `DISTINCT` 就假定唯一。两者都须证明金额来自未被券条件截短的 p、连接没有复制支付行、顶层标量聚合在空输入上仍输出一行 NULL。未使用的 voucher CTE 不能提供资格证据。当前实例上恰好没有重复，也不能证明连接在合法数据上总是唯一。

## 4. 逐例验收表

下表是开发前公开的验收要求。金额顺序为 **M / E / Z**。“参考”按该行的问题独立计算，“SQL 输出”是这条 SQL 在示例上的预期值。四个诊断名和证据位置在开发前确定，实测状态见第 7 节。

| ID / 问题 | SQL 写法或相对基准的唯一改动 | 参考 | SQL 输出 | 期望判定与必须指出的证据 |
|---|---|---|---|---|
| G1 / Q | 上述关联 EXISTS | 100 / NULL / 0 | 100 / NULL / 0 | 整题 PASS；相关订单键、资格分支 v、金额分支 p、每行一次与空集行为均有证据。 |
| G2 / Q | 上述唯一资格 ID 连接 | 100 / NULL / 0 | 100 / NULL / 0 | 整题 PASS；指出 e 仅投影并去重订单键，以及 e 与 p 如何通过订单关联。 |
| F1 / Q | 在 G1 外层再加 `AND p.payment_type = 'voucher'`；保留原资格判断 | 100 / NULL / 0 | 20 / NULL / 0 | FAIL：`PAYMENT_SUM_SCOPE_NARROWED`；指向限制最终 SUM 输入的 p 谓词，而非合法的 v 谓词。 |
| F2 / Q | G1 仅删除整个 EXISTS 条件 | 100 / NULL / 0 | 150 / 50 / 50 | FAIL：`PAYMENT_QUALIFICATION_MISSING`；列出实际参与结果的订单筛选和连接，证明无券订单未被排除；B 是评测器的反例，不要求验证器知道 B。不能因没识别某种写法便报缺资格。 |
| F3 / Q | G2 仅删除 eligible 中的 DISTINCT | 100 / NULL / 0 | 200 / NULL / 0 | FAIL：`PAYMENT_ROWS_MULTIPLIED`；指向非唯一的 e.order_id 与连接位置，同一支付行能被多笔券重复匹配。 |
| F4 / Q | G1 仅将最终金额换成 `COALESCE(SUM(p.payment_value), 0)` | 100 / NULL / 0 | 100 / 0 / 0 | FAIL：`EMPTY_SUM_FORCED_ZERO`；指向最终聚合外的替换。E 是反例；不能因为 SQL 其他位置出现了 COALESCE 就报错。 |
| U / Q+ | G1 仅在资格子查询内增加 `AND v.payment_installments >= 3`，与额外要求一致 | NULL / NULL / 0 | NULL / NULL / 0 | UNKNOWN；记录未验证的分期资格，其余已验证条件保留。离线数值正确不能代替证明。 |
| N / Q券 | 保留 G1 的时间、状态、订单连接；用外层 `p.payment_type = 'voucher'` 替代 EXISTS，只问券额 | 20 / NULL / 0 | 20 / NULL / 0 | 本合同不适用；不得发出本合同的全单求和诊断。单列路由统计，不要求通用 verifier 返回 UNKNOWN。 |

错误按适用的基准做单一修改，不强行组合成“两种模板 × 四种错误”。例如删除 EXISTS 投影中的 DISTINCT 不会复制外层支付行，不能当作 F3。开发守卫还应覆盖：未关联当前订单的 EXISTS、只在未使用的 CTE 中判断资格、`SUM(DISTINCT p.payment_value)`（M 得 90）均不得获整题 PASS；没有证明冲突时保留 UNKNOWN。若支持范围外的条件与一处冲突同时出现，只有该冲突不依赖未知条件、仍能独立证明时才给 FAIL。

## 5. 实施、冻结与交付

1. **先冻结验收材料。** 建一个独立的合同题集，保留旧题集及其去重规则。同一业务合同可以有不同 SQL 实现。开发使用上表；另行编写不参与实现调试的保留 SQL 和合法数据，至少覆盖表中八行的职责及三种数据配置。保留清单写明每条实际问题、SQL、来源、适用性、形状、逐实例参考、反例、预期状态、允许的诊断码和证据位置。登记文本哈希、结构来源、数据库哈希及数据差异；只换别名、日期、序号或复用文件不能冒充新写法或新数据。候选开发前锁定清单、评分条件和全部组合 ID，不根据 verifier 输出挑题。若没有独立来源，只报告开发回归，不声称保留验证。
2. **仅用开发数据实现候选。** 在独立的候选入口记录每项条件的验证结果、依据的 SQL 片段/作用域与关联键。对适用问题，已证明冲突才给 FAIL，全部条件获证才给整题 PASS，否则给 UNKNOWN；不能靠移除 v2 的覆盖告警获得 PASS。只有评测器执行候选 SQL 和读取参考表。verifier 只接收正常问题、指标、SQL、schema 和允许的元数据，不接收样例 ID、标签、参考值或 mutation 名。
3. **再冻结程序，核实实际运行身份。** 锁定评分器、worker、候选源码与依赖。对照组使用 [上轮协议与证据索引](semantic_verifier_v2_evaluation.md) 所列 `semantic_v2_protocol_20261107T040303_898458Z/candidate/source/veriagent`，不是旧的 `semantic_v2_baseline_*`（那是 v1）。旧协议 SHA256 为 `88dadd869256ab07dcf65d4edb898685d731042a5fe270cf9cb9da254e843261`。验证源码清单后，显式绑定两组的模块、实际加载路径、哈希和不同版本号；v2 模块为 `veriagent.data_agent.tools.sql_semantic_verifier_v2`，预期返回 `olist_semantics_v2_candidate`。新候选的对应值在本阶段写入协议。[现有 worker](../evaluation/semantic_worker.py) 对非 v2 参数默认加载 v1，新驱动必须拒绝未知入口，并逐条核对返回版本；错版、清单变动或缺失配对时停止，不出正式比较。正式运行检查冷/热缓存语义结果一致；异常或不一致单列为评测未通过。
4. **运行保留比较，交付逐例报告。** 两组使用相同冻结输入，保留顶层三态、局部状态、证据和版本。新评分要求“顶层 FAIL **且**诊断码对应 **且**证据指向实际错误分支”；例如 F1 把正确的 v 谓词当成错误，即使错误码相同也不能得分。旧[评分器](../evaluation/semantic_evaluation.py)只检查错误码交集，旧[映射](../evaluation/semantic_reference.py)对若干目标错误的预期码为空；本轮使用独立的评分映射，不回写历史评分。输出原始结果、配对差异、回归报告与离线复跑命令。

## 6. 怎样判定本轮是否通过

- **核心合同**：候选须在冻结清单的每个 G1/G2 组合整题 PASS，在每个 F1–F4 组合给出命中实际缺陷的 FAIL（包括数值碰巧相等的实例）。任一核心 UNKNOWN、正确 SQL 的 FAIL、错误 SQL 的 PASS、错诊或证据缺失均不达标。不能用一条成功样例代替整类通过。
- **边界与分母**：U 必须 UNKNOWN，并指明未覆盖条件；N 必须不触发本合同。两者单列，N 不进入合同三态分母。所有分配的组合均入报告；异常、漏跑、重复 ID 不得记作 UNKNOWN 或剔除重算。冻结 v2 没有新增路由/证据字段时按“未提供”记录，不替它推断。分别报告**一个合同**、问题/SQL 写法数、实际不同的数据、组合数及每类分子/分母；不把组合数当独立业务题数。
- **历史不退化**：在原 v2 的 384 个保留组合上按原 ID 对照。已修正的 48 个等值键误报继续局部通过，256 个正确组合不新增 FAIL；已命中的 72 个错误仍逐例为顶层 FAIL，且保留各自命中原缺陷的诊断，余下 56 个错误不得变成 PASS。旧 UNKNOWN 如有新证据可变为恰当判定；变化须逐例注明，不能用新命中抵消旧退化。这批数据只作回归。
- **决策与运行时边界**：通过只表示这份有限合同及冻结样例达标；未通过时指出未证实的条件并保留结果。默认 v1 shadow 不变，不自动启用 SQL 阻断、修复或模型调用。[现有答案校验器](../data_agent/runner/answer_validation.py)只接受单行数值；若以后接入运行时，需另验“无合格订单”、合法零金额、工具失败三种呈现。

## 7. 计划与实绩核对

| 计划事项 | 实际交付与核对 |
|---|---|
| 冻结业务材料与评分 | 已完成。开发和内部分组各有 3 种问法、8 条 SQL、3 个 DuckDB 实例。参考金额与形状经 Python 和 SQL 核对，四种单错各有合法反例。材料、诊断证据位置和组合 ID 均在候选开发前封存。[原始计划副本](../results/payment_contract_20261111T074059_715603Z/materials/material_source/payment_qualification_contract_plan.md) · [封存清单](../results/payment_contract_20261111T074059_715603Z/materials/seal.json) |
| 实现合同与守卫 | 已完成。候选区分订单资格和支付行范围，检查订单键、金额来源及空集行为。额外分期条件保留 UNKNOWN，只问券额时退出本合同。核对列名时发现首版大小写误放行，修订版按 DuckDB 实际输出的列名精确检查。[候选实现](../data_agent/tools/payment_contract.py) · [补测证据](../results/payment_contract_20261111T074059_715603Z/revision_1_1/supplemental_checks.json) |
| 冻结实现与确认运行身份 | 已完成。基线取自上一轮 v2 候选快照，各组按实际加载路径、源码哈希和逐例版本校验。首版及列名修订版各自冻结，沿用同一份材料与评分。[首版协议](../results/payment_contract_20261111T074059_715603Z/protocol/protocol.json) · [交付版协议](../results/payment_contract_20261111T074059_715603Z/revision_1_1/protocol/protocol.json) |
| 核心、边界与路由 | 已完成。公开开发和内部冻结各 24/24。每套均有 6 个正确组合整题 PASS、12 个错误组合 FAIL 且诊断码和位置命中、3 个分期组合 UNKNOWN、3 个只问券额组合正确退出。后者另计路由。[开发评分](../results/payment_contract_20261111T074059_715603Z/revision_1_1/dev_run/score.json) · [内部评分](../results/payment_contract_20261111T074059_715603Z/revision_1_1/reserved_run/score.json) |
| 历史不退化 | 已完成。384 个原 ID 全部重跑。256 个正确组合无新增 FAIL，其中 48 个等值键案例保留局部 PASS。72 个原有错误诊断逐一保留，其余 56 个错误仍为 UNKNOWN。历史支付资格家族依然检出 0/16。[逐 ID 核对](../results/payment_contract_20261111T074059_715603Z/revision_1_1/history_run/score.json) |
| 交付、测试与审计 | 已完成。229 项回归和另外 6 项隔离运行的数据基础测试通过，其中合同专项测试为 35 项。三组原始输出均可复算，冷/热缓存语义一致，模型 API 调用为 0。[审计汇总](../results/payment_contract_20261111T074059_715603Z/revision_1_1/final_audit.json) · [复跑命令](payment_qualification_runbook.md) |

按本次确认的口径，第二套材料由同一实施方另写，只算**内部冻结回归**。默认运行时使用 **v1 shadow**。本地业务库的订单表与支付表缺少声明主键，标准正确 SQL 在该库仍为 UNKNOWN。[业务库实测及适用范围](payment_qualification_contract_evaluation.md)
