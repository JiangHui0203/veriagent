"""Frozen, budgeted three-condition schema recovery experiments and replay."""

from __future__ import annotations

from collections import Counter
from datetime import datetime
import importlib.metadata
import json
from pathlib import Path
import platform
import time

from ..data_agent.db import available_table_catalog
from ..data_agent.llm.client import LLMClient, RequestBudget
from ..data_agent.memory.store import digest
from ..data_agent.runner.minimal_runner import DataAgentRunner
from ..data_agent.tools.metric_search import METRICS
from ..data_agent.tools.registry import create_registry
from ..data_agent.trace import load_trace
from .challenge_catalog import file_sha256, load_tasks, write_json
from .challenge_reference import equal_values
from .memory_metrics import summarize_group
from .recovery_statistics import paired_difference


POLICIES = ("off", "generic_retry", "diagnostic_repair")
ROOT = Path(__file__).resolve().parents[1]


def implementation_snapshot():
    files = {str(p.relative_to(ROOT)): file_sha256(p)
             for folder in ("data_agent", "evaluation", "scripts") for p in sorted((ROOT / folder).rglob("*.py"))}
    for name in ("requirements.txt", "requirements-dev.txt", "pyproject.toml"):
        if (ROOT / name).is_file():
            files[name] = file_sha256(ROOT / name)
    return {"files": files, "sha256": digest(files), "python": platform.python_version(),
            "dependencies": {name: importlib.metadata.version(name) for name in ("duckdb", "sqlglot", "python-dotenv")}}


def generation_config(client):
    return {key: getattr(client.config, key) for key in (
        "base_url", "model", "temperature", "max_tokens", "timeout_seconds", "allow_json_repair", "thinking")}


def snapshots_from_run(source: Path, database: Path, client: LLMClient, *, kind: str):
    """Only off/no-memory failures. Never read reference answers or score files."""
    if kind not in {"historical", "natural"}:
        raise ValueError("Use historical or natural source kind")
    source = source.resolve()
    manifest = json.loads((source / "evaluation_manifest.json").read_text())
    if manifest["status"] != "COMPLETED" or manifest["model"] != client.model:
        raise ValueError("Replay requires a completed run with the same model")
    if kind == "natural" and (manifest.get("experiment") != "schema_recovery_v0" or manifest.get("mode") != "end_to_end"):
        raise ValueError("Natural replay requires a new recovery end-to-end experiment")
    catalog = Path(manifest["catalog"])
    load_tasks(catalog, manifest["split"], database)
    if kind == "natural" and (manifest["implementation"] != implementation_snapshot() or manifest["generation"] != generation_config(client)):
        raise ValueError("Natural replay implementation/configuration differs from its source")
    snapshots = []
    for row in manifest["runs"]:
        if row["group"] not in {"off", "without_memory"}:
            continue
        path = source / row["group"] / row["run_id"] / "trace.jsonl"
        if row.get("trace_sha256") and file_sha256(path) != row["trace_sha256"]:
            raise ValueError("Source trace changed")
        events = load_trace(path)
        failure = next((e for e in events if e.event_type == "schema_inspection_completed"
                        and e.data["tool_result"].get("error_type") == "INVALID_TABLE"), None)
        if failure is None:
            continue
        prefix_events = [e for e in events if e.event_id <= failure.event_id]
        analysis = next(e.data for e in prefix_events if e.event_type == "analysis_generated")
        question = next(e.data["question"] for e in prefix_events if e.event_type == "question_received")
        calls = [e.data for e in prefix_events if e.event_type == "llm_request_completed"]
        elapsed = max(0, (datetime.fromisoformat(failure.timestamp) - datetime.fromisoformat(events[0].timestamp)).total_seconds() * 1000)
        snapshot = {"analysis": analysis, "question_sha256": digest(question),
            "table_catalog_sha256": digest(available_table_catalog(database)),
            "metric_contract_sha256": digest(METRICS), "model": client.model,
            "source": {"kind": kind, "evaluation": str(source), "group": row["group"], "run_id": row["run_id"],
                       "trace_sha256": file_sha256(path), "manifest_sha256": file_sha256(source / "evaluation_manifest.json"),
                       "prefix_time_basis": "wall_clock_trace_timestamps"},
            "prefix": {"requests": sum(c["attempts"] for c in calls),
                       "prompt_tokens": sum(c["prompt_tokens"] for c in calls),
                       "completion_tokens": sum(c["completion_tokens"] for c in calls),
                       "unreported_usage_requests": sum(c.get("unreported_usage_requests", 0) for c in calls),
                       "elapsed_ms": round(elapsed, 2)}}
        snapshots.append({"task_id": row["task_id"], "question": question, "repeat": row["repeat"], "snapshot": snapshot})
    return catalog, manifest["split"], snapshots


