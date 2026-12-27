"""Generate receipts, sample independent candidates, and score saved votes offline."""
from __future__ import annotations

import argparse
import hashlib
import json
import os
import sys
from pathlib import Path
from urllib.request import ProxyHandler, Request, build_opener

ROOT = Path(__file__).resolve().parents[2]
if __package__ in (None, ""):
    sys.path.insert(0, str(ROOT.parent))

from veriagent.data_agent.harness.database import EvidenceDB
from veriagent.data_agent.harness.evaluation import analyze, export_traces, markdown
from veriagent.data_agent.harness.preview import CATALOG, DATABASE, DEEPSEEK, OUTPUT, SFT, preview
from veriagent.data_agent.harness.runner import run_tasks, save
from veriagent.data_agent.harness.runtime import BudgetClient, SampleRunner, conservative_tokens, local_counter
from veriagent.data_agent.llm.client import LLMConfig
from veriagent.evaluation.extended_catalog import load_extended_tasks

MODEL = "qwen3-8b-sft-v2"
ADAPTER = ROOT / "results/post_training/policy_v2/sft_v2_adapter"


def sha(path):
    h = hashlib.sha256()
    with path.open("rb") as stream:
        for block in iter(lambda: stream.read(1024 * 1024), b""):
            h.update(block)
    return h.hexdigest()


def require_service(config):
    request = Request(config.base_url + "/models", headers={"Authorization": "Bearer " + config.api_key})
    opener = build_opener(ProxyHandler({})) if config.base_url.startswith("http://127.0.0.1:") else build_opener()
    with opener.open(request, timeout=8) as response:
        cards = {r["id"]: r for r in json.load(response)["data"]}
    if config.model not in cards:
        raise ValueError("SFT route missing from /models: " + config.model)
    card = cards[config.model]
    length = card.get("max_model_len") or cards.get(card.get("parent"), {}).get("max_model_len")
    if length is None:
        bases = [c for c in cards.values() if c.get("parent") is None and c.get("max_model_len")]
        if len(bases) == 1:
            length = bases[0]["max_model_len"]
    if length != 8192:
        raise ValueError(f"Expected an 8192-token service, got {length!r}")


def parser():
    p = argparse.ArgumentParser(description=__doc__)
    sub = p.add_subparsers(dest="cmd", required=True)
    for name in ("preview", "preflight", "run", "analyze", "historical"):
        cmd = sub.add_parser(name)
        cmd.add_argument("--catalog", type=Path, default=CATALOG)
        if name != "analyze":
            cmd.add_argument("--database", type=Path, default=DATABASE)
        if name in ("preview", "analyze", "historical"):
            cmd.add_argument("--sft-trace", type=Path, default=SFT)
        if name in ("analyze", "historical"):
            cmd.add_argument("--deepseek-trace", type=Path, default=DEEPSEEK)
        if name in ("preview", "historical"):
            cmd.add_argument("--out", type=Path, default=OUTPUT)
        if name in ("preflight", "run"):
            cmd.add_argument("--adapter", type=Path, default=ADAPTER)
        if name in ("run", "analyze"):
            cmd.add_argument("--run-dir", type=Path, required=True)
        if name == "run":
            cmd.add_argument("--n-samples", type=int, default=5)
            cmd.add_argument("--temperature", type=float, default=0.6)
            cmd.add_argument("--threshold", type=int, help="default ceil(0.8 × N)")
            cmd.add_argument(
                "--refusal-threshold",
                type=int,
                default=None,
                help="Independent RED refusal consensus threshold (default: None = unanimous identical gap)",
            )
            cmd.add_argument(
                "--enable-verifier-repair",
                action="store_true",
                help="Enable L2/L3 Verifier-in-the-Loop SQL self-repair and online VerificationPipeline gate",
            )
            cmd.add_argument(
                "--allow-custom-adapter",
                action="store_true",
                help="Allow custom adapters/catalogs (e.g. RPO-v4 on catalog_v2) while still logging SHA-256",
            )
            cmd.add_argument("--tokenizer", type=Path, help="service tokenizer directory (Qwen chat template)")
            cmd.add_argument("--base-url", default="http://127.0.0.1:8000/v1")
            cmd.add_argument("--model", default=MODEL)
            cmd.add_argument("--resume", action="store_true")
            cmd.add_argument("--escalate-model")
            cmd.add_argument("--escalate-base-url", help="defaults to primary endpoint")
            cmd.add_argument(
                "--sft-native-analysis",
                action="store_true",
                help="Keep analysis output_schema aligned with SFT-v2 (omit optional target_columns prompt key)",
            )
            cmd.add_argument(
                "--sample-workers",
                type=int,
                default=1,
                help="Concurrent per-task sample threads for batched vLLM prefix-cache serving (default: 1)",
            )
        if name == "analyze":
            cmd.add_argument("--thresholds", nargs="+", type=int, help="integer vote counts, default N down to majority")
    return p


