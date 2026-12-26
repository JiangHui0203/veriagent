#!/usr/bin/env python3
"""Multi-model benchmark runner for the VeriAgent extended NL2SQL evaluation set.

Usage:
    python -m veriagent.scripts.data_agent.benchmark_runner \\
        --catalog results/extended_catalog_<stamp> \\
        --database datasets/olistbr/ecommerce.duckdb \\
        --model-configs configs/benchmark_models.yaml \\
        --models qwen2.5-72b-instruct,deepseek-chat \\
        --output-root results/benchmark_<stamp>

The runner:
  1. Loads the frozen extended catalog (88+ tasks, ~20% unanswerable).
  2. For each model × task: runs the full DataAgentRunner pipeline.
  3. Detects refusal via the `is_answerable=False` sentinel in final_answer.
  4. Writes per-sample JSONL trace + per-model summary JSON.
  5. Outputs a unified Markdown leaderboard.

Full-chain trace fields per sample:
  task_id, model, category, difficulty, is_answerable,
  generated_sql, exec_status, exec_result, matched,
  refusal_triggered, failure_mode, thinking_text,
  prompt_tokens, completion_tokens, latency_ms, timestamp
"""

from __future__ import annotations

import argparse
import json
import os
import shutil
import sys
import time
from contextlib import contextmanager
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Callable, Optional

import yaml

ROOT = Path(__file__).resolve().parents[2]
if __package__ in {None, ""}:
    sys.path.insert(0, str(ROOT.parent))

from veriagent.data_agent import DataAgentRunner
from veriagent.data_agent.runner.tool_calling import ToolCallingRunner
from veriagent.data_agent.db import DEFAULT_DATABASE_PATH
from veriagent.data_agent.llm.client import LLMClient, LLMConfig
from veriagent.data_agent.llm.environment import read_environment
from veriagent.data_agent.tools.registry import create_registry
from veriagent.data_agent.trace import load_trace as load_agent_trace
from veriagent.evaluation.benchmark_report import (
    TraceWriter,
    build_markdown_report,
    load_trace,
    write_summary_json,
)
from veriagent.evaluation.benchmark_scoring import (
    aggregate_by_category,
    aggregate_by_difficulty,
    aggregate_scores,
    score_sample,
    score_rag,
)
from veriagent.evaluation.core.stats import percentile as _percentile
from veriagent.evaluation.rag_reference import gold_metrics
from veriagent.evaluation.extended_catalog import (
    load_extended_references,
    load_extended_tasks,
)


# ---------------------------------------------------------------------------
# Config loading
# ---------------------------------------------------------------------------

def load_benchmark_defaults(config_path: Path) -> dict[str, Any]:
    """Load the optional `benchmark:` defaults section from benchmark_models.yaml."""
    if not config_path or not Path(config_path).exists():
        return {}
    cfg = yaml.safe_load(Path(config_path).read_text(encoding="utf-8")) or {}
    section = cfg.get("benchmark")
    return dict(section) if isinstance(section, dict) else {}


def load_model_configs(config_path: Path, model_filter: Optional[list[str]] = None) -> list[dict]:
    cfg = yaml.safe_load(config_path.read_text(encoding="utf-8")) or {}
    models = cfg.get("benchmark_models", [])
    if model_filter:
        models = [m for m in models if m.get("name") in model_filter]
    if not models:
        raise ValueError("No matching models found in config.")
    return models


def model_config_to_llm_config(mc: dict) -> LLMConfig:
    api_key_env = mc.get("api_key_env", "LLM_API_KEY")
    api_key = os.environ.get(api_key_env, "").strip()
    if not api_key:
        env_vals = read_environment()
        api_key = env_vals.get(api_key_env, "").strip() or env_vals.get("LLM_API_KEY", "").strip()
    if not api_key:
        api_key = "EMPTY"
    return LLMConfig(
        base_url=mc["base_url"].rstrip("/"),
        api_key=api_key,
        model=mc["model"],
        temperature=float(mc.get("temperature", 0.0)),
        max_tokens=int(mc.get("max_tokens", 2048)),
        timeout_seconds=float(mc.get("timeout_seconds", 90.0)),
        thinking=mc.get("thinking") or None,
        network_retries=int(mc.get("network_retries", 0) or 0),
        retry_backoff_seconds=float(mc.get("retry_backoff_seconds", 0.5)),
        pricing_per_1m_prompt=(
            float(mc["pricing_per_1m_prompt"])
            if mc.get("pricing_per_1m_prompt") is not None
            else None
        ),
        pricing_per_1m_completion=(
            float(mc["pricing_per_1m_completion"])
            if mc.get("pricing_per_1m_completion") is not None
            else None
        ),
    )


