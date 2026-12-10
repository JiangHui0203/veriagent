"""Offline verifier evaluation: frozen gold/mutations plus explicitly selected traces.

The verifier sees only question, SQL, metric IDs, schema and database metadata.
Execution/reference values are used solely here to establish evaluation labels.
No LLM calls, memory writes, repair, or historical trace edits.
"""

from __future__ import annotations

import argparse
from collections import Counter
from datetime import datetime, timezone
import json
from pathlib import Path
import sys
import time

ROOT = Path(__file__).resolve().parents[2]
if __package__ in {None, ""}:
    sys.path.insert(0, str(ROOT.parent))

from veriagent.data_agent.db import DEFAULT_DATABASE_PATH
from veriagent.data_agent.memory.store import digest
from veriagent.data_agent.tools.metric_rules import MACHINE_RULES_VERSION, machine_rules
from veriagent.data_agent.tools.sql_executor import execute_sql
from veriagent.data_agent.tools.sql_semantic_verifier import verify_sql_semantics
from veriagent.evaluation.challenge_catalog import file_sha256, load_tasks, write_json
from veriagent.evaluation.challenge_reference import equal_values


GROUNDING_CODES = {"INVALID_TABLE_REFERENCE", "INVALID_COLUMN_OR_ALIAS_REFERENCE"}


def values(result):
    if not result.ok or result.result["truncated"] or len(result.result["rows"]) != 1:
        return {}
    return dict(zip(result.result["columns"], result.result["rows"][0]))


def confusion(negative, positive):
    fp = sum(c["verification"]["status"] == "FAIL" for c in negative)
    tp = sum(c["verification"]["status"] == "FAIL" for c in positive)
    unknown = sum(c["verification"]["status"] == "UNKNOWN" for c in negative + positive)
    return {"true_positive": tp, "false_positive": fp, "false_negative_including_unknown": len(positive) - tp,
            "precision": tp / (tp + fp) if tp + fp else None,
            "recall": tp / len(positive) if positive else None,
            "false_positive_rate": fp / len(negative) if negative else None,
            "unknown": unknown, "negative_count": len(negative), "positive_count": len(positive)}


