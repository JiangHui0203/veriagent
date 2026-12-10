# 原生 Function Calling 十题冒烟评测

在冻结的 `extended_catalog_v1` 上，默认 `minimal` 和原生 `tool_calling` 各运行一次相同的 10 题，端到端均通过 7 题。模型请求名为 `deepseek-v4-flash`，关闭思考模式，温度为 0。原生模式的 37 次模型响应均返回模型名 `deepseek-flash`。每题最多进行 6 轮模型决策。

| 模式 | 端到端通过率 | 可回答题通过 | 正确拒答 | tool_call_success_rate | param_hallucination_rate | avg_tool_turns |
|---|---:|---:|---:|---:|---:|---:|
| minimal（baseline） | 70%（7/10） | 7/8 | 0/2 | N/A | N/A | N/A |
| tool_calling | 70%（7/10） | 5/8 | 2/2 | 100%（48/48） | 0%（0/48） | 2.9（29/10） |

两项调用率的分母都是模型发起的工具调用总数，包括参数校验失败和显式拒答调用。成功调用须通过校验并执行成功。参数幻觉按引用缺失表、字段或非法指标 ID 的调用计数。单题工具轮次只计算发起工具调用的模型回复，同一回复中的多个调用计一轮，直接给出最终答案的回复计零轮。旧模式的三个指标在 JSON 中为 `null`，在榜单中显示为 `N/A`。

| 类别 | 题号 | minimal | tool_calling | 工具调用数 | 工具轮次 |
|---|---|---|---|---:|---:|
| 时间窗口 | TW01 | 未通过 | 未通过 | 5 | 2 |
| 时间窗口 | TW06 | 通过 | 通过 | 5 | 3 |
| 时间窗口 | TW12 | 通过 | 通过 | 4 | 3 |
| 粒度陷阱 | GT01 | 通过 | 未通过 | 3 | 2 |
| 粒度陷阱 | GT05 | 通过 | 通过 | 4 | 3 |
| 粒度陷阱 | GT10 | 通过 | 通过 | 6 | 3 |
| 干扰项 | DI01 | 通过 | 通过 | 5 | 3 |
| 干扰项 | DI07 | 通过 | 未通过 | 5 | 3 |
| 拒答 | UA03 | 未通过 | 通过 | 6 | 4 |
| 拒答 | UA16 | 未通过 | 通过 | 5 | 3 |

`TW01` 的题面要求包含 12 月 31 日全天。原生 SQL 使用下一年 1 月 1 日的开区间，冻结金标使用 12 月 31 日零点的闭区间，2017 年订单数分别为 43,428 和 43,357。本次比较沿用冻结金标。`GT01` 的平均支付金额吻合，但返回了带时段后缀的列名和额外的订单数。`DI07` 的支付金额及运费均吻合，但也多返回一列订单数。现有评分器要求结果列集合与金标一致。

## 复现

两种模式共享项目 DuckDB、冻结题集和评分器。每个模式使用单独的输出目录。Agent 仅收到问题，参考答案由评分器读取。

```bash
for mode in minimal tool_calling; do
  .venv/bin/python -m veriagent.scripts.data_agent.benchmark_runner \
    --catalog results/extended_catalog_v1 \
    --models deepseek-v4-flash \
    --task-ids TW01,TW06,TW12,GT01,GT05,GT10,DI01,DI07,UA03,UA16 \
    --agent-mode "$mode" --max-turns 6 \
    --output-root "results/replay_native_tools_smoke/$mode"
done
```

冻结目录的 `catalog_id` 为 `1e760359ffc2e120ee57ee9814fe40b505e97db7f463d2f89cf5420d5c9ce0bd`。运行产物包含逐题 SQL、执行结果和失败归因，原生 trace 还记录每次工具调用的 ID、轮次、名称、参数、校验状态及工具输出。[minimal 汇总](../results/native_tools_smoke/minimal/benchmark_summary.json) · [tool_calling 汇总](../results/native_tools_smoke/tool_calling/benchmark_summary.json) · [原生逐题记录](../results/native_tools_smoke/tool_calling/deepseek-v4-flash/trace.jsonl)
