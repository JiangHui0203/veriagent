#!/usr/bin/env python3
"""Unified AgentRuntime 3-mode comparison: fixed_stage vs tool_loop (MCP) vs voting_harness."""

from __future__ import annotations

import argparse
from concurrent.futures import ThreadPoolExecutor, as_completed
import json
from pathlib import Path
import sys
import tempfile
import time
from typing import Any

ROOT = Path(__file__).resolve().parents[2]
if str(ROOT.parent) not in sys.path:
    sys.path.insert(0, str(ROOT.parent))

from veriagent.core.contracts import TaskContract
from veriagent.data_agent.db import DEFAULT_DATABASE_PATH
from veriagent.data_agent.llm.client import LLMClient, LLMConfig
from veriagent.data_agent.runtime import AgentRuntime
from veriagent.data_agent.trace import load_trace as load_agent_trace
from veriagent.data_agent.verification.consensus_router import GREEN, RED, YELLOW
from veriagent.data_agent.workspace import WorkspaceManager
from veriagent.evaluation.benchmark_scoring import score_sample
from veriagent.evaluation.core.stats import percentile
from veriagent.evaluation.extended_catalog import load_extended_references, load_extended_tasks


from veriagent.data_agent.conversation.engine import _collect_run_tokens


def _extract_from_runner_trace(trace_path: Path | None, summary_path: Path | None) -> dict[str, Any]:
    events = []
    if trace_path and trace_path.is_file():
        events = [e.to_dict() if hasattr(e, "to_dict") else e for e in load_agent_trace(trace_path)]
    summary = {}
    if summary_path and summary_path.is_file():
        summary = json.loads(summary_path.read_text(encoding="utf-8"))

    sql = None
    exec_ok = False
    exec_err = None
    exec_res = None
    tool_calls = []
    pt = 0
    ct = 0

    for ev in events:
        et = ev.get("event_type", "")
        data = ev.get("data") or {}
        if not isinstance(data, dict):
            continue
        pt += int(data.get("prompt_tokens") or 0)
        ct += int(data.get("completion_tokens") or 0)
        if et == "sql_generated" and data.get("sql"):
            sql = data["sql"]
        elif et == "sql_execution_completed":
            tr = data.get("tool_result") or {}
            if isinstance(tr, dict):
                exec_ok = bool(tr.get("ok"))
                exec_err = tr.get("error") if not exec_ok else None
                exec_res = tr.get("result") if exec_ok else None
        elif et == "tool_call_completed":
            tool_calls.append(data)
            if data.get("tool_name") in {"execute_readonly_sql", "execute_sql"}:
                out = data.get("tool_output") or {}
                if isinstance(data.get("arguments"), dict) and data["arguments"].get("sql"):
                    sql = data["arguments"]["sql"]
                exec_ok = bool(out.get("ok"))
                exec_err = out.get("error") if not exec_ok else None
                exec_res = out.get("result") if exec_ok else None

    return {
        "sql": sql,
        "exec_ok": exec_ok,
        "exec_error": exec_err,
        "exec_result": exec_res,
        "tool_calls": tool_calls,
        "prompt_tokens": pt,
        "completion_tokens": ct,
    }


