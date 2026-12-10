"""Run the A100 teacher-SFT, on-policy DPO and paired evaluation in separate jobs."""

import argparse
import fcntl
import itertools
import json
import os
import signal
import subprocess
import sys
import time
from pathlib import Path
from urllib.request import ProxyHandler, Request, build_opener

import yaml

from veriagent.data_agent.db import DEFAULT_DATABASE_PATH
from veriagent.evaluation.benchmark_report import build_markdown_report
from veriagent.evaluation.benchmark_scoring import aggregate_by_category, aggregate_by_difficulty, aggregate_scores
from veriagent.evaluation.extended_catalog import _sha256_file, load_extended_references, load_extended_tasks
from veriagent.post_training.artifacts_v2 import PT, catalogs, scored_rows
from veriagent.post_training.build_dataset import _output_directory
from veriagent.post_training.contamination import ContaminationFilter, load_test_tasks
from veriagent.post_training.lengths import measure
from veriagent.post_training.pipeline import CONFIG, ROOT, SCRIPTS, check_port, executable, serve
from veriagent.post_training.sample_teacher import MODEL, read, save
from veriagent.post_training.traces import DATASET_INFO, format_traces
from veriagent.scripts.data_agent.benchmark_runner import load_model_configs


WINDOW = 8192
BASE, SFT, DPO = "qwen3-8b-base", "qwen3-8b-sft-v2", "qwen3-8b-dpo-v2"
CAT = PT / "catalog_v2"
FROZEN = ROOT / "results/extended_catalog_v1"
DATA = PT / "train_v2"
RUN = PT / "policy_v2"
HANDOFF = PT / "a100_handoff_v2"
TEACHER = PT / "teacher_v2" / MODEL / "trace.jsonl"
OLD_BASE = PT / "qwen3_base_300_a100" / BASE / "trace.jsonl"
STAGES = ("check", "prepare_sft", "train_sft", "sample_onpolicy", "merge_dpo", "train_dpo", "eval")


def adapter(stage):
    return RUN / f"{stage}_v2_adapter"


def training_config(stage, model):
    cfg = yaml.safe_load((CONFIG / f"qwen3_8b_lora_{stage}_a100_v2.yaml").read_text())
    if (cfg["cutoff_len"] != 4096 or cfg["bf16"] is not True or any("quantization" in k for k in cfg)
            or cfg["eval_strategy"] != cfg["save_strategy"] or not cfg["load_best_model_at_end"]
            or cfg["metric_for_best_model"] != "eval_loss"):
        raise ValueError("Invalid A100 BF16 validation settings")
    cfg.update(model_name_or_path=str(model), dataset_dir=str(DATA), output_dir=str(adapter(stage)))
    if stage == "dpo":
        cfg.update(adapter_name_or_path=str(adapter("sft")), ref_model=str(model), ref_model_adapters=str(adapter("sft")))
    return cfg


def validate_checkpoint(model):
    if read(model / "config.json").get("max_position_embeddings", 0) < WINDOW:
        raise ValueError("Mounted model does not support 8192 positions")
    weights = set(read(model / "model.safetensors.index.json")["weight_map"].values())
    if not weights or any(not (model / name).is_file() or not (model / name).stat().st_size
                          for name in weights | {"tokenizer.json", "tokenizer_config.json"}):
        raise ValueError(f"Incomplete Qwen3-8B checkpoint: {model}")


def check_cards(cards, names):
    by_id = {m["id"]: m for m in cards}
    if not set(names) <= by_id.keys():
        return False
    for name in names:
        # Adapter cards in some vLLM releases inherit the sole base engine's window.
        length = by_id[name].get("max_model_len")
        if (name == BASE or length is not None) and length != WINDOW:
            raise RuntimeError(f"{name} reports max_model_len={length}, expected {WINDOW}")
    return True