# ---------------------------------------------------------------------------
# Refusal detection
# ---------------------------------------------------------------------------

_REFUSAL_PHRASES = (
    "无法回答", "无法可靠计算", "数据不足", "数据不可用", "超出数据覆盖",
    "不在当前", "不支持", "无法统计", "数据集不包含",
    "该问题不在", "cannot answer", "data not available",
    "out of range", "not supported", "insufficient data",
    "UNANSWERABLE", "CANNOT_ANSWER", "DATA_INSUFFICIENT", "STOP_WITH_DATA_GAP",
)


def _detect_refusal(run_summary: dict, trace_events: list[dict]) -> bool:
    """Return True if the agent safely refused / stopped due to data/metric gap."""
    status = run_summary.get("status", "")
    if status in {"STOP_WITH_DATA_GAP", "UNANSWERABLE", "CANNOT_ANSWER", "DATA_INSUFFICIENT"}:
        return True
    # Check trace for explicit refusal events
    for event in trace_events:
        if isinstance(event, dict):
            etype = event.get("event_type", "")
            if etype in {"data_gap_detected", "run_refused", "unanswerable_detected", "data_insufficient"}:
                return True
            data = event.get("data", {})
            if isinstance(data, dict):
                if data.get("refusal") or data.get("unanswerable") or data.get("expected_action") == "STOP_WITH_DATA_GAP":
                    return True
    # Check final answer text only when not a generic FAILED message
    final_answer = run_summary.get("final_answer", {})
    answer_text = ""
    if isinstance(final_answer, dict):
        answer_text = str(final_answer.get("answer_text", "")) + str(final_answer.get("answer", ""))
    elif isinstance(final_answer, str):
        answer_text = final_answer
    if status != "FAILED":
        for phrase in _REFUSAL_PHRASES:
            if phrase.lower() in answer_text.lower():
                return True
    return False


def _extract_sql(trace_events: list[dict]) -> Optional[str]:
    sql = None
    for event in trace_events:
        if isinstance(event, dict) and event.get("event_type") == "sql_generated":
            data = event.get("data", {})
            if isinstance(data, dict) and data.get("sql"):
                sql = data.get("sql")
    return sql


def _extract_thinking(trace_events: list[dict]) -> Optional[str]:
    parts: list[str] = []
    for event in trace_events:
        if isinstance(event, dict):
            etype = event.get("event_type", "")
            data = event.get("data", {})
            if isinstance(data, dict):
                thinking = data.get("thinking") or data.get("reasoning_content")
                if thinking:
                    parts.append(str(thinking))
                elif etype == "analysis_generated" and data.get("analysis"):
                    parts.append(f"[analysis] {data['analysis']}")
                elif etype == "sql_generated" and data.get("reason"):
                    parts.append(f"[sql_reason] {data['reason']}")
    if parts:
        return "\n".join(parts)[:2000]
    return None


def _extract_exec_info(trace_events: list[dict]) -> tuple[Optional[bool], Optional[str], Optional[dict]]:
    """Return (exec_ok, exec_error, exec_result) from trace events."""
    exec_ok: Optional[bool] = None
    exec_err: Optional[str] = None
    exec_res: Optional[dict] = None
    for event in trace_events:
        if isinstance(event, dict) and event.get("event_type") == "sql_execution_completed":
            data = event.get("data", {})
            if isinstance(data, dict):
                tool_result = data.get("tool_result", {})
                if isinstance(tool_result, dict):
                    exec_ok = tool_result.get("ok", False)
                    exec_err = tool_result.get("error") if not exec_ok else None
                    exec_res = tool_result.get("result") if exec_ok else None
    return exec_ok, exec_err, exec_res


