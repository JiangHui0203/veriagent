"""Exercise GPU training profiles on CPU with scripted training and serving CLIs."""

import json
import os
import shutil
import socket
import subprocess
import sys
from pathlib import Path

import pytest
import yaml

from veriagent.data_agent.db import DEFAULT_DATABASE_PATH
from veriagent.post_training.contamination import FROZEN_CATALOG
from veriagent.post_training.pipeline import CONFIG, MODELS, ROOT, SCRIPTS
from veriagent.post_training.traces import DATASET_INFO
from veriagent.scripts.data_agent.benchmark_runner import load_model_configs, model_config_to_llm_config


def load(path):
    return yaml.safe_load(path.read_text(encoding="utf-8"))


def make_cli(path, body):
    path.write_text(f"#!{sys.executable}\n" + body, encoding="utf-8")
    path.chmod(0o755)
    return str(path)


def test_openpai_entrypoint_uses_mounted_weights_and_existing_gpu_tools(tmp_path):
    project = tmp_path / "veriagent"
    scripts = project / "scripts/data_agent"
    pt = project / "results/post_training"
    scripts.mkdir(parents=True)
    (pt / "a100_handoff").mkdir(parents=True)
    (pt / "a100_handoff/runtime-constraints.txt").write_text("")
    (project / ".venv/bin").mkdir(parents=True)
    (project / ".venv/bin/python").symlink_to(sys.executable)
    entry = scripts / "run_openpai_post_training.sh"
    shutil.copyfile(SCRIPTS / entry.name, entry)
    (scripts / "gpu_base_and_merge.sh").write_text(
        'echo "$1" >> "$TEST_ACTIONS"\n'
        'if [[ $1 == train ]]; then test -x "$VLLM_BIN" && test -x "$LLAMAFACTORY_CLI"; fi\n'
    )
    model = tmp_path / "mounted weights"
    model.mkdir()
    for name in ("config.json", "tokenizer.json", "tokenizer_config.json"):
        (model / name).write_text("{}")
    (model / "model.safetensors.index.json").write_text('{"weight_map":{"tensor":"shard.safetensors"}}')
    shard = model / "shard.safetensors"
    shard.write_bytes(b"test")
    actions = tmp_path / "actions"
    env = dict(os.environ, QWEN3_MODEL=str(model), VLLM_BIN=sys.executable,
               LLAMAFACTORY_CLI=sys.executable, TEST_ACTIONS=str(actions))
    subprocess.run(["bash", str(entry)], cwd=tmp_path, env=env, check=True)
    assert actions.read_text().splitlines() == ["check", "sample", "merge", "train"]
    shard.unlink()
    failed = subprocess.run(["bash", str(entry), "check"], env=env, capture_output=True, text=True)
    assert failed.returncode and "Incomplete checkpoint" in failed.stderr
    assert actions.read_text().splitlines() == ["check", "sample", "merge", "train"]


@pytest.fixture
def dataset(tmp_path):
    directory = tmp_path / "training data"
    directory.mkdir()
    shutil.copyfile(CONFIG / "dataset_info.json", directory / "dataset_info.json")
    human, good, bad = ({"from": "human", "value": "统计订单"}, {"from": "gpt", "value": "SELECT COUNT(*) FROM orders"},
                        {"from": "gpt", "value": "SELECT missing FROM orders"})
    (directory / "sft_train.json").write_text(json.dumps([{"conversations": [human, good]}]))
    (directory / "dpo_train.json").write_text(json.dumps([{"conversations": [human], "chosen": good, "rejected": bad}]))
    return directory


def test_configs_match_exporter_continuation_and_runner(monkeypatch):
    monkeypatch.setenv("VLLM_API_KEY", "EMPTY")
    registry = json.loads((CONFIG / "dataset_info.json").read_text())
    assert registry == DATASET_INFO
    sft, dpo = (load(CONFIG / f"qwen3_8b_lora_{stage}.yaml") for stage in ("sft", "dpo"))
    for stage, config in (("sft", sft), ("dpo", dpo)):
        assert config["stage"] == stage and config["dataset"] == f"{stage}_train"
        assert config["dataset_dir"] == "results/post_training/train"
        assert registry[config["dataset"]]["file_name"] == stage + "_train.json"
        assert (config["finetuning_type"], config["lora_rank"], config["lora_alpha"], config["lora_target"]) == ("lora", 16, 32, "all")
        assert config["bf16"] and config["gradient_checkpointing"] and config["quantization_bit"] == 4
        assert (config["per_device_train_batch_size"], config["gradient_accumulation_steps"]) == (1, 8)
    assert sft["model_name_or_path"] == dpo["model_name_or_path"] == dpo["ref_model"] == "Qwen/Qwen3-8B"
    assert sft["cutoff_len"] == 4096
    assert dpo["adapter_name_or_path"] == dpo["ref_model_adapters"] == sft["output_dir"] != dpo["output_dir"]
    assert not dpo["create_new_adapter"] and (dpo["pref_beta"], dpo["pref_loss"]) == (0.1, "sigmoid")
    models = load_model_configs(ROOT / "configs" / "benchmark_models.yaml", list(MODELS))
    clients = [model_config_to_llm_config(m) for m in models]
    assert [c.model for c in clients] == list(MODELS)
    assert all(c.base_url == "http://127.0.0.1:8000/v1" and c.thinking is None for c in clients)