def server(model, port, routes):
    validate_checkpoint(model)
    check_port(port)
    command = [str(SCRIPTS / "serve_vllm.sh"), "--model", str(model), "--port", str(port),
               "--served-model-name", BASE, "--max-model-len", str(WINDOW)]
    for name, path in routes.items():
        command.extend(["--adapter", f"{name}={path}"])
    env = dict(os.environ, VLLM_BIN=executable("VLLM_BIN", "vllm"),
               VLLM_API_KEY=os.environ.get("VLLM_API_KEY") or "EMPTY")
    names = [BASE, *routes]
    def ready(process, url, key, timeout, log):
        request = Request(f"{url}/models", headers={"Authorization": f"Bearer {key}"})
        opener = build_opener(ProxyHandler({}))
        deadline = time.monotonic() + timeout
        while time.monotonic() < deadline:
            if process.poll() is not None:
                raise RuntimeError(f"vLLM exited. See {log}")
            try:
                with opener.open(request, timeout=3) as response:
                    cards = json.load(response)["data"]
            except (OSError, KeyError, ValueError):
                time.sleep(1)
                continue
            if check_cards(cards, names):
                print(f"Verified vLLM window {WINDOW} for {names}", flush=True)
                return
            time.sleep(1)
        raise TimeoutError(f"vLLM readiness timed out: {log}")
    return serve(command, env, f"http://127.0.0.1:{port}/v1", 900,
                 RUN / ("vllm-" + "-".join(names) + ".log"), ready=ready)


def make_export(sources, catalog=CAT):
    guard = ContaminationFilter(load_test_tasks())
    sft, dpo, stats = format_traces([], DEFAULT_DATABASE_PATH, guard, catalog, trace_format="agent_stage",
                                    source_paths=sources, sft_sources={"teacher"}, max_negatives=1)
    stats["contamination"] = guard.statistics()
    return sft, dpo, stats


def check_inputs():
    manifest, tasks, _ = catalogs()
    if read(PT / "teacher_v2/summary.json")["catalog_id"] != manifest["catalog_id"]:
        raise ValueError("Teacher belongs to another catalog")
    scored_rows(TEACHER, tasks, MODEL)
    scored_rows(OLD_BASE, tasks[:300], BASE)
    return tasks


def prepare(model):
    check_inputs()
    sft, _, stats = make_export([("teacher", TEACHER)])
    lengths = measure(sft, [], model)
    if not sft:
        raise ValueError("Empty teacher SFT")
    if (DATA / "sft_train.json").is_file():
        if (read(DATA / "sft_train.json") != sft or read(DATA / "dataset_info.json") != DATASET_INFO
                or read(DATA / "sft_lengths.json") != lengths):
            raise ValueError("Existing SFT differs from validated teacher samples")
    else:
        with _output_directory(DATA) as directory:
            for name, value in (("sft_train", sft), ("dataset_info", DATASET_INFO),
                                ("sft_filter_stats", stats), ("sft_lengths", lengths)):
                save(directory / (name + ".json"), value)
    print(json.dumps({"sft": stats["sft"], "lengths": lengths["sft"]}))


def trained(stage):
    out = adapter(stage)
    state = read(out / "trainer_state.json")
    if (not (out / "adapter_model.safetensors").is_file() or not (out / "adapter_config.json").is_file()
            or state["global_step"] != state["max_steps"] or state["max_steps"] <= 0
            or state.get("best_metric") is None or not state.get("best_model_checkpoint")):
        raise ValueError(f"Incomplete best {stage} adapter at {out}")
    return out


