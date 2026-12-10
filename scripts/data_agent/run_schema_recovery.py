"""Build, evaluate or replay the frozen Schema Recovery v0 protocol."""

import argparse
from datetime import datetime, timezone
from pathlib import Path
import sys

ROOT = Path(__file__).resolve().parents[2]
if __package__ in {None, ""}:
    sys.path.insert(0, str(ROOT.parent))

from veriagent.data_agent.db import DEFAULT_DATABASE_PATH
from veriagent.data_agent.llm import LLMClient, LLMConfig
from veriagent.data_agent.llm.environment import read_environment
from veriagent.evaluation.recovery_catalog import build_recovery_catalog
from veriagent.evaluation.recovery_evaluation import run_evaluation, snapshots_from_run


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("mode", choices=("build-catalog", "evaluate", "replay"))
    parser.add_argument("--database", type=Path, default=DEFAULT_DATABASE_PATH)
    parser.add_argument("--catalog", type=Path)
    parser.add_argument("--source-eval", type=Path)
    parser.add_argument("--source-kind", choices=("historical", "natural"), default="natural")
    parser.add_argument("--split", choices=("dev", "test"), default="dev")
    parser.add_argument("--repeats", type=int)
    parser.add_argument("--max-requests", type=int)
    parser.add_argument("--env-file", type=Path, default=ROOT / ".env")
    parser.add_argument("--output", type=Path)
    args = parser.parse_args()
    stamp = datetime.now(timezone.utc).strftime("%Y%m%dT%H%M%S_%fZ")
    output = args.output or ROOT / "results" / f"schema_recovery_{args.mode}_{stamp}"
    if args.mode == "build-catalog":
        manifest = build_recovery_catalog(args.database, output)
        print(f"Catalog: {output.resolve()}; {manifest['splits']}")
        return 0
    if args.mode == "evaluate" and args.catalog is None:
        parser.error("evaluate requires --catalog")
    if args.mode == "replay" and args.source_eval is None:
        parser.error("replay requires --source-eval")
    config = LLMConfig.from_env(read_environment(args.env_file), temperature=0.0, max_tokens=1024, timeout_seconds=90)
    if config.api_key.lower() in {"", "empty", "your-api-key", "replace-me"}:
        parser.error("Configure LLM_API_KEY locally")
    client = LLMClient(config)
    try:
        snapshots = None
        catalog, split = args.catalog, args.split
        if args.mode == "replay":
            catalog, split, snapshots = snapshots_from_run(args.source_eval, args.database, client, kind=args.source_kind)
            print(f"Frozen {args.source_kind} failure states: {len(snapshots)}", flush=True)
        print(f"Model: {config.model}; output: {output.resolve()}", flush=True)
        report = run_evaluation(client=client, catalog=catalog, database=args.database, output=output,
            split=split, repeats=args.repeats if args.repeats is not None else (2 if split == "dev" else 3),
            snapshots=snapshots, max_requests=args.max_requests)
    except (OSError, ValueError) as error:
        print(str(error).replace(config.api_key, "[REDACTED]"), file=sys.stderr)
        return 2
    for name, group in report["groups"].items():
        print(f"{name}: {group['passed']}/{group['total']}; false accepts: {group['false_accepts']}; opportunities: {group['recovery_opportunities']}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
