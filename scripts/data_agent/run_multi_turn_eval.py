"""CLI for validating and running the independent 12-dialog multi-turn benchmark."""

from __future__ import annotations

import argparse
import json
from pathlib import Path

from veriagent.data_agent.llm.client import LLMClient, LLMConfig
from veriagent.data_agent.workspace import WorkspaceManager
from veriagent.evaluation.multi_turn_benchmark import run_method_on_dialog, score_multi_turn_runs
from veriagent.evaluation.multi_turn_tasks import MULTI_TURN_BENCHMARK


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="Validate or run the 12-dialog multi-turn evaluation suite.")
    parser.add_argument("--mode", choices=["offline-check", "live"], default="offline-check")
    parser.add_argument("--workspace-id", default="olist")
    parser.add_argument("--methods", nargs="+", choices=["baseline_a", "baseline_b", "proposed"], default=["baseline_a", "baseline_b", "proposed"])
    parser.add_argument("--n-samples", type=int, default=1)
    parser.add_argument("--output", type=Path, default=None)
    args = parser.parse_args(argv)

    if args.mode == "offline-check":
        turn_total = sum(len(d["turns"]) for d in MULTI_TURN_BENCHMARK)
        intents = sorted({t["expected_intent"] for d in MULTI_TURN_BENCHMARK for t in d["turns"]})
        print(
            json.dumps(
                {
                    "status": "ok",
                    "dialogs": len(MULTI_TURN_BENCHMARK),
                    "total_turns": turn_total,
                    "covered_intents": intents,
                    "note": "Offline catalog integrity check passed; run --mode live with configured LLM for real metrics.",
                },
                ensure_ascii=False,
                indent=2,
            )
        )
        return 0

    manager = WorkspaceManager()
    ws = manager.get(args.workspace_id)
    report: dict[str, dict] = {}
    for method in args.methods:
        results = [
            run_method_on_dialog(
                method,
                ws,
                manager,
                dialog,
                lambda temp: LLMClient(LLMConfig.from_env(temperature=temp)),
                n_samples=args.n_samples,
            )
            for dialog in MULTI_TURN_BENCHMARK
        ]
        report[method] = {
            "metrics": score_multi_turn_runs(
                MULTI_TURN_BENCHMARK,
                results,
                database_path=ws.db_path if args.workspace_id == "olist" else None,
            ),
            "dialogs": results,
        }
    text = json.dumps(report, ensure_ascii=False, indent=2)
    if args.output:
        args.output.parent.mkdir(parents=True, exist_ok=True)
        args.output.write_text(text, encoding="utf-8")
    else:
        print(text)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