def evaluate(*, catalog: Path, database: Path, run_dirs: list[Path], output: Path) -> dict:
    cm, dev = load_tasks(catalog, "dev", database)
    _, test = load_tasks(catalog, "test", database)
    if file_sha256(catalog / "references.json") != cm["files"]["references.json"]:
        raise ValueError("Frozen references changed")
    references = json.loads((catalog / "references.json").read_text())
    tasks = {t["task_id"]: t for t in dev + test}
    cases, excluded = [], []

    def observe(question, sql, metrics, label, task_id, **extra):
        started = time.perf_counter()
        result = verify_sql_semantics(question, sql, metrics, [], database)
        cases.append({"task_id": task_id, "label": label, "family": references[task_id]["family"],
                      "question_sha256": digest(question), "sql": sql, "sql_sha256": digest(sql),
                      "verification_ms": round((time.perf_counter() - started) * 1000, 3),
                      "verification": result.to_dict(), **extra})

    for task_id, ref in references.items():
        task = tasks[task_id]
        if digest(task["question"]) != ref["question_sha256"] or not equal_values(ref["values"], ref["python_values"]):
            raise ValueError("Question or independent reference mismatch")
        for label, field in (("gold", "reference_sql"), ("mutation", "mutation_sql")):
            sql = ref[field]
            replay = execute_sql(sql, database_path=database)
            matches = equal_values(values(replay), ref["values"])
            if not replay.ok or matches != (label == "gold"):
                raise ValueError(f"Invalid executable semantic evaluation label: {task_id}/{label}")
            observe(task["question"], sql, ref["metrics"], label, task_id,
                    mutation=ref["mutation"] if label == "mutation" else None,
                    label_evidence={"executable": True, "matches_independent_reference": matches})
    source_hashes = {}
    for run_dir in run_dirs:
        manifest_path = run_dir / "evaluation_manifest.json"
        manifest = json.loads(manifest_path.read_text())
        if manifest["status"] != "COMPLETED" or manifest["catalog_id"] != cm["catalog_id"]:
            raise ValueError("Only completed runs on the same frozen catalog may be replayed")
        source_hashes[str(manifest_path)] = file_sha256(manifest_path)
        for run in manifest["runs"]:
            trace_path = run_dir / run["group"] / run["run_id"] / "trace.jsonl"
            events = [json.loads(line) for line in trace_path.read_text().splitlines()]
            generated = [e["data"]["sql"] for e in events if e["event_type"] == "sql_generated"]
            if not generated:
                excluded.append({"trace": str(trace_path), "reason": "no_generated_sql"})
                continue
            questions = [e["data"]["question"] for e in events if e["event_type"] == "question_received"]
            task_id = run["task_id"]
            if len(generated) != 1 or questions != [tasks[task_id]["question"]]:
                raise ValueError("Historical question/SQL evidence is inconsistent")
            metrics = [e["data"]["tool_result"]["result"]["metric_id"] for e in events
                       if e["event_type"] == "metric_search_completed" and e["status"] == "success"]
            if set(metrics) != set(references[task_id]["metrics"]):
                excluded.append({"trace": str(trace_path), "reason": "upstream_metric_selection_mismatch"})
                continue
            replay = execute_sql(generated[0], database_path=database)
            matches = equal_values(values(replay), references[task_id]["values"])
            label = "real_correct" if matches else "real_semantic_failure" if replay.ok else "real_execution_failure"
            observe(questions[0], generated[0], metrics, label, task_id,
                    run_id=run["run_id"], group=run["group"], trace=str(trace_path),
                    trace_sha256=file_sha256(trace_path), source_model=manifest["model"],
                    label_evidence={"executable": replay.ok, "matches_independent_reference": matches,
                                    "execution_error_type": replay.error_type})
    subsets = {label: [c for c in cases if c["label"] == label] for label in
               ("gold", "mutation", "real_correct", "real_semantic_failure", "real_execution_failure")}
    by_label = {label: {"total": len(rows), "accepted": sum(c["verification"]["passed"] for c in rows),
                        "rejected": sum(c["verification"]["status"] == "FAIL" for c in rows),
                        "unknown": sum(c["verification"]["status"] == "UNKNOWN" for c in rows),
                        "unique_question_sql_pairs": len({(c["question_sha256"], c["sql_sha256"]) for c in rows})}
                for label, rows in subsets.items()}
    by_family = {family: {"total": sum(c["family"] == family for c in subsets["mutation"]),
                          "detected": sum(c["family"] == family and any(v["code"] not in GROUNDING_CODES for v in c["verification"]["violations"]) for c in subsets["mutation"])}
                 for family in sorted({r["family"] for r in references.values()})}
    false_positives = [c for c in subsets["gold"] + subsets["real_correct"] if c["verification"]["status"] == "FAIL"]
    misses = [c for c in subsets["mutation"] + subsets["real_semantic_failure"] if c["verification"]["status"] != "FAIL"]
    report = {"verifier_version": MACHINE_RULES_VERSION, "mode": "shadow", "enforcement_recommended": False,
              "catalog_id": cm["catalog_id"], "catalog": str(catalog.resolve()),
              "database_sha256": cm["database_sha256"], "source_manifest_hashes": source_hashes,
              "implementation_sha256": {name: file_sha256(ROOT / name) for name in (
                  "data_agent/tools/sql_semantic_verifier.py", "data_agent/tools/metric_rules.py")},
              "machine_rules": {m: machine_rules(m) for r in references.values() for m in r["metrics"]},
              "by_label": by_label, "mutations_by_family": by_family,
              "synthetic_confusion": confusion(subsets["gold"], subsets["mutation"]),
              "historical_semantic_confusion": confusion(subsets["real_correct"], subsets["real_semantic_failure"]),
              "violation_queries_by_code": dict(Counter(code for c in cases for code in {v["code"] for v in c["verification"]["violations"]})),
              "false_positives": [{k: c.get(k) for k in ("label", "task_id", "run_id", "trace")} for c in false_positives],
              "misses": [{k: c.get(k) for k in ("label", "task_id", "run_id", "trace")} for c in misses],
              "excluded": excluded, "cases": cases,
              "limitations": [
                  "已知题目与历史样本参与了实现和调试；这是回归验证，不是未见过的独立测试。",
                  "历史重复及等价 SQL 不是独立的新坏例；本轮真实可执行语义坏例只有 1 条。",
                  "尚未全面检查客户所在州、支付类型/分期资格、重复消费者的条件范围、合格订单的全部支付记录是否计入，以及子表数量阈值是否完全正确。",
                  "不能证明任意算术、NULL 等价性、UDF、复杂布尔谓词、窗口函数、递归 CTE 或集合运算的业务语义。明确识别的非支持结构返回 UNKNOWN，PASS 也只覆盖已实现规则。",
                  "自然语言时间/状态仅支持文档列出的语法；SQL 不支持所有等价改写。",
                  "JOIN 基数依赖当前数据库；若某个额外筛选使子表变为唯一，结构风险检查仍可能误报。",
                  "没有执行拦截、retry、修复或新增模型调用；不以此声称最终回答准确率提升。",
              ]}
    output.mkdir(parents=True, exist_ok=False)
    write_json(output / "semantic_verifier_evaluation.json", report)
    lines = ["# SQL Semantic Verifier v1 评估", "", "模式：Shadow；仅检测，继续原 SQL 执行。评估不调用模型、不更新经验、不修改历史轨迹。", "",
             "## 1. 检查范围", "", "基于 DuckDB 方言 AST、CTE/子查询列来源、指标机器规则及实际 JOIN 基数：", "",
             "- 物理表、列、别名与作用域；schema 错误单列，不计作可执行语义错误的核心收益。",
             "- 订单计数粒度、订单级支付均值、金额来源与聚合方式。",
             "- 实际 JOIN 的行数放大；沿订单键关联图追踪分支，识别已按键聚合的安全分支。",
             "- 真实消费者身份列与 customer_id 关联；支持先按身份去重再计数。",
             "- 每个指标各自的状态和购买/签收半开区间；支持显式状态覆盖和条件聚合。",
             "- 子表行数条件误放在唯一订单键分组上的历史错误。", "",
             "## 2. Gold / mutation / 历史轨迹", "", "| 样本 | 总数 | PASS | FAIL | UNKNOWN | 不同问题与 SQL 组合 |", "|---|---:|---:|---:|---:|---:|"]
    for label, row in by_label.items():
        lines.append(f"| {label} | {row['total']} | {row['accepted']} | {row['rejected']} | {row['unknown']} | {row['unique_question_sql_pairs']} |")
    lines += ["", "Gold 与 mutation 在评估器中重新执行并对照冻结的独立参考，确认 mutation 是可执行但结果错误。Verifier 接口不接收参考答案，也不执行候选 SQL。", "",
              "## 3. Mutation 家族检出", "", "| 家族 | 检出 / 总数 |", "|---|---:|"]
    for family, row in by_family.items():
        lines.append(f"| {family} | {row['detected']} / {row['total']} |")
    lines += ["", "## 4. Precision / Recall / False Positive Rate", "", "正例＝语义错误，负例＝正确 SQL。UNKNOWN 单独报告，正例 UNKNOWN 计作漏检。", "",
              "| 样本来源 | Precision | Recall | False positive rate |", "|---|---:|---:|---:|"]
    for name in ("synthetic_confusion", "historical_semantic_confusion"):
        row = report[name]
        numbers = [f"{row[k]:.1%}" if row[k] is not None else "N/A" for k in ("precision", "recall", "false_positive_rate")]
        lines.append(f"| {name} | {' | '.join(numbers)} |")
    lines += ["", "## 5. 真实 bad case", ""]
    for c in subsets["real_semantic_failure"] + subsets["real_execution_failure"]:
        lines.append(f"- {c['group']}/{c['run_id']}（{c['label']}）：{c['verification']['status']}；" + ", ".join(sorted({v["code"] for v in c["verification"]["violations"]})))
    lines += ["", f"没有生成 SQL 的上游失败等排除记录共 {len(excluded)} 条；它们不是 verifier 已检出的 SQL 错误。", "",
              "## 6. False positive 与漏检", "", f"正确 SQL 的 FAIL：{len(false_positives)}；已知语义正例未检出：{len(misses)}。具体 SQL、期望和观察证据保存在同目录 JSON。", ""]
    for c in false_positives + misses:
        lines.append(f"- {c['label']}/{c['task_id']}/{c.get('run_id', '')}: {c['verification']['status']}")
    lines += ["", "## 7. 明确边界", ""] + [f"- {s}" for s in report["limitations"]]
    lines += ["", "支持的时间语法为“购买/实际签收时间从 YYYY-MM-DD（含）到 YYYY-MM-DD（不含）”；状态支持明确的全状态、状态为某值，以及订单数全状态/支付 delivered 的分指标表达。SQL 使用 AST，不用正则抽取 SQL。", "",
              "## 8. 是否进入 enforcement", "", "本轮不建议进入 enforcement。已知样本上的结果只能作为 v1 回归证据：真实可执行语义坏例数量很少，且实现使用了这些已知样本。应先增加未参与开发的正确等价写法、复杂条件与真实坏例，评估误报与 UNKNOWN 覆盖率。当前实现保持 shadow，不接 Controller、不重试、不修复，也不宣称 Agent 准确率提升。", "",
              "解析器使用 [SQLGlot 的 AST 与作用域/列限定能力](https://sqlglot.com/)，版本固定于 requirements.txt。", ""]
    (output / "semantic_verifier_evaluation.md").write_text("\n".join(lines), encoding="utf-8")
    return report


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--catalog", type=Path, required=True)
    parser.add_argument("--database", type=Path, default=DEFAULT_DATABASE_PATH)
    parser.add_argument("--run-dir", type=Path, action="append", default=[])
    parser.add_argument("--output-root", type=Path)
    args = parser.parse_args()
    stamp = datetime.now(timezone.utc).strftime("%Y%m%dT%H%M%S_%fZ")
    output = args.output_root or ROOT / "results" / f"semantic_eval_{stamp}"
    report = evaluate(catalog=args.catalog, database=args.database, run_dirs=args.run_dir, output=output)
    print(json.dumps({"output": str(output), "by_label": report["by_label"], "mutations_by_family": report["mutations_by_family"]}, indent=2))


if __name__ == "__main__":
    main()
