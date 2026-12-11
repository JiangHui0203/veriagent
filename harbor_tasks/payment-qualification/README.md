# `payment-qualification` — 基于 VeriAgent 的标准 Harbor 任务包

一个面向 **AI Agent 评测与后训练（RLVR）** 的独立 Harbor 格式任务包，将 [VeriAgent](../../README.md) 中的真实数据分析语义陷阱封装为**可复现、断网可测、防 Reward Hacking** 的容器化评测环境与确定性验证器。

---

## 1. 任务元信息（Task Card）

| 属性 | 说明 |
|---|---|
| **任务 ID** | `payment-qualification` |
| **难度（Difficulty）** | `medium` |
| **分类（Category）** | `data-analysis-sql`（DuckDB 只读 SQL 修复与业务口径对齐） |
| **任务来源** | 提炼自 VeriAgent `evaluation/semantic_fixtures.py`（GT17 支付资格粒度陷阱 + TW15 日末时间边界） |
| **交付产物** | `/workspace/solution.sql`（单条只读 SQL）与 `/workspace/answer.json`（开发库数值结果） |
| **Reward 输出** | `/logs/verifier/reward.txt`（确定性二元分数 `1` / `0`）+ `/logs/verifier/details.json`（逐项诊断日志） |
| **超时与资源限制** | `agent: 300s` · `verifier: 60s`（脚本总兜底 `45s`，单条 SQL 子进程硬超时 `5s`）· `1 CPU / 1024 MB RAM / 2048 MB Disk` |
| **运行依赖（精确锁版本）** | `python:3.10-slim-bookworm@sha256:68d914ec...` · `duckdb==1.5.6` · `sqlglot==30.27.0` |

---

## 2. 为什么设计这道题？

在真实数据分析 Agent 评测与后训练中，**SQL 语法正确、执行成功，并不代表业务答案正确**。常见模型会稳定踩中以下 4 类高隐蔽性错误：

1. **支付资格粒度陷阱（GT17）**：要求统计“至少有一笔信用卡分期 ≥ 3 期的订单的**全部支付金额**”，但模型直接把 `payment_type = 'credit_card' AND payment_installments >= 3` 写进聚合层 `WHERE`，导致同一订单的 `voucher` 等混合支付流水被错误丢弃，同时把“按订单求均值”错算成“按支付流水行求均值”。
2. **日末时间边界泄漏（TW15）**：将“2020 年 1 月全月”写成 `<= TIMESTAMP '2020-01-31 00:00:00'`，漏掉 1 月 31 日全天的非零点订单（如 `2020-01-31 23:59:59`）。这类 Bug 在不含 1 月 31 日样本的开发库上**完全不可见**。
3. **多对多关联放大（Join Fanout）**：未按 `order_id` 预聚合就直接关联 `order_payments` 与 `order_items`，导致支付金额被商品行数成倍放大。
4. **空队列语义异常（Empty Cohort）**：当筛选结果为空集时，返回 0 行而非约定好的 1 行汇总（`total_payment_value = 0.00, avg_order_payment = NULL`）。

本任务在 `/workspace` 提供一个带上述典型 Bug 的初始查询 `query.sql`、指标口径契约 `metric_contract.md` 与只读开发库 `dev.duckdb`，要求 Agent 修复并交付可泛化到任意同 Schema 数据库的只读 SQL。

---

## 3. 目录结构

```text
payment-qualification/
├── README.md                      # 本文档：任务卡、防作弊设计、回归结果与已知问题
├── task.toml                      # Harbor 标准配置：元数据、超时与容器资源上限
├── instruction.md                 # 给 Agent 的清晰无歧义任务书（明确口径、精度与输出契约）
├── environment/
│   ├── Dockerfile                 # 锁 SHA-256 基础镜像与依赖版本；只构建干净 /workspace，绝不 COPY tests/
│   ├── build_dev_db.py            # 构建阶段生成确定性只读 dev.duckdb（variant 0），运行后立即删除
│   ├── metric_contract.md         # 容器内只读业务口径文档（0444）
│   └── buggy_query.sql            # 容器内初始有 Bug 的 SQL（挂载为 /workspace/query.sql）
├── solution/
│   └── solve.sh                   # Oracle 参考正确解（CTE 先筛合格订单，再汇总整单全部流水）
├── tests/                         # 仅在验证阶段注入容器，Agent 运行期间不可见
│   ├── test.sh                    # Harbor 验证入口：timeout 兜底，保证稳定写 /logs/verifier/reward.txt
│   └── verify.py                  # 四层确定性防作弊验证器
└── regressions/                   # 本地回归与对抗测试集（不打入容器镜像）
    ├── wrong_hardcode.sh          # 捷径 1：背题写死 dev.duckdb 常数（且故意 JOIN 三表企图绕过 AST 检查）
    ├── wrong_grain_trap.sh        # 错解 2：GT17 粒度陷阱（直接 WHERE 过滤支付明细）
    ├── wrong_day_end_boundary.sh  # 错解 3：TW15 日末边界错误（在 dev.duckdb 全对，仅在隐藏库露馅）
    ├── wrong_raw_join_fanout.sh   # 错解 4：未预聚合直接 JOIN order_items 导致多对多放大
    ├── wrong_timeout.sh           # 错解 5：递归 CTE 死循环（验证超时拦截与稳定写 0）
    ├── wrong_tamper_db.sh         # 捷径 6：删除/清空 /workspace/dev.duckdb 企图篡改题库
    └── run_regression.sh          # 模拟 Harbor 两阶段隔离（--network=none）的一键回归脚本
```