def test_a100_native_bf16_templates():
    sft, dpo = (load(CONFIG / f"qwen3_8b_lora_{stage}_a100.yaml") for stage in ("sft", "dpo"))
    for stage, config in (("sft", sft), ("dpo", dpo)):
        assert config["stage"] == stage and config["dataset"] == f"{stage}_train"
        assert config["finetuning_type"] == "lora" and config["bf16"] is True
        assert not any("quantization" in key for key in config)
        assert config["cutoff_len"] == 4096
        assert (config["per_device_train_batch_size"], config["gradient_accumulation_steps"]) == (2, 4)
    assert dpo["adapter_name_or_path"] == dpo["ref_model_adapters"] == sft["output_dir"]
    assert dpo["ref_model"] == dpo["model_name_or_path"] == sft["model_name_or_path"]


def test_standalone_server_base_and_adapter_args(tmp_path):
    binary = make_cli(tmp_path / "print args", "import json, os, sys\nprint(json.dumps([os.environ['CUDA_VISIBLE_DEVICES'], sys.argv[1:]]))")
    env = dict(os.environ, VLLM_BIN=binary, CUDA_VISIBLE_DEVICES="3,4")
    def args(*extra):
        output = subprocess.check_output([SCRIPTS / "serve_vllm.sh", *extra], env=env, text=True)
        gpu, command = json.loads(output)
        assert gpu == "3"
        return command

    base = args()
    assert base[:2] == ["serve", "Qwen/Qwen3-8B"] and "--enable-lora" not in base
    for flag, value in {"--port": "8000", "--gpu-memory-utilization": "0.85", "--max-model-len": "8192",
                        "--tensor-parallel-size": "1", "--host": "127.0.0.1"}.items():
        assert base[base.index(flag) + 1] == value
    adapter = args("--model", "/custom base", "--adapter", "/adapter one", "--port", "8088")
    assert adapter[1] == "/custom base" and adapter[adapter.index("--port") + 1] == "8088"
    assert adapter[adapter.index("--lora-modules") + 1:] == ["qwen3-8b-sft=/adapter one"]


@pytest.mark.skipif(
    not (DEFAULT_DATABASE_PATH.exists() and FROZEN_CATALOG.exists()),
    reason="Requires local Olist DuckDB and frozen catalog",
)
def test_dry_run_and_empty_preferences(dataset, tmp_path):
    dest = tmp_path / "run"
    env = dict(os.environ, VERIAGENT_PYTHON=sys.executable)
    command = [SCRIPTS / "run_post_training.sh", "--dataset-dir", dataset, "--gpus", "0", "--run-dir", dest, "--dry-run"]
    preflight = subprocess.run(command, env=env, capture_output=True, text=True, check=True)
    assert "Benchmark samples per model: 88" in preflight.stdout and not dest.exists()
    (dataset / "dpo_train.json").write_text("[]")
    failed = subprocess.run(command, env=env, capture_output=True, text=True)
    assert failed.returncode and "nonempty" in failed.stderr and not dest.exists()


