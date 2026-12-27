"""Run cross-domain evaluation on the independent 24-task SaaS RevOps benchmark via AgentRuntime."""

from __future__ import annotations

import argparse
from concurrent.futures import ThreadPoolExecutor, as_completed
import json
from pathlib import Path
import time
from typing import Any

from veriagent.core import TaskContract
from veriagent.data_agent.llm.client import LLMClient, LLMConfig
from veriagent.data_agent.runtime import AgentRuntime
from veriagent.data_agent.workspace import WorkspaceManager
from veriagent.evaluation.benchmark_scoring import score_sample

ROOT = Path(__file__).resolve().parents[2]
SAAS_DIR = ROOT / "datasets/saas_revops"


def _evaluate_task(
    task: dict[str, Any],
    ref: dict[str, Any],
    *,
    runtime: AgentRuntime,
    workspace_id: str,
    base_url: str,
    model: str,
    n_samples: int,
    threshold: int,
    temperature: float,
    enable_l2_repair: bool,
) -> dict[str, Any]:
    cfg = LLMConfig(
        base_url=base_url.rstrip("/"),
        api_key="EMPTY",
        model=model,
        temperature=temperature,
        max_tokens=1536,
        timeout_seconds=120,
    )
    client = LLMClient(cfg)
    contract = TaskContract(
        task_id=task["task_id"],
        workspace_id=workspace_id,
        question=task["question"],
        execution_mode="voting_harness",
        n_samples=n_samples,
        vote_threshold=threshold,
    )
    t0 = time.monotonic()
    outcome = runtime.execute(
        contract,
        client,
        enable_l2_repair=enable_l2_repair,
        write_trace=False,
    )
    latency_ms = round((time.monotonic() - t0) * 1000.0, 1)
    raw = outcome.raw_output
    route = raw.get("route") or {}
    cands = raw.get("candidates") or []
    winner_idx = route.get("winner")
    winner = next((c for c in cands if c.get("sample") == winner_idx), cands[0] if cands else {})
    decision = outcome.decision
    refusal_triggered = decision == "STOP_WITH_DATA_GAP"
    exec_result = winner.get("result") if isinstance(winner, dict) else None
    exec_ok = exec_result is not None
    # For GREEN/RED autonomous decisions, score winning candidate; YELLOW counts as human-deferred (not auto-pass)
    winner_score = score_sample(
        task_id=task["task_id"],
        is_answerable=ref["is_answerable"],
        gold_result=ref["gold_result"],
        refusal_triggered=(winner.get("status") == "gap") if isinstance(winner, dict) else False,
        exec_ok=exec_ok,
        exec_error=winner.get("error") if isinstance(winner, dict) and not exec_ok else None,
        exec_result=exec_result,
        require_completion=True,
        agent_status="FAILED" if (isinstance(winner, dict) and winner.get("status") == "failed") else "SUCCESS",
    )
    auto_e2e_pass = (decision != "NEEDS_HUMAN_REVIEW") and bool(winner_score["e2e_pass"])
    silent_error = (decision == "AUTO_DELIVER") and (not bool(winner_score["e2e_pass"]))
    # Any-sample Pass@N
    any_pass = False
    for c in cands:
        sc_c = score_sample(
            task_id=task["task_id"],
            is_answerable=ref["is_answerable"],
            gold_result=ref["gold_result"],
            refusal_triggered=c.get("status") == "gap",
            exec_ok=c.get("result") is not None,
            exec_error=c.get("error") if c.get("result") is None else None,
            exec_result=c.get("result"),
            require_completion=True,
            agent_status="FAILED" if c.get("status") == "failed" else "SUCCESS",
        )
        if sc_c["e2e_pass"]:
            any_pass = True
            break

    receipt = outcome.receipt or {}
    l2_l3_fails = [
        chk["check_id"]
        for chk in (receipt.get("checks") or [])
        if chk.get("status") == "FAIL"
    ]
    total_repairs = sum(int(c.get("repairs") or 0) for c in cands)
    return {
        "task_id": task["task_id"],
        "category": task["category"],
        "is_answerable": ref["is_answerable"],
        "model": model,
        "n_samples": n_samples,
        "threshold": threshold,
        "decision": decision,
        "votes": route.get("votes", 0),
        "downgraded_by": route.get("downgraded_by", []),
        "l2_l3_fails": l2_l3_fails,
        "winner_e2e_pass": bool(winner_score["e2e_pass"]),
        "auto_e2e_pass": auto_e2e_pass,
        "pass_at_n": any_pass,
        "silent_error": silent_error,
        "refusal_triggered": refusal_triggered,
        "failure_mode": winner_score["failure_mode"],
        "winner_sql": winner.get("sql") if isinstance(winner, dict) else None,
        "winner_result": exec_result,
        "gold_result": ref["gold_result"],
        "repairs": total_repairs,
        "latency_ms": latency_ms,
    }


