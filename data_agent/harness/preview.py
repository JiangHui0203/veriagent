"""Replay a frozen single-sample trace without calling a model."""
import json
from collections import Counter
from pathlib import Path

from veriagent.evaluation.extended_catalog import load_extended_references, load_extended_tasks
from .audit_receipt import ERRORS, build_receipt, inline, render_markdown
from .database import EvidenceDB

ROOT = Path(__file__).resolve().parents[2]
CATALOG = ROOT / "results/extended_catalog_v1"
DATABASE = ROOT / "datasets/olistbr/ecommerce.duckdb"
SFT = ROOT / "results/post_training/policy_v2/benchmark/qwen3-8b-sft-v2/trace.jsonl"
DEEPSEEK = ROOT / "results/benchmark_v2/deepseek-v4-flash/trace.jsonl"
OUTPUT = ROOT / "results/harness_v3"

EXAMPLES = {
    "TW04": "两个季度各有自己的 CASE 窗口，支付表先按订单聚合。",
    "GT01": "在支付表按订单聚合时以 HAVING 筛出至少两条支付记录，再按订单求平均。",
    "TW06": "delivered 写入全局 WHERE，连全部状态的订单数也随之缩小。",
    "GT10": "共享 base CTE 同时筛掉非 SP 和非 delivered 订单，三个指标一起继承了该限制。",
    "TW15": "候选的上界为 4 月 1 日零点（开），包含整个 3 月 31 日。冻结金标取 3 月 31 日零点（闭）。题面写“3 月 31 日含”，此处应由人复核金标的日末解释。",
}


def jsonl(path):
    with Path(path).open(encoding="utf-8") as stream:
        for line in stream:
            if line.strip():
                yield json.loads(line)


def aligned_history(path, questions):
    records = {}
    for row in jsonl(path):
        key = row["task_id"]
        if key in records or row["question"] != questions.get(key) or type(row["e2e_pass"]) is not bool:
            raise ValueError(f"Unpaired, duplicate or invalid history at {key}")
        records[key] = row
    if records.keys() != questions.keys():
        raise ValueError("History and frozen task IDs differ")
    return records


def preview(trace=SFT, database=DATABASE, catalog=CATALOG, out=OUTPUT):
    manifest, tasks = load_extended_tasks(catalog, database)
    questions = {t["task_id"]: t["question"] for t in tasks}
    records = aligned_history(trace, questions)
    refs = load_extended_references(catalog)
    db = EvidenceDB(database)
    out.mkdir(exist_ok=True, parents=True)
    summaries = {}
    census = Counter()
    target = out / "offline_receipts.jsonl"
    with target.with_suffix(".tmp").open("w", encoding="utf-8") as stream:
        for key, record in records.items():
            events = list(jsonl(trace.parent / "traces" / record["run_id"] / "trace.jsonl"))
            metrics = [e["data"]["tool_result"]["result"]["metric_id"] for e in events if
                       e["event_type"] == "metric_search_completed" and e["data"]["tool_result"]["ok"]]
            gaps = [e["data"] for e in events if e["event_type"] == "data_gap_detected"]
            sql = record["generated_sql"]
            c = {"sample": 1, "sql": sql, "metric_ids": metrics,
                 "repairs": sum(e["event_type"] == "sql_repair_generated" for e in events)}
            if gaps:
                c["gap"] = {"trace_event": gaps[-1], "available_tables": list(db.schema)}
            if sql:
                try:
                    c["result"] = db.execute(sql)
                except ERRORS as exc:
                    c["execution_error"] = c["error"] = str(exc)
            receipt = build_receipt(c, db, decision="历史单路回放", votes=int(bool(c.get("result"))),
                                    total=1)
            label = "no_sql" if not sql else "parsed" if receipt["parsed"] else "parse_error"
            census[label] += 1
            row = {"task_id": key, "question": questions[key], "frozen_e2e_pass": record["e2e_pass"],
                   "frozen_failure_mode": record["failure_mode"], "receipt": receipt}
            stream.write(inline(row) + "\n")
            if key in EXAMPLES:
                summaries[key] = row
    target.with_suffix(".tmp").replace(target)
    n, yes = len(tasks), census["parsed"]
    attempted = n - census["no_sql"]
    lines = ["# SFT-v2 冻结轨迹审核回执", "",
             f"冻结 catalog_id　`{manifest['catalog_id']}`。数据库、题面和金标均已通过原清单 SHA-256 校验。",
             "", f"共 {n} 题，{attempted} 题有 SQL，sqlglot 解析成功 {yes}/{attempted}（{yes/attempted:.2%}）。"
             f"以全部题目为分母，AST 覆盖率 {yes}/{n}（{yes/n:.2%}）。"
             f"另有 {census['no_sql']} 题没有 SQL，语法解析失败 {census['parse_error']} 题。",
             "", "每题一条独立历史采样。下列判定沿用冻结评分，数值及行数在本地 DuckDB 重算。"
             "分支一致性只记录实际票数。全量结构化回执见同目录 offline_receipts.jsonl。", ""]
    for key, note in EXAMPLES.items():
        row = summaries[key]
        lines += [f"## {key} · {row['frozen_failure_mode']}", "", questions[key], "", note,
                  "", "冻结金标　`" + inline(refs[key]["gold_result"]) + "`", "",
                  render_markdown(row["receipt"])]
    (out / "offline_receipt_preview.md").write_text("\n".join(lines), encoding="utf-8")
    return dict(census)


if __name__ == "__main__":
    print(preview())
