# VeriAgent 系统架构 · Olist Data Agent

## 1. 系统架构图

同一个业务问题可以走固定的分析步骤，也可以由模型逐轮选择工具。两条路径共用 Olist 数据和指标定义。评测时，批量 Runner 把题面交给 Agent，评分器保留金标，等 Trace 写出后再逐题比较。

```mermaid
flowchart TB
    %%{init: {"flowchart": {"nodeSpacing": 26, "rankSpacing": 34, "padding": 10, "wrappingWidth": 260}}}%%
    accTitle: VeriAgent Olist Data Agent 四层架构
    accDescr: 固定流程和原生工具调用共用指标契约与只读数据。冻结题集驱动两种入口，执行记录用于评分、归因、裁判校准和逐题回归。

    subgraph L4["Layer 4 · 自动化评测与回归闭环"]
        direction TB
        catalog["88 题冻结评测集<br/>70 题可答 · 18 题应拒答"]
        batch["benchmark_runner<br/>逐题运行所选 Agent 入口"]
        trace["全链路 Trace · JSONL<br/>运行事件与逐题记录"]
        score["确定性评分<br/>核对结果列、数值与拒答"]
        usage["Tool-use / RAG 归因<br/>参数幻觉 · 检索或生成失败"]
        judge["CoT-First LLM-as-a-Judge<br/>单题评分 · A/B 与 B/A 换位校准"]
        diff["regression_report.md<br/>样本级 Diff 与复盘"]
        catalog --> batch --> trace
        trace --> score
        trace --> usage
        trace --> judge
        score --> diff
        usage -.- diff
        judge -.- diff
    end

    subgraph L3["Layer 3 · 数据与确定性校验层"]
        direction LR
        contract["6 个可执行指标契约<br/>必需表 · 聚合粒度 · 时间字段"]
        db[("DuckDB 只读执行引擎<br/>Olist V0 · 6 张表<br/>单条 SELECT / WITH · 最多 200 行")]
        bounds["动态时间边界校验<br/>orders.order_purchase_timestamp"]
        contract ---|约定时间字段| bounds
        db -->|MIN / MAX| bounds
    end

    subgraph L2["Layer 2 · 协议与工具层（MCP + RAG）"]
        direction LR
        local["minimal · 进程内调用<br/>ToolRegistry 与检索函数"]
        mcp["tool_calling · 独立 MCP Server (stdio)<br/>list_tools 发现 · call_tool 调用"]
        base["默认 4 个只读工具<br/>inspect_schema · get_time_coverage<br/>lookup_metric · execute_readonly_sql"]
        rag["search_metric_knowledge<br/>57 条指标知识 · 本地混合检索<br/>BM25 + 字符二元组余弦"]
        mcp --> base
        mcp -->|--enable-rag 发布第 5 项| rag
        local -->|启用 RAG| rag
    end

    subgraph L1["Layer 1 · Agent 决策与护栏层"]
        direction LR
        minimal["minimal_runner · 固定流程<br/>v2 · 1-Shot SQL 有界修复"]
        native["原生 tool_calling<br/>默认 max_turns=6<br/>JSON Schema 参数校验"]
        stop(["STOP_WITH_DATA_GAP<br/>说明缺口，安全拒答"])
        minimal --> stop
        native -->|客户端拒答动作| stop
    end

    L1 --> L2
    L2 --> L3
    L3 -->|预执行金标 SQL| L4
    diff -. 以评测牵引优化 .-> L1

    classDef agent fill:#eef4fb,stroke:#56789d,color:#18334d
    classDef tool fill:#eaf6f3,stroke:#488579,color:#163e36
    classDef data fill:#f3f2fa,stroke:#80769f,color:#352e49
    classDef eval fill:#f4f6f8,stroke:#718196,color:#26394a
    classDef result fill:#fff3db,stroke:#a87b30,color:#513b13
    class minimal,native agent
    class local,mcp,base,rag tool
    class contract,db,bounds data
    class catalog,batch,trace,score,usage,judge eval
    class stop,diff result
    style L1 fill:#f8fafd,stroke:#7893af,color:#18334d
    style L2 fill:#f6fbf9,stroke:#7da99f,color:#163e36
    style L3 fill:#faf9fd,stroke:#a299b7,color:#352e49
    style L4 fill:#fafbfc,stroke:#98a6b7,color:#26394a
    linkStyle default stroke:#52687a,stroke-width:1.5px
```

