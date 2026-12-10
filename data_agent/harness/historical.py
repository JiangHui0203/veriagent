"""One-draw offline routing pilot from archived SFT answers and locally re-executed SQL."""
import json
from pathlib import Path

from veriagent.evaluation.extended_catalog import load_extended_references, load_extended_tasks
from ..runner.answer_validation import verify_answer_values
from .database import EvidenceDB
from .evaluation import evaluate, markdown
from .preview import aligned_history, jsonl
from .runner import save
from .runtime import coverage_gap, refusal_evidence


def historical_report(out, catalog, database, sft, deepseek):
    manifest, tasks = load_extended_tasks(catalog, database)
    questions = {r["task_id"]: r["question"] for r in tasks}
    history, expert = [aligned_history(p, questions) for p in (sft, deepseek)]
    db = EvidenceDB(database)
    records = {}
    receipts = list(jsonl(out / "offline_receipts.jsonl"))
    if len(receipts) != len(tasks):
        raise ValueError("Generate the full receipt preview before the historical pilot")
    for r in receipts:
        key = r["task_id"]
        receipt = r["receipt"]
        old = history[key]
        if r["question"] != questions[key] or receipt["reproduce"]["sql"] != old["generated_sql"]:
            raise ValueError(f"Receipt and history disagree for {key}")
        c = {"sample": 1, "sql": old["generated_sql"], "result": receipt["result"], "status": "failed"}
        if old["refusal_triggered"]:
            event = receipt["confidence"]["gap_evidence"]["trace_event"]
            gap = coverage_gap(questions[key], db) or refusal_evidence(questions[key], event["metric_query"], db)
            if gap:
                c.update(status="gap", gap=gap)
        elif old["agent_status"] == "SUCCESS" and c["result"]:
            summary = json.loads((sft.parent / "traces" / old["run_id"] / "run_summary.json").read_text())
            try:
                verified = verify_answer_values(summary["final_answer"], c["result"],
                    [{"metric_id": col} for col in summary["final_answer"]["key_values"]])
            except ValueError as exc:
                c["error"] = str(exc)
            else:
                c.update(status="verified", answer=verified)
        records[key] = {"candidates": [c]}
    report = evaluate(records, load_extended_references(catalog), [1], {k: r["e2e_pass"] for k, r in history.items()},
                      {k: r["e2e_pass"] for k, r in expert.items()})
    report["source"] = {"mode": "archived_sft_v2_single_draw", "catalog_id": manifest["catalog_id"],
                        "sft": str(sft), "deepseek": str(deepseek)}
    save(out / "historical_n1_evaluation.json", report)
    path = out / "historical_n1_evaluation.md"
    path.write_text("# 历史单路回放（n=1）\n\n使用落盘的 SFT-v2 SQL、末答与拒答记录，"
                    "重新验证后应用 v3 分流。这次回放没有新采样，未运行 v3 的生成和修复阶段。\n\n" +
                    markdown(report).replace("# Harness v3 离线评测\n\n", ""), encoding="utf-8")
    return path