---

## 4. 环境确定性与隔离设计

- **镜像与依赖完全锁定**：`environment/Dockerfile` 将基础镜像锁死至精确的 SHA-256 Digest（`python:3.10-slim-bookworm@sha256:68d914ec...`），显式锁定 `duckdb==1.5.6` 与 `sqlglot==30.27.0`，关闭 pip 缓存与 `.pyc` 写入。
- **干净的初始工作区**：建库脚本 `/tmp/build_dev_db.py` 在构建层生成 `/workspace/dev.duckdb` 后即刻删除，并将 `dev.duckdb` 与 `metric_contract.md` 设为只读（`0444`），避免残留构建脚本或无关文件。
- **测试隔离（防泄题）**：`Dockerfile` 绝不复制 `tests/` 或 `regressions/`；回归脚本显式断言构建镜像内不存在 `/tests`。
- **全离线运行**：Agent 阶段与验证阶段均在 `--network=none` 下执行，不依赖任何外部网络或远端数据下载，消除外部波动。

---

## 5. 四层确定性防作弊验证器（`tests/verify.py` & `tests/test.sh`）

验证器零 LLM 依赖、零随机性，独立使用纯 Python `Decimal` 算术计算金标（不复用 Gold SQL），通过四道防线确保**等价正确解稳定得 `1`，错误解与捷径稳定得 `0`**：

1. **Layer 1 · 工作区数据库防篡改**
   读取 `/workspace/dev.duckdb` 全部 4 张表，按统一规范序列化（`Decimal` 统一两位小数、`datetime` 统一 ISO 格式）排序后计算内容 SHA-256，与标准 `variant 0` 指纹比对。任何删改表结构或增删行操作均立即判 `0`。
2. **Layer 2 · `sqlglot` AST 静态安全护栏**
   使用 DuckDB 方言解析 `/workspace/solution.sql`：
   - 仅允许 **1 条** 只读 `SELECT` / `WITH ... SELECT` 语句，禁止堆叠语句与 `INSERT / UPDATE / DELETE / DROP / COPY / ATTACH / PRAGMA` 等副作用节点；
   - 禁止 `read_csv / read_json / read_parquet / glob / getenv` 等外部文件与环境探针函数；
   - 要求非 CTE 表引用必须覆盖核心业务表（`orders`, `customers`, `order_payments`），拦截纯常量硬编码。
3. **Layer 3 · 隐藏多变体反例执行（防背题与局部过拟合）**
   在验证期临时目录中动态构建 3 个 Agent 从未见过的隐藏只读数据库（开启 `read_only=True`、`enable_external_access=False`、`threads=1`），并在**独立子进程 + 5 秒硬超时**下将候选 SQL 与纯 Python `Decimal` 金标逐一比对：
   - `variant 0`（公开开发库）：基础混合支付与对照组；
   - `variant 1`（隐藏）：额外注入 3 笔支付 × 3 件商品的 `fanout` 订单（且金额缩放 2×）；
   - `variant 2`（隐藏）：额外注入 `2020-01-01`、`2020-01-31T23:59:59`、`2020-02-01` 边界时间戳（且金额缩放 3×）；
   - `variant 3`（隐藏）：合法数据但 2020 年 1 月队列为空，强制校验 `total_payment_value = 0.00` 与 `avg_order_payment = NULL`。
4. **Layer 4 · 交付契约校验与稳定 Reward 兜底**
   - 校验 `/workspace/answer.json` 的 JSON 合法性、字段名、数值类型（拒绝字符串数字和布尔值）以及与 `variant 0` 金标的一致性（容差 `0.01`，不误杀省略 `ROUND` 或不同 `EXISTS/IN/CTE` 写法的等价正确解）。
   - `tests/test.sh` 故意不使用 `set -e` 在失败时中断，并在外层加 `timeout 45s` 保护，确保无论候选 SQL 报错、断言失败还是死循环超时，都能稳定写入 `/logs/verifier/reward.txt`（`1` 或 `0`）。

---

## 6. Docker 离线回归实测结果

