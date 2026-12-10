"""Validate v2 trace provenance and assemble the two disjoint teacher samples."""

import argparse
import json
from collections import Counter
from datetime import datetime, timezone
from decimal import Decimal
from pathlib import Path

from veriagent.data_agent.db import DEFAULT_DATABASE_PATH
from veriagent.evaluation.extended_catalog import _sha256_file, _write_jsonl, load_extended_references, load_extended_tasks
from veriagent.post_training.catalog_v2 import PT
from veriagent.post_training.sample_teacher import MODEL, balance, read, save


def scored_rows(path, tasks, model, *, partial=False):
    by_id = {t["task_id"]: t for t in tasks}
    rows = {}
    with path.open(encoding="utf-8") as stream:
        for line in stream:
            row = json.loads(line)
            tid = row["task_id"]
            task = by_id.get(tid)
            if (tid in rows or not task or row["question"] != task["question"]
                    or row["is_answerable"] != task["is_answerable"] or row["model"] != model
                    or row.get("agent_mode") != "minimal" or row.get("optimization_profile") != "v2"
                    or not isinstance(row.get("stage_calls"), list) or type(row.get("e2e_pass")) is not bool):
                raise ValueError(f"Conflicting task, model or trace at {path}: {tid}")
            rows[tid] = row
    if not partial and rows.keys() != by_id.keys():
        raise ValueError(f"Incomplete trace at {path}: {len(rows)}/{len(tasks)}")
    return [rows[k] for k in by_id if k in rows]


def catalogs():
    manifest, tasks = load_extended_tasks(PT / "catalog_v2", DEFAULT_DATABASE_PATH)
    original, old = load_extended_tasks(PT / "catalog_300", DEFAULT_DATABASE_PATH)
    increment, new = load_extended_tasks(PT / "catalog_v2/increment", DEFAULT_DATABASE_PATH)
    audit = read(PT / "catalog_v2/validation.json")
    if (len(old) != 300 or len(new) != 120 or tasks != old + new or len({t["task_id"] for t in tasks}) != 420
            or audit["contamination"]["filtered"] or audit["contamination"]["checked"] != 420
            or audit["duckdb"]["answerable_replayed"] != 360 or audit["duckdb"]["raw_detail_join"] != 50
            or audit["original_catalog_id"] != original["catalog_id"]):
        raise ValueError("Invalid v2 catalog or validation receipt")
    refs = load_extended_references(PT / "catalog_v2")
    for path in (PT / "catalog_300", PT / "catalog_v2/increment"):
        if any(refs[k] != r for k, r in load_extended_references(path).items()):
            raise ValueError(f"Reference mismatch in {path}")
    return manifest, tasks, increment


def merge_teacher():
    manifest, tasks, increment = catalogs()
    output = PT / "teacher_v2"
    old = PT / "teacher_300" / MODEL / "trace.jsonl"
    new = output / "increment" / MODEL / "trace.jsonl"
    before = scored_rows(old, tasks[:300], MODEL)
    after = scored_rows(new, tasks[300:], MODEL)
    receipt = read(output / "increment/summary.json")
    if receipt["catalog_id"] != increment["catalog_id"] or receipt["task_count"] != len(after):
        raise ValueError("Sampling receipt belongs to another catalog")
    model_dir = output / MODEL
    model_dir.mkdir(exist_ok=True)
    temp = model_dir / "trace.tmp"
    _write_jsonl(temp, before + after)
    temp.replace(model_dir / "trace.jsonl")
    refs = load_extended_references(PT / "catalog_v2")
    families = {}
    for row in after:
        counts = families.setdefault(refs[row["task_id"]]["template_family"], Counter())
        counts["total"] += 1
        counts["scored_pass"] += int(row["e2e_pass"])
        counts["completed_and_passed"] += int(row["e2e_pass"] and row["agent_status"] == "SUCCESS")
    usage = Counter()
    request_ids = set()
    for path in new.parent.glob("attempts/*/usage.jsonl"):
        for line in path.read_text().splitlines():
            entry = json.loads(line)
            if not entry.get("usage"):
                continue
            rid = entry["request_id"]
            if not rid or rid in request_ids:
                raise ValueError("Missing or duplicate provider receipt")
            request_ids.add(rid)
            usage.update({k: entry["usage"][k] for k in ("prompt_tokens", "completion_tokens", "total_tokens",
                          "prompt_cache_hit_tokens", "prompt_cache_miss_tokens")})
    summary = {"catalog_id": manifest["catalog_id"], "original": len(before), "increment": len(after),
               "passed": sum(r["e2e_pass"] for r in before + after), "increment_by_family": families,
               "source_sha256": {"original": _sha256_file(old), "increment": _sha256_file(new)},
               "retried": receipt["retried_task_ids"], "requests": len(request_ids), "usage": usage,
               "balance_delta_at_completion": receipt["balance_delta"]}
    save(output / "summary.json", summary)
    return summary


def reconcile_billing():
    from veriagent.data_agent.db import PROJECT_DIR
    from veriagent.scripts.data_agent.benchmark_runner import load_model_configs, model_config_to_llm_config
    folder = PT / "teacher_v2/increment"
    summary = read(folder / "summary.json")
    before = read(folder / ".opening_balance.json")
    config, = load_model_configs(PROJECT_DIR / "configs/benchmark_models.yaml", [MODEL])
    end = balance(model_config_to_llm_config(config))
    delta = {k: str(Decimal(before[k]) - Decimal(end[k])) for k in before.keys() & end.keys()}
    data = {"checked_utc": datetime.now(timezone.utc).isoformat(), "task_count": summary["task_count"],
            "at_completion": summary["balance_delta"], "balance_delta": delta}
    save(PT / "teacher_v2/billing.json", data)
    return data


def audit_lengths(model):
    from veriagent.post_training.lengths import distribution, measure
    from veriagent.post_training.pipeline_v2 import make_export
    catalog = PT / "catalog_v2/increment"
    trace = PT / "teacher_v2/increment" / MODEL / "trace.jsonl"
    _, tasks = load_extended_tasks(catalog, DEFAULT_DATABASE_PATH)
    rows = scored_rows(trace, tasks, MODEL)
    samples, _, stats = make_export([("teacher", trace)], catalog)
    raw = []
    for row in rows:
        for call in row["stage_calls"]:
            if call.get("raw_reply"):
                conv = [{"from": {"system": "system", "user": "human", "assistant": "gpt"}[m["role"]],
                         "value": m["content"]} for m in call["messages"]]
                raw.append({"conversations": [*conv, {"from": "gpt", "value": call["raw_reply"]}]})
    data = {"qwen3_all_stage_replies": measure(raw, [], model)["sft"],
            "qwen3_exported_sft": measure(samples, [], model)["sft"], "export": stats,
            "provider_per_task": {k: distribution([r[k] for r in rows]) for k in ("prompt_tokens", "completion_tokens")}}
    save(PT / "teacher_v2/increment_lengths.json", data)
    return data


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    mode = parser.add_mutually_exclusive_group()
    mode.add_argument("--billing", action="store_true", help="refresh account delta without submitting model requests")
    mode.add_argument("--lengths", type=Path, metavar="QWEN_TOKENIZER_DIR")
    args = parser.parse_args()
    if args.billing:
        result = reconcile_billing()
    elif args.lengths:
        result = audit_lengths(args.lengths)
    else:
        result = merge_teacher()
    print(json.dumps(result, ensure_ascii=False))
