"""Offline policy scoring. The model and the router never receive gold answers."""
from __future__ import annotations

import json
from math import comb

from veriagent.evaluation.benchmark_scoring import score_sample
from veriagent.evaluation.extended_catalog import load_extended_references, load_extended_tasks
from veriagent.evaluation.regression_report import exact_mcnemar_p_value
from .preview import aligned_history
from .routing import GREEN, RED, YELLOW, clusters, decide


def correctness(task_id, c, ref, *, completion=True):
    return score_sample(task_id=task_id, is_answerable=ref["is_answerable"],
                        gold_result=ref["gold_result"], refusal_triggered=c["status"] == "gap",
                        exec_ok=c["result"] is not None, exec_error=c.get("execution_error"),
                        exec_result=c["result"], require_completion=completion,
                        agent_status="FAILED" if c["status"] == "failed" else "SUCCESS")["e2e_pass"]


def ratio(value, count):
    return value / count if count else None


def paired(before, after):
    if not before or before.keys() != after.keys():
        raise ValueError("McNemar requires the same nonempty task IDs")
    fixed = sum(after[k] and not v for k, v in before.items())
    regressed = sum(not after[k] and v for k, v in before.items())
    return {"paired_count": len(before), "fixed": fixed, "regressed": regressed,
            "p_value": exact_mcnemar_p_value(fixed, regressed)}


