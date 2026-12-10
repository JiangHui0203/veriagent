"""Train SFT and DPO adapters, serve both on one GPU, and benchmark all three policies."""

from __future__ import annotations

import argparse
import json
import os
import shlex
import shutil
import signal
import socket
import subprocess
import sys
import time
from contextlib import contextmanager, suppress
from datetime import datetime, timezone
from pathlib import Path
from urllib.request import ProxyHandler, Request, build_opener

import yaml

ROOT = Path(__file__).resolve().parents[1]
if __package__ in {None, ""}:
    sys.path.insert(0, str(ROOT.parent))

from veriagent.data_agent.db import DEFAULT_DATABASE_PATH
from veriagent.evaluation.extended_catalog import load_extended_tasks
from veriagent.scripts.data_agent.benchmark_runner import load_model_configs


CONFIG = ROOT / "configs" / "post_training"
SCRIPTS = ROOT / "scripts" / "data_agent"
RESULTS = ROOT / "results" / "post_training"
MODELS = ("qwen3-8b-base", "qwen3-8b-sft", "qwen3-8b-dpo")
TRAINING_TEMPLATES = {
    "4090": "qwen3_8b_lora_{stage}.yaml",
    "a100": "qwen3_8b_lora_{stage}_a100.yaml",
}


def read_json(path):
    with path.open(encoding="utf-8") as stream:
        return json.load(stream)


def training_configs(dataset_dir, run_dir, model, profile="4090"):
    registry = read_json(dataset_dir / "dataset_info.json")
    defaults = read_json(CONFIG / "dataset_info.json")
    configs = {}
    for stage in ("sft", "dpo"):
        template = CONFIG / TRAINING_TEMPLATES[profile].format(stage=stage)
        config = yaml.safe_load(template.read_text(encoding="utf-8"))
        print(f"Using {template.name} for {stage.upper()}", flush=True)
        name = config["dataset"]
        entry = registry[name]
        spec = defaults[name]
        if (entry.get("formatting") != spec["formatting"] or entry.get("columns") != spec["columns"]
                or entry.get("ranking", False) != spec.get("ranking", False)):
            raise ValueError(f"Expected the post_training ShareGPT registration for {name}")
        path = dataset_dir / entry["file_name"]
        samples = read_json(path)
        if not isinstance(samples, list) or not samples:
            raise ValueError(f"Expected a nonempty JSON array for {name}: {path}")
        print(f"{name}: {len(samples)} rows from {path}", flush=True)
        config.update(model_name_or_path=model, dataset_dir=str(dataset_dir),
                      output_dir=str(run_dir / f"{stage}_adapter"))
        configs[stage] = config
    sft_dir = configs["sft"]["output_dir"]
    configs["dpo"].update(adapter_name_or_path=sft_dir, ref_model=model, ref_model_adapters=sft_dir)
    return configs


def executable(variable, default):
    name = os.environ.get(variable) or default
    search_path = os.pathsep.join((os.environ.get("PATH", ""), str(ROOT / ".venv" / "bin")))
    path = shutil.which(name, path=search_path)
    if not path:
        raise FileNotFoundError(f"Cannot find {name}. Set {variable} to the executable in its GPU environment.")
    return str(Path(path).absolute())


def check_port(port):
    with socket.socket() as sock:
        sock.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1)
        sock.bind(("127.0.0.1", port))


def wait_for_models(process, url, key, timeout, log_path):
    opener = build_opener(ProxyHandler({}))
    request = Request(f"{url}/models", headers={"Authorization": f"Bearer {key}"})
    deadline = time.monotonic() + timeout
    while time.monotonic() < deadline:
        if process.poll() is not None:
            raise RuntimeError(f"vLLM exited with code {process.returncode}. See {log_path}")
        try:
            with opener.open(request, timeout=2) as response:
                ids = {item["id"] for item in json.load(response)["data"]}
            if ids.issuperset(MODELS):
                return
        except (OSError, ValueError, KeyError, TypeError):
            pass
        time.sleep(1)
    raise TimeoutError(f"Timed out waiting for {', '.join(MODELS)} at {url}. See {log_path}")


