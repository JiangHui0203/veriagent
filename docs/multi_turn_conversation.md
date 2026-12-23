# VeriAgent 多轮对话与连续数据分析（Conversation Layer）

> **核心原则**：继承上下文，但不盲目信任上下文；继承分析口径，但不继承未经验证的结论。

---

## 一、系统架构

多轮会话层（`data_agent/conversation/`）构建在现有 `Workspace` 与 `generic_runtime.analyze_question()` 之上，不绕过任何只读 SQL 安全校验、指标契约、数值校验或 Harness 三态路由，同时 100% 兼容原有单轮 `/analyze`、`/analyze/stream`、`/history` 与冻结 88 题基准。

```mermaid
flowchart TB
    U["用户输入 (question + 可选 referenced_turn_id)"] --> STORE["ConversationStore<br/>按 Workspace 严格隔离 + 并发锁 + 幂等去重 + 数据/指标指纹"]
    STORE --> MEM["Tiered ConversationMemory<br/>短期记忆 + 结构化 AnalysisContext + 证据引用 + 历史摘要 (Token 预算)"]
    MEM --> ROUTER["Follow-up Intent Router<br/>7 类结构化 JSON 意图 + 确定性防绕过门控"]
    ROUTER --> RESOLVER["ContextResolver<br/>优先级合并 (当前轮 > 显式引用 > 最近有效 > 契约默认) + 独立问题重写"]

    RESOLVER -->|"Path 1: VERIFY / 完整绿灯确定性查找"| REUSE["DeterministicEvidenceResponder<br/>Python 确定性极值/排序或回执直读 (0 次 SQL)"]
    RESOLVER -->|"Path 2: NEW_TASK / REFINE / DRILL_DOWN / COMPARE"| HARNESS["generic_runtime.analyze_question()<br/>采样 + DuckDB 只读执行 + 动态 Join 扇出审计 + 三态投票"]
    RESOLVER -->|"Path 3: EXPLAIN 归因分析"| EXPLAIN["analyze_question() 数据因素分解<br/>+ 统计相关非因果护栏"]
    RESOLVER -->|"Path 4: CLARIFY 歧义"| CLARIFY["返回结构化澄清问题<br/>不污染 active_context"]

    REUSE & HARNESS & EXPLAIN & CLARIFY --> UPDATE["Evidence-Aware 状态更新 + TurnTrace 落盘"]
```

---

## 二、核心数据结构

定义位于 [data_agent/conversation/models.py](../data_agent/conversation/models.py)：

| 数据结构 | 核心职责 | 关键字段 |
| --- | --- | --- |
| `AnalysisContext` | 结构化业务分析状态 | `original_question`, `standalone_question`, `topic`, `metric_ids`, `tables`, `columns`, `time_range`, `time_field`, `filters`, `group_by`, `granularity`, `sort_by`, `top_k`, `comparison`, `last_sql`, `result_ref`, `receipt_ref`, `decision`, `data_fingerprint`, `metric_fingerprint`, `confirmed_constraints`, `inferred_constraints`, `pending_clarifications` |
| `IntentRoute` | 结构化追问意图与条件变更 | `intent` (`NEW_TASK`/`REFINE`/`DRILL_DOWN`/`COMPARE`/`EXPLAIN`/`VERIFY`/`CLARIFY`), `referenced_turn_ids`, `standalone_question`, `inherited_constraints`, `added_constraints`, `updated_constraints`, `removed_constraints`, `requires_execution`, `ambiguities`, `clarification_question` |
| `TurnRecord` | 单轮完整记录与证据引用 | `turn_id`, `parent_turn_id`, `conversation_id`, `workspace_id`, `raw_question`, `standalone_question`, `context_before`, `context_after`, `context_diff`, `execution_path`, `run_id`, `decision`, `answer`, `result`, `receipt`, `stale_warning`, `trace` |
| `ConversationState` | 持久化会话对象 | `conversation_id`, `workspace_id`, `title`, `active_context`, `turns`, `summary`, `data_fingerprint`, `metric_fingerprint` |

### 证据感知上下文策略（Evidence-Aware Context）
- **绿灯 `AUTO_DELIVER`（且非截断、非空）**：写入可信 `result_ref` / `last_sql`，允许后续极值/排序/核查追问基于完整结果确定性复用。
- **黄灯 `NEEDS_HUMAN_REVIEW`**：仅保留待审核候选证据，**禁止作为已确认事实复用**；后续任何计算追问都会被确定性规则强制走 `recompute`。
- **红灯 `STOP_WITH_DATA_GAP`**：保留拒答缺口证据，不污染上一轮有效分析状态；当用户修正时间范围或更换合法指标后可正常重新执行。
- **数据/指标指纹失效**：每次提问均计算 `(database_path + 表行数/列结构)` 与 `metrics` 的 SHA-256 指纹；一旦发生变化，强制重新执行并在结果中附带失效提示。

---

## 三、后端 API 接口

定义位于 [api/server.py](../api/server.py)，原有 `/analyze`、`/analyze/stream`、`/history` 保持完全不变：

