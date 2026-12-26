# VeriAgent 工程流程图

先沿着主线看一笔查询：**提交问题 → 理清口径 → 生成 SQL → 执行与纠错 → 证据与交付**。每个节点都能继续打开子流程，看到分支、失败去向和对应源码。离线评测、训练和复测单列在下方，不是用户查询的必经步骤。

![VeriAgent 工程流程图：Studio 在线查询与离线评测迭代](veriagent-map.svg)

**[下载可编辑流程图（.drawio）](veriagent-map.drawio)**。上图是静态预览，不能点击展开。打开文件后：

1. 在[网页版 draw.io](https://app.diagrams.net/) 选 **文件 → 打开自 → 设备**，打开下载的 `.drawio`。
2. 从 **00 主流程** 开始。选中带 **↳** 的节点，再点选中后显示的链接，即可进入子流程。也可以用底部的同名标签切换。
3. 详图左上角的 **返回主流程** 回到入口。带 **↗** 的节点链接到源码或报告。

建议先走一遍 **04 执行与纠错 → 05 证据与交付**，再看 **GT17**：为什么两段 SQL 都能执行，先筛付款行却得到 200.58，先筛订单再汇总全部付款才得到 202.02。

主线按 Studio 实现绘制；Olist 固定流程和 MCP 是其他入口，不是串行步骤。图示基线对应历史快照 `20b9c6b`，最新 **Kernel (L0) + 三正交平面** 工程地图（含 `core/`、`data_agent/runtime/`、`data_agent/verification/`、`evaluation/core/`、`governance/` 与 `post_training/admission.py`）见 [architecture.md](architecture.md) 与 [legacy_modules.md](legacy_modules.md)。
