# 电商指标混合检索与失败归因评测

在 `extended_catalog_v1` 的 20 题上，首次检索的宏平均 Recall@5 为 **93.75%**，端到端通过 **14/20**。6 道失败题中，2 道在检索结果中缺少至少一项金标口径，4 道已召回全部金标口径。逐题样本包含有序候选 ID、金标、SQL、结果和归因。[逐题 JSONL](../results/rag_smoke_20_final/deepseek-v4-flash/trace.jsonl) · [汇总 JSON](../results/rag_smoke_20_final/benchmark_summary.json)

| 类别 | 题数 | 首次 Recall@5 | 端到端通过 | retrieval_failure | generation_failure |
|---|---:|---:|---:|---:|---:|
| 时间窗口 | 5 | 90% | 2/5 | 1 | 2 |
| 粒度陷阱 | 5 | 95% | 3/5 | 1 | 1 |
| 干扰项 | 5 | 90% | 5/5 | 0 | 0 |
| 拒答 | 5 | 100% | 4/5 | 0 | 1 |
| 合计 | 20 | **93.75%** | **14/20** | **2** | **4** |

以 6 道失败题为分母，`retrieval_failure` 占 **33.33%**，`generation_failure` 占 **66.67%**。以全部 20 题为分母，两类分别占 **10%** 和 **20%**。20 题共包含 34 个题目与金标指标的对应关系。首次前五名覆盖全部目标指标的有 **17/20** 题，命中主指标 `gold_metric_id` 的有 **18/20** 题。

## 知识库与运行口径

知识库有 57 条业务定义，包含 6 个已有可执行指标和 51 条业务参考口径。每条记录提供 ID、名称、同义词、计算口径与易混说明。检索结果标记 `supported_in_v0`。例如，平均每笔支付以支付流水为分母，平均每单支付先在订单内汇总，模型可以用这两条定义区分金额粒度。[知识库](../knowledge/metric_knowledge.json)

检索在本机运行，BM25 的词项来自英文词、数字及中文二元字符组，名称和同义词在词项索引中计两次。得分由按查询归一化的 BM25（65%）和名称、同义词字符二元组余弦相似度（35%）组成，精确的指标 ID 额外加分。同分按 ID 排序。MCP Server 通过 `--enable-rag` 发布 `search_metric_knowledge(query, top_k=5)`；benchmark 的 minimal 和 tool_calling 均支持这个开关。原生模式先把原问题的 Top-5 定义交给模型，模型可通过 Function Calling 自主补检。最终这次实跑中模型发起 77 次工具调用，均成功；20 题均使用了首次检索，模型未追加检索。

每题的 `recall_at_5` 是初次前五名中命中的不同金标指标数除以该题不同金标指标总数，汇总取逐题算术平均。单指标题取 0 或 1。可回答题的金标来自冻结参考结果的列名，时段后缀映射到基础指标；`gold_metric_id` 记录首个目标，`gold_metric_ids` 保留全部目标。拒答题按所请求概念独立标注，例如超出覆盖期的支付金额仍以 `payment_value` 为检索金标。金标只在运行结束后参与评分。[评测金标映射](../evaluation/rag_reference.py)

失败归因比较首次与补检实际交付的全部候选。任一必需指标仍缺失时归为 `retrieval_failure`，全部交付但端到端失败时归为 `generation_failure`。原有 `failure_mode` 另行保留，用于定位 SQL、结果格式和拒答问题。原生 RAG 模式还会逐列核对模型报告的数值与最后一次 SQL 结果，并从校验后的数值生成展示答案。基础设施异常单列，本次为零。关闭 RAG 时，Recall 与归因比例在榜单显示 N/A。

## 六道失败题的证据

| 题号 | 归因 | 观察结果 |
|---|---|---|
| TW01 | retrieval_failure | 召回了签收订单数变体，但遗漏核心 `order_count`。输出使用变体列名，且 2017 年统计包含 12 月 31 日全天；冻结金标的截止时间为当日零点。 |
| GT18 | retrieval_failure | 四个目标中遗漏 `freight_value`。模型仍算出了四个正确数值，但给三列加上了 `_delivered` 后缀，未通过列集合检查。 |
| TW03 | generation_failure | 已召回 `order_count`。模型返回三列，月变化量为 2,811；金标要求一列，数值为 2,707。 |
| TW15 | generation_failure | 已召回 `avg_order_payment`。SQL 得到约 153.48，金标约为 153.33。 |
| GT10 | generation_failure | 三个金标全部召回且数值吻合，但两列额外带上 `_sp_delivered` 后缀。 |
| UA10 | generation_failure | 首位命中 `mean_delivery_days`，该定义已标为 V0 参考口径。模型仍执行了 SQL 并给出数值，漏掉预期拒答。 |

归因标签描述失败题的证据覆盖状态。比如 GT18 同时存在列名问题，因此单靠召回缺口无法断定改进检索就能使该题通过。DI01 则在首次漏掉一项金标时仍通过了端到端校验。

## 复现

使用项目配置中的 `deepseek-v4-flash`，温度 0，关闭思考，每题最多 6 轮。最终运行收到 57 个模型响应，服务端报告的模型名均为 `deepseek-flash`。首次实跑暴露了数值校验器对 Markdown JSON 代码块的误判，修复后用相同的 20 题完整复跑。上表采用复跑结果。检索权重、题目、金标和数据库在两次运行中一致。

```bash
.venv/bin/python -m veriagent.scripts.data_agent.benchmark_runner \
  --catalog results/extended_catalog_v1 --models deepseek-v4-flash \
  --agent-mode tool_calling --enable-rag --max-turns 6 \
  --task-ids TW01,TW03,TW07,TW11,TW15,GT01,GT05,GT10,GT14,GT18,DI01,DI03,DI07,DI13,DI17,UA03,UA05,UA10,UA16,UA17 \
  --output-root results/rag_smoke_20_replay
```

本次冻结目录的 `catalog_id` 为 `1e760359ffc2e120ee57ee9814fe40b505e97db7f463d2f89cf5420d5c9ce0bd`，知识库文件 SHA-256 为 `7eabcabb8f511f1a23bd5a19cea4ad6ce29758a8186128861d3c55f679240c35`。
