r"""Build Olist training tasks or export scored repeats for LLaMA-Factory.

From the VeriAgent checkout:
  .venv/bin/python -m post_training.build_dataset --mode template_synth \
      --num-samples 30 --output-dir results/post_training/catalog
  .venv/bin/python -m post_training.build_dataset --mode format_from_traces \
      --catalog results/post_training/catalog --traces results/post_training/benchmark \
      --output-dir results/post_training/train

Use the synthesized catalog as benchmark_runner.py's --catalog with --repeats 2
or more. Pass its benchmark output root, model directories or scored trace.jsonl
files to --traces. With --catalog, replay checks both the recorded result and
the training reference. Without it, replay uses the runner's scored result.
"""

from __future__ import annotations

import argparse
import json
import sys
from contextlib import contextmanager
from pathlib import Path
from tempfile import TemporaryDirectory

if __package__ in {None, ""}:  # also support python post_training/build_dataset.py
    sys.path.insert(0, str(Path(__file__).resolve().parents[2]))

from veriagent.data_agent.db import DEFAULT_DATABASE_PATH, PROJECT_DIR, resolve_database_path
from veriagent.evaluation.extended_catalog import _write_json
from veriagent.post_training.contamination import ContaminationFilter, load_test_tasks
from veriagent.post_training.synthesis import synthesize, write_catalog
from veriagent.post_training.traces import DATASET_INFO, format_traces


@contextmanager
def _output_directory(destination):
    """Publish a complete dataset at once, including its loader metadata."""
    destination = destination.resolve()
    if destination.exists() and (not destination.is_dir() or any(destination.iterdir())):
        raise FileExistsError(f"Choose a new or empty output directory: {destination}")
    destination.parent.mkdir(parents=True, exist_ok=True)
    with TemporaryDirectory(dir=destination.parent, prefix=".post-training-") as staging:
        directory = Path(staging)
        yield directory
        directory.rename(destination)


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument("--mode", required=True, choices=("template_synth", "format_from_traces"))
    parser.add_argument("--database", type=Path, default=DEFAULT_DATABASE_PATH)
    parser.add_argument("--output-dir", type=Path, help="new or empty destination")
    parser.add_argument("--num-samples", type=int, help="synthetic tasks (default 30) or distinct trace tasks (default all)")
    parser.add_argument("--seed", type=int, default=42, help="template sampling seed")
    parser.add_argument("--threshold", type=float, default=0.65, help="question N-gram Jaccard threshold")
    parser.add_argument("--trace", "--traces", dest="traces", type=Path, nargs="+", action="extend",
                        help="scored trace.jsonl files, model directories or benchmark output roots")
    parser.add_argument("--catalog", type=Path, help="training catalog used to score the traces")
    parser.add_argument("--source-trace", nargs=2, action="append", default=[], metavar=("ROLE", "PATH"),
                        help="v2 export: label a scored file or directory as teacher, base or onpolicy (repeatable)")
    parser.add_argument("--sft-sources", help="v2 stage export: comma-separated roles, e.g. teacher")
    parser.add_argument("--max-negatives", type=int, help="v2 unique negatives per teacher prompt, onpolicy first (default 1)")
    parser.add_argument("--revise-catalog", type=Path,
                        help="in template_synth, replace approval templates in place order from this catalog")
    parser.add_argument("--trace-format", choices=("auto", "agent_stage", "legacy"), default="auto",
                        help="agent_stage requires real minimal/v2 exchanges; auto recognizes historical flat traces")
    parser.add_argument("--dry-run", action="store_true", help="run validation and report counts without writing files")
    args = parser.parse_args(argv)
    if args.num_samples is not None and args.num_samples < 1:
        parser.error("--num-samples must be positive")
    if not 0 < args.threshold <= 1:
        parser.error("--threshold must be in (0, 1]")
    synth = args.mode == "template_synth"
    if not synth and not (args.traces or args.source_trace):
        parser.error("--mode format_from_traces requires --traces")
    if not synth and args.revise_catalog:
        parser.error("--revise-catalog requires --mode template_synth")
    if synth and (args.traces or args.catalog or args.trace_format != "auto" or args.source_trace
                  or args.sft_sources is not None or args.max_negatives is not None):
        parser.error("--traces, --catalog and --trace-format apply to --mode format_from_traces")
    database = resolve_database_path(args.database)
    guard = ContaminationFilter(load_test_tasks(), args.threshold)
    v2_export = bool(args.source_trace) or args.sft_sources is not None or args.max_negatives is not None
    default_name = "catalog" if synth else ("train_v2" if v2_export else "train")
    output = args.output_dir or PROJECT_DIR / "results" / "post_training" / default_name
    if synth:
        tasks, references, stats = synthesize(database, args.num_samples or 30, args.seed, guard, args.revise_catalog)
    else:
        sft, dpo, stats = format_traces(args.traces or [], database, guard, args.catalog, args.num_samples,
                                        args.trace_format, source_paths=args.source_trace,
                                        sft_sources=args.sft_sources.split(",") if args.sft_sources is not None else None,
                                        max_negatives=args.max_negatives)
    stats.update(mode=args.mode, dry_run=args.dry_run, contamination=guard.statistics())
    if not args.dry_run:
        with _output_directory(output) as directory:
            if synth:
                write_catalog(directory, database, tasks, references)
            else:
                _write_json(directory / "sft_train.json", sft)
                _write_json(directory / "dpo_train.json", dpo)
                _write_json(directory / "dataset_info.json", DATASET_INFO)
            _write_json(directory / "filter_stats.json", stats)
    print(json.dumps(stats, ensure_ascii=False, sort_keys=True))
    return stats


if __name__ == "__main__":
    main()
