# VeriAgent LLM-as-Judge 评测与校准分析报告

**Judge 模型**: `deepseek-v4-flash`  
**对比模型 (Pairwise)**: `deepseek-v4-flash-v1` vs. `deepseek-v4-flash-v2`  
**生成时间**: `2026-11-26T17:39:56Z`

> 评测协议：Chain-of-Thought 理由先于结构化 JSON；Pointwise 覆盖 3 个细粒度维度（1-5 分）；Pairwise 采用双向位置互换 + 一致才判胜（CoT + Position-Swap Agreement）校准策略。

## 2. Pairwise 位置偏差检测与校准分析

| 统计项 | 数值 | 说明 |
|--------|------|------|
| 对比任务对总数 | 88 | 每对均执行正序 (A在前) + 反序 (B在前) 共 2 次判定 |
| **位置一致率 (Position Consistency Rate)** | **89.8%** (79/88) | 互换位置后判定完全一致（A=A / B=B / tie=tie）的比例 |
| **位置偏差率 (Position Bias Rate)** | **10.2%** (9/88) | 仅因交换 A/B 顺序就改变胜负判断的比例 |
| 严重反转（Hard Reversal: A↔B） | 0 (0.0%) | 正序判一侧胜、反序判另一侧胜 |
| 轻度偏移（Soft Shift: win↔tie） | 9 (10.2%) | 换序后从分出胜负变为平局（或反之） |
| 首位置偏好 vs 末位置偏好 | Position A: 41 (48.2%) vs Position B: 44 (51.8%) | 跨 2N 轮非平局中先/后出现位置的胜率分布 |

### 2.1 校准前后稳定性对比（CoT + 位置互换一致才判胜）

| 评估模式 | deepseek-v4-flash-v1 胜 | deepseek-v4-flash-v2 胜 | 平局 (Tie) | 顺序敏感度（Win-Rate Swing） | 位置不变量（Order Invariance） |
|----------|---|---|---|----|----|
| 校准前 · 正序单轮 (A→B) | 7 (8.0%) | 37 (42.0%) | 44 (50.0%) | 3.4% | 89.8% |
| 校准前 · 反序单轮 (B→A) | 7 (8.0%) | 34 (38.6%) | 47 (53.4%) | 3.4% | 89.8% |
| **校准后 · 双向一致才判胜** | **4** (4.5%) | **34** (38.6%) | **50** (56.8%) | **0.0%** | **100.0%** |

### 2.2 位置偏差样本明细（Biased Pairs -> Calibrated to Tie）

| Task ID | 正序判胜 (R1) | 反序判胜 (R2) | 反转类型 | 校准结论 |
|---------|--------------|--------------|---------|---------|
| `TW01` | `tie` (pos=tie) | `deepseek-v4-flash-v1` (pos=B) | Soft Shift (win↔tie) | `tie` |
| `TW10` | `deepseek-v4-flash-v1` (pos=A) | `tie` (pos=tie) | Soft Shift (win↔tie) | `tie` |
| `TW14` | `deepseek-v4-flash-v1` (pos=A) | `tie` (pos=tie) | Soft Shift (win↔tie) | `tie` |
| `TW22` | `deepseek-v4-flash-v2` (pos=B) | `tie` (pos=tie) | Soft Shift (win↔tie) | `tie` |
| `GT07` | `deepseek-v4-flash-v2` (pos=B) | `tie` (pos=tie) | Soft Shift (win↔tie) | `tie` |
| `GT10` | `tie` (pos=tie) | `deepseek-v4-flash-v1` (pos=B) | Soft Shift (win↔tie) | `tie` |
| `GT14` | `deepseek-v4-flash-v2` (pos=B) | `tie` (pos=tie) | Soft Shift (win↔tie) | `tie` |
| `DI15` | `tie` (pos=tie) | `deepseek-v4-flash-v1` (pos=B) | Soft Shift (win↔tie) | `tie` |
| `DI18` | `deepseek-v4-flash-v1` (pos=A) | `tie` (pos=tie) | Soft Shift (win↔tie) | `tie` |

## 3. 校准结论与改进建议

- **位置稳定性较好（Consistency = 89.8%，Bias Rate = 10.2%）**：CoT-first 协议有效抑制了位置偏差，双向校准进一步消除了剩余单轮摆动。

---

> [!NOTE]
> - **Cohen's Kappa (κ)**: 扣除随机猜测一致后的净一致率；通常 `0.61–0.80` 为 Substantial，`>0.80` 为 Almost Perfect。
> - **位置偏差率 (Position Bias Rate)**: `1 - 位置一致率`，表示交换 A/B 出现顺序后胜负或平局判断发生改变的样本比例。
> - **一致才判胜策略**: 正序 (A,B) 与反序 (B,A) 必须指向同一胜者模型才判胜；若出现反转或 win↔tie 偏移则校准为 `tie`，使最终胜率具备 100% 顺序不变性。
