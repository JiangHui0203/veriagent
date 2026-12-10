"""Offline qualification contract: seal material, freeze programs, compare, audit."""

import argparse
import json
from pathlib import Path
import sys

ROOT = Path(__file__).resolve().parents[2]
if __package__ in {None, ""}:
    sys.path.insert(0, str(ROOT.parent))

from veriagent.evaluation import payment_catalog, payment_evaluation


def main():
    p = argparse.ArgumentParser(description=__doc__)
    commands = p.add_subparsers(dest="command", required=True)
    seal = commands.add_parser("materials")
    seal.add_argument("--output", required=True, type=Path)
    dev = commands.add_parser("develop")
    dev.add_argument("--materials", type=Path, required=True)
    dev.add_argument("--material-sha", required=True)
    dev.add_argument("--output", type=Path, required=True)
    freeze = commands.add_parser("freeze")
    freeze.add_argument("--materials", type=Path, required=True)
    freeze.add_argument("--material-sha", required=True)
    freeze.add_argument(
        "--archive",
        type=Path,
        default=ROOT / "results",
        help="Directory containing the pinned historical v2 artifacts",
    )
    freeze.add_argument("--output", type=Path, required=True)
    for action in ("compare", "audit"):
        sub = commands.add_parser(action)
        sub.add_argument("--protocol", required=True, type=Path)
        sub.add_argument("--protocol-sha", required=True)
        sub.add_argument("--split", choices=("dev", "reserved", "history"), required=True)
        sub.add_argument(
            "--output",
            required=True,
            type=Path,
            help="New run directory for compare; completed run directory for audit",
        )
    args = p.parse_args()
    if args.command == "materials":
        print(payment_catalog.build(args.output))
    elif args.command == "develop":
        result = payment_evaluation.develop(args.materials, args.material_sha, args.output)
        print(json.dumps(result, ensure_ascii=False))
        if result["gates_met"] != result["assigned"]:
            raise SystemExit(1)
    elif args.command == "freeze":
        print(payment_evaluation.freeze(args.materials, args.archive, args.output, args.material_sha))
    else:
        func = payment_evaluation.run if args.command == "compare" else payment_evaluation.audit
        result = func(args.protocol, args.protocol_sha, args.split, args.output)
        print(json.dumps({k: v for k, v in result.items() if k != "ids"}, ensure_ascii=False))
        if not result["candidate_met_all"]:
            raise SystemExit(1)


if __name__ == "__main__":
    main()
