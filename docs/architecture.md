# VeriAgent 系统架构（Kernel + 3 Orthogonal Planes）

> VeriAgent 是一套 **可验证 Data Agent 与质量工程体系**。系统以 **Kernel（L0）+ 三张正交工程平面（Online Runtime & Verifiable Delivery / Offline Evaluation & Calibration / Governance & Post-Training）** 组织，并通过静态单向依赖门禁（[test_architecture_boundaries.py](../tests/test_architecture_boundaries.py)）防止循环耦合。

---

## 1. 总体架构图

```mermaid
flowchart TB
    subgraph K0["Kernel (L0) · core/ — 零向上依赖公共内核"]
        direction LR
        K_ID["ids / hashing / versioning<br/>Task·Run·Trace·Receipt·BadCase ID"]
        K_CON["7 大核心数据契约<br/>Task · Metric · AuditReceipt · Eval<br/>BadCase · DatasetManifest · Experiment"]
        K_SQL["SafeSQLExecutor<br/>sqlglot AST 沙箱 · 只读 · 内存/超时硬限"]
        K_IO["storage / trace / contamination<br/>flock 原子写 · UnifiedTraceWriter · 6 集防污染"]
    end

    subgraph P1["Plane 1 · 在线执行与独立可验证交付 (Online Runtime & Delivery)"]
        direction TB
        subgraph P1A["Plane 1A · Agent 工程执行"]
            RT["AgentRuntime 状态机<br/>(fixed_stage / voting_harness / tool_loop)<br/>RecoveryManager · ContextAssembler"]
            CONV["ConversationEngine 多轮状态<br/>意图路由 · 歧义澄清 · 证据复用 · 会话持久化"]
            DIAG["DiagnosticWorkflow (What → Why 四步归因)<br/>LMDI-I / Kitagawa-Mix · 受控下钻 · L4 护栏"]
            WS["WorkspaceManager + MetricContractStore<br/>CSV/XLSX/Parquet/DuckDB · 冷启动指标草案 · 混合检索"]
            TOOLS["ToolRegistry (版本/权限) ↔ MCP Server<br/>支持 --workspace-id 任意工作区接入"]
            STUDIO["VeriAgent Studio<br/>FastAPI SSE (CORS/Token/流式上传/限流) + Vue"]
        end
        subgraph P1B["Plane 1B · 独立四级确定性校验"]
            VP["VerificationPipeline<br/>L1 执行安全 · L2 结构/扇出/基数探针<br/>L3 契约与时间语义 · L4 多行/正文数字落地校验"]
            CR["ConsensusRouter (strict | generic)<br/>多路执行聚类投票 → 绿 / 黄 / 红三态"]
            AR["AuditReceipt<br/>含 receipt_id / run_id / trace_id / checks / versions"]
        end
        STUDIO --> CONV --> RT
        CONV --> DIAG --> VP
        RT --> WS
        RT --> TOOLS
        RT --> VP --> CR --> AR
    end

    subgraph P2["Plane 2 · 离线评测与校准 (Evaluation & Regression)"]
        direction TB
        REG["BenchmarkRegistry<br/>olist_v1(冻结) · olist_v2(半开修正) · multi_turn_v1 · challenge"]
        RUN["benchmark_runner & multi_turn_benchmark<br/>YAML 默认参数 · --resume · 成本/P95 · 30 条多轮确定性金标"]
        STAT["evaluation/core/<br/>精确 McNemar · Holm-Bonferroni · 簇 Bootstrap CI"]
        JUDGE["llm_judge<br/>领域无关 RubricSpec · generate_text()<br/>位置互换校准 · ECE/Brier · 4 态决策器"]
        REGR["regression_report<br/>样本级 Diff · --fail-on-regression CI 门禁"]
        REG --> RUN --> STAT --> REGR
        RUN --> JUDGE
    end

    subgraph P3["Plane 3 · 问题治理与以评促训 (Governance & Post-Training)"]
        direction TB
        RCA["governance/<br/>两级故障分类 · TraceAnalyzer · SQL AST-Diff RCA<br/>(自动识别金标缺陷 / JOIN 扇出 / 过滤差异 / API 超窗)"]
        ROUTE["FixRouter & BadCaseStore<br/>按根因分流至 catalog / rag / runtime / policy / data"]
        ADMIT["post_training/admission.py<br/>6 道硬入池门槛 (含 6 集防污染 & DPO ≥50% on-policy)<br/>签发内容寻址 DatasetManifest"]
        PTRUN["post_training/runner.py & ExperimentRegistry<br/>统一 4090/A100 声明式流程 · 自动 PROMOTED / REJECTED"]
        RCA --> ROUTE --> ADMIT --> PTRUN
    end

    P1 --> K0
    P2 --> K0
    P3 --> K0
    P2 -->|"Trace & 失败样本"| P3
    P3 -. "晋级后回流基准复测" .-> P2
    P3 -. "策略 / 契约 / 适配器升级" .-> P1
```

