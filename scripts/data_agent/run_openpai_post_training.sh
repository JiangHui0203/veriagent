#!/usr/bin/env bash
# Run inside an OpenPAI job with the VeriAgent project on writable user storage.
set -euo pipefail
root=$(cd -- "$(dirname -- "${BASH_SOURCE[0]}")/../.." && pwd)
cd "$root"
action=${1:-all}
case "$action" in
  check|setup-gpu|sample|merge|train|all) ;;
  *) echo 'Usage: bash run_openpai_post_training.sh {check|setup-gpu|sample|merge|train|all}' >&2; exit 2 ;;
esac
export QWEN3_MODEL="${QWEN3_MODEL:-/path/to/models/Qwen3-8B}"
constraints=results/post_training/a100_handoff/runtime-constraints.txt
runner=scripts/data_agent/gpu_base_and_merge.sh
tools_dir=${OPENPAI_TOOLS_DIR:-"$root/.openpai-tools"}

# A simultaneous job must not write to the same environments, traces or training output.
exec 9>results/post_training/.openpai.lock
flock -n 9 || { echo "Another job is using $root" >&2; exit 1; }

if [[ ! -x .venv/bin/python ]]; then
  python3 -m venv --without-pip .venv
fi
if ! .venv/bin/python - "$constraints" <<'PY'
import sys
from importlib import metadata
from pathlib import Path
try:
    for line in Path(sys.argv[1]).read_text().splitlines():
        name, version = line.split("==")
        if metadata.version(name) != version:
            sys.exit(1)
except metadata.PackageNotFoundError:
    sys.exit(1)
PY
then
  python3 -m pip --python .venv/bin/python install --disable-pip-version-check \
    -r requirements.txt -c "$constraints"
fi

.venv/bin/python - "$QWEN3_MODEL" <<'PY'
import json, sys
from pathlib import Path
model = Path(sys.argv[1])
for name in ("config.json", "tokenizer.json", "tokenizer_config.json", "model.safetensors.index.json"):
    if not (model / name).is_file():
        sys.exit(f"Missing {model / name}. Set QWEN3_MODEL to the mounted Qwen3-8B checkpoint.")
shards = set(json.loads((model / "model.safetensors.index.json").read_text())["weight_map"].values())
if not shards or any(not (model / name).is_file() or not (model / name).stat().st_size for name in shards):
    sys.exit(f"Incomplete checkpoint: {model}")
print(f"Qwen3-8B checkpoint: {len(shards)} shards at {model}", flush=True)
PY
bash "$runner" check
if [[ $action == check ]]; then exit 0; fi

gpu_cli() {
  local var=$1 cli=$2 package=$3 supplied=${!1:-} env_dir="$tools_dir/$2"
  local path uv
  if [[ -n $supplied ]]; then
    path=$(command -v -- "$supplied") || { echo "Cannot find $var=$supplied" >&2; return 1; }
  elif path=$(command -v -- "$cli"); then
    :
  else
    path="$env_dir/bin/$cli"
    if [[ ! -x $path || ! -f "$env_dir/.installed-$package" ]]; then
      if ! uv=$(command -v uv); then
        uv="$root/.venv/bin/uv"
        if [[ ! -x $uv ]]; then
          python3 -m pip --python .venv/bin/python install 'uv>=0.9,<1'
        fi
      fi
      mkdir -p "$tools_dir"
      export UV_PYTHON_INSTALL_DIR="$tools_dir/python" UV_CACHE_DIR="$tools_dir/cache"
      "$uv" python install 3.11
      if [[ ! -x "$env_dir/bin/python" ]]; then "$uv" venv --managed-python --python 3.11 "$env_dir"; fi
      "$uv" pip install --python "$env_dir/bin/python" --torch-backend "${UV_TORCH_BACKEND:-auto}" "$package"
      test -x "$path"
      touch "$env_dir/.installed-$package"
    fi
  fi
  export "$var=$path"
}
case "$action" in
  sample|train|all|setup-gpu) gpu_cli VLLM_BIN vllm 'vllm==0.14.1' ;;
esac
case "$action" in
  train|all|setup-gpu) gpu_cli LLAMAFACTORY_CLI llamafactory-cli 'llamafactory==0.9.5' ;;
esac
case "$action" in
  setup-gpu) printf 'vLLM: %s\nLLaMA-Factory: %s\n' "$VLLM_BIN" "$LLAMAFACTORY_CLI" ;;
  all)
    bash "$runner" sample
    bash "$runner" merge
    bash "$runner" train
    ;;
  *) exec bash "$runner" "$action" ;;
esac