def preflight(args):
    manifest, tasks = load_extended_tasks(args.catalog, args.database)
    adapter_hash = sha(args.adapter / "adapter_model.safetensors")
    if getattr(args, "allow_custom_adapter", False):
        if len(tasks) != 88:
            raise ValueError(f"Expected 88 tasks in catalog, got {len(tasks)}")
        return manifest, tasks, adapter_hash
    signature = json.loads(SFT.with_name("inputs.json").read_text())
    if signature["adapter"] != adapter_hash or signature["catalog_id"] != manifest["catalog_id"] or len(tasks) != 88:
        raise ValueError("SFT-v2 adapter or frozen 88-task fingerprint mismatch")
    return manifest, tasks, adapter_hash


def main(argv=None):
    p = parser()
    args = p.parse_args(argv)
    if args.cmd == "preview":
        print(preview(args.sft_trace, args.database, args.catalog, args.out))
        return
    if args.cmd == "historical":
        from veriagent.data_agent.harness.historical import historical_report
        report = historical_report(args.out, args.catalog, args.database, args.sft_trace, args.deepseek_trace)
        print(report)
        return
    if args.cmd == "analyze":
        n = json.loads((args.run_dir / "run.json").read_text())["n_samples"]
        thresholds = args.thresholds or list(range(n, n // 2, -1))
        if len(set(thresholds)) != len(thresholds) or not all(1 <= t <= n for t in thresholds):
            p.error("Thresholds must be distinct vote counts in 1..N")
        report = analyze(args.run_dir, args.catalog, args.sft_trace, args.deepseek_trace, thresholds)
        export_traces(report, args.run_dir)
        save(args.run_dir / "evaluation.json", report)
        (args.run_dir / "evaluation.md").write_text(markdown(report), encoding="utf-8")
        print(args.run_dir / "evaluation.md")
        return
    manifest, tasks, adapter_hash = preflight(args)
    if args.cmd == "preflight":
        print(f"{len(tasks)} tasks · catalog {manifest['catalog_id']} · adapter {adapter_hash}")
        return
    threshold = args.threshold if args.threshold is not None else (4 * args.n_samples + 4) // 5
    refusal_threshold = getattr(args, "refusal_threshold", None)
    enable_verifier_repair = bool(getattr(args, "enable_verifier_repair", False))
    if not 1 <= threshold <= args.n_samples or not 0 <= args.temperature <= 2:
        p.error("Require 1 <= threshold <= N and temperature in [0, 2]")
    if refusal_threshold is not None and not 1 <= refusal_threshold <= args.n_samples:
        p.error("Require 1 <= refusal-threshold <= N")
    db = EvidenceDB(args.database)
    config = LLMConfig(args.base_url.rstrip("/"), os.getenv("VLLM_API_KEY", "EMPTY"),
                       args.model, temperature=args.temperature, timeout_seconds=120)
    require_service(config)
    counter = local_counter(args.tokenizer) if args.tokenizer else conservative_tokens
    include_target_columns = not bool(getattr(args, "sft_native_analysis", False))
    sampler = SampleRunner(
        db,
        BudgetClient(config, counter),
        include_target_columns=include_target_columns,
        enable_verifier_repair=enable_verifier_repair,
    )
    expert = None
    if args.escalate_model:
        url = (args.escalate_base_url or args.base_url).rstrip("/")
        key = os.getenv("HARNESS_ESCALATE_API_KEY", config.api_key if url == config.base_url else "")
        expert_config = LLMConfig(url, key, args.escalate_model, temperature=0, timeout_seconds=120)
        expert = SampleRunner(
            db,
            BudgetClient(expert_config),
            enable_verifier_repair=enable_verifier_repair,
        )
    settings = {"catalog_id": manifest["catalog_id"], "database_sha256": manifest["database_sha256"],
                "adapter_sha256": adapter_hash, "model": args.model, "base_url": config.base_url,
                "n_samples": args.n_samples, "temperature": args.temperature, "window": 8192,
                "threshold": threshold, "refusal_threshold": refusal_threshold,
                "enable_verifier_repair": enable_verifier_repair,
                "enable_verification_gate": enable_verifier_repair,
                "escalate_model": args.escalate_model,
                "escalate_base_url": expert.client.config.base_url if expert else None,
                "tokenizer_sha256": sha(args.tokenizer / "tokenizer.json") if args.tokenizer else None,
                "include_target_columns": include_target_columns}
    run_tasks(
        args.run_dir,
        settings,
        tasks,
        sampler,
        escalate=expert,
        resume=args.resume,
        sample_workers=max(1, int(getattr(args, "sample_workers", 1))),
    )


if __name__ == "__main__":
    main()
