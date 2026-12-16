"""CLI for ingesting heterogeneous datasets, profiling workspaces, and running verifiable analysis."""

from __future__ import annotations

import argparse
import json
import sys
from pathlib import Path

from veriagent.data_agent.harness.generic_runtime import analyze_question
from veriagent.data_agent.llm.client import LLMClient, LLMConfig
from veriagent.data_agent.workspace import WorkspaceManager


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        prog="run_generic_analysis",
        description="Ingest arbitrary CSV/Excel/Parquet/DuckDB files into a VeriAgent Workspace and run verifiable analysis.",
    )
    parser.add_argument("--workspaces-dir", type=Path, default=None, help="Directory storing user workspaces.")
    sub = parser.add_subparsers(dest="command", required=True)

    p_list = sub.add_parser("list", help="List available workspaces (including built-in olist).")
    p_list.set_defaults(command="list")

    p_ingest = sub.add_parser("ingest", help="Create a workspace from one or more CSV/TSV/XLSX/Parquet/JSON/DuckDB files.")
    p_ingest.add_argument("workspace_id", help="Short identifier for the workspace (e.g. online_retail, nyc_taxi).")
    p_ingest.add_argument("files", nargs="+", type=Path, help="Input data files.")
    p_ingest.add_argument("--name", default=None, help="Human-readable workspace name.")
    p_ingest.add_argument("--description", default="", help="Optional dataset description.")
    p_ingest.add_argument("--overwrite", action="store_true", help="Overwrite an existing workspace with the same ID.")

    p_prof = sub.add_parser("profile", help="Print the automatic schema, temporal, and relationship profile.")
    p_prof.add_argument("workspace_id", help="Workspace ID.")
    p_prof.add_argument("--refresh", action="store_true", help="Re-run profiler instead of using cached profile.json.")

    p_ask = sub.add_parser("ask", help="Ask a natural-language question with verifiable audit receipt.")
    p_ask.add_argument("workspace_id", help="Workspace ID (or 'olist').")
    p_ask.add_argument("question", help="Natural-language analysis question.")
    p_ask.add_argument("--n-samples", type=int, default=3, help="Number of independent draws for execution voting (default: 3).")
    p_ask.add_argument("--threshold", type=int, default=None, help="Vote threshold for AUTO_DELIVER.")
    p_ask.add_argument("--temperature", type=float, default=0.3, help="Sampling temperature when n_samples > 1.")
    p_ask.add_argument("--json-out", type=Path, default=None, help="Optional path to save full JSON output.")
    return parser


def main(argv: list[str] | None = None) -> int:
    args = build_parser().parse_args(argv)
    manager = WorkspaceManager(root_dir=args.workspaces_dir)

    if args.command == "list":
        for ws in manager.list_workspaces():
            print(f"- {ws.workspace_id} ({ws.mode}, builtin={ws.builtin}): {ws.name} -> {ws.database_path}")
        return 0

    if args.command == "ingest":
        ws, info = manager.create_from_files(
            args.workspace_id,
            args.files,
            name=args.name,
            description=args.description,
            overwrite=args.overwrite,
        )
        print(json.dumps({"workspace": ws.to_summary(), **info}, ensure_ascii=False, indent=2))
        return 0

    if args.command == "profile":
        ws = manager.get(args.workspace_id)
        print(json.dumps(ws.load_profile(refresh=args.refresh), ensure_ascii=False, indent=2))
        return 0

    if args.command == "ask":
        ws = manager.get(args.workspace_id)
        temp = 0.0 if args.n_samples == 1 else args.temperature
        config = LLMConfig.from_env(temperature=temp)
        client = LLMClient(config)
        result = analyze_question(
            ws,
            client,
            args.question,
            n_samples=args.n_samples,
            threshold=args.threshold,
            on_event=lambda ev: print(f"[{ev['type']}] {json.dumps(ev, ensure_ascii=False)}", file=sys.stderr, flush=True),
        )
        if args.json_out is not None:
            args.json_out.parent.mkdir(parents=True, exist_ok=True)
            args.json_out.write_text(json.dumps(result, ensure_ascii=False, indent=2), encoding="utf-8")
        print(f"=== Decision: {result['delivery']['decision']} ({result['route']['votes']}/{result['route']['total']}) ===")
        if result["answer"]:
            print(result["answer"]["answer"])
            print("Key values:", json.dumps(result["answer"]["key_values"], ensure_ascii=False))
            print("Chart hint:", json.dumps(result["answer"]["chart_hint"], ensure_ascii=False))
        print("\n" + result["receipt_markdown"])
        return 0

    return 1


if __name__ == "__main__":
    raise SystemExit(main())
