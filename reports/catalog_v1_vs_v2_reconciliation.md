# `olist_extended_v1` vs `olist_extended_v2` 双口径对账报告

> **目的**：在不破坏历史冻结基线 `olist_extended_v1`（`catalog_id = 1e760359ffc2`，用于复现既有公开报告）的前提下，透明披露 `olist_extended_v2`（`catalog_id = ee0d0c1eb02d`）修复 11 道 `TW*` 时间窗口题日末零点截断（`<= TIMESTAMP 'YYYY-MM-DD'` → 半开区间 `< TIMESTAMP '<next_day>'`）后对全部历史模型真实 Trace 的重评结果。

---

## 1. Catalog 身份指纹

| 版本 | 路径 | `catalog_id`（前 12 位） | 总题数 | 变更题数 | 变更原因 |
|---|---|---|---:|---:|---|
| `olist_extended_v1` | `results/extended_catalog_v1` | `1e760359ffc2` | 88 | —（冻结保留） | 历史基线；11 道 `TW*` 题金标 SQL 使用闭区间 `<= TIMESTAMP 'YYYY-MM-DD'`（截断末日 `00:00:01`–`23:59:59` 订单） |
| `olist_extended_v2` | `results/extended_catalog_v2` | `ee0d0c1eb02d` | 88 | 11 | 统一改为半开区间 `< TIMESTAMP '<next_day>'`，与题面“含两端（全天）”口径一致；其余 77 题逐字节不变 |

---

## 2. 11 道变更题目金标数值对账

| Task ID | `v1` 金标结果（零点截断） | `v2` 金标结果（半开区间含末日全天） | 说明 |
|---|---|---|---|
| `TW01` | `order_count_2017=43357`, `payment_value_2017=6912975.54`, `order_count_2018=52783`, `payment_value_2018=8452975.20` | `order_count_2017=43428` (+71), `payment_value_2017=6922900.24`, `order_count_2018=52783`, `payment_value_2018=8452975.20` | 补回 `2017-12-31` 全天 71 笔已签收订单 |
| `TW02` | `payment_value_yoy_growth=2338140.60` | `payment_value_yoy_growth=2352582.03` | 补回 `2017-03-31` 与 `2018-03-31` 末日订单 |
| `TW03` | `order_count_mom_change=2707` | `order_count_mom_change=2811` | 补回 `2017-10-31` 与 `2017-11-30` 末日订单 |
| `TW09` | `unique_customers_change=15188` | `unique_customers_change=15166` | 补回 `2017-06-30` 与 `2017-12-31` 末日客户 |
| `TW11` | `item_revenue=7218125.12`, `freight_value=1233459.65` | `item_revenue=7218125.12`, `freight_value=1233459.65` | `2018-12-31` 无数据，数值不变、SQL 规范化 |
| `TW13` | `payment_value_ratio=0.8791` | `payment_value_ratio=0.8961` | 补回 `2018-03-31` 与 `2018-06-30` 末日订单 |
| `TW15` | `avg_order_payment=153.3324` | `avg_order_payment=153.4782` | 补回 `2018-03-31` 末日订单（历史案例 `TW15`） |
| `TW16` | `order_count=2129`, `payment_value=352480.98` | `order_count=2133` (+4), `payment_value=352649.19` | 补回末日 4 笔订单 |
| `TW20` | `item_revenue=409186.48`, `freight_value=66113.44` | `item_revenue=421923.37`, `freight_value=68127.00` | 补回末日商品销售额与运费 |
| `TW24` | `payment_value=4596.90`, `item_revenue=3979.90`, `freight_value=617.01` | `payment_value=4596.90`, `item_revenue=3979.90`, `freight_value=617.01` | 末日无符合条件订单，数值不变、SQL 规范化 |
| `TW25` | `order_count_2017=43357`, `avg_order_payment_2017=159.4431`, `order_count_2018h1=40150`, `avg_order_payment_2018h1=159.9291` | `order_count_2017=43428`, `avg_order_payment_2017=159.4110`, `order_count_2018h1=40273`, `avg_order_payment_2018h1=159.9001` | 补回 `2017-12-31` (+71) 与 `2018-06-30` (+123) |

---

## 3. 5 组历史真实模型 Trace 双口径重评结果

所有数据直接基于原 Trace 中记录的 `exec_result` 对照 `v1` 与 `v2` 金标重新打分（0 次新模型调用）：

| 模型 / 运行 | `v1` 通过率（冻结历史基线） | `v2` 通过率（修正半开边界） | 变化（Δ） | 翻转题目（`v1 → v2`） |
|---|---:|---:|---:|---|
| `deepseek-v4-flash (v1)` | 50/88 (**56.8%**) | 53/88 (**60.2%**) | +3 (+3.4 pp) | `TW15`, `TW16`, `TW20` (`False → True`) |
| `deepseek-v4-flash (v2)` | 75/88 (**85.2%**) | 79/88 (**89.8%**) | +4 (+4.5 pp) | `TW15`, `TW16`, `TW20`, `TW25` (`False → True`) |
| `qwen3-8b-base` | 28/88 (**31.8%**) | 26/88 (**29.5%**) | -2 (-2.3 pp) | `TW15`, `TW20` (`True → False`) |
| `qwen3-8b-sft-v2` | 44/88 (**50.0%**) | 47/88 (**53.4%**) | +3 (+3.4 pp) | `TW15`, `TW16`, `TW20` (`False → True`) |
| `qwen3-8b-dpo-v2` | 41/88 (**46.6%**) | 44/88 (**50.0%**) | +3 (+3.4 pp) | `TW15`, `TW16`, `TW20` (`False → True`) |

### 核心结论

1. **历史实验排序与核心结论 100% 保持不变**：
   - `deepseek-v4-flash` 的 `v1 → v2` 提升：`+25`（`+28.4 pp`）in `v1` vs `+26`（`+29.5 pp`）in `v2`。
   - `Qwen3-8B` 排序严格保持 `SFT-v2 (53.4%) > DPO-v2 (50.0%) > Base (29.5%)`；在修正 `v1` 午夜误杀后，`Base → SFT-v2` 实际净提升从 `+16`（`+18.2 pp`）扩大至 **`+21`（`+23.9 pp`）**，因为 Base 原本恰好与 `v1` 犯了相同的 `<=` 截断错误，而 `SFT-v2` 学会了正确的半开区间写法。
   - `DPO-v2` 在两套口径下均稳定落后 `SFT-v2` 3 题（`-3.4 pp`），验证了 `G6` on-policy 门禁拦截 `train_v2/dpo_train.json` 的必要性。
2. **评测使用约定**：
   - 对比历史公开基线时，显式使用 `results/extended_catalog_v1`（不可修改）；
   - 新开发迭代、回归门禁与治理归因统一使用 `results/extended_catalog_v2`（同时在 `BenchmarkRegistry` 与 `build_full_contamination_guard()` 中双集受保护防污染）。