def _extract_from_voting_output(raw: dict[str, Any]) -> dict[str, Any]:
    receipt = raw.get("receipt") or {}
    cands = raw.get("candidates") or []
    _, pt, ct = _collect_run_tokens(raw)
    route = raw.get("route") or {}
    by_id = {c["sample"]: c for c in cands}
    winner = by_id.get(route.get("winner")) or (cands[0] if cands else {})
    exec_ok = bool(winner.get("status") == "verified" and winner.get("result") is not None)
    return {
        "sql": winner.get("sql") or receipt.get("sql"),
        "exec_ok": exec_ok,
        "exec_error": winner.get("error") if not exec_ok else None,
        "exec_result": winner.get("result") or receipt.get("result"),
        "tool_calls": [],
        "prompt_tokens": pt,
        "completion_tokens": ct,
        "downgraded_by": route.get("downgraded_by") or [],
        "votes": route.get("votes", 0),
    }


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--base-url", type=str, required=True)
    parser.add_argument("--model", type=str, required=True)
    parser.add_argument("--catalog", type=Path, default=ROOT / "results/extended_catalog_v2")
    parser.add_argument("--database", type=Path, default=DEFAULT_DATABASE_PATH)
    parser.add_argument("--modes", type=str, default="fixed_stage,tool_loop,voting_harness")
    parser.add_argument("--voting-n", type=int, default=3)
    parser.add_argument("--voting-threshold", type=int, default=3)
    parser.add_argument("--voting-temperature", type=float, default=0.6)
    parser.add_argument("--workers", type=int, default=4)
    parser.add_argument("--task-ids", type=str, default=None)
    parser.add_argument("--out", type=Path, required=True)
    args = parser.parse_args()

    t0 = time.monotonic()
    modes = [m.strip() for m in args.modes.split(",") if m.strip()]
    _, tasks = load_extended_tasks(args.catalog, args.database, verify_db=False)
    refs = load_extended_references(args.catalog)
    if args.task_ids:
        wanted = {t.strip() for t in args.task_ids.split(",") if t.strip()}
        tasks = [t for t in tasks if t["task_id"] in wanted]

    print(f"[Runtime 3-Mode] model={args.model} modes={modes} tasks={len(tasks)} workers={args.workers}", flush=True)

    summary_out: dict[str, Any] = {
        "model": args.model,
        "catalog": str(args.catalog),
        "task_count": len(tasks),
        "modes": {},
    }

    with tempfile.TemporaryDirectory(prefix="veriagent_3mode_") as tmp_dir:
        tmp_root = Path(tmp_dir)
        shared_mgr = WorkspaceManager(root_dir=tmp_root / "shared", olist_database_path=args.database)
        shared_ws = shared_mgr.get("olist")
        shared_ws.load_profile()
        for mode in modes:
            m_t0 = time.monotonic()
            temp = args.voting_temperature if mode == "voting_harness" else 0.0
            records: list[dict[str, Any]] = []

            def _run_one(task: dict[str, Any]) -> dict[str, Any]:
                tid = task["task_id"]
                ref = refs[tid]
                client = LLMClient(
                    LLMConfig(
                        base_url=args.base_url.rstrip("/"),
                        api_key="EMPTY",
                        model=args.model,
                        temperature=temp,
                        max_tokens=2048,
                        timeout_seconds=120.0,
                    )
                )
                rt = AgentRuntime(workspace_manager=shared_mgr, trace_root=tmp_root / f"tr_{mode}_{tid}")
                contract = TaskContract(
                    task_id=tid,
                    workspace_id="olist",
                    question=task["question"],
                    execution_mode=mode,
                    profile="v2",
                    n_samples=args.voting_n if mode == "voting_harness" else 1,
                    vote_threshold=args.voting_threshold if mode == "voting_harness" else 1,
                    max_model_requests=7,
                )
                st = time.perf_counter()
                try:
                    outcome = rt.execute(contract, client, workspace=shared_ws, write_trace=True)
                    err_str = None
                except Exception as exc:
                    return {
                        "task_id": tid,
                        "category": ref.get("category", ""),
                        "is_answerable": bool(ref.get("is_answerable", True)),
                        "mode": mode,
                        "decision": "FAILED",
                        "final_state": "FAILED",
                        "e2e_pass": False,
                        "auto_e2e_pass": False,
                        "silent_error": False,
                        "refusal_triggered": False,
                        "failure_mode": "runtime_error",
                        "error": str(exc),
                        "prompt_tokens": 0,
                        "completion_tokens": 0,
                        "latency_ms": round((time.perf_counter() - st) * 1000.0, 1),
                        "state_transitions": 0,
                    }
                lat_ms = round((time.perf_counter() - st) * 1000.0, 1)

                if mode == "voting_harness":
                    info = _extract_from_voting_output(outcome.raw_output)
                else:
                    sp = outcome.raw_output.get("summary_path")
                    info = _extract_from_runner_trace(outcome.trace_path, Path(sp) if sp else None)

                refusal = outcome.decision == RED
                agent_status = (
                    "STOP_WITH_DATA_GAP"
                    if refusal
                    else ("SUCCESS" if outcome.decision == GREEN else "FAILED")
                )
                scored = score_sample(
                    task_id=tid,
                    is_answerable=bool(ref.get("is_answerable", True)),
                    gold_result=ref.get("gold_result"),
                    refusal_triggered=refusal,
                    exec_ok=bool(info["exec_ok"]),
                    exec_error=info["exec_error"],
                    exec_result=info["exec_result"],
                    semantic_violations=[],
                    tool_calls=info["tool_calls"] if mode == "tool_loop" else None,
                    agent_status=agent_status,
                    require_completion=False,
                )
                winner_pass = bool(scored["e2e_pass"])
                # Auto-delivered E2E: GREEN or RED only (YELLOW goes to escalation/human review)
                auto_pass = bool(winner_pass and outcome.decision in {GREEN, RED})
                silent_err = bool(outcome.decision == GREEN and not winner_pass)

                return {
                    "task_id": tid,
                    "category": ref.get("category", ""),
                    "is_answerable": bool(ref.get("is_answerable", True)),
                    "mode": mode,
                    "decision": outcome.decision,
                    "final_state": outcome.final_state,
                    "e2e_pass": winner_pass,
                    "auto_e2e_pass": auto_pass,
                    "silent_error": silent_err,
                    "refusal_triggered": refusal,
                    "failure_mode": scored["failure_mode"],
                    "sql": info["sql"],
                    "downgraded_by": info.get("downgraded_by", []),
                    "votes": info.get("votes"),
                    "tool_call_count": len(info["tool_calls"]),
                    "tool_call_valid": sum(1 for tc in info["tool_calls"] if tc.get("is_valid")),
                    "tool_param_hallucinations": sum(1 for tc in info["tool_calls"] if tc.get("param_hallucination")),
                    "prompt_tokens": info["prompt_tokens"],
                    "completion_tokens": info["completion_tokens"],
                    "latency_ms": lat_ms,
                    "state_transitions": len(outcome.state_transitions),
                }

            done = 0
            with ThreadPoolExecutor(max_workers=args.workers) as pool:
                futs = [pool.submit(_run_one, t) for t in tasks]
                for fut in as_completed(futs):
                    records.append(fut.result())
                    done += 1
                    if done % 20 == 0 or done == len(tasks):
                        print(f"  [{mode}] {done}/{len(tasks)} ({time.monotonic() - m_t0:.1f}s)", flush=True)

            records.sort(key=lambda r: r["task_id"])
            n = len(records) or 1
            greens = [r for r in records if r["decision"] == GREEN]
            yellows = [r for r in records if r["decision"] == YELLOW]
            reds = [r for r in records if r["decision"] == RED]
            unans = [r for r in records if not r["is_answerable"]]
            ref_tp = sum(1 for r in unans if r["refusal_triggered"])
            ref_all = sum(1 for r in records if r["refusal_triggered"])
            lats = [r["latency_ms"] for r in records]
            toks = [r["prompt_tokens"] + r["completion_tokens"] for r in records]
            tc_tot = sum(r["tool_call_count"] for r in records)
            tc_ok = sum(r["tool_call_valid"] for r in records)
            tc_hall = sum(r["tool_param_hallucinations"] for r in records)

            mode_summary = {
                "elapsed_seconds": round(time.monotonic() - m_t0, 1),
                "total": len(records),
                "green": len(greens),
                "yellow": len(yellows),
                "red": len(reds),
                "failed": sum(1 for r in records if r["decision"] == "FAILED"),
                "e2e_pass": sum(1 for r in records if r["e2e_pass"]),
                "e2e_pass_rate": round(sum(1 for r in records if r["e2e_pass"]) / n, 4),
                "auto_e2e_pass": sum(1 for r in records if r["auto_e2e_pass"]),
                "auto_e2e_rate": round(sum(1 for r in records if r["auto_e2e_pass"]) / n, 4),
                "silent_errors": sum(1 for r in records if r["silent_error"]),
                "silent_error_rate": round(sum(1 for r in records if r["silent_error"]) / n, 4),
                "green_selective_accuracy": (
                    round(sum(1 for r in greens if r["e2e_pass"]) / len(greens), 4) if greens else None
                ),
                "refusal_recall": round(ref_tp / len(unans), 4) if unans else None,
                "refusal_precision": round(ref_tp / ref_all, 4) if ref_all else None,
                "avg_total_tokens": round(sum(toks) / n, 1),
                "avg_latency_ms": round(sum(lats) / n, 1),
                "p95_latency_ms": round(percentile(lats, 95.0), 1),
                "downgraded_count": sum(1 for r in records if r.get("downgraded_by")),
                "tool_calls_total": tc_tot,
                "tool_call_success_rate": round(tc_ok / tc_tot, 4) if tc_tot else None,
                "tool_param_hallucination_rate": round(tc_hall / tc_tot, 4) if tc_tot else None,
                "tasks": records,
            }
            summary_out["modes"][mode] = mode_summary
            print(
                f"SUMMARY [{args.model} | {mode}]: G/Y/R/F={mode_summary['green']}/{mode_summary['yellow']}/"
                f"{mode_summary['red']}/{mode_summary['failed']} "
                f"E2E={mode_summary['e2e_pass']}/{len(records)} ({mode_summary['e2e_pass_rate']*100:.1f}%) "
                f"AutoE2E={mode_summary['auto_e2e_pass']}/{len(records)} ({mode_summary['auto_e2e_rate']*100:.1f}%) "
                f"SilentErr={mode_summary['silent_errors']}/{len(records)} ({mode_summary['silent_error_rate']*100:.1f}%) "
                f"AvgTok={mode_summary['avg_total_tokens']} AvgLat={mode_summary['avg_latency_ms']}ms",
                flush=True,
            )

    summary_out["total_elapsed_seconds"] = round(time.monotonic() - t0, 1)
    args.out.parent.mkdir(parents=True, exist_ok=True)
    args.out.write_text(json.dumps(summary_out, ensure_ascii=False, indent=2), encoding="utf-8")
    print(f"Saved 3-mode comparison to {args.out}", flush=True)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