def main() -> None:
    p = argparse.ArgumentParser(description=__doc__)
    p.add_argument("--base-url", required=True)
    p.add_argument("--model", required=True)
    p.add_argument("--out", type=Path, required=True)
    p.add_argument("--n-samples", type=int, default=1)
    p.add_argument("--threshold", type=int, default=1)
    p.add_argument("--temperature", type=float, default=0.0)
    p.add_argument("--workers", type=int, default=4)
    p.add_argument("--disable-l2-repair", action="store_true")
    args = p.parse_args()

    ws_root = args.out.parent / f"_ws_{args.model.replace('/', '_')}_n{args.n_samples}"
    mgr = WorkspaceManager(root_dir=ws_root)
    csvs = sorted((SAAS_DIR / "raw_csv").glob("*.csv"))
    if (ws_root / "saas_revops" / "workspace.json").is_file():
        ws = mgr.get("saas_revops")
    else:
        ws, _ = mgr.create_from_files("saas_revops", csvs)
        ws.metrics_path.write_text((SAAS_DIR / "metrics.json").read_text(encoding="utf-8"), encoding="utf-8")

    tasks = [json.loads(l) for l in (SAAS_DIR / "tasks_v1.jsonl").read_text(encoding="utf-8").splitlines() if l.strip()]
    refs = json.loads((SAAS_DIR / "references_v1.json").read_text(encoding="utf-8"))
    runtime = AgentRuntime(workspace_manager=mgr)

    t0 = time.monotonic()
    rows = []
    with ThreadPoolExecutor(max_workers=args.workers) as pool:
        futs = {
            pool.submit(
                _evaluate_task,
                t,
                refs[t["task_id"]],
                runtime=runtime,
                workspace_id="saas_revops",
                base_url=args.base_url,
                model=args.model,
                n_samples=args.n_samples,
                threshold=args.threshold,
                temperature=args.temperature,
                enable_l2_repair=not args.disable_l2_repair,
            ): t["task_id"]
            for t in tasks
        }
        for fut in as_completed(futs):
            r = fut.result()
            rows.append(r)
            print(
                f"[{args.model} n={args.n_samples}] {r['task_id']} {r['decision']} "
                f"votes={r['votes']}/{args.n_samples} auto_pass={r['auto_e2e_pass']} "
                f"silent={r['silent_error']} downgraded={r['downgraded_by']}",
                flush=True,
            )

    rows.sort(key=lambda x: x["task_id"])
    args.out.parent.mkdir(parents=True, exist_ok=True)
    total = len(rows)
    green = sum(r["decision"] == "AUTO_DELIVER" for r in rows)
    yellow = sum(r["decision"] == "NEEDS_HUMAN_REVIEW" for r in rows)
    red = sum(r["decision"] == "STOP_WITH_DATA_GAP" for r in rows)
    auto_pass = sum(r["auto_e2e_pass"] for r in rows)
    winner_pass = sum(r["winner_e2e_pass"] for r in rows)
    pass_at_n = sum(r["pass_at_n"] for r in rows)
    silent = sum(r["silent_error"] for r in rows)
    by_cat = {}
    for cat in ("time_window", "grain_trap", "distractor", "unanswerable"):
        sub = [r for r in rows if r["category"] == cat]
        by_cat[cat] = {
            "total": len(sub),
            "auto_e2e_pass": sum(r["auto_e2e_pass"] for r in sub),
            "pass_at_n": sum(r["pass_at_n"] for r in sub),
            "silent_errors": sum(r["silent_error"] for r in sub),
        }
    summary = {
        "model": args.model,
        "n_samples": args.n_samples,
        "threshold": args.threshold,
        "temperature": args.temperature,
        "enable_l2_repair": not args.disable_l2_repair,
        "total_tasks": total,
        "green": green,
        "yellow": yellow,
        "red": red,
        "auto_e2e_pass": auto_pass,
        "auto_e2e_rate": round(auto_pass / total, 4),
        "winner_e2e_pass": winner_pass,
        "winner_e2e_rate": round(winner_pass / total, 4),
        "pass_at_n": pass_at_n,
        "pass_at_n_rate": round(pass_at_n / total, 4),
        "silent_errors": silent,
        "silent_error_rate": round(silent / total, 4),
        "green_selective_accuracy": round((green - silent) / green, 4) if green else None,
        "downgraded_count": sum(1 for r in rows if r["downgraded_by"]),
        "total_repairs": sum(r["repairs"] for r in rows),
        "elapsed_seconds": round(time.monotonic() - t0, 1),
        "by_category": by_cat,
        "tasks": rows,
    }
    args.out.write_text(json.dumps(summary, ensure_ascii=False, indent=2), encoding="utf-8")
    print(
        f"SUMMARY [{args.model} n={args.n_samples}]: G/Y/R={green}/{yellow}/{red} "
        f"AutoE2E={auto_pass}/{total} ({auto_pass/total:.1%}) "
        f"Pass@{args.n_samples}={pass_at_n}/{total} ({pass_at_n/total:.1%}) "
        f"SilentErr={silent}/{total} ({silent/total:.1%}) "
        f"Downgraded={summary['downgraded_count']} Repairs={summary['total_repairs']}",
        flush=True,
    )


if __name__ == "__main__":
    main()
