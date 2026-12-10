#!/usr/bin/env bash
# OpenPAI single-A100 launch. Durable artifacts belong to harness_v3 only.
set -euo pipefail
root=$(cd -- "$(dirname -- "${BASH_SOURCE[0]}")/../.." && pwd)
cd "$root"
model=${QWEN3_MODEL:-/path/to/models/Qwen3-8B}
adapter="$root/results/post_training/policy_v2/sft_v2_adapter"
port=${HARNESS_PORT:-8013}
out=${HARNESS_RUN_DIR:-results/harness_v3/a100_n5}
job=$(mktemp -d "${TMPDIR:-/tmp}/veriagent-harness-v3.XXXXXXXX")
export PYTHONPATH="$root/..${PYTHONPATH:+:$PYTHONPATH}"
if [[ -z ${VERIAGENT_PYTHON:-} || -z ${VLLM_BIN:-} ]]; then
  if ! uv=$(command -v uv); then
    python3 -m pip install --disable-pip-version-check --target "$job/bootstrap" 'uv>=0.9,<1'
    uv="$job/bootstrap/bin/uv"
  fi
  export UV_PYTHON_INSTALL_DIR="$job/python" UV_CACHE_DIR="$job/cache"
  "$uv" python install 3.11
fi
if [[ -z ${VERIAGENT_PYTHON:-} ]]; then
  "$uv" venv --managed-python --python 3.11 "$job/runtime"
  export VERIAGENT_PYTHON="$job/runtime/bin/python"
  "$uv" pip install --python "$VERIAGENT_PYTHON" -r requirements.txt \
    -c results/post_training/a100_handoff_v2/runtime-constraints.txt 'tokenizers==0.20.1' 'Jinja2==3.1.4'
fi
if [[ -z ${VLLM_BIN:-} ]]; then
  if ! VLLM_BIN=$(command -v vllm); then
    "$uv" venv --managed-python --python 3.11 "$job/vllm"
    "$uv" pip install --python "$job/vllm/bin/python" --torch-backend "${UV_TORCH_BACKEND:-auto}" 'vllm==0.14.1'
    VLLM_BIN="$job/vllm/bin/vllm"
  fi
  export VLLM_BIN
fi
"$VERIAGENT_PYTHON" scripts/data_agent/harness_v3.py preflight
"$VERIAGENT_PYTHON" - "$model" "$port" <<'PY'
import json, socket, sys
from pathlib import Path
from veriagent.scripts.data_agent.harness_v3 import SFT, sha
p = Path(sys.argv[1])
idx = p / "model.safetensors.index.json"
if sha(idx) != json.loads(SFT.with_name("inputs.json").read_text())["checkpoint_index"]:
    raise SystemExit("Base checkpoint index differs from the SFT-v2 benchmark")
for name in set(json.loads(idx.read_text())["weight_map"].values()):
    if not (p / name).stat().st_size:
        raise SystemExit(f"Empty model shard: {name}")
with socket.socket() as sock:
    sock.bind(("127.0.0.1", int(sys.argv[2])))
PY
export VLLM_API_KEY=${VLLM_API_KEY:-EMPTY}
mkdir -p results/harness_v3
log=$(mktemp "$root/results/harness_v3/vllm-a100.XXXXXXXX.log")
echo "vLLM log $log"
setsid bash scripts/data_agent/serve_vllm.sh --model "$model" --port "$port" --max-model-len 8192 \
  --served-model-name qwen3-8b-base --adapter "qwen3-8b-sft-v2=$adapter" >"$log" 2>&1 &
pid=$!
trap 'kill -TERM -- "-$pid" 2>/dev/null || true' EXIT
trap 'exit 130' INT
trap 'exit 143' TERM
url="http://127.0.0.1:$port/v1"
ready=0
for ((i=0; i<450; i++)); do
  if ! kill -0 "$pid" 2>/dev/null; then tail -40 "$log"; exit 1; fi
  if curl -fsS --noproxy '*' --max-time 2 -H "Authorization: Bearer $VLLM_API_KEY" "$url/models" >/dev/null 2>&1; then
    ready=1
    break
  fi
  sleep 2
done
(( ready )) || { echo "vLLM readiness timed out"; exit 1; }
"$VERIAGENT_PYTHON" scripts/data_agent/harness_v3.py run --run-dir "$out" --base-url "$url" \
  --model qwen3-8b-sft-v2 --tokenizer "$model" --n-samples 5 --temperature 0.6 "$@"
