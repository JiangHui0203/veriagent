# Schema Recovery 离线示例

[轨迹节选](schema_recovery_trace_excerpt.json) 来自五场景离线 demo 中的 `diagnostic` 场景：分析选择不存在的 `payments`，schema 检查产生 `INVALID_TABLE`，一次表选择修复改为 `orders`，重新检查后执行查询并返回 4 个订单。

该文件保留原始事件编号及恢复证据，只摘取解释流程所需的事件。它是脚本化 transport 的实现示例，不是真实模型效果证据，也不是可直接交给 trace loader 的完整轨迹。

安装项目后可以生成自己的完整轨迹：

```bash
veriagent-recovery-demo --output /tmp/my-schema-recovery-demo
```

输出路径必须尚不存在。目录内包含小型数据库、五个场景的完整 JSONL 轨迹及 `demo_report.json`，不需要 API key 或 Olist 私有数据。

安装步骤、三种策略与真实模型评测入口见 [Schema Recovery v0](../schema_recovery_v0.md)。