| 方法与路径 | 说明 |
| --- | --- |
| `POST /api/workspaces/{workspace_id}/conversations` | 创建新会话（返回 `conversation_id`） |
| `GET /api/workspaces/{workspace_id}/conversations` | 获取该数据空间下的全部会话摘要 |
| `GET /api/workspaces/{workspace_id}/conversations/{conversation_id}` | 获取完整多轮会话及全部轮次证据（跨 Workspace 隔离） |
| `DELETE /api/workspaces/{workspace_id}/conversations/{conversation_id}` | 删除指定会话 |
| `POST /api/workspaces/{workspace_id}/conversations/{conversation_id}/turns/stream` | 提交新一轮问题（支持 `referenced_turn_id` 与幂等 `client_turn_id`），通过 SSE 流式推送 `context_loaded`、`intent_routed`、`context_resolved`、`question_rewritten`、`evidence_reuse`、`analysis_started`、`sample_start`、`sample_done`、`clarification_requested`、`turn_completed` 及最终 `result` |

---

## 四、本地启动与使用

```bash
# 1. 构建前端（首次或修改前端后）
cd frontend && npm install && npm run build && cd ..

# 2. 启动 VeriAgent Studio（自动托管 API + Vue 3 前端）
.venv/bin/python -m veriagent.api --host 127.0.0.1 --port 8088
```

打开 `http://127.0.0.1:8088`：
- 左侧切换到 **`对话`** Tab，可新建/切换/恢复/删除多轮会话；
- 在连续对话流中，每轮卡片可展开查看 **「本轮分析口径与条件变更」**（继承 / 新增 / 修改 / 移除），并支持一键 **「基于此轮追问」** 或 **「查看审核回执」**。

---

## 五、完整 7 轮演示案例（已在端到端测试中复现）

见 [tests/test_multi_turn_e2e.py](../tests/test_multi_turn_e2e.py)（基于独立小型 DuckDB 夹具自动验证真实数值）：
1. **T1**：`统计2017年各季度已签收订单的支付金额` → `NEW_TASK` / `recompute` → `Q1=150, Q2=200, Q3=300, Q4=1600`（`AUTO_DELIVER`）
2. **T2**：`哪个季度最高？` → `EXPLAIN` / `evidence_reuse`（0 次 SQL）→ `2017-Q4 (1600.0)`
3. **T3**：`排除SP州之后重新计算` → `REFINE` / `recompute` → 继承 2017/已签收/季度，新增排除 SP 州 → `Q2=200, Q3=300, Q4=1600`
4. **T4**：`把第四季度按照月份拆开` → `DRILL_DOWN` / `recompute` → 保留排除 SP 州，时间收窄到 Q4，粒度改为月 → `10月=250, 11月=350, 12月=1000`
5. **T5**：`为什么12月份的金额比较高？` → `EXPLAIN` / `explain_verified` → 查询数据库分解订单量（2 单）与单均支付额（500），并自动附加「统计观察不构成因果证明」限制声明
6. **T6**：`你这个数字是怎么计算的？` → `VERIFY` / `evidence_reuse`（0 次 SQL）→ 读取历史 SQL、数据表、筛选条件与 DuckDB 探针回执
7. **T7**：`现在分析2018年的全部订单` → `NEW_TASK` / `recompute` → 重置 2017/已签收/排除 SP 州旧条件 → 返回全部 3 单

---

## 六、独立多轮评测集与对照实验脚本

- **评测集**：[evaluation/multi_turn_tasks.py](../evaluation/multi_turn_tasks.py) 包含 12 组（`MT01`–`MT12`，共 46 轮）独立多轮对话，覆盖 7 类意图、跨轮引用、歧义澄清与越界恢复，完全独立于冻结 88 题基准。
- **评测指标与对照框架**：[evaluation/multi_turn_benchmark.py](../evaluation/multi_turn_benchmark.py) 与 [scripts/data_agent/run_multi_turn_eval.py](../scripts/data_agent/run_multi_turn_eval.py) 支持 **Baseline A（每轮独立无历史）**、**Baseline B（原始文本拼接）** 与 **Proposed（结构化状态 + 证据感知会话引擎）** 统一对比。

```bash
# 离线校验 12 组多轮评测集完整性
.venv/bin/python -m veriagent.scripts.data_agent.run_multi_turn_eval --mode offline-check

# 使用真实 LLM 运行三方对照实验（需在 .env 配置模型与 API Key）
.venv/bin/python -m veriagent.scripts.data_agent.run_multi_turn_eval \
  --mode live --workspace-id olist --methods baseline_a baseline_b proposed \
  --output results/multi_turn_eval.json
```

---

## 七、已完成能力、未完成能力与已知限制

- **已完成**：Workspace 隔离持久化会话、结构化 `AnalysisContext` 与 7 类意图路由、确定性防绕过策略、证据感知（绿/黄/红/截断/指纹失效）、分层 Token 预算记忆、FastAPI + SSE 多轮流式接口、Vue 3 多轮对话工作台、12 组多轮评测集与对比脚本、离线单测与 7 轮 DuckDB 端到端测试。
- **未完成 / 已知限制**：
  - 真实大模型在 12 组多轮评测集上的 Baseline A / Baseline B / Proposed 实测分数尚未运行在线 API 跑完（严禁虚构指标，待配置配额后通过 `--mode live` 产出真实实验报告）；
  - 确定性复用路径目前支持 `VERIFY` 及常见极值/排名（argmax / argmin / Top-K）查询，复杂派生公式（如自定义同比差值比率）仍保守走 `recompute` 经 DuckDB 实算；
  - 轻量本地 JSON 文件存储适合单机研究与演示，不适用于高并发多节点分布式部署。