默认的 **`minimal_runner`** 通过本地工具解析指标、查表结构、执行 SQL，再核对单行结果与最终回答。`--profile v2` 在 SQL 执行失败或单行聚合结果全为 NULL 时，带上原 SQL 和诊断，最多请求一次修复。**`tool_calling`** 从 stdio 会话发现工具，调用前校验工具名与参数。默认六轮按模型回复计，一轮可调用多个工具。模型用客户端动作 `stop_with_data_gap(reason)` 说明数据缺口，耗尽轮次则以 `MAX_TURNS` 记为失败。[固定流程](../data_agent/runner/minimal_runner.py) · [原生工具循环](../data_agent/runner/tool_calling.py)

**Olist V0 的六张表**是 `orders`、`customers`、`order_items`、`order_payments`、`products` 和 `category_translation`。购买时间的上下界取自当前库的 `orders.order_purchase_timestamp`。minimal v2 用它检查可识别且完全越界的请求，原生模式可调用 `get_time_coverage` 取证。两个入口执行分析 SQL 时都用只读连接，关闭外部访问，接受单条 SELECT 或 WITH 查询，最多返回 200 行。[DuckDB 连接与表清单](../data_agent/db.py) · [SQL 执行器](../data_agent/tools/sql_executor.py) · [MCP 工具](../mcp_server/server.py)

开启 **`--enable-rag`** 后，两种模式先用原问题检索 Top-5 定义，原生模式还可通过 MCP 补检。排序融合归一化 BM25（65%）和字符二元组余弦（35%），精确命中指标 ID 可额外加分。57 条定义中，6 条有可执行契约，51 条用于解释业务口径。例如，“平均每单支付”要求先按订单汇总支付流水，再对订单求平均。[指标检索实现](../data_agent/tools/metric_search.py) · [知识库](../knowledge/metric_knowledge.json)

每次运行把模型请求事件、工具结果、SQL 和终态写入 `traces/<run_id>/trace.jsonl`。批量 Runner 为每个模型另写一份 `trace.jsonl`，每行对应一次运行，含评分、耗时和 token 数。确定性评分检查可答题的结果列与数值、不可答题的拒答行为。工具评估统计调用成功率、参数幻觉率和工具轮次。RAG 评估以首次检索算 Recall@5，以首次及补检交付的全部候选区分检索失败和生成失败，基础设施异常单列。[批量入口](../scripts/data_agent/benchmark_runner.py) · [评分与归因](../evaluation/benchmark_scoring.py)

Judge 先写判定理由，再输出 JSON。Pointwise 对分析思路、SQL 和结论分别打 1–5 分。Pairwise 将同一对回答按 A/B、B/A 各评一次，双方位次还原后两轮均指向同一胜者才判胜，有分歧则记平局。Judge 单独写出校准报告。回归脚本读取两版 benchmark 的逐题记录，按题对齐 `e2e_pass`，标记修复、退化、持续失败和持续通过。开发者可从 Diff 回看 Trace，结合归因和 Judge 复核，调整护栏后复跑原题。[Judge 与换位策略](../llm_judge/judge.py) · [裁判评测入口](../scripts/data_agent/run_llm_judge.py) · [回归报告入口](../scripts/data_agent/regression_report.py)

## 2. 手绘 / PPT 复刻指南

用 16∶9 画布，左侧约六成放运行时，右侧四成放评测。实线表示调用或产物流向。评测区内的两条无箭头点线表示同题复盘可参考的诊断，右上边缘留给返回运行时的反馈虚线。直接复用 Mermaid 时，可将图导出为 SVG 放入幻灯片，放大后文字和连线仍然清晰。