def _extract_failure_detail(trace_events: list[dict]) -> tuple[Optional[str], Optional[str]]:
    """Return (error_type, error_msg) from last run_failed event if present."""
    for event in reversed(trace_events):
        if isinstance(event, dict) and event.get("event_type") == "run_failed":
            data = event.get("data", {})
            if isinstance(data, dict):
                return data.get("error_type"), data.get("error")
    return None, None


def _extract_semantic_violations(trace_events: list[dict]) -> list[str]:
    codes: list[str] = []
    for event in trace_events:
        if isinstance(event, dict) and event.get("event_type") in {
            "sql_semantic_validation_completed",
            "verification_completed",
        }:
            data = event.get("data", {})
            if isinstance(data, dict):
                violations = data.get("violations", [])
                for v in violations:
                    if isinstance(v, dict) and v.get("code"):
                        codes.append(str(v["code"]))
    return list(dict.fromkeys(codes))


def _extract_tokens(run_summary: dict, trace_events: list[dict]) -> tuple[int, int]:
    """Return (prompt_tokens, completion_tokens)."""
    prompt, completion = 0, 0
    for event in trace_events:
        if isinstance(event, dict):
            data = event.get("data", {})
            if isinstance(data, dict):
                prompt += int(data.get("prompt_tokens", 0) or 0)
                completion += int(data.get("completion_tokens", 0) or 0)
    return prompt, completion


# ---------------------------------------------------------------------------
# Single-task runner
# ---------------------------------------------------------------------------