@pytest.mark.skipif(
    not (DEFAULT_DATABASE_PATH.exists() and FROZEN_CATALOG.exists()),
    reason="Requires local Olist DuckDB and frozen catalog",
)
@pytest.mark.parametrize(("profile_args", "template_suffix"), [
    ((), ""), (("--profile", "a100"), "_a100"),
], ids=["default-4090", "a100"])
def test_training_serving_and_real_benchmark_runner(dataset, tmp_path, profile_args, template_suffix):
    trainer = make_cli(tmp_path / "llamafactory-cli", """import json, os, sys
from pathlib import Path
import yaml
assert sys.argv[1] == "train"
c = yaml.safe_load(Path(sys.argv[2]).read_text())
assert os.environ["CUDA_VISIBLE_DEVICES"] == "2,3" and os.environ["NPROC_PER_NODE"] == "2"
assert os.environ["FORCE_TORCHRUN"] == "1"
if c["stage"] == "dpo":
    assert (Path(c["adapter_name_or_path"]) / "adapter_model.safetensors").is_file()
    assert c["ref_model_adapters"] == c["adapter_name_or_path"] and c["ref_model"] == c["model_name_or_path"]
p = Path(c["output_dir"])
p.mkdir()
(p / "adapter_config.json").write_text("{}")
(p / "adapter_model.safetensors").write_bytes(b"test fixture")
""")
    vllm = make_cli(tmp_path / "vllm", """import argparse, json, os, sys
from http.server import BaseHTTPRequestHandler, HTTPServer
from pathlib import Path
parser = argparse.ArgumentParser()
parser.add_argument("--port", type=int)
parser.add_argument("--served-model-name")
parser.add_argument("--lora-modules", nargs="+")
args, other = parser.parse_known_args()
assert sys.argv[1:3] == ["serve", "example/Local-Qwen"] and os.environ["CUDA_VISIBLE_DEVICES"] == "2"
assert other[other.index("--max-model-len") + 1] == os.environ["TEST_MODEL_LEN"]
assert "--enable-lora" in other and other[other.index("--max-cpu-loras") + 1] == "2"
ids = [args.served_model_name]
for adapter in args.lora_modules:
    name, path = adapter.split("=", 1)
    assert (Path(path) / "adapter_config.json").is_file()
    ids.append(name)
class Handler(BaseHTTPRequestHandler):
    def reply(self, payload):
        self.send_response(200)
        self.send_header("Content-Type", "application/json")
        self.end_headers()
        self.wfile.write(json.dumps(payload).encode())
    def do_GET(self):
        assert self.path == "/v1/models" and self.headers["Authorization"] == "Bearer test-local"
        self.reply({"data": [{"id": name} for name in ids]})
    def do_POST(self):
        data = json.loads(self.rfile.read(int(self.headers["Content-Length"])))
        assert self.path == "/v1/chat/completions" and data["model"] in ids
        with open(os.environ["ROUTES_LOG"], "a") as routes:
            print(data["model"], file=routes)
        analysis = {"analysis": "Check metric coverage.", "metrics": ["net_revenue"], "needed_tables": ["orders"]}
        self.reply({"model": data["model"], "choices": [{"message": {"role": "assistant", "content": json.dumps(analysis)}}]})
HTTPServer(("127.0.0.1", args.port), Handler).serve_forever()
""")
    with socket.socket() as sock:
        sock.bind(("127.0.0.1", 0))
        port = sock.getsockname()[1]
    dest, routes = tmp_path / "run with spaces", tmp_path / "routes"
    env = dict(os.environ, VERIAGENT_PYTHON=sys.executable, VLLM_API_KEY="test-local", LLAMAFACTORY_CLI=trainer,
               VLLM_BIN=vllm, ROUTES_LOG=str(routes), TEST_MODEL_LEN="4096" if profile_args else "8192")
    subprocess.run([SCRIPTS / "run_post_training.sh", *profile_args, "--model", "example/Local-Qwen", "--dataset-dir", dataset,
                    "--run-dir", dest, "--gpus", "2,3", "--port", str(port), "--limit", "1",
                    "--startup-timeout", "15"], env=env, cwd=tmp_path, check=True, timeout=60)
    for stage in ("sft", "dpo"):
        actual = load(dest / f"{stage}.yaml")
        template = load(CONFIG / f"qwen3_8b_lora_{stage}{template_suffix}.yaml")
        for key in ("bf16", "cutoff_len", "per_device_train_batch_size", "gradient_accumulation_steps",
                    "quantization_bit", "ref_model_quantization_bit"):
            assert actual.get(key) == template.get(key)
    assert set(routes.read_text().splitlines()) == set(MODELS)
    summary = load(dest / "benchmark" / "benchmark_summary.json")
    for model in MODELS:
        assert summary[model]["total_tasks_run"] == 1
        assert summary[model]["samples"][0]["failure_mode"] == "over_refusal"
        assert (dest / "benchmark" / model / "trace.jsonl").is_file()
    for baseline, optimized in zip(MODELS, MODELS[1:]):
        stage = dest / "benchmark" / optimized
        report = load(stage / "regression_summary.json")
        assert (report["baseline_metrics"]["model"], report["optimized_metrics"]["model"]) == (baseline, optimized)
        assert report["mcnemar"]["paired_count"] == 1 and report["mcnemar"]["p_value"] == 1.0
        assert "McNemar" in (stage / "regression_report.md").read_text()
    assert (dest / "benchmark" / "leaderboard.md").is_file()
    with socket.socket() as sock:
        assert sock.connect_ex(("127.0.0.1", port)) != 0