---

## 2. 跨平面单向依赖与协议边界

由 [test_architecture_boundaries.py](../tests/test_architecture_boundaries.py) 在 CI 中静态解析 AST 强制校验：

1. **Kernel (`core/`)**：严格零向上依赖，禁止导入 `data_agent`、`api`、`evaluation`、`governance`、`llm_judge`、`post_training`、`mcp_server`、`scripts`。
2. **Plane 1 (`data_agent/`)**：禁止反向导入 `post_training`、`governance`、`api`，确保在线运行与离线训练/治理完全解耦。
3. **贯穿全链路的统一追踪标识**：
   - `task_id`：题目或轮次业务标识；
   - `run_id`：单次执行实例（仅在实际执行 SQL 时生成，0-SQL 证据复用轮次保持 `None`）；
   - `trace_id`：全链路事件流标识（每轮会话与每次执行必签发）；
   - `receipt_id`：独立审核回执标识，与 `TraceEvent`、`EvaluationRecord`、`BadCaseRecord`、`ExperimentRecord` 闭环关联。

---

## 3. 四大核心工程能力与代码映射

### 3.1 Kernel L0 公共基础设施 (`core/`)

| 模块 | 职责 | 核心实现 |
|---|---|---|
| ID / 哈希 / 版本 | 唯一 ID 生成、规范化 SHA-256、Git/代码/契约版本戳 | [ids.py](../core/ids.py) · [hashing.py](../core/hashing.py) · [versioning.py](../core/versioning.py) |
| 7 大数据契约 | `TaskContract`、`MetricContract`、`AuditReceiptContract`、`EvaluationRecord`、`BadCaseRecord`、`DatasetManifest`、`ExperimentRecord` | [contracts.py](../core/contracts.py) |
| 统一 SQL 沙箱 | `sqlglot` AST 只读校验（阻断多语句、`$$` 注入、30 类写/DDL AST、27 个文件/元数据函数）+ `read_only` / `enable_external_access=false` / 内存与中断超时硬限 | [sql_sandbox.py](../core/sql_sandbox.py) |
| 并发持久化与追踪 | 跨线程/跨进程 `flock` + 原子写、`UnifiedTraceWriter`、统一 `HybridMetricRetriever`、6 套评测集防污染卫士 | [storage.py](../core/storage.py) · [trace.py](../core/trace.py) · [metric_contract.py](../core/metric_contract.py) · [contamination.py](../core/contamination.py) |

### 3.2 Plane 1：在线执行（1A）与独立四级验证（1B）

- **1A Agent 运行时（`data_agent/runtime/`、`data_agent/conversation/`、`data_agent/workspace/`、`mcp_server/`、`api/`）**：
  - [state_machine.py](../data_agent/runtime/state_machine.py) 与 [engine.py](../data_agent/runtime/engine.py)：显式状态机 `AgentRuntime` 统一编排 `fixed_stage`、`voting_harness`、`tool_loop` 三种执行模式；
  - [recovery.py](../data_agent/runtime/recovery.py) 与 [client.py](../data_agent/llm/client.py)：区分瞬态网络/429/5xx 错误指数退避重试与逻辑错误定向修复，新增公共 `generate_text()` 与费用估算 `estimate_cost_usd()`；
  - [registry.py](../data_agent/tools/registry.py) 与 [mcp_server/](../mcp_server/__main__.py)：工具版本与只读权限元数据、MCP `--workspace-id` 泛化接入任意异构工作区；
  - [workflow.py](../data_agent/diagnostics/workflow.py) 与 [decomposition.py](../data_agent/diagnostics/decomposition.py)：四步可验证 `What → Why` 归因引擎（LMDI-I / Kitagawa-Shapley 零残差分解 + 零扇出维度下钻加总对账 + L1–L3 逐步骤 `AuditReceipt` + Step 4 强制 L4 正文数字落地与幻觉硬回退），同步暴露 `POST /api/workspaces/{id}/diagnose` 与 `ConversationEngine` `explain_verified` 钩子；
  - [ambiguity.py](../data_agent/conversation/ambiguity.py) 与 [metric_drafter.py](../data_agent/workspace/metric_drafter.py)：前置三类确定性歧义澄清（`POST /clarify` + 一键选项回填）与雪花 Schema 感知冷启动指标契约自动草案器（`POST /metrics/draft`）；
  - [server.py](../api/server.py) 与 `frontend/`：CORS 白名单、可选 `VERIAGENT_API_TOKEN` 鉴权、流式上传限额与 XLSX ZIP-bomb 防护、有界并发线程池与 SSE 断连感知；Vue 3 工作台打通一键澄清选项（`TurnCard`）、冷启动指标草案审阅（`MetricDraftDialog`）、四步归因卡片（`DiagnosticCard`），以及在线纠错直通 Plane 3 `BadCaseStore` + 实时 SQL AST-Diff + `FixRouter` 的治理闭环（`POST /feedback`、`GET/PATCH /bad-cases`、`FeedbackDialog`）。