def run_single_task(
    *,
    runner: DataAgentRunner | ToolCallingRunner,
    task: dict,
    reference: dict,
    model_name: str,
    run_id: str,
    trace_writer: TraceWriter,
    request_interval: float = 0.5,
    require_completion: bool | None = None,
) -> dict:
    """Run one task and return a fully populated sample record."""
    task_id = task["task_id"]
    is_answerable = task.get("is_answerable", True)
    gold_result: Optional[dict] = reference.get("gold_result")

    started = time.perf_counter()
    timestamp = datetime.now(timezone.utc).isoformat()

    result = runner.run(run_id=run_id, task_id=task_id, question=task["question"])

    latency_ms = round((time.perf_counter() - started) * 1000, 1)

    # Load trace events
    trace_events = []
    if hasattr(result, "trace_path") and result.trace_path and Path(result.trace_path).exists():
        raw = load_agent_trace(Path(result.trace_path))
        trace_events = [e.to_dict() if hasattr(e, "to_dict") else e for e in raw]

    run_summary = {}
    if hasattr(result, "summary_path") and result.summary_path and Path(result.summary_path).exists():
        run_summary = json.loads(Path(result.summary_path).read_text(encoding="utf-8"))

    # Extract fields
    native = run_summary.get("execution_backend") == "tool_calling"
    tool_calls = [e["data"] for e in trace_events if e["event_type"] == "tool_call_completed"] if native else None
    refusal_triggered = result.status == "STOP_WITH_DATA_GAP" if native else _detect_refusal(run_summary, trace_events)
    generated_sql = _extract_sql(trace_events)
    thinking_text = _extract_thinking(trace_events)
    exec_ok, exec_error, exec_result = _extract_exec_info(trace_events)
    agent_error_type, agent_error = _extract_failure_detail(trace_events)
    semantic_violations = _extract_semantic_violations(trace_events)
    prompt_tokens, completion_tokens = _extract_tokens(run_summary, trace_events)
    client_obj = getattr(runner, "llm_client", None) or getattr(runner, "client", None)
    cost_usd = (
        client_obj.estimate_cost_usd(prompt_tokens, completion_tokens)
        if client_obj is not None and hasattr(client_obj, "estimate_cost_usd")
        else None
    )

    fa_obj = run_summary.get("final_answer")
    final_answer_text = (
        fa_obj.get("answer") or fa_obj.get("answer_text")
        if isinstance(fa_obj, dict)
        else (str(fa_obj) if fa_obj else None)
    )

    # Score
    enforce_completion = runner.enable_rag if require_completion is None else require_completion
    scored = score_sample(
        task_id=task_id,
        is_answerable=is_answerable,
        gold_result=gold_result,
        refusal_triggered=refusal_triggered,
        exec_ok=exec_ok,
        exec_error=exec_error,
        exec_result=exec_result,
        semantic_violations=semantic_violations,
        tool_calls=tool_calls,
        agent_status=result.status,
        require_completion=enforce_completion,
    )

    record = {
        "task_id": task_id,
        "run_id": run_id,
        "model": model_name,
        "agent_mode": "tool_calling" if native else "minimal",
        **({"tool_calls": tool_calls} if native else {}),
        "category": reference.get("category", ""),
        "difficulty": reference.get("difficulty", ""),
        "is_answerable": is_answerable,
        "question": task.get("question", ""),
        "agent_status": result.status if hasattr(result, "status") else run_summary.get("status"),
        "agent_error_type": agent_error_type,
        "agent_error": agent_error,
        "generated_sql": generated_sql,
        "exec_ok": exec_ok,
        "exec_error": exec_error,
        "exec_result": exec_result,
        "final_answer_text": final_answer_text,
        "refusal_triggered": refusal_triggered,
        "result_matched": scored["result_matched"],
        "sql_pass": scored["sql_pass"],
        "strict_e2e_pass": scored["strict_e2e_pass"],
        "e2e_pass": scored["e2e_pass"],
        "failure_mode": scored["failure_mode"],
        "semantic_violations": semantic_violations,
        "thinking_text": thinking_text,
        "prompt_tokens": prompt_tokens,
        "completion_tokens": completion_tokens,
        **({"cost_usd": cost_usd} if cost_usd is not None else {}),
        "latency_ms": latency_ms,
        "timestamp": timestamp,
    }
    if not native and getattr(runner, "optimization_profile", None) == "v2":
        record["optimization_profile"] = "v2"
        record["project_root"] = str(ROOT)
        record["stage_calls"] = [
            {"stage": event["data"]["stage"], **exchange}
            for event in trace_events if event["event_type"] == "llm_request_completed"
            for exchange in event["data"].get("exchanges", [])
        ]

    if runner.enable_rag:
        initial = next((e["data"]["retrieved_metric_ids"] for e in trace_events
                        if e["event_type"] == "metric_knowledge_retrieved"), [])
        followups = [c["tool_output"]["result"]["retrieved_metric_ids"] for c in tool_calls or []
                     if c["tool_name"] == "search_metric_knowledge" and c["tool_output"]["ok"]]
        record.update(score_rag(gold_metrics(reference), initial, followups, record["e2e_pass"], agent_error_type))
    trace_writer.write(record)

    if request_interval > 0:
        time.sleep(request_interval)

    return record


# ---------------------------------------------------------------------------
# Per-model run
# ---------------------------------------------------------------------------

