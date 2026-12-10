"""Offline semantic evaluation; no API keys or private Olist database needed."""

import argparse
from pathlib import Path
import sys

ROOT = Path(__file__).resolve().parents[2]
if __package__ in {None, ""}:
    sys.path.insert(0, str(ROOT.parent))

from veriagent.evaluation.semantic_catalog import build_catalog, select_scenarios
from veriagent.evaluation.semantic_evaluation import evaluate, freeze, snapshot


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    commands = parser.add_subparsers(dest="command", required=True)
    capture = commands.add_parser("snapshot")
    capture.add_argument("--source", type=Path, default=ROOT)
    capture.add_argument("--output", type=Path, required=True)
    build = commands.add_parser("build-catalog")
    build.add_argument("--output", type=Path, required=True)
    smoke = commands.add_parser("smoke")
    smoke.add_argument("--output", type=Path, required=True)
    protocol = commands.add_parser("freeze")
    protocol.add_argument("--catalog", type=Path, required=True)
    protocol.add_argument("--baseline-source", type=Path, required=True)
    protocol.add_argument("--output", type=Path, required=True)
    run = commands.add_parser("evaluate")
    run.add_argument("--catalog", type=Path, required=True)
    run.add_argument("--baseline-source", type=Path, required=True)
    run.add_argument("--split", choices=["dev", "test"], default="dev")
    run.add_argument("--protocol", type=Path)
    run.add_argument("--output", type=Path, required=True)
    args = parser.parse_args()
    if args.command == "snapshot":
        result = snapshot(args.source.resolve(), args.output)
        print(result["source"])
    elif args.command == "build-catalog":
        result = build_catalog(args.output)
        print(result["status"], result["split_counts"], result["catalog_id"])
    elif args.command == "freeze":
        result = freeze(args.catalog, args.baseline_source, args.output)
        print(result["status"], len(result["planned_ids"]))
    elif args.command == "smoke":
        args.output.mkdir(parents=True, exist_ok=False)
        catalog = args.output / "catalog"
        build_catalog(catalog, [select_scenarios()[0]])
        baseline = snapshot(ROOT, args.output / "baseline")
        result = evaluate(catalog.resolve(), Path(baseline["source"]), (args.output / "evaluation").resolve())
        print({v: data["total"] for v, data in result["groups"].items()})
    else:
        result = evaluate(args.catalog.resolve(), args.baseline_source, args.output.resolve(),
                          split=args.split, protocol_path=args.protocol)
        print({v: {k: data[k] for k in ("total", "correct", "incorrect")} for v, data in result["groups"].items()})


if __name__ == "__main__":
    main()