- **1B 独立可验证交付（`data_agent/verification/`、`data_agent/harness/`、`data_agent/runner/`）**：
  - [pipeline.py](../data_agent/verification/pipeline.py)：独立于 Agent 自述的四级验证——`L1` 沙箱执行安全、`L2` AST 结构与 JOIN 扇出/子进程基数探针（[l2_structural.py](../data_agent/verification/l2_structural.py)）、`L3` 指标契约与时间边界语义（[l3_semantic.py](../data_agent/verification/l3_semantic.py)）、`L4` 多行/派生计数/正文数字落地核对（[answer_validation.py](../data_agent/runner/answer_validation.py)）；
  - [consensus_router.py](../data_agent/verification/consensus_router.py)：合并严格模式与通用模式的多路执行聚类路由，输出绿 / 黄 / 红三态与完整 [audit_receipt.py](../data_agent/harness/audit_receipt.py)。

### 3.3 Plane 2：离线评测、统计检验与裁判校准（`evaluation/`、`llm_judge/`）

- [evaluation/core/](../evaluation/core/stats.py) 与 [registry.py](../evaluation/registry.py)：精确 McNemar、**真正 step-down Holm-Bonferroni 校正**、配对簇 Bootstrap CI、统一数值/多行比对与版本化 `BenchmarkRegistry`（`olist_extended_v1` 冻结保留、`olist_extended_v2` 修正 11 道 `TW*` 午夜截断）。
- [benchmark_runner.py](../scripts/data_agent/benchmark_runner.py) 与 [regression_report.py](../scripts/data_agent/regression_report.py)：支持 YAML `benchmark:` 默认配置、`--resume` 断点续跑、成本与 P95 统计、`Pass@k / Maj@k` 榜单渲染及 `--fail-on-regression` 自动化门禁。
- [multi_turn_tasks.py](../evaluation/multi_turn_tasks.py) 与 [multi_turn_benchmark.py](../evaluation/multi_turn_benchmark.py)：为 12 个对话中的 30 个可执行轮次补齐确定性 DuckDB 金标 SQL，新增 `numeric_accuracy` 校验并修复基线 `baseline_a` / `baseline_b` 真实 token 与耗时遥测。
- [llm_judge/](../llm_judge/calibration.py)：新增领域无关 `GENERIC_DATA_AGENT_RUBRIC_SPEC`、切换至公共 `LLMClient.generate_text()`、新增 Brier / ECE / MCE / 可靠性分箱、4+1 态 `EvaluationDecisionEngine` 与人工校准 dev/val 防泄露校验（[evaluation/gold/README.md](../evaluation/gold/README.md)）。

### 3.4 Plane 3：根因治理与后训练入池闭环（`governance/`、`post_training/`）

- [governance/](../governance/ast_diff_rca.py)：两级故障分类 + `sqlglot` 8 维 SQL AST-Diff 归因 + `FixRouter` 防盲目微调分流 + `flock` 持久化的 `BadCaseStore` 与 `ExperimentRegistry`。
- [admission.py](../post_training/admission.py) 与 [runner.py](../post_training/runner.py)：6 道硬入池门槛（Schema、6 集零污染、AST/DuckDB 实跑、去重平衡、长度截断、DPO ≥50% on-policy 溯源）签发 `DatasetManifest`；声明式 `PostTrainingRunner` 在上卡前拦截不合格数据（实证拦截 `train_v2/dpo_train.json` 6.5% on-policy 负样本集），并在评测后自动完成 `PROMOTED` / `REJECTED` 裁决。

---

## 4. 历史核心指标与冻结遗留边界

- **冻结 `olist_extended_v1` 历史基准**：DeepSeek-v4-flash `56.8% → 85.2%`（`p=5.96e-8`）；Qwen3-8B `Base 31.8% → SFT-v2 50.0%`（Holm `p=0.0046`），`DPO-v2 46.6%`；Judge `κ=0.726`；Harness v3 历史 `n=1` 升级 `67.05%`。
- **修正 `olist_extended_v2` 双口径对账**：DeepSeek-v4-flash `60.2% → 89.8%`；Qwen3-8B `Base 29.5% → SFT-v2 53.4%`（`+23.9 pp`），`DPO-v2 50.0%`。详见 [v1 vs v2 双口径对账报告](../reports/catalog_v1_vs_v2_reconciliation.md)。
- **冻结与遗留模块管理**：详见 [冻结/遗留模块清单](legacy_modules.md)。