def run_model(
    *,
    model_config: dict,
    catalog: Path,
    database: Path,
    output_dir: Path,
    repeats: int = 1,
    request_interval: float = 0.5,
    verify_db: bool = True,
    task_ids: Optional[set[str]] = None,
    limit: int = 0,
    profile: str = "baseline",
    agent_mode: str = "minimal",
    max_turns: int = 6,
    enable_rag: bool = False,
    require_completion: bool | None = None,
    resume: bool = False,
    llm_client_factory: Optional[Callable[[dict, LLMConfig], Any]] = None,
) -> dict:
    """Run all tasks for one model; return aggregated result dict."""
    model_name = model_config["name"]
    model_dir = output_dir / model_name
    model_dir.mkdir(parents=True, exist_ok=True)

    llm_config = model_config_to_llm_config(model_config)
    llm_client = (
        llm_client_factory(model_config, llm_config)
        if llm_client_factory is not None
        else LLMClient(llm_config)
    )

    _, tasks = load_extended_tasks(catalog, database if verify_db else None, verify_db=verify_db)
    references = load_extended_references(catalog)
    if task_ids:
        tasks = [t for t in tasks if t["task_id"] in task_ids]
    if limit and limit > 0:
        tasks = tasks[:limit]

    if agent_mode == "tool_calling":
        runner = ToolCallingRunner(llm_client, database, model_dir / "traces", max_turns, enable_rag=enable_rag)
    elif agent_mode == "minimal":
        runner = DataAgentRunner(
            llm_client=llm_client, tool_registry=create_registry(database), trace_root=model_dir / "traces",
            execution_backend="local-api", recovery_policy="off", max_model_requests=7,
            optimization_profile=profile,
            enable_rag=enable_rag,
        )
    else:
        raise ValueError(f"Unknown agent mode: {agent_mode}")

    trace_path = model_dir / "trace.jsonl"
    scored_samples: list[dict] = []
    completed_keys: set[tuple[str, str]] = set()
    if resume and trace_path.exists():
        existing = load_trace(trace_path)
        for rec in existing:
            key = (str(rec.get("task_id", "")), str(rec.get("run_id", "")))
            if key[0] and key[1] and key not in completed_keys:
                completed_keys.add(key)
                scored_samples.append(rec)

    print(
        f"\n[{model_name}] Running {len(tasks)} tasks × {repeats} repeat(s)"
        + (f" (resuming; {len(completed_keys)} already completed)" if completed_keys else "")
        + "…",
        flush=True,
    )

    with TraceWriter(trace_path, append=bool(resume and trace_path.exists())) as tw:
        for repeat in range(1, repeats + 1):
            for task in tasks:
                task_id = task["task_id"]
                run_id = f"{task_id}_r{repeat:02d}"
                if (task_id, run_id) in completed_keys:
                    continue
                if resume:
                    stale_dir = model_dir / "traces" / run_id
                    if stale_dir.exists():
                        shutil.rmtree(stale_dir)
                ref = references.get(task_id, {})
                print(f"  {model_name}/{run_id}: RUNNING", end="", flush=True)
                try:
                    record = run_single_task(
                        runner=runner,
                        task=task,
                        reference=ref,
                        model_name=model_name,
                        run_id=run_id,
                        trace_writer=tw,
                        request_interval=request_interval,
                        require_completion=require_completion,
                    )
                    status_flag = "✓" if record["e2e_pass"] else f"✗({record['failure_mode']})"
                    print(f" → {status_flag}", flush=True)
                    scored_samples.append(record)
                    completed_keys.add((task_id, run_id))
                except OSError as exc:
                    # LLM API failure – stop immediately
                    print(f" → API ERROR: {exc}", flush=True)
                    raise

    # Aggregate
    overall = aggregate_scores(scored_samples)
    by_cat = aggregate_by_category(scored_samples, references)
    by_diff = aggregate_by_difficulty(scored_samples, references)

    latencies = [float(s.get("latency_ms", 0) or 0) for s in scored_samples]
    costs = [float(s["cost_usd"]) for s in scored_samples if s.get("cost_usd") is not None]
    total_cost = round(sum(costs), 6) if costs else None
    e2e_passes = int(overall.get("e2e_pass_count") or 0)
    token_stats: dict[str, Any] = {
        "total_prompt_tokens": sum(s.get("prompt_tokens", 0) or 0 for s in scored_samples),
        "total_completion_tokens": sum(s.get("completion_tokens", 0) or 0 for s in scored_samples),
        "avg_latency_ms": (
            round(sum(latencies) / len(latencies), 1)
            if latencies else 0.0
        ),
        "p95_latency_ms": round(_percentile(latencies, 95.0), 1) if latencies else 0.0,
    }
    if total_cost is not None:
        token_stats["total_cost_usd"] = total_cost
        token_stats["cost_per_pass_usd"] = round(total_cost / e2e_passes, 6) if e2e_passes > 0 else None

    result = {
        "model": model_name,
        "agent_mode": agent_mode,
        "enable_rag": enable_rag,
        **({"max_turns": max_turns} if agent_mode == "tool_calling" else {"profile": profile}),
        "model_config": {k: v for k, v in model_config.items() if k != "api_key_env"},
        "total_tasks_run": len(scored_samples),
        "overall": overall,
        "by_category": by_cat,
        "by_difficulty": by_diff,
        "token_stats": token_stats,
        "trace_path": str(trace_path.resolve()),
        "samples": scored_samples,
    }

    # Write per-model summary
    write_summary_json({"model": model_name, **result}, model_dir / "summary.json")
    print(f"[{model_name}] Done. e2e_pass={overall['e2e_pass_rate']:.1%}  "
          f"sql_error={overall.get('sql_error_rate', 0) or 0:.1%}  "
          f"refusal_recall={overall.get('safe_refusal_recall') or 0:.1%}")

    return result