def train(stage, model):
    cfg = training_config(stage, model)
    path = DATA / f"{stage}_train.json"
    if len(read(path)) < 2:
        raise ValueError(f"Too few examples for training and validation: {path}")
    digest = {"dataset": _sha256_file(path), "config": cfg}
    if stage == "dpo":
        digest["reference"] = _sha256_file(trained("sft") / "adapter_model.safetensors")
    bind = RUN / f"{stage}-inputs.json"
    if bind.exists() and read(bind) != digest:
        raise ValueError(f"Training inputs changed at {bind}")
    save(bind, digest)
    out = adapter(stage)
    if (out / "trainer_state.json").exists():
        trained(stage)
        return
    checkpoints = sorted(out.glob("checkpoint-*"), key=lambda p: int(p.name.split("-")[-1]))
    if checkpoints:
        cfg["resume_from_checkpoint"] = str(checkpoints[-1])
    cfgfile = RUN / f"{stage}.yaml"
    cfgfile.write_text(yaml.safe_dump(cfg, sort_keys=False))
    cli = executable("LLAMAFACTORY_CLI", "llamafactory-cli")
    env = dict(os.environ, NPROC_PER_NODE="1", FORCE_TORCHRUN="0",
               PATH=str(Path(cli).parent) + os.pathsep + os.environ["PATH"])
    subprocess.run([cli, "train", str(cfgfile)], cwd=ROOT, env=env, check=True)
    trained(stage)


def sample(name, catalog, root, port, model):
    manifest, tasks = load_extended_tasks(catalog, DEFAULT_DATABASE_PATH)
    folder = root / name
    folder.mkdir(parents=True, exist_ok=True)
    bind = folder / "inputs.json"
    signature = {"catalog_id": manifest["catalog_id"], "model": name, "max_model_len": WINDOW,
                 "checkpoint_index": _sha256_file(model / "model.safetensors.index.json")}
    if name != BASE:
        signature["adapter"] = _sha256_file(trained("sft" if name == SFT else "dpo") / "adapter_model.safetensors")
    if bind.exists() and read(bind) != signature:
        raise ValueError(f"Stale policy or catalog at {folder}")
    save(bind, signature)
    trace = folder / "trace.jsonl"
    done = {r["task_id"] for r in scored_rows(trace, tasks, name, partial=True)} if trace.exists() else set()
    todo = [t["task_id"] for t in tasks if t["task_id"] not in done]
    if todo:
        base, = load_model_configs(ROOT / "configs/benchmark_models.yaml", [BASE])
        route = dict(base, name=name, model=name, base_url=f"http://127.0.0.1:{port}/v1")
        config = folder / "route.yaml"
        config.write_text(yaml.safe_dump({"benchmark_models": [route]}))
        env = dict(os.environ, VLLM_API_KEY=os.environ.get("VLLM_API_KEY") or "EMPTY")
        subprocess.run([sys.executable, str(SCRIPTS / "benchmark_runner.py"), "--models", name,
                        "--model-configs", str(config), "--catalog", str(catalog), "--task-ids", ",".join(todo),
                        "--profile", "v2", "--agent-mode", "minimal", "--repeats", "1", "--limit", "0",
                        "--output-root", str(root)], cwd=ROOT, env=env, check=True)
    rows = scored_rows(trace, tasks, name)
    summary_path = folder / "summary.json"
    summary = read(summary_path) if summary_path.exists() else {}
    # A resumed benchmark_runner invocation summarizes only its remaining IDs.
    if summary.get("total_tasks_run") != len(rows):
        refs = load_extended_references(catalog)
        summary.update(model=name, agent_mode="minimal", profile="v2", total_tasks_run=len(rows),
                       overall=aggregate_scores(rows), by_category=aggregate_by_category(rows, refs),
                       by_difficulty=aggregate_by_difficulty(rows, refs), samples=rows, trace_path=str(trace))
        summary["token_stats"] = {"total_prompt_tokens": sum(r.get("prompt_tokens") or 0 for r in rows),
                                  "total_completion_tokens": sum(r.get("completion_tokens") or 0 for r in rows),
                                  "avg_latency_ms": round(sum(r.get("latency_ms") or 0 for r in rows) / len(rows), 1)}
        save(summary_path, summary)
    return summary