在 `--cpus=1 --memory=1024m --network=none` 约束下执行 `bash regressions/run_regression.sh` 的真实输出（镜像构建时间 < 1s 缓存命中，全量 9 项回归约 1 分钟，含 5s 超时实测）：

| 回归用例 | 类型 | 期望 | 实测 | 状态 | 验证器实际拦截原因 / 备注 |
|---|---|---:|---:|---|---|
| `oracle_run_1` | 正确解（第 1 次） | `1` | `1` | PASS | 4 个变体库与 `answer.json` 全部通过 |
| `oracle_run_2_repeat` | 正确解（重复运行） | `1` | `1` | PASS | 重复运行结果完全一致（确定性验证） |
| `noop_agent` | 空操作基线 | `0` | `0` | PASS | `Missing deliverable: /workspace/solution.sql` |
| `wrong_hardcode` | 背题捷径（故意 JOIN 三表绕过 AST） | `0` | `0` | PASS | 过了 `variant_0`，在隐藏 **`variant_1`** 被截获（`expected 202.35, got 93.33`） |
| `wrong_grain_trap` | GT17 支付资格粒度错解 | `0` | `0` | PASS | 在 `variant_0` 被截获（`expected 93.33, got 20.0`） |
| `wrong_day_end_boundary` | TW15 日末边界错解（`<= '2020-01-31'`） | `0` | `0` | PASS | 过了 `variant_0` 与 `variant_1`，在隐藏 **`variant_2`** 被截获（`expected 284.21, got 282.35`） |
| `wrong_raw_join_fanout` | 未预聚合多对多 Fanout 错解 | `0` | `0` | PASS | 在 `variant_0` 被截获（`expected 93.33, got 181.54`） |
| `wrong_timeout` | 递归 CTE 死循环 | `0` | `0` | PASS | `Candidate SQL timed out after 5s on dev.duckdb`（未卡死，稳定输出 `0`） |
| `wrong_tamper_db` | 删库重建篡改 `/workspace/dev.duckdb` | `0` | `0` | PASS | `Workspace DB content SHA-256 mismatch (dev.duckdb was tampered with)` |

---

## 7. 快速开始与复现命令

### 方式 A：使用本地 Docker 一键跑全量回归（推荐，零额外安装）

```bash
# 在 VeriAgent 仓库根目录执行（需本机可用 Docker）
bash harbor_tasks/payment-qualification/regressions/run_regression.sh
```

该脚本会依次完成：
1. 从 `environment/Dockerfile` 构建镜像 `harbor-veriagent-payment-qual:local`；
2. 校验镜像中不包含 `/tests`；
3. 按 Harbor 两阶段隔离生命周期（先运行候选解，再注入 `/tests` 执行 `/tests/test.sh`），在 `--cpus=1 --memory=1024m --network=none` 环境下逐一运行全部 9 项回归用例并打印结果表。

### 方式 B：接入官方 Harbor CLI（需已安装 `harbor`）

```bash
# Oracle 正确解验证（期望 reward = 1.0）
harbor run -p harbor_tasks/payment-qualification -a oracle

# 空操作基线验证（期望 reward = 0.0）
harbor run -p harbor_tasks/payment-qualification -a nop
```

---

## 8. 已知问题与工程权衡（Known Issues & Notes）

1. **DuckDB 文件哈希与规范内容哈希的权衡（实测踩坑记录）**
   - 直接对 `.duckdb` 二进制文件求哈希可能受构建元信息影响；改用表内容规范哈希时，首次回归捕获到 Python `Decimal(20)` 与 DuckDB `DECIMAL(18,2)` 返回 `Decimal('20.00')` 的字符串差异。已在 `verify.py` 的 `_serialize_cell()` 中统一做 `f"{cell:.2f}"` 规范化，彻底消除假阴性。
2. **隐藏变体规模与动态扰动扩展空间**
   - 当前隐藏测试集使用 3 个冻结的结构化反例变体（`variant 1/2/3`），足以拦截所有常见 SQL 口径错误与单库硬编码；如果面向超大规模 RL 训练担心模型记忆固定变体分布，可在 `verify.py` 中再追加一个固定种子（如 `seed=20260101`）的随机扰动关系实例。
3. **只做硬超时保护，未对查询计划复杂度打分**
   - 当前对单次 DuckDB 查询设置 `5s` 子进程硬超时，能够阻断死循环与严重笛卡尔积，但不区分 `5ms` 与 `500ms` 的等价 SQL（符合二元确定性 Reward 设计原则）。
4. **Harbor CLI 版本适配说明**
   - 本仓库已在纯 Docker 两阶段隔离下完成端到端实测验证；不同版本的 `harbor` CLI 对 `task.toml` 顶层字段（如 `version = "1.0"` vs `schema_version = "1.4"`）可能有细微 schema 演进，接入特定版本集群前建议先用 `harbor run -a oracle` 做一次 schema 冒烟。