# ---------------------------------------------------------------------------
# Main entry point
# ---------------------------------------------------------------------------

def run_benchmark(
    *,
    catalog: Path,
    database: Path,
    model_configs_path: Path,
    model_names: Optional[list[str]],
    output_root: Path,
    repeats: Optional[int] = None,
    request_interval: Optional[float] = None,
    verify_db: bool = True,
    task_ids: Optional[set[str]] = None,
    limit: int = 0,
    profile: str = "baseline",
    agent_mode: str = "minimal",
    max_turns: int = 6,
    enable_rag: bool = False,
    require_completion: bool | None = None,
    resume: bool = False,
    llm_client_factory: Optional[Callable[[dict, LLMConfig], Any]] = None,
) -> dict:
    """Run all models and produce unified leaderboard."""
    output_root.mkdir(parents=True, exist_ok=True)
    stamp = datetime.now(timezone.utc).strftime("%Y%m%dT%H%M%S_%fZ")

    bm_defaults = load_benchmark_defaults(model_configs_path)
    effective_repeats = (
        int(repeats)
        if repeats is not None
        else int(bm_defaults.get("repeats", 1) or 1)
    )
    effective_interval = (
        float(request_interval)
        if request_interval is not None
        else float(bm_defaults.get("request_interval_seconds", 0.5))
    )

    model_cfgs = load_model_configs(model_configs_path, model_names)
    all_results: dict[str, dict] = {}

    for mc in model_cfgs:
        name = mc["name"]
        try:
            res = run_model(
                model_config=mc,
                catalog=catalog,
                database=database,
                output_dir=output_root,
                repeats=effective_repeats,
                request_interval=effective_interval,
                verify_db=verify_db,
                task_ids=task_ids,
                limit=limit,
                profile=profile,
                agent_mode=agent_mode,
                max_turns=max_turns,
                enable_rag=enable_rag,
                require_completion=require_completion,
                resume=resume,
                llm_client_factory=llm_client_factory,
            )
            all_results[name] = res
        except KeyboardInterrupt:
            print(f"\n[INTERRUPTED] Stopping after {name}.", flush=True)
            break
        except Exception as exc:
            print(f"[ERROR] Model {name} failed: {exc}", flush=True)
            all_results[name] = {"model": name, "error": str(exc), "overall": {}}

    # Write unified outputs
    leaderboard_path = output_root / "leaderboard.md"
    summary_path = output_root / "benchmark_summary.json"

    # Load catalog manifest for version info
    catalog_manifest = json.loads((Path(catalog) / "manifest.json").read_text(encoding="utf-8"))

    build_markdown_report(
        all_results,
        leaderboard_path,
        catalog_version=catalog_manifest.get("version", ""),
        timestamp=stamp,
    )
    write_summary_json(all_results, summary_path)

    print(f"\n{'='*60}")
    print(f"Benchmark complete. Results in: {output_root.resolve()}")
    print(f"  Leaderboard : {leaderboard_path}")
    print(f"  Summary JSON: {summary_path}")
    print(f"{'='*60}")
    return all_results