def run_evaluation(*, client, catalog: Path, database: Path, output: Path, split="dev", repeats=2,
                   snapshots=None, max_requests=None):
    if not isinstance(client, LLMClient) or type(repeats) is not int or not 1 <= repeats <= 20:
        raise ValueError("Use a budget-aware client and 1-20 repetitions")
    catalog, database = catalog.resolve(), database.resolve()
    catalog_manifest, tasks = load_tasks(catalog, split, database)
    tasks_by_id = {t["task_id"]: t for t in tasks}
    mode = "end_to_end" if snapshots is None else "frozen_failure_replay"
    cases = [{**task, "repeat": repeat} for repeat in range(1, repeats + 1) for task in tasks] if snapshots is None else snapshots
    if len({(t["task_id"], t["repeat"]) for t in cases}) != len(cases):
        raise ValueError("Duplicate planned task/repeat")
    for case in cases:
        if tasks_by_id.get(case["task_id"]) != {k: case[k] for k in ("task_id", "question")}:
            raise ValueError("Replay task differs from frozen catalog")
    limit = max_requests if max_requests is not None else len(cases) * (21 if snapshots is None else 10)
    budget = RequestBudget(limit)
    output.mkdir(parents=True, exist_ok=False)
    snapshots_index = {}
    if snapshots is not None:
        (output / "snapshots").mkdir()
        for case in cases:
            key = f"{case['task_id']}_r{case['repeat']:02d}"
            path = output / "snapshots" / f"{key}.json"
            write_json(path, case["snapshot"])
            snapshots_index[key] = file_sha256(path)
    frozen = implementation_snapshot()
    config = generation_config(client)
    manifest = {"experiment": "schema_recovery_v0", "status": "RUNNING", "mode": mode,
        "model": client.model, "generation": config, "implementation": frozen,
        "catalog": str(catalog), "catalog_id": catalog_manifest["catalog_id"], "split": split,
        "conditions": list(POLICIES), "repeats": repeats if snapshots is None else None,
        "tasks": [{k: c[k] for k in ("task_id", "question", "repeat")} for c in cases],
        "snapshots": snapshots_index, "runs": [], "memory_enabled": False,
        "semantic_mode": "shadow", "max_requests_per_task": 7, "max_recovery_requests": 1,
        "max_experiment_requests": limit, "actual_requests": 0, "response_models": [],
        "statistics": {"primary": "diagnostic_repair-minus-generic_retry", "iterations": 10000,
                       "seed": 20261106, "confidence": 0.95, "unit": "scenario_cluster"},
        "natural_replay_sampling": "all INVALID_TABLE prefixes from off condition; no outcome-based selection"}
    manifest_path = output / "evaluation_manifest.json"
    write_json(manifest_path, manifest)
    runners = {policy: DataAgentRunner(llm_client=client, tool_registry=create_registry(database),
        trace_root=output / policy, recovery_policy=policy, experiment_budget=budget,
        execution_backend="local-api", experience_memory=None) for policy in POLICIES}
    try:
        for index, case in enumerate(cases):
            offset = index % 3
            order = POLICIES[offset:] + POLICIES[:offset]
            for policy in order:
                if implementation_snapshot() != frozen or generation_config(client) != config:
                    raise ValueError("Implementation or model configuration changed during experiment")
                run_id = f"{case['task_id']}_r{case['repeat']:02d}"
                print(f"{policy}/{run_id}: RUNNING", flush=True)
                started = time.perf_counter()
                result = runners[policy].run(run_id=run_id, task_id=case["task_id"], question=case["question"],
                    analysis_replay=case.get("snapshot"))
                elapsed = round((time.perf_counter() - started) * 1000, 2)
                events = load_trace(result.trace_path)
                models = {m for e in events if e.event_type == "llm_request_completed" for m in e.data.get("response_models", [])}
                prior_models = set(manifest["response_models"])
                manifest["runs"].append({"group": policy, "task_id": case["task_id"], "repeat": case["repeat"],
                    "run_id": run_id, "status": result.status, "elapsed_ms": elapsed,
                    "trace_sha256": file_sha256(result.trace_path), "summary_sha256": file_sha256(result.summary_path)})
                manifest["actual_requests"] = budget.used
                manifest["response_models"] = sorted(prior_models | models)
                write_json(manifest_path, manifest)
                print(f"{policy}/{run_id}: {result.status}; requests={budget.used}/{limit}", flush=True)
                if len(models) > 1 or (prior_models and models and prior_models != models):
                    raise ValueError("Provider response model identity changed")
                failures = [e.data for e in events if e.event_type == "run_failed"]
                if failures and failures[-1]["error_type"] == "LLM_API_ERROR":
                    raise OSError(failures[-1]["error"])
                if failures and failures[-1]["error_type"] == "MODEL_REQUEST_BUDGET_EXHAUSTED" and budget.used >= limit:
                    raise ValueError("Experiment request budget exhausted")
        load_tasks(catalog, split, database)
        if implementation_snapshot() != frozen or generation_config(client) != config:
            raise ValueError("Implementation/configuration changed before completion")
    except (Exception, KeyboardInterrupt) as error:
        manifest.update(status="ABORTED", abort_type=type(error).__name__, actual_requests=budget.used)
        write_json(manifest_path, manifest)
        raise
    manifest["status"] = "COMPLETED"
    write_json(manifest_path, manifest)
    return score_evaluation(output, database)


