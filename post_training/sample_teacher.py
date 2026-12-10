"""Collect one minimal/v2 teacher run per task, retaining receipts and any network retry."""

import argparse
import fcntl
import json
import socket
import ssl
import urllib.error
import urllib.request
from concurrent.futures import ThreadPoolExecutor, as_completed
from datetime import datetime, timezone
from decimal import Decimal
from http.client import IncompleteRead, RemoteDisconnected
from pathlib import Path

from veriagent.data_agent import DataAgentRunner
from veriagent.data_agent.db import DEFAULT_DATABASE_PATH, PROJECT_DIR
from veriagent.data_agent.llm.client import LLMClient, _http_transport
from veriagent.data_agent.tools.registry import create_registry
from veriagent.evaluation.benchmark_report import TraceWriter
from veriagent.evaluation.benchmark_scoring import aggregate_scores
from veriagent.evaluation.extended_catalog import load_extended_references, load_extended_tasks
from veriagent.scripts.data_agent.benchmark_runner import load_model_configs, model_config_to_llm_config, run_single_task


MODEL = "deepseek-v4-flash"


def read(path):
    return json.loads(path.read_text(encoding="utf-8"))


def save(path, value):
    tmp = path.with_suffix(".tmp")
    tmp.write_text(json.dumps(value, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
    tmp.replace(path)


def balance(config):
    request = urllib.request.Request(config.base_url.rstrip("/") + "/user/balance",
                                     headers={"Authorization": "Bearer " + config.api_key})
    with urllib.request.urlopen(request, timeout=30) as response:
        data = json.load(response)
    return {entry["currency"]: entry["total_balance"] for entry in data["balance_infos"]}


def network_interruption(exc):
    if isinstance(exc, urllib.error.HTTPError):
        return False
    reason = exc.reason if isinstance(exc, urllib.error.URLError) else exc
    if isinstance(reason, ssl.SSLCertVerificationError):
        return False
    return isinstance(reason, (ConnectionError, TimeoutError, socket.gaierror, ssl.SSLError,
                               IncompleteRead, RemoteDisconnected))


def sample(task, reference, config, database, root):
    tid = task["task_id"]
    for attempt in (1, 2):
        run_id = tid + ("_r01" if attempt == 1 else "_r01_netretry")
        folder = root / "attempts" / run_id
        score = folder / "score.jsonl"
        receipts = folder / "usage.jsonl"
        if not score.exists():
            # An incomplete on-disk attempt must not silently reissue paid requests.
            folder.mkdir(parents=True, exist_ok=False)
            def transport(url, payload, headers, timeout):
                entry = {"task_id": tid, "run_id": run_id, "at": datetime.now(timezone.utc).isoformat()}
                try:
                    response = _http_transport(url, payload, headers, timeout)
                except (OSError, ValueError, IncompleteRead) as exc:
                    entry["network_interruption"] = network_interruption(exc)
                    if isinstance(exc, IncompleteRead):
                        raise ConnectionResetError("Incomplete provider response") from exc
                    raise
                else:
                    entry.update(created=response.get("created"), model=response.get("model"),
                                 request_id=response.get("id"), usage=response.get("usage"))
                    return response
                finally:
                    with receipts.open("a", encoding="utf-8") as stream:
                        stream.write(json.dumps(entry, ensure_ascii=False) + "\n")
            runner = DataAgentRunner(llm_client=LLMClient(config, transport), tool_registry=create_registry(database),
                                     trace_root=root / "traces", execution_backend="local-api", recovery_policy="off",
                                     max_model_requests=7, optimization_profile="v2")
            temp_score = score.with_suffix(".tmp")
            with TraceWriter(temp_score) as writer:
                row = run_single_task(runner=runner, task=task, reference=reference, model_name=MODEL,
                                      run_id=run_id, trace_writer=writer, request_interval=0)
            temp_score.rename(score)
        else:
            row = read(score)
        if (row["task_id"], row["question"], row["run_id"]) != (tid, task["question"], run_id):
            raise ValueError(f"Inconsistent saved attempt: {run_id}")
        if attempt == 1 and row.get("agent_error_type") == "LLM_API_ERROR" and receipts.is_file():
            last = json.loads(receipts.read_text().splitlines()[-1])
            if last.get("network_interruption") is True:
                continue
        return row, attempt


def run(args):
    catalog = args.catalog.resolve()
    manifest, tasks = load_extended_tasks(catalog, args.database)
    refs = load_extended_references(catalog)
    ids = [t["task_id"] for t in tasks]
    if len(set(ids)) != len(ids) or set(ids) != refs.keys():
        raise ValueError("Training task IDs and references must correspond one to one")
    mc, = load_model_configs(PROJECT_DIR / "configs/benchmark_models.yaml", [MODEL])
    config = model_config_to_llm_config(mc)
    if not config.api_key or config.api_key == "EMPTY":
        raise ValueError("Teacher API credential is unavailable")
    root = args.output_dir.resolve()
    root.mkdir(parents=True, exist_ok=True)
    model_root = root / MODEL
    meta = {"catalog_id": manifest["catalog_id"], "model": MODEL, "config": mc,
            "profile": "v2", "agent_mode": "minimal", "repeats": 1, "task_count": len(tasks)}
    with (root / ".lock").open("a") as lock:
        fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
        path = root / "run.json"
        if path.exists() and read(path) != meta:
            raise ValueError("Output already belongs to another catalog or model configuration")
        save(path, meta)
        if (root / "summary.json").exists():
            print(f"Completed run at {root}", flush=True)
            return
        model_root.mkdir(exist_ok=True)
        before = root / ".opening_balance.json"
        if not before.exists():
            snapshot = balance(config)
            before.touch(mode=0o600, exist_ok=False)
            before.write_text(json.dumps(snapshot), encoding="utf-8")
        results = {}
        with ThreadPoolExecutor(max_workers=args.workers) as pool:
            futures = [pool.submit(sample, t, refs[t["task_id"]], config, args.database, model_root) for t in tasks]
            for f in as_completed(futures):
                row, attempt = f.result()
                results[row["task_id"]] = (row, attempt)
                print(f"{len(results)}/{len(tasks)} {row['run_id']} {row['failure_mode']}", flush=True)
        effective = [results[tid][0] for tid in ids]
        temp = model_root / "trace.tmp"
        with temp.open("w", encoding="utf-8") as stream:
            for row in effective:
                stream.write(json.dumps(row, ensure_ascii=False) + "\n")
        temp.replace(model_root / "trace.jsonl")
        start = read(before)
        end = balance(config)
        cost = {c: str(Decimal(start[c]) - Decimal(end[c])) for c in start.keys() & end.keys()}
        save(root / "summary.json", {**meta, "overall": aggregate_scores(effective),
             "retried_task_ids": [tid for tid in ids if results[tid][1] == 2], "balance_delta": cost})
        print(f"Completed {len(effective)} tasks at {model_root}", flush=True)


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--catalog", type=Path, required=True)
    parser.add_argument("--output-dir", type=Path, required=True)
    parser.add_argument("--database", type=Path, default=DEFAULT_DATABASE_PATH)
    parser.add_argument("--workers", type=int, default=4)
    args = parser.parse_args()
    if args.workers < 1:
        parser.error("--workers must be positive")
    run(args)


if __name__ == "__main__":
    main()
