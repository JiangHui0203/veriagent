#!/usr/bin/env python3
"""Compare two VeriAgent evaluation run directories and generate regression_report.md.

Supports both per-model run directories (e.g. `baseline_run/` with `trace.jsonl`)
and multi-model benchmark root directories (`baseline_run/<model>/trace.jsonl`).

Usage:
    python -m veriagent.scripts.data_agent.regression_report \\
        results/baseline_run results/optimized_run \\
        --output results/optimized_run/regression_report.md

    # Or with explicit flags & model filter:
    python scripts/data_agent/regression_report.py \\
        --baseline results/benchmark_v1 \\
        --optimized results/benchmark_v2 \\
        --model qwen2.5-72b-instruct,deepseek-chat \\
        --catalog results/extended_catalog_v1 \\
        --baseline-label "v1-baseline" \\
        --optimized-label "v2-semantic-fix" \\
        --output results/regression_v1_vs_v2.md
"""

from __future__ import annotations

import argparse
import sys
from datetime import datetime, timezone
from pathlib import Path
from typing import Optional

ROOT = Path(__file__).resolve().parents[2]
if __package__ in {None, ""}:
    sys.path.insert(0, str(ROOT.parent))

from veriagent.evaluation.regression_report import (
    RegressionComparison,
    apply_holm_bonferroni,
    build_regression_markdown,
    compare_runs,
    evaluate_regression_gate,
    resolve_model_pairs,
    write_regression_json,
)


def _resolve_input_dirs(args: argparse.Namespace) -> tuple[Path, Path]:
    positional = args.run_dirs or []
    if args.baseline and args.optimized:
        if positional:
            raise ValueError("Specify either positional dirs OR --baseline/--optimized, not both.")
        return Path(args.baseline), Path(args.optimized)
    if len(positional) == 2 and not args.baseline and not args.optimized:
        return Path(positional[0]), Path(positional[1])
    raise ValueError(
        "Provide exactly two run directories: "
        "`regression_report.py <baseline_dir> <optimized_dir>` "
        "or `--baseline <dir> --optimized <dir>`."
    )


def main(argv: Optional[list[str]] = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument(
        "run_dirs",
        nargs="*",
        type=Path,
        help="Baseline and Optimized run directories (positional shorthand)",
    )
    parser.add_argument("--baseline", type=Path, default=None, help="Baseline run directory")
    parser.add_argument("--optimized", type=Path, default=None, help="Optimized run directory")
    parser.add_argument(
        "--model",
        type=str,
        default=None,
        help="Comma-separated model names to compare (for benchmark root dirs)",
    )
    parser.add_argument("--baseline-label", type=str, default="Baseline", help="Display label for baseline")
    parser.add_argument("--optimized-label", type=str, default="Optimized", help="Display label for optimized")
    parser.add_argument(
        "--catalog",
        type=Path,
        default=None,
        help="Optional extended catalog directory (enriches question text in diffs)",
    )
    parser.add_argument(
        "--output",
        type=Path,
        default=None,
        help="Output Markdown path (default: <optimized_dir>/regression_report.md)",
    )
    parser.add_argument(
        "--json-output",
        type=Path,
        default=None,
        help="Output JSON summary path (default: <output_dir>/regression_summary.json)",
    )
    parser.add_argument(
        "--no-json",
        action="store_true",
        help="Skip writing JSON summary alongside regression_report.md",
    )
    parser.add_argument(
        "--max-samples",
        type=int,
        default=50,
        help="Max Fixed/Regressed rows rendered per table (0 = unlimited, default: 50)",
    )
    parser.add_argument(
        "--fail-on-regression",
        action="store_true",
        help="Return exit code 1 if regression gate thresholds are violated",
    )
    parser.add_argument(
        "--max-regressed",
        type=int,
        default=0,
        help="Maximum allowed regressed samples when --fail-on-regression is set (default: 0)",
    )
    parser.add_argument(
        "--min-net-gain",
        type=int,
        default=None,
        help="Optional minimum required net fix gain (Fixed - Regressed) when gating",
    )
    parser.add_argument(
        "--max-e2e-drop",
        type=float,
        default=0.0,
        help="Maximum allowed E2E pass rate drop (fraction, e.g. 0.01 = 1pp) when gating",
    )
    args = parser.parse_args(argv)

    try:
        baseline_dir, optimized_dir = _resolve_input_dirs(args)
        model_filter = [m.strip() for m in args.model.split(",") if m.strip()] if args.model else None
        pairs = resolve_model_pairs(baseline_dir, optimized_dir, model_filter=model_filter)
        comparisons: list[RegressionComparison] = []
        for display_name, b_model_dir, o_model_dir in pairs:
            comparisons.append(compare_runs(
                b_model_dir,
                o_model_dir,
                model_name=display_name if len(pairs) > 1 or model_filter else None,
                baseline_label=args.baseline_label,
                optimized_label=args.optimized_label,
                catalog_dir=args.catalog,
            ))
    except (ValueError, FileNotFoundError) as exc:
        print(f"[ERROR] {exc}", file=sys.stderr)
        return 2

    apply_holm_bonferroni(comparisons)
    output_md = args.output or (optimized_dir / "regression_report.md")
    json_out = None if args.no_json else (args.json_output or (output_md.parent / "regression_summary.json"))

    stamp = datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")
    build_regression_markdown(
        comparisons,
        output_md,
        baseline_root=baseline_dir,
        optimized_root=optimized_dir,
        timestamp=stamp,
        max_diff_rows=args.max_samples,
    )
    if json_out is not None:
        write_regression_json(comparisons, json_out)

    for comp in comparisons:
        bm = comp.baseline_metrics
        om = comp.optimized_metrics
        print(
            f"[Regression] {om.model}: "
            f"E2E {bm.e2e_pass_rate:.1%} -> {om.e2e_pass_rate:.1%} ({(om.e2e_pass_rate - bm.e2e_pass_rate)*100:+.1f}pp) | "
            f"SQL_ERR {bm.sql_error_rate or 0:.1%} -> {om.sql_error_rate or 0:.1%} | "
            f"RefusalAcc {bm.safe_refusal_accuracy:.1%} -> {om.safe_refusal_accuracy:.1%} | "
            f"Fixed=+{len(comp.fixed)} Regressed=-{len(comp.regressed)} Net={comp.net_fix_gain:+d}"
        )
    print(f"[Regression] Markdown written to: {output_md}")
    if json_out is not None:
        print(f"[Regression] JSON written to    : {json_out}")

    if args.fail_on_regression:
        passed, violations = evaluate_regression_gate(
            comparisons,
            max_regressed=args.max_regressed,
            min_net_gain=args.min_net_gain,
            max_e2e_drop=args.max_e2e_drop,
        )
        if not passed:
            for msg in violations:
                print(f"[GATE FAILED] {msg}", file=sys.stderr)
            return 1
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
