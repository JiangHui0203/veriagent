"""Persist individual draws before voting. A stopped job can resume between draws."""
from concurrent.futures import ThreadPoolExecutor, as_completed
import fcntl
import json
import os
from contextlib import contextmanager
from pathlib import Path

from .audit_receipt import build_receipt, render_markdown
from .routing import GREEN, YELLOW, decide
from ..tools.metric_search import METRICS
from ..verification.pipeline import VerificationPipeline


def save(path, value):
    tmp = path.with_suffix(path.suffix + ".tmp")
    with tmp.open("w", encoding="utf-8") as stream:
        json.dump(value, stream, ensure_ascii=False, allow_nan=False)
    tmp.replace(path)


@contextmanager
def run_directory(directory, config, resume):
    if resume:
        if not directory.is_dir():
            raise ValueError("Resume requires an existing run")
    else:
        directory.mkdir(parents=True, exist_ok=False)
    fd = os.open(directory, os.O_RDONLY)
    try:
        fcntl.flock(fd, fcntl.LOCK_EX | fcntl.LOCK_NB)
        path = directory / "run.json"
        if resume and (not path.exists() or json.loads(path.read_text()) != config):
            raise ValueError("Cannot resume with a different sampling configuration")
        if not resume:
            save(path, config)
        for folder in ("tasks", "receipts"):
            (directory / folder).mkdir(exist_ok=True)
        yield
    finally:
        os.close(fd)


def run_tasks(directory, config, tasks, sampler, *, escalate=None, resume=False, sample_workers: int = 1):
    if sample_workers > 1:
        # Warm up cached schema & coverage metadata before spawning worker threads.
        _ = sampler.db.schema
        _ = sampler.db.coverage()
    with run_directory(directory, config, resume):
        for task in tasks:
            key, question = task["task_id"], task["question"]
            if Path(key).name != key:
                raise ValueError("Invalid task ID")
            path = directory / "tasks" / (key + ".json")
            partial = path.with_suffix(".partial.json")
            md = directory / "receipts" / (key + ".md")
            if path.exists():
                row = json.loads(path.read_text())
                if row["question"] != question or len(row["candidates"]) != config["n_samples"]:
                    raise ValueError("Completed task differs from the sampling configuration")
            else:
                row = json.loads(partial.read_text()) if partial.exists() else {
                    "task_id": key, "question": question, "candidates": []}
                candidates = row["candidates"]
                existing_ids = {c["sample"] for c in candidates}
                remaining = [i for i in range(1, config["n_samples"] + 1) if i not in existing_ids]
                if sample_workers <= 1 or len(remaining) <= 1:
                    for i in remaining:
                        candidates.append(sampler.sample(question, i))
                        save(partial, row)
                else:
                    with ThreadPoolExecutor(max_workers=min(sample_workers, len(remaining))) as pool:
                        futures = {pool.submit(sampler.sample, question, i): i for i in remaining}
                        for fut in as_completed(futures):
                            candidates.append(fut.result())
                            candidates.sort(key=lambda c: c["sample"])
                            save(partial, row)
                candidates.sort(key=lambda c: c["sample"])
                refusal_threshold = config.get("refusal_threshold")
                use_vp = bool(config.get("enable_verification_gate", False))
                by_id = {c["sample"]: c for c in candidates}
                if use_vp:
                    verifier = VerificationPipeline(sampler.db, mode="strict")
                    resolved_metrics = [
                        METRICS[mid]
                        for mid in {m for c in candidates for m in (c.get("metric_ids") or [])}
                        if mid in METRICS
                    ]
                    route, receipt, _, _ = verifier.finalize_delivery(
                        candidates,
                        threshold=config["threshold"],
                        refusal_threshold=refusal_threshold,
                        resolved_metrics=resolved_metrics or None,
                        question=question,
                        task_id=key,
                    )
                    row["route"] = route
                    row["receipt"] = receipt
                    top = [by_id[i] for i in route["top2"]]
                    primary = by_id[route["winner"]] if route["winner"] else (top or candidates)[0]
                else:
                    route = row["route"] = decide(
                        candidates,
                        config["threshold"],
                        refusal_threshold=refusal_threshold,
                    )
                    top = [by_id[i] for i in route["top2"]]
                    primary = by_id[route["winner"]] if route["winner"] else (top or candidates)[0]
                    row["receipt"] = build_receipt(
                        primary,
                        sampler.db,
                        decision=route["decision"],
                        votes=route["votes"],
                        total=len(candidates),
                        alternatives=top if route["decision"] == YELLOW else [],
                    )
                row["answer"] = primary.get("answer") if route["decision"] == GREEN else None
                row["delivery"] = {"source": "primary", "decision": route["decision"]}
                if escalate and route["decision"] == YELLOW:
                    handoff = [{"sql": c.get("sql"), "result_columns": (c.get("result") or {}).get("columns"),
                                "first_row": ((c.get("result") or {}).get("rows") or [])[:1],
                                "error": c.get("error")} for c in top]
                    for branch in handoff:
                        if len(json.dumps(branch["first_row"], ensure_ascii=False).encode()) > 1024:
                            branch["first_row"] = []
                            branch["result_preview_truncated"] = True
                    expert = escalate.sample(question, 1, handoff=handoff)
                    reviewed = decide([expert], 1)
                    row["delivery"] = {"source": "escalation", "decision": reviewed["decision"]}
                    row["answer"] = expert.get("answer") if reviewed["decision"] == GREEN else None
                    row["escalation"] = {"model": config["escalate_model"], "candidate": expert,
                        "receipt": build_receipt(expert, sampler.db, decision=reviewed["decision"],
                                                 votes=reviewed["votes"], total=1)}
                save(path, row)
            if not md.exists():
                content = render_markdown(row["receipt"])
                if "escalation" in row:
                    content += "\n### 升级复核\n\n" + render_markdown(row["escalation"]["receipt"])
                tmp = md.with_suffix(".md.tmp")
                tmp.write_text(f"# {key}\n\n{question}\n\n" + content, encoding="utf-8")
                tmp.replace(md)
            partial.unlink(missing_ok=True)
            print(f"{key} {row['route']['decision']} {row['route']['votes']}/{config['n_samples']}", flush=True)