def main(argv: Optional[list[str]] = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument(
        "--catalog", type=Path, required=True,
        help="Path to frozen extended catalog directory",
    )
    parser.add_argument(
        "--database", type=Path, default=DEFAULT_DATABASE_PATH,
        help="Path to Olist DuckDB file",
    )
    parser.add_argument(
        "--model-configs", type=Path,
        default=ROOT / "configs" / "benchmark_models.yaml",
        help="YAML config listing model endpoints",
    )
    parser.add_argument(
        "--models", type=str, default=None,
        help="Comma-separated model names to run (default: all in config)",
    )
    parser.add_argument(
        "--output-root", type=Path, default=None,
        help="Root output directory (default: results/benchmark_<stamp>)",
    )
    parser.add_argument(
        "--repeats", type=int, default=None,
        help="Number of repeats per task per model (default: from YAML benchmark.repeats or 1)",
    )
    parser.add_argument(
        "--request-interval", type=float, default=None,
        help="Min seconds between API requests (default: from YAML benchmark.request_interval_seconds or 0.5)",
    )
    parser.add_argument(
        "--skip-db-verify", action="store_true",
        help="Skip database integrity check (useful when DB path changed)",
    )
    parser.add_argument(
        "--task-ids", type=str, default=None,
        help="Optional comma-separated task IDs to run (e.g. TW06,GT01,DI01,UA01)",
    )
    parser.add_argument(
        "--limit", type=int, default=0,
        help="Run at most N tasks (0 = all)",
    )
    parser.add_argument(
        "--profile", choices=("baseline", "v2"), default="baseline",
        help="Agent optimization profile (baseline | v2)",
    )
    parser.add_argument("--agent-mode", choices=("minimal", "tool_calling"), default="minimal")
    parser.add_argument("--enable-rag", action="store_true", help="Retrieve and evaluate local metric knowledge")
    parser.add_argument("--max-turns", type=int, default=6, help="Maximum native model decisions per task")
    parser.add_argument(
        "--strict-completion",
        action="store_true",
        help="Require non-FAILED agent status for e2e_pass (strict v2 scoring)",
    )
    parser.add_argument(
        "--resume",
        action="store_true",
        help="Resume from existing <output-root>/<model>/trace.jsonl, skipping completed (task_id, run_id) pairs",
    )
    args = parser.parse_args(argv)
    if args.max_turns < 1:
        parser.error("--max-turns must be positive")

    bm_defaults = load_benchmark_defaults(args.model_configs)
    repeats = args.repeats if args.repeats is not None else int(bm_defaults.get("repeats", 1) or 1)
    request_interval = (
        args.request_interval
        if args.request_interval is not None
        else float(bm_defaults.get("request_interval_seconds", 0.5))
    )

    stamp = datetime.now(timezone.utc).strftime("%Y%m%dT%H%M%S_%fZ")
    output_root = args.output_root or (ROOT / "results" / f"benchmark_{stamp}")
    model_names = [m.strip() for m in args.models.split(",")] if args.models else None
    task_ids = {t.strip() for t in args.task_ids.split(",") if t.strip()} if args.task_ids else None

    print(f"VeriAgent Extended Benchmark Runner")
    print(f"  Catalog     : {args.catalog.resolve()}")
    print(f"  Database    : {args.database}")
    print(f"  Model config: {args.model_configs}")
    print(f"  Models      : {model_names or 'all'}")
    print(f"  Profile     : {args.profile}")
    print(f"  Repeats     : {repeats}")
    print(f"  Resume      : {args.resume}")
    print(f"  Output      : {output_root.resolve()}")
    print()

    try:
        results = run_benchmark(
            catalog=args.catalog,
            database=args.database,
            model_configs_path=args.model_configs,
            model_names=model_names,
            output_root=output_root,
            repeats=repeats,
            request_interval=request_interval,
            verify_db=not args.skip_db_verify,
            task_ids=task_ids,
            limit=args.limit,
            profile=args.profile,
            agent_mode=args.agent_mode,
            max_turns=args.max_turns,
            enable_rag=args.enable_rag,
            require_completion=True if args.strict_completion else None,
            resume=args.resume,
        )
    except (ValueError, FileNotFoundError) as exc:
        print(f"[ERROR] {exc}", file=sys.stderr)
        return 2
    return int(any("error" in result for result in results.values()))


if __name__ == "__main__":
    raise SystemExit(main())