def evaluate(records, refs, thresholds, baseline, expert, *, refusal_threshold=None):
    if not records or records.keys() != refs.keys() or refs.keys() != baseline.keys() or refs.keys() != expert.keys():
        raise ValueError("Scoring requires identical task IDs in all inputs")
    n = len(next(iter(records.values()))["candidates"])
    if n < 1 or any(len(r["candidates"]) != n for r in records.values()):
        raise ValueError("Incomplete candidate set")
    scores = {key: {c["sample"]: correctness(key, c, refs[key]) for c in r["candidates"]} for key, r in records.items()}
    executed_scores = {key: {c["sample"]: correctness(key, c, refs[key], completion=False)
                             for c in r["candidates"]} for key, r in records.items()}
    executions = {key: clusters(r["candidates"], executed=True) for key, r in records.items()}
    total = len(records)
    sampling = {}
    for k in range(1, n + 1):
        possible = comb(n, k)
        hits = majority = 0
        for key, r in records.items():
            hits += possible - comb(n - sum(scores[key].values()), k)
            for g in executions[key]:
                if not executed_scores[key][g["samples"][0]]:
                    continue
                size = len(g["samples"])
                majority += sum(comb(size, j) * comb(n - size, k - j)
                                for j in range(k // 2 + 1, min(size, k) + 1))
        sampling[k] = {"pass_at_k": hits / (total * possible), "exec_maj_at_k": majority / (total * possible)}
    summaries, pareto = [], []
    for threshold in thresholds:
        green = yellow = red = green_hits = handoff_hits = 0
        outcomes, routed, details = {}, {}, {}
        for key, row in records.items():
            route = decide(row["candidates"], threshold, refusal_threshold=refusal_threshold)
            decision = route["decision"]
            correct = scores[key].get(route["winner"], False)
            green += decision == GREEN
            yellow += decision == YELLOW
            red += decision == RED
            green_hits += decision == GREEN and correct
            hit = any(executed_scores[key][idx] for idx in route["top2"])
            handoff_hits += decision == YELLOW and hit
            outcomes[key] = decision != YELLOW and correct
            routed[key] = expert[key] if decision == YELLOW else outcomes[key]
            failure = ("correct" if outcomes[key] else "other_error" if decision == YELLOW else
                       "over_refusal" if decision == RED else "scope_error" if refs[key]["is_answerable"] else "missed_refusal")
            details[key] = {"task_id": key, "decision": decision, "e2e_pass": outcomes[key],
                            "is_answerable": refs[key]["is_answerable"], "refusal_triggered": decision == RED,
                            "exec_ok": True if decision == GREEN else None, "failure_mode": failure,
                            "category": refs[key].get("category"), "difficulty": refs[key].get("difficulty"),
                            "top2": route["top2"], "handoff_hit": hit if decision == YELLOW else None,
                            "candidate_e2e_pass": scores[key]}
        summaries.append({"threshold": threshold, "n_samples": n, "green": green, "yellow": yellow, "red": red,
                          "green_correct": green_hits, "green_wrong": green - green_hits, "handoff_hits": handoff_hits,
                          "selective_accuracy": ratio(green_hits, green), "auto_delivery_coverage": green / total,
                          "silent_failure_rate": (green - green_hits) / total,
                          "handoff_top2_hit_rate": ratio(handoff_hits, yellow),
                          "e2e_pass_count": sum(outcomes.values()), "e2e_pass_rate": sum(outcomes.values()) / total,
                          "mcnemar_vs_sft_v2": paired(baseline, outcomes), "tasks": details})
        pareto.append({"policy": f"{threshold}/{n} + DeepSeek-v2", "escalations": yellow,
                       "expert_fraction": yellow / total, "accuracy": sum(routed.values()) / total,
                       "mcnemar_vs_sft_v2": paired(baseline, routed)})
    pareto += [{"policy": "SFT-v2", "escalations": 0, "expert_fraction": 0, "accuracy": sum(baseline.values()) / total},
               {"policy": "DeepSeek-v2", "escalations": total, "expert_fraction": 1, "accuracy": sum(expert.values()) / total}]
    for row in pareto:
        row["non_dominated"] = not any(other["accuracy"] >= row["accuracy"] and
            other["escalations"] <= row["escalations"] and (other["accuracy"] > row["accuracy"] or
            other["escalations"] < row["escalations"]) for other in pareto)
    return {"task_count": total, "n_samples": n, "sampling": sampling, "thresholds": summaries, "routing_pareto": pareto}


def pct(x):
    return "—" if x is None else f"{x:.2%}"


def markdown(report):
    n = report["n_samples"]
    lines = ["# Harness v3 离线评测", "", f"配对题数 {report['task_count']}，每题 {n} 个独立候选。",
             "", "Pass@k 统计均匀抽取 k 路时至少一路通过的概率。Exec-Maj@k 要求同一个正确执行结果簇"
             "（含相同证据的拒答簇）取得严格过半票，按实算值评分。两个指标均按题等权。", "",
             "| k | Pass@k | Exec-Maj@k |", "|---:|---:|---:|"]
    for k, row in report["sampling"].items():
        lines.append(f"| {k} | {pct(row['pass_at_k'])} | {pct(row['exec_maj_at_k'])} |")
    lines += ["", "绿灯准确率的分母是绿灯题数，覆盖率与静默翻车率的分母均为全部题，静默翻车分子是错误绿灯。"
              "Top-2 命中率按移交卡实算值或拒答证据评分，以全部黄灯为分母。分母为零记作 —。自主 e2e_pass 计入正确绿灯及正确红灯；"
              "待人工处理题计为未完成。McNemar 使用同题历史 SFT-v2 端到端结果，双侧精确检验。", "",
              "| 票数 | 绿/黄/红 | 绿灯准确率 | 绿灯覆盖率 | 静默翻车率 | 黄灯 Top-2 命中率 | 自主 E2E | McNemar p |",
              "|---|---|---:|---:|---:|---:|---:|---:|"]
    for r in report["thresholds"]:
        lines.append(f"| {r['threshold']}/{n} | {r['green']}/{r['yellow']}/{r['red']} | " +
                     " | ".join(pct(r[k]) for k in ("selective_accuracy", "auto_delivery_coverage", "silent_failure_rate",
                     "handoff_top2_hit_rate", "e2e_pass_rate")) + f" | {r['mcnemar_vs_sft_v2']['p_value']:.5g} |")
    lines += ["", "## 离线路由帕累托表", "", "黄灯取相同题目的历史 DeepSeek v2 一次作答。"
              "比较维度为专家调用比例和全题准确率。表中未估算两种模型的价格或延迟。", "",
              "| 策略 | 专家调用题数 | 专家比例 | E2E | 帕累托前沿 |", "|---|---:|---:|---:|---|"]
    for r in report["routing_pareto"]:
        lines.append(f"| {r['policy']} | {r['escalations']} | {pct(r['expert_fraction'])} | {pct(r['accuracy'])} | "
                     + ("是" if r["non_dominated"] else "否") + " |")
    if "online_escalation" in report:
        v = report["online_escalation"]
        lines += ["", f"在线升级模型 `{v['model']}` 实际处理 {v['count']} 题，通过 {v['escalated_correct']} 题。"
                  f"按部署阈值计算，升级后全题端到端通过率为 {pct(v['end_to_end_accuracy'])}。"]
    return "\n".join(lines) + "\n"


def analyze(run, catalog, sft, deepseek, thresholds):
    manifest, tasks = load_extended_tasks(catalog, verify_db=False)
    config = json.loads((run / "run.json").read_text())
    if manifest["catalog_id"] != config["catalog_id"]:
        raise ValueError("Run was sampled on a different catalog")
    questions = {t["task_id"]: t["question"] for t in tasks}
    sft_rows, expert_rows = [aligned_history(p, questions) for p in (sft, deepseek)]
    records = {}
    for key, question in questions.items():
        row = json.loads((run / "tasks" / (key + ".json")).read_text())
        if (row["task_id"] != key or row["question"] != question or
                [c["sample"] for c in row["candidates"]] != list(range(1, config["n_samples"] + 1))):
            raise ValueError(f"Wrong or incomplete samples for {key}")
        records[key] = row
    refs = load_extended_references(catalog)
    report = evaluate(records, refs, thresholds,
                      {k: r["e2e_pass"] for k, r in sft_rows.items()},
                      {k: r["e2e_pass"] for k, r in expert_rows.items()})
    report["config"] = config
    report["historical_traces"] = {"sft_v2": str(sft), "deepseek_v2": str(deepseek)}
    observed = {key: correctness(key, row["escalation"]["candidate"], refs[key])
                for key, row in records.items() if "escalation" in row}
    if observed:
        deployed = {key: (observed[key] if key in observed else correctness(
            key, next(c for c in row["candidates"] if c["sample"] == row["route"]["winner"]), refs[key]))
            for key, row in records.items()}
        report["online_escalation"] = {"model": config["escalate_model"], "count": len(observed),
            "escalated_correct": sum(observed.values()), "end_to_end_accuracy": sum(deployed.values()) / len(records),
            "mcnemar_vs_sft_v2": paired({k: r["e2e_pass"] for k, r in sft_rows.items()}, deployed)}
    return report


def export_traces(report, run):
    """Use the historical trace.jsonl format for the existing regression_report CLI."""
    for policy in report["thresholds"]:
        dest = run / "thresholds" / f"{policy['threshold']}of{report['n_samples']}"
        dest.mkdir(parents=True, exist_ok=True)
        target = dest / "trace.jsonl"
        tmp = target.with_suffix(".tmp")
        with tmp.open("w", encoding="utf-8") as stream:
            for key, item in policy["tasks"].items():
                record = {**item, "run_id": key + "_r01", "model": report["config"]["model"]}
                stream.write(json.dumps(record, ensure_ascii=False) + "\n")
        tmp.replace(target)
