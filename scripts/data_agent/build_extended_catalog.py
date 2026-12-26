#!/usr/bin/env python3
"""Build the extended benchmark catalog from the Olist DuckDB database.

Usage:
    python -m veriagent.scripts.data_agent.build_extended_catalog \\
        --database path/to/ecommerce.duckdb \\
        --output path/to/extended_catalog/

The script pre-executes every gold_sql against DuckDB, records gold_result,
and writes a frozen manifest. Fails loudly if any gold SQL errors out.
"""

from __future__ import annotations

import argparse
import json
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
if __package__ in {None, ""}:
    sys.path.insert(0, str(ROOT.parent))

from veriagent.data_agent.db import DEFAULT_DATABASE_PATH
from veriagent.evaluation.extended_catalog import build_extended_catalog
from veriagent.evaluation.extended_tasks import EXTENDED_TASKS, VERSION, validate_extended_tasks
from veriagent.evaluation.extended_tasks_v2 import EXTENDED_TASKS_V2, VERSION_V2


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument(
        "--database",
        type=Path,
        default=DEFAULT_DATABASE_PATH,
        help="Path to the Olist DuckDB file",
    )
    parser.add_argument(
        "--output",
        type=Path,
        required=True,
        help="Output directory for the frozen catalog",
    )
    parser.add_argument(
        "--catalog-version",
        choices=["v1", "v2"],
        default="v1",
        help="Catalog revision to build: v1 (historical baseline) or v2 (fixed TW* end-date bounds)",
    )
    parser.add_argument(
        "--overwrite",
        action="store_true",
        help="Overwrite existing output directory",
    )
    parser.add_argument(
        "--dry-run",
        action="store_true",
        help="Validate task definitions only; skip DB execution",
    )
    args = parser.parse_args(argv)

    tasks = EXTENDED_TASKS_V2 if args.catalog_version == "v2" else EXTENDED_TASKS
    version = VERSION_V2 if args.catalog_version == "v2" else VERSION

    # Always validate task definitions first
    try:
        validate_extended_tasks(tasks)
    except ValueError as exc:
        print(f"[ERROR] Task validation failed: {exc}", file=sys.stderr)
        return 2

    by_cat: dict[str, dict] = {}
    for t in tasks:
        entry = by_cat.setdefault(t.category, {"total": 0, "answerable": 0, "unanswerable": 0})
        entry["total"] += 1
        if t.is_answerable:
            entry["answerable"] += 1
        else:
            entry["unanswerable"] += 1
    unanswerable_ratio = sum(1 for t in tasks if not t.is_answerable) / len(tasks)

    print(f"Extended task set ({version}): {len(tasks)} tasks")
    for cat, info in sorted(by_cat.items()):
        print(f"  {cat}: {info['total']} total "
              f"({info['answerable']} answerable, {info['unanswerable']} unanswerable)")
    print(f"  Unanswerable ratio: {unanswerable_ratio:.1%}")

    if args.dry_run:
        print("[DRY RUN] Skipping DB execution. Validation passed.")
        return 0

    if not args.database.exists():
        print(f"[ERROR] Database not found: {args.database}", file=sys.stderr)
        return 2

    print(f"\nBuilding catalog...")
    print(f"  Database : {args.database.resolve()}")
    print(f"  Output   : {args.output.resolve()}")

    try:
        manifest = build_extended_catalog(
            database=args.database,
            output=args.output,
            tasks=tasks,
            version=version,
            overwrite=args.overwrite,
        )
    except FileExistsError as exc:
        print(f"[ERROR] {exc}", file=sys.stderr)
        return 2
    except ValueError as exc:
        print(f"[ERROR] Gold SQL execution failed:\n{exc}", file=sys.stderr)
        return 2

    print(f"\n[OK] Catalog built successfully.")
    print(f"  catalog_id  : {manifest['catalog_id']}")
    print(f"  total_tasks : {manifest['total_tasks']}")
    print(f"  unanswerable: {manifest['unanswerable_count']} ({manifest['unanswerable_ratio']:.1%})")
    print(f"  status      : {manifest['status']}")
    print(f"\nFiles written to: {args.output.resolve()}/")
    for fname in ("manifest.json", "tasks.jsonl", "references.json"):
        fpath = args.output / fname
        print(f"  {fname:20s}  ({fpath.stat().st_size:,} bytes)")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
