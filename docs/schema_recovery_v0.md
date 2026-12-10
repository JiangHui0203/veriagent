# Schema Recovery v0

实现日期：2026-11-06（Asia/Shanghai）。本功能对应 [实施计划](schema_recovery_v0_plan.md)。

## 使用与边界

Data Agent 的分析提示现在包含实际存在且允许访问的业务表目录。候选表依然由确定性 schema 检查验证；额外问题条件需要的合法表可以保留。

Runner 新增三种恢复策略：

- off：默认设置，非法表引用导致任务失败。
- generic_retry：在首次非法表引用后，要求模型重新选择表。
- diagnostic_repair：同样重新选择表，同时提供具体错误码、非法引用和目录证据。

两种恢复共用原问题、指标合同、目录和原候选。恢复只能返回表选择及简短说明，不能修改指标或输出 SQL。新的表选择通过 schema 检查后，继续正常 SQL 与最终回答流程。每种策略都使用同样的只读 SQL 和数值一致性检查，语义验证器继续保持 shadow。

恢复最多一个实际模型请求，关闭该请求内部的 JSON repair；正常阶段维持相同的 JSON repair 策略。默认每次任务最多 7 个请求，失败请求也计数。恢复成功后的 SQL 和回答调用计入总成本，不声称端到端只增加一次调用。

数据库/合同配置问题、不支持指标、SQL 执行错误、语义 UNKNOWN/FAIL 都不触发表选择修复。恢复始终沿同一个 writer 追加轨迹，并保留错误产生阶段、检测阶段、修复次数、累计请求数和最终状态。已有运行目录不能被覆盖。

生产 HTTP 预算由 LLMClient 在请求发出前执行；恢复策略要求这个预算感知客户端。离线演示通过脚本化 transport 使用同一请求与校验路径。

## 无 API、无私有数据的演示

从仓库目录运行：

~~~bash
python -m venv .venv
.venv/bin/python -m pip install -e '.[dev]'
.venv/bin/python -B -m pytest -c pytest.ini -q -p no:cacheprovider tests
.venv/bin/veriagent-recovery-demo --output /tmp/veriagent-recovery-demo
~~~

输出目录必须是新的目录。演示自动创建小型 DuckDB，运行正常回答、普通重试、诊断修复、修复失败、数据缺口停止五种情况；输出 demo_report.json 和各案例轨迹。预期状态分别为 SUCCESS、SUCCESS、SUCCESS、FAILED、STOP_WITH_DATA_GAP。脚本化结果仅验证实现。

仓库提供一份 [实际 demo 的轨迹节选](examples/README.md)，便于直接查看错误证据、一次修复和后续执行。完整轨迹由上述命令重新生成。

安装包包含运行代码和指标说明，不包含真实 Olist 数据、.env、历史实验或经验库。完整 Olist 实验需要现有本地数据库与模型配置。GitHub Actions 配置执行仓库内离线测试和演示；远端 CI 需在推送后运行。

## 真实模型实验

~~~bash
# 只做数据验证，不调用模型
.venv/bin/python -B scripts/data_agent/run_schema_recovery.py build-catalog

# 用上一步的新题集运行开发集：12 题，各条件重复 2 次
.venv/bin/python -B scripts/data_agent/run_schema_recovery.py evaluate \
  --catalog results/<catalog> --split dev --repeats 2

# 在完成开发与冻结后，运行保留测试：24 题，各条件重复 3 次
.venv/bin/python -B scripts/data_agent/run_schema_recovery.py evaluate \
  --catalog results/<catalog> --split test --repeats 3

# 从完成的端到端实验中提取停止组全部自然非法表失败并重放
.venv/bin/python -B scripts/data_agent/run_schema_recovery.py replay \
  --source-eval results/<evaluation> --source-kind natural

# 旧实验的已知错误仅作为历史材料
.venv/bin/python -B scripts/data_agent/run_schema_recovery.py replay \
  --source-eval results/<historical-evaluation> --source-kind historical
~~~

每次运行新建目录；不得修改已冻结题目来覆盖原结果。默认实验请求上限为完整任务数 × 7，重放为冻结状态数 × 10；--max-requests 可以设置更小的硬上限，预算耗尽导致中断并保留产物。API 故障不生成不完整的正式比较报告。

模型配置沿用本地 .env/环境变量；请求参数和代码/数据/题集哈希会保存，API key 不进入 manifest。提供商返回的 model 字符串变化会终止比较，但同名模型别名不等于可固定的服务端权重版本。

## 冻结与评分

新题集为 12 道开发题、24 道测试题。使用比旧题集更严格的条件组合分组：日期、州值、指标或错误家族名称的变化本身都不能使场景变为独立新题。排除全部旧挑战题条件簇，数值由独立 SQL 与 Python 计算核对，并检验典型错误 SQL 能改变结果。这个基准仍局限于 Olist 和已支持的单行指标。

所有组共用 grounding、初始提示、配置、合同和 shadow verifier，并关闭经验记忆。三组的执行顺序按场景轮换。题目标准答案仅在全部任务完成后读取评分，未进入模型提示或重放输入。

产物包括：

- evaluation_manifest.json：计划任务、代码/配置、运行结果与预算。
- 各条件独立的 trace.jsonl、run_summary.json，以及哈希。
- 重放时的 snapshots/：原分析、问题/目录/合同哈希、前缀成本与来源。
- recovery_score.json、recovery_score.md：独立正确性、错误放行、恢复机会、恢复后最终正确性、成本与配对统计。

主比较为诊断修复减普通重试，次要比较为诊断修复减停止组。先计算每题的通过率差，再按场景簇成对 bootstrap：10,000 次，固定种子 20261106，报告 95% percentile 区间。每题的重复和对应条件一起保留；重复执行不能当作独立的新题。

没有观察到非法表引用时，报告恢复增量不可识别。零差异可能得到退化的 [0, 0] bootstrap 区间，它不能证明方法完全等效或风险为零。历史重放、新自然错误与人为注入分别解释。

重放记录实际分支成本，也提供包含共享前缀的虚拟完整成本。前缀耗时基于 trace 时间戳估计，重放包含重新校验的开销，不作为精确部署延迟。报告中的成本包含失败消耗；服务商未报告的 Token 单列请求数，Token 不等于费用账单。

## 本轮验证

本机完整相关回归 167 项通过；最终小范围变更后的恢复/评测测试 22 项通过。在不含 .env、真实数据、历史结果和父目录测试的源码副本中构建 wheel，并安装进独立 Python 3.12 虚拟环境；其中 113 项仓库测试和 5 个离线演示场景通过。

安装验证使用与原环境独立安装的依赖；GitHub Actions 的 Python 3.10/3.12 矩阵已配置，远端运行状态不包含在上述本地结果中。

2026-11-07 继续交付时，另将当前仓库测试复制到没有项目源码或私有数据的临时目录，以 Python 的 isolated 模式运行独立环境中已安装的 wheel：113 项测试与 5 个 demo 场景再次通过。wheel 中每个冻结运行文件的哈希均与正式协议一致。该检查验证安装包，不依赖当前源码目录导入。记录位于 `results/schema_recovery_completion_20261106T175633_984301Z/portable_validation.json`。

完整冻结测试已完成 216/216 次，off / generic_retry / diagnostic_repair 分别正确完成 71/72、72/72、72/72。三组均未触发目标恢复，诊断增量不可识别；默认恢复保持关闭。结果、历史重放、成本、shadow 误报复核及阶段验收见 [本轮评估报告](schema_recovery_v0_evaluation.md)。
