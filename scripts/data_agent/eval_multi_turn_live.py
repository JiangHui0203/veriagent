#!/usr/bin/env python3
"""Live Multi-Turn 12-dialog (46-turn, 30 DuckDB numeric gold) benchmark evaluator."""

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

from veriagent.data_agent.db import DEFAULT_DATABASE_PATH
from veriagent.data_agent.llm.client import LLMClient, LLMConfig
from veriagent.data_agent.workspace import WorkspaceManager
from veriagent.evaluation.multi_turn_benchmark import (
    evaluate_gold_sql_map,
    run_method_on_dialog,
    score_multi_turn_runs,
)
from veriagent.evaluation.multi_turn_tasks import MULTI_TURN_BENCHMARK


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--base-url", type=str, required=True)
    parser.add_argument("--model", type=str, required=True)
    parser.add_argument("--methods", type=str, default="baseline_a,baseline_b,proposed")
    parser.add_argument("--n-samples", type=int, default=1)
    parser.add_argument("--workers", type=int, default=4)
    parser.add_argument("--database", type=Path, default=DEFAULT_DATABASE_PATH)
    parser.add_argument("--out", type=Path, required=True)
    args = parser.parse_args()

    t0 = time.monotonic()
    methods = [m.strip() for m in args.methods.split(",") if m.strip()]
    gold_results = evaluate_gold_sql_map(args.database, MULTI_TURN_BENCHMARK)
    print(
        f"[Multi-Turn Live] model={args.model} methods={methods} dialogs={len(MULTI_TURN_BENCHMARK)} "
        f"turns={sum(len(d['turns']) for d in MULTI_TURN_BENCHMARK)} gold_numeric={len(gold_results)}",
        flush=True,
    )

    def make_client(temp: float) -> LLMClient:
        return LLMClient(
            LLMConfig(
                base_url=args.base_url.rstrip("/"),
                api_key="EMPTY",
                model=args.model,
                temperature=float(temp),
                max_tokens=1536,
                timeout_seconds=120.0,
            )
        )

    out_payload: dict[str, Any] = {
        "model": args.model,
        "n_samples": args.n_samples,
        "dialogs": len(MULTI_TURN_BENCHMARK),
        "turns": sum(len(d["turns"]) for d in MULTI_TURN_BENCHMARK),
        "gold_numeric_turns": len(gold_results),
        "methods": {},
    }

    with tempfile.TemporaryDirectory(prefix="veriagent_mt_eval_") as tmp_dir:
        tmp_root = Path(tmp_dir)
        # Pre-warm built-in Olist profile ONCE in main thread so worker threads hit cache without DuckDB config races
        shared_mgr = WorkspaceManager(root_dir=tmp_root / "shared", olist_database_path=args.database)
        shared_ws = shared_mgr.get("olist")
        shared_ws.load_profile()

        for method in methods:
            m_t0 = time.monotonic()
            dialog_results: list[dict[str, Any]] = []

            def _run_one(dialog: dict[str, Any]) -> dict[str, Any]:
                return run_method_on_dialog(
                    method,
                    shared_ws,
                    shared_mgr,
                    dialog,
                    make_client,
                    n_samples=args.n_samples,
                )

            with ThreadPoolExecutor(max_workers=args.workers) as pool:
                futs = {pool.submit(_run_one, d): d["dialog_id"] for d in MULTI_TURN_BENCHMARK}
                for fut in as_completed(futs):
                    did = futs[fut]
                    res = fut.result()
                    dialog_results.append(res)
                    print(
                        f"  [{args.model} | {method}] {did} done ({len(res['turns'])} turns)",
                        flush=True,
                    )

            dialog_results.sort(key=lambda r: r["dialog_id"])
            metrics_strict = score_multi_turn_runs(
                MULTI_TURN_BENCHMARK,
                dialog_results,
                gold_results=gold_results,
                enforce_numeric_in_e2e=True,
            )
            metrics_decision_only = score_multi_turn_runs(
                MULTI_TURN_BENCHMARK,
                dialog_results,
                gold_results=gold_results,
                enforce_numeric_in_e2e=False,
            )
            elapsed = round(time.monotonic() - m_t0, 1)
            out_payload["methods"][method] = {
                "elapsed_seconds": elapsed,
                "metrics_strict_numeric": metrics_strict,
                "metrics_decision_only": metrics_decision_only,
                "dialog_results": dialog_results,
            }
            print(
                f"SUMMARY [{args.model} | {method}] ({elapsed}s): "
                f"TurnE2E(num)={metrics_strict['turn_e2e_pass_rate']*100:.1f}% "
                f"NumAcc={metrics_strict.get('numeric_passed_turns', 0)}/{metrics_strict.get('numeric_checked_turns', 0)} "
                f"({metrics_strict.get('numeric_accuracy', 0)*100:.1f}%) "
                f"IntentAcc={metrics_strict['intent_accuracy']*100:.1f}% "
                f"UnnecSQL={metrics_strict['unnecessary_sql_execution_rate']*100:.1f}% "
                f"AvgTok={metrics_strict['avg_tokens_per_turn']}",
                flush=True,
            )

    out_payload["total_elapsed_seconds"] = round(time.monotonic() - t0, 1)
    args.out.parent.mkdir(parents=True, exist_ok=True)
    args.out.write_text(json.dumps(out_payload, ensure_ascii=False, indent=2), encoding="utf-8")
    print(f"Saved multi-turn evaluation to {args.out}", flush=True)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