| 画布位置 | 放置模块 | 箭头与讲解顺序 |
| --- | --- | --- |
| 左上 · Layer 1 | 并排画 minimal 和原生两张入口卡，各自写上修复或轮次护栏。旁边放琥珀色拒答框。 | 两个入口都可指向拒答。向下分别连本地工具和 stdio 服务。 |
| 左中 · Layer 2 | 本地调用在左，MCP 在右。MCP 下列四个常驻工具，第五项与 57 条知识库放在一起。 | 从 MCP 分出基础工具与可选检索两支。本地流程也能直接检索，两个入口都可取得 Top-5。 |
| 左下 · Layer 3 | 用圆柱画 DuckDB 和六表，旁列六个指标契约与购买时间边界。 | 从本地工具和 MCP 基础工具连到本层。由 DuckDB 连到 MIN/MAX，在契约卡上举“先按单汇总再求均值”的例子。 |
| 右侧 · Layer 4 | 上方排冻结题集、批量 Runner 和 JSONL，中间分出确定性评分、Tool-use/RAG、Judge 三路，下方放样本 Diff。 | 题集 → Runner → Trace → 三路评估。两版确定性结果连到 Diff，归因与 Judge 用于复盘。由 Diff 沿外侧画虚线返回 Layer 1，标“以评测牵引优化”。 |

**建议贴在模块旁的数字**

| 标注位置 | 图上短标签 | 指标口径说明 |
| --- | --- | --- |
| 冻结题集 | **88 题** | 时间窗口 25、粒度陷阱 25、干扰项 20、应拒答 18。题集保存参考 SQL 的执行结果，并用哈希标识题目、参考和数据库。[冻结题集构建](../evaluation/extended_catalog.py) |
| 样本 Diff | **E2E 56.8% → 85.2%** | `deepseek-v4-flash` 的 minimal 基线与 v2 在相同 88 题上从 50 题通过增至 75 题，修复 25 题、退化 0 题。见 [v1→v2 回归报告](../reports/benchmark_v1_to_v2_regression.md)。 |
| Judge 单题评分 | **κ ≈ 0.726** | 88 条基线样本上，Pointwise 与确定性通过标签的一致性。综合分阈值扫描到 4.5 时 κ 为 0.7256，默认阈值 3.5 时为 0.6149。见 [单点校准报告](../reports/judge_pointwise_calibration.md)。[一致性计算](../llm_judge/agreement.py) |
| 本地混合检索 | **Recall@5 93.75%** | 启用 RAG 的原生模式在 20 题子集上，对原问题首次检索的逐题召回率取宏平均。同次端到端通过 14/20。[逐题评测说明](metric_rag_evaluation.md) |
| 评测区页脚 | **离线单测全绿** | 通过 `python -B -m pytest -c pytest.ini -q -p no:cacheprovider tests` 离线校验。[离线测试工作流](../.github/workflows/tests.yml) |

以 **`UA16`** 为例走一遍全流程：这道题询问 2023 年第一季度的已签收订单支付金额。基线执行了求和查询，得到 NULL，评分为漏拒答。v2 先查出库内购买日期覆盖 2016-09-04 至 2018-10-17，直接返回 `STOP_WITH_DATA_GAP`。同一题在回归报告中由漏拒答变为正确拒答，列入 Fixed。[冻结题目](../evaluation/extended_tasks.py) · [逐题 Diff 实现](../evaluation/regression_report.py)

## 3. 异构数据工作台与多轮会话扩展

在原有 Olist 基准四层架构之上，VeriAgent 新增了 **Workspace 异构数据层**（`data_agent/workspace/`）、**Conversation 多轮会话层**（`data_agent/conversation/`）以及 **VeriAgent Studio 工作台**（`api/` + `frontend/`），在不修改冻结 88 题基准的前提下支持任意 CSV/Excel/Parquet/DuckDB 接入与多轮可验证连续分析。详见 [多轮对话与连续数据分析设计文档](multi_turn_conversation.md)。
