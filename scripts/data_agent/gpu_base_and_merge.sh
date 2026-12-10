#!/usr/bin/env bash
# A100 80 GB: collect base negatives, merge with the effective teacher runs,
# then train and evaluate with the two native BF16, 4096-token A100 profiles.
set -euo pipefail
root=$(cd -- "$(dirname -- "${BASH_SOURCE[0]}")/../.." && pwd)
cd "$root"
export PYTHONPATH="$(dirname -- "$root")${PYTHONPATH:+:$PYTHONPATH}"
pt=results/post_training
catalog="$pt/catalog_300"
teacher="$pt/teacher_300/deepseek-v4-flash/trace.jsonl"
student="$pt/qwen3_base_300_a100"
base_trace="$student/qwen3-8b-base/trace.jsonl"
python=.venv/bin/python
model=${QWEN3_MODEL:-Qwen/Qwen3-8B}
action=${1:-help}
case "$action" in
  help|-h|--help) echo 'A100 BF16 / 4096 tokens. Run check, sample, merge, then train.'; exit 0 ;;
  check|sample|merge|train) ;;
  *) echo 'Expected check, sample, merge or train' >&2; exit 2 ;;
esac

"$python" - "$catalog" "$teacher" "$base_trace" "$action" <<'PY'
import json, sys
from pathlib import Path
import yaml
from veriagent.data_agent.db import DEFAULT_DATABASE_PATH
from veriagent.evaluation.extended_catalog import load_extended_tasks
from veriagent.post_training.contamination import load_test_tasks

catalog, teacher, student = map(Path, sys.argv[1:4])
manifest, tasks = load_extended_tasks(catalog, DEFAULT_DATABASE_PATH)
meta = json.loads((teacher.parents[1] / "run.json").read_text())
if len(tasks) != 300 or meta["catalog_id"] != manifest["catalog_id"]:
    sys.exit("Teacher run does not match this 300-task catalog")
if len(load_test_tasks()) != 88:
    sys.exit("Expected the frozen 88-task holdout")
for stage in ("sft", "dpo"):
    cfg = yaml.safe_load(Path(f"configs/post_training/qwen3_8b_lora_{stage}_a100.yaml").read_text())
    if cfg["cutoff_len"] != 4096 or cfg["bf16"] is not True or any("quantization" in key for key in cfg):
        sys.exit(f"Expected the native BF16 A100 / 4096 {stage} profile")
inputs = [(teacher, "deepseek-v4-flash")]
if student.is_file() or sys.argv[4] in ("merge", "train"):
    inputs.append((student, "qwen3-8b-base"))
expected = {t["task_id"]: t for t in tasks}
for path, model in inputs:
    seen = set()
    with path.open(encoding="utf-8") as stream:
        for line in stream:
            row = json.loads(line)
            tid = row["task_id"]
            if (tid not in expected or tid in seen or row["question"] != expected[tid]["question"]
                    or row["is_answerable"] != expected[tid]["is_answerable"] or row["model"] != model
                    or row.get("agent_mode") != "minimal" or row.get("optimization_profile") != "v2"
                    or not isinstance(row.get("stage_calls"), list)):
                sys.exit(f"Invalid, duplicate or stale scored record in {path}: {tid}")
            seen.add(tid)
    if seen != expected.keys():
        sys.exit(f"Incomplete {model} coverage: {len(seen)}/300")
print(f"A100 / 4096, catalog {manifest['catalog_id']}, verified {', '.join(name for _, name in inputs)}")
PY

case "$action" in
  check) ;;
  sample)
    if [[ -f "$base_trace" ]]; then
      echo 'Reusing the verified 300-task base trace.'
      exit 0
    fi
    "$python" -c 'from post_training.pipeline import check_port; check_port(8000)'
    mkdir -p "$student"
    export VLLM_API_KEY=EMPTY
    setsid scripts/data_agent/serve_vllm.sh --model "$model" --served-model-name qwen3-8b-base \
      --max-model-len 4096 --port 8000 >> "$student/vllm.log" 2>&1 &
    pid=$!
    trap 'kill -TERM -- "-$pid" 2>/dev/null || true; wait "$pid" 2>/dev/null || true' EXIT
    "$python" - "$pid" <<'PY'
import json, os, sys, time
from urllib.request import build_opener, ProxyHandler, Request

pid = int(sys.argv[1])
opener = build_opener(ProxyHandler({}))
request = Request("http://127.0.0.1:8000/v1/models", headers={"Authorization": "Bearer EMPTY"})
deadline = time.monotonic() + 900
while time.monotonic() < deadline:
    try:
        os.kill(pid, 0)
    except ProcessLookupError:
        sys.exit("vLLM exited. Check qwen3_base_300_a100/vllm.log")
    try:
        with opener.open(request, timeout=3) as response:
            if any(m["id"] == "qwen3-8b-base" for m in json.load(response)["data"]):
                break
    except (OSError, ValueError, KeyError):
        pass
    time.sleep(2)
else:
    sys.exit("vLLM startup timed out. Check qwen3_base_300_a100/vllm.log")
PY
    "$python" scripts/data_agent/benchmark_runner.py --catalog "$catalog" --models qwen3-8b-base \
      --agent-mode minimal --profile v2 --limit 300 --repeats 1 --output-root "$student"
    test -s "$base_trace"
    bash "$root/scripts/data_agent/gpu_base_and_merge.sh" check
    ;;
  merge)
    "$python" -m post_training.build_dataset --mode format_from_traces --trace-format agent_stage \
      --catalog "$catalog" --traces "$teacher" "$base_trace" --output-dir "$pt/train"
    ;;
  train)
    exec scripts/data_agent/run_post_training.sh --profile a100 --gpus "${CUDA_VISIBLE_DEVICES:-0}" \
      --model "$model" --dataset-dir "$pt/train"
    ;;
esac