def score_evaluation(output: Path, database: Path):
    manifest = json.loads((output / "evaluation_manifest.json").read_text())
    if manifest["status"] != "COMPLETED":
        raise ValueError("Only score a complete experiment")
    catalog = Path(manifest["catalog"])
    catalog_manifest, tasks = load_tasks(catalog, manifest["split"], database)
    if catalog_manifest["catalog_id"] != manifest["catalog_id"]:
        raise ValueError("Catalog identity changed")
    questions = {t["task_id"]: t["question"] for t in tasks}
    planned = {(g, t["task_id"], t["repeat"]) for g in POLICIES for t in manifest["tasks"]}
    observed = {(r["group"], r["task_id"], r["repeat"]) for r in manifest["runs"]}
    if planned != observed or len(observed) != len(manifest["runs"]):
        raise ValueError("Missing or duplicate paired runs")
    for filename in ("references.json", "clusters.json"):
        if filename in catalog_manifest["files"] and file_sha256(catalog / filename) != catalog_manifest["files"][filename]:
            raise ValueError("Frozen reference or clustering changed")
    references = json.loads((catalog / "references.json").read_text())
    clusters = json.loads((catalog / "clusters.json").read_text()) if "clusters.json" in catalog_manifest["files"] else {
        key: digest(value["group_key"]) for key, value in references.items()}
    groups = {}
    for policy in POLICIES:
        cases = []
        for row in (r for r in manifest["runs"] if r["group"] == policy):
            path = output / policy / row["run_id"]
            if file_sha256(path / "trace.jsonl") != row["trace_sha256"] or file_sha256(path / "run_summary.json") != row["summary_sha256"]:
                raise ValueError("Trace or summary changed")
            events = load_trace(path / "trace.jsonl")
            summary = json.loads((path / "run_summary.json").read_text())
            terminals = [e for e in events if e.event_type in {"run_failed", "run_finished"}]
            if (len(terminals) != 1 or events[-1] != terminals[0] or events[0].data["recovery_policy"] != policy
                    or summary["run_id"] != row["run_id"] or summary["task_id"] != row["task_id"]
                    or summary["status"] != row["status"] or events[0].data["memory_enabled"]
                    or next(e.data["question"] for e in events if e.event_type == "question_received") != questions[row["task_id"]]):
                raise ValueError("Invalid run identity, condition or lifecycle")
            prefix = {"requests": 0, "prompt_tokens": 0, "completion_tokens": 0, "unreported_usage_requests": 0, "elapsed_ms": 0}
            if manifest["mode"] == "frozen_failure_replay":
                state = output / "snapshots" / f"{row['run_id']}.json"
                if file_sha256(state) != manifest["snapshots"][row["run_id"]]:
                    raise ValueError("Replay snapshot changed")
                snapshot = json.loads(state.read_text())
                if events[0].data["replay_snapshot_id"] != digest(snapshot):
                    raise ValueError("Runtime replay snapshot mismatch")
                prefix = snapshot["prefix"]
            sql_events = [e for e in events if e.event_type == "sql_execution_completed" and e.status == "success"]
            values = {}
            if sql_events:
                result = sql_events[-1].data["tool_result"]["result"]
                if len(result["rows"]) == 1 and not result["truncated"]:
                    values = dict(zip(result["columns"], result["rows"][0]))
            reference = references[row["task_id"]]
            if reference["question_sha256"] != digest(questions[row["task_id"]]):
                raise ValueError("Reference question changed")
            metrics = {e.data["tool_result"]["result"]["metric_id"] for e in events if e.event_type == "metric_search_completed" and e.status == "success"}
            passed = (summary["status"] == "SUCCESS" and metrics == set(reference["metrics"])
                      and equal_values(values, reference["values"])
                      and equal_values(summary["final_answer"]["key_values"], reference["values"]))
            calls = [e.data for e in events if e.event_type == "llm_request_completed"]
            repair_calls = [c for c in calls if c["stage"] == "table_selection"]
            repairs = [e for e in events if e.event_type == "recovery_attempt_completed"]
            failure = terminals[0].data if terminals[0].event_type == "run_failed" else None
            case = {"task_id": row["task_id"], "repeat": row["repeat"], "run_id": row["run_id"],
                "passed": passed, "status": summary["status"], "family": reference["family"],
                "answerable": True, "analysis_succeeded": any(e.event_type == "analysis_generated" for e in events),
                "invalid_table": any(e.event_type == "recovery_decision" for e in events),
                "recovery_attempted": sum(c["attempts"] for c in repair_calls) > 0,
                "schema_recovered": bool(repairs and repairs[-1].data["recovery_result"] == "SCHEMA_VALID"),
                "false_accept": summary["status"] == "SUCCESS" and not passed,
                "llm_requests": sum(c["attempts"] for c in calls),
                "prompt_tokens": sum(c["prompt_tokens"] for c in calls),
                "completion_tokens": sum(c["completion_tokens"] for c in calls),
                "unreported_usage_requests": sum(c.get("unreported_usage_requests", 0) for c in calls),
                "llm_latency_ms": sum(c["latency_ms"] for c in calls), "end_to_end_ms": row["elapsed_ms"],
                "memory_hits": 0, "failure_category": None if passed else failure["error_type"] if failure else "OFFLINE_REFERENCE_MISMATCH",
                "prefix": prefix, "final_key_values": summary["final_answer"]["key_values"]}
            if sum(c["attempts"] for c in repair_calls) > 1 or summary["model_requests_used"] != case["llm_requests"] + prefix["requests"]:
                raise ValueError("Recovery or total request accounting violated")
            cases.append(case)
        group = summarize_group(cases)
        group.update(recovery_opportunities=sum(c["invalid_table"] for c in cases),
            recovery_attempts=sum(c["recovery_attempted"] for c in cases),
            schema_recovered=sum(c["schema_recovered"] for c in cases),
            completed_after_recovery=sum(c["schema_recovered"] and c["passed"] for c in cases),
            unreported_usage_requests=sum(c["unreported_usage_requests"] for c in cases),
            prefix_requests=sum(c["prefix"]["requests"] for c in cases),
            virtual_full_requests=sum(c["llm_requests"] + c["prefix"]["requests"] for c in cases),
            virtual_full_tokens=sum(c["prompt_tokens"] + c["completion_tokens"] + c["prefix"]["prompt_tokens"] + c["prefix"]["completion_tokens"] for c in cases),
            virtual_full_elapsed_ms=sum(c["end_to_end_ms"] + c["prefix"]["elapsed_ms"] for c in cases))
        groups[policy] = group
    if sum(g["llm_requests"] for g in groups.values()) != manifest["actual_requests"]:
        raise ValueError("Experiment request accounting mismatch")
    stats = manifest["statistics"]
    primary = paired_difference(groups["generic_retry"]["tasks"], groups["diagnostic_repair"]["tasks"], clusters,
        iterations=stats["iterations"], seed=stats["seed"])
    secondary = paired_difference(groups["off"]["tasks"], groups["diagnostic_repair"]["tasks"], clusters,
        iterations=stats["iterations"], seed=stats["seed"])
    report = {"mode": manifest["mode"], "model": manifest["model"], "split": manifest["split"],
              "groups": groups, "diagnostic_minus_generic": primary, "diagnostic_minus_off": secondary,
              "opportunity_note": "No observed target failures; diagnostic increment is not identifiable." if not any(g["recovery_opportunities"] for g in groups.values()) else "Opportunity counts are conditional diagnostics; end-to-end comparison retains all assigned tasks.",
              "manifest_sha256": file_sha256(output / "evaluation_manifest.json")}
    write_json(output / "recovery_score.json", report)
    lines = ["# Schema Recovery v0 evaluation", "", f"Mode: {report['mode']}; split: {report['split']}; model: {report['model']}.", "",
        "| Condition | Correct | False accepts | Opportunities | Repair calls | Schema recovered | Correct after repair | Requests | Reported tokens | Unknown usage requests |",
        "|---|---:|---:|---:|---:|---:|---:|---:|---:|---:|"]
    for policy, g in groups.items():
        lines.append(f"| {policy} | {g['passed']}/{g['total']} | {g['false_accepts']} | {g['recovery_opportunities']} | {g['recovery_attempts']} | {g['schema_recovered']} | {g['completed_after_recovery']} | {g['llm_requests']} | {g['total_tokens']} | {g['unreported_usage_requests']} |")
    lines += ["", f"C−B: {primary['difference']}; 95% paired cluster bootstrap interval: {primary['ci95']}.",
        f"C−A: {secondary['difference']}; 95% interval: {secondary['ci95']}.", "", report["opportunity_note"], "",
        "All failures count toward cost. Reported tokens are not a bill. Repeats are not independent tasks. Zero observed errors is not proof of zero risk.",
        "Replay reports actual branch cost and virtual full cost including the reused prefix in JSON; prefix elapsed time is estimated from trace timestamps.",
        "Scripted transports only validate implementation; historical/injected replay is not independent natural-failure evidence."]
    (output / "recovery_score.md").write_text("\n".join(lines) + "\n")
    return report