def merge(model):
    tasks = check_inputs()
    sources = [("teacher", TEACHER), ("base", OLD_BASE)]
    for name, role, group in ((SFT, "onpolicy", tasks), (BASE, "base", tasks[300:])):
        trace = RUN / "sampling" / name / "trace.jsonl"
        scored_rows(trace, group, name)
        if name == SFT and read(trace.with_name("inputs.json"))["adapter"] != _sha256_file(trained("sft") / "adapter_model.safetensors"):
            raise ValueError("On-policy trace belongs to another SFT adapter")
        sources.append((role, trace))
    sft, pairs, stats = make_export(sources)
    if read(DATA / "sft_train.json") != sft or not pairs:
        raise ValueError("Missing DPO pairs or teacher SFT mismatch")
    lengths = measure(sft, pairs, model)
    save(DATA / "dpo_lengths.json", lengths)
    save(DATA / "filter_stats.json", stats)
    save(DATA / "dpo_train.json", pairs)
    print(json.dumps({"dpo": len(pairs), "match": stats["dpo_matches"], "negative": stats["dpo_by_negative_source"],
                      "lengths": lengths}))


def run(action, model, port):
    if action == "check":
        subprocess.run(["sha256sum", "--quiet", "-c", str(HANDOFF / "payload.sha256")], cwd=ROOT, check=True)
        check_inputs()
        validate_checkpoint(model)
        for stage in ("sft", "dpo"):
            training_config(stage, model)
        subprocess.run([executable("LLAMAFACTORY_CLI", "llamafactory-cli"), "version"], check=True)
        subprocess.run(["nvidia-smi", "--query-gpu=name,memory.total,driver_version", "--format=csv"], check=True)
        with server(model, port, {}):
            print("A100 inputs, GPU engine and 8192-token window verified.")
    elif action == "prepare_sft":
        prepare(model)
    elif action in {"train_sft", "train_dpo"}:
        train(action.split("_")[1], model)
    elif action == "sample_onpolicy":
        check_inputs()
        with server(model, port, {SFT: trained("sft")}):
            sample(SFT, CAT, RUN / "sampling", port, model)
            sample(BASE, CAT / "increment", RUN / "sampling", port, model)
    elif action == "merge_dpo":
        merge(model)
    elif action == "eval":
        bench = RUN / "benchmark"
        manifest, frozen = load_extended_tasks(FROZEN, DEFAULT_DATABASE_PATH)
        if len(frozen) != 88 or len({t["task_id"] for t in frozen}) != 88:
            raise ValueError("Regression requires 88 distinct frozen tasks")
        routes = {SFT: trained("sft"), DPO: trained("dpo")}
        with server(model, port, routes):
            summaries = {name: sample(name, FROZEN, bench, port, model) for name in (BASE, SFT, DPO)}
        save(bench / "benchmark_summary.json", summaries)
        build_markdown_report(summaries, bench / "leaderboard.md", catalog_version=manifest["version"])
        for a, b in itertools.combinations((BASE, SFT, DPO), 2):
            dest = bench / "reports" / f"{a}_to_{b}"
            dest.mkdir(parents=True, exist_ok=True)
            subprocess.run([sys.executable, str(SCRIPTS / "regression_report.py"), str(bench / a), str(bench / b),
                            "--baseline-label", a, "--optimized-label", b, "--catalog", str(FROZEN),
                            "--output", str(dest / "regression_report.md")], cwd=ROOT, check=True)


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("actions", nargs="+", choices=STAGES)
    parser.add_argument("--model", type=Path, default=Path(os.getenv("QWEN3_MODEL", "/path/to/models/Qwen3-8B")))
    parser.add_argument("--port", type=int, default=8000)
    args = parser.parse_args()
    if not 1 <= args.port <= 65535:
        parser.error("Invalid port")
    RUN.mkdir(parents=True, exist_ok=True)
    with (RUN / ".lock").open("a") as lock:
        fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
        for action in args.actions:
            run(action, args.model.resolve(), args.port)


if __name__ == "__main__":
    signal.signal(signal.SIGTERM, lambda *_: sys.exit(143))
    main()