@contextmanager
def serve(command, env, url, timeout, log_path, *, ready=wait_for_models):
    with log_path.open("w", encoding="utf-8") as log:
        process = subprocess.Popen(command, env=env, stdout=log, stderr=subprocess.STDOUT, start_new_session=True)
        try:
            ready(process, url, env["VLLM_API_KEY"], timeout, log_path)
            yield
        finally:
            # vLLM has a separate engine process. Stop only the group we started.
            with suppress(ProcessLookupError):
                os.killpg(process.pid, signal.SIGTERM)
            try:
                process.wait(timeout=20)
            except subprocess.TimeoutExpired:
                os.killpg(process.pid, signal.SIGKILL)
                process.wait()


def run(args):
    gpus = [gpu.strip() for gpu in args.gpus.split(",")]
    if not (1 <= len(gpus) <= 2 and all(gpus) and len(set(gpus)) == len(gpus)):
        raise ValueError("--gpus requires one or two distinct CUDA device IDs")
    if not (0 < args.port <= 65535 and args.limit >= 0 and args.repeats > 0 and args.startup_timeout > 0):
        raise ValueError("Check --port (1-65535), --limit (>=0), --repeats and --startup-timeout (>0)")

    stamp = datetime.now(timezone.utc).strftime("%Y%m%dT%H%M%S_%fZ")
    run_dir = (args.run_dir or RESULTS / "runs" / stamp).resolve()
    local_model = Path(args.model).expanduser()
    model = str(local_model.resolve()) if local_model.exists() else args.model
    configs = training_configs(args.dataset_dir.resolve(), run_dir, model, profile=args.profile)
    catalog, database = args.catalog.resolve(), args.database.resolve()
    _, tasks = load_extended_tasks(catalog, database)
    count = min(args.limit or len(tasks), len(tasks)) * args.repeats
    if not count:
        raise ValueError(f"Empty benchmark catalog: {catalog}")

    url = f"http://127.0.0.1:{args.port}/v1"
    models = load_model_configs(ROOT / "configs" / "benchmark_models.yaml", list(MODELS))
    by_name = {m["name"]: m for m in models}
    if len(models) != len(MODELS) or any(by_name.get(name, {}).get("model") != name for name in MODELS):
        raise ValueError("Expected distinct base, SFT and DPO benchmark routes")
    configs["benchmark_models"] = {"benchmark_models": [{**by_name[name], "base_url": url} for name in MODELS]}
    server = [str(SCRIPTS / "serve_vllm.sh"), "--model", model, "--port", str(args.port),
              "--served-model-name", MODELS[0], "--adapter", f"{MODELS[1]}={configs['sft']['output_dir']}",
              "--adapter", f"{MODELS[2]}={configs['dpo']['output_dir']}"]
    if args.profile == "a100":
        server.extend(["--max-model-len", str(configs["sft"]["cutoff_len"])])
    benchmark_dir = run_dir / "benchmark"
    benchmark = [sys.executable, str(SCRIPTS / "benchmark_runner.py"),
                 "--model-configs", str(run_dir / "benchmark_models.yaml"), "--models", ",".join(MODELS),
                 "--catalog", str(catalog), "--database", str(database), "--output-root", str(benchmark_dir),
                 "--repeats", str(args.repeats), "--limit", str(args.limit)]
    stats_path = args.dataset_dir / "filter_stats.json"
    if stats_path.is_file() and read_json(stats_path).get("trace_format") == "agent_stage":
        benchmark.extend(["--agent-mode", "minimal", "--profile", "v2"])
    reports = [
        [sys.executable, str(SCRIPTS / "regression_report.py"),
         str(benchmark_dir / baseline), str(benchmark_dir / optimized),
         "--baseline-label", baseline, "--optimized-label", optimized, "--catalog", str(catalog)]
        for baseline, optimized in zip(MODELS, MODELS[1:])
    ]
    print(f"Run directory: {run_dir}\nTraining GPUs: {','.join(gpus)}\nServing GPU: {gpus[0]}\n"
          f"Benchmark samples per model: {count}", flush=True)
    if args.dry_run:
        for stage in ("sft", "dpo"):
            print(shlex.join(["llamafactory-cli", "train", f"{stage}.yaml"]), f"(cwd {run_dir})")
        for command in (server, benchmark, *reports):
            print(shlex.join(command))
        return

    trainer = executable("LLAMAFACTORY_CLI", "llamafactory-cli")
    vllm = executable("VLLM_BIN", "vllm")
    check_port(args.port)
    run_dir.mkdir(parents=True, exist_ok=False)
    for name, config in configs.items():
        (run_dir / f"{name}.yaml").write_text(yaml.safe_dump(config, sort_keys=False), encoding="utf-8")
    train_env = dict(os.environ, CUDA_VISIBLE_DEVICES=",".join(gpus), NPROC_PER_NODE=str(len(gpus)),
                     FORCE_TORCHRUN=str(int(len(gpus) == 2)),
                     PATH=str(Path(trainer).parent) + os.pathsep + os.environ.get("PATH", ""))
    if len(gpus) == 2:
        train_env.setdefault("NCCL_P2P_DISABLE", "1")
        train_env.setdefault("NCCL_IB_DISABLE", "1")
    for stage in ("sft", "dpo"):
        subprocess.run([trainer, "train", f"{stage}.yaml"], cwd=run_dir, env=train_env, check=True)
        adapter = Path(configs[stage]["output_dir"])
        if not (adapter / "adapter_config.json").is_file() or not any(
            (adapter / f"adapter_model.{ext}").is_file() for ext in ("bin", "safetensors")
        ):
            raise FileNotFoundError(f"{stage.upper()} did not produce a PEFT adapter in {adapter}")

    check_port(args.port)
    local_env = dict(os.environ, CUDA_VISIBLE_DEVICES=gpus[0], VLLM_BIN=vllm,
                     VLLM_API_KEY=os.environ.get("VLLM_API_KEY") or "EMPTY")
    with serve(server, local_env, url, args.startup_timeout, run_dir / "vllm.log"):
        subprocess.run(benchmark, cwd=ROOT, env=local_env, check=True)
    # benchmark_runner can write a partial report on interruption.
    summary = read_json(benchmark_dir / "benchmark_summary.json")
    if any(summary.get(name, {}).get("total_tasks_run") != count for name in MODELS):
        raise RuntimeError(f"Incomplete benchmark. See {benchmark_dir}")
    for command in reports:
        subprocess.run(command, cwd=ROOT, check=True)
    print(f"Regression report: {benchmark_dir / 'leaderboard.md'}", flush=True)


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--profile", choices=TRAINING_TEMPLATES, default="4090",
                        help="training templates for 4090 24 GB or A100 80 GB (default %(default)s)")
    parser.add_argument("--model", default="Qwen/Qwen3-8B", help="HF model ID or local checkpoint directory")
    parser.add_argument("--dataset-dir", type=Path, default=RESULTS / "train", help="format_from_traces export")
    parser.add_argument("--gpus", default=os.environ.get("CUDA_VISIBLE_DEVICES", "0"), help="e.g. 0 or 0,1")
    parser.add_argument("--port", type=int, default=8000)
    parser.add_argument("--catalog", type=Path, default=ROOT / "results" / "extended_catalog_v1")
    parser.add_argument("--database", type=Path, default=DEFAULT_DATABASE_PATH)
    parser.add_argument("--run-dir", type=Path, help="new directory for configs, adapters, server log and benchmark")
    parser.add_argument("--repeats", type=int, default=1)
    parser.add_argument("--limit", type=int, default=0, help="benchmark tasks per model (0 = full catalog)")
    parser.add_argument("--startup-timeout", type=int, default=900, help="seconds to wait for all model IDs")
    parser.add_argument("--dry-run", action="store_true", help="validate inputs and show commands without GPU or writes")
    run(parser.parse_args(argv))


if __name__ == "__main__":
    def stop(signum, _frame):
        raise SystemExit(128 + signum)

    signal.signal(signal.SIGTERM, stop)
    try:
        main()
    except (OSError, ValueError, KeyError, RuntimeError, subprocess.CalledProcessError) as exc:
        sys.exit(str(exc))
