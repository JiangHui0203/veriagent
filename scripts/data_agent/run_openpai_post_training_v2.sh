#!/usr/bin/env bash
# Provision each fresh OpenPAI container; all durable inputs/outputs live on the shared mount.
set -euo pipefail
root=$(cd -- "$(dirname -- "${BASH_SOURCE[0]}")/../.." && pwd)
cd "$root"
if (( $# == 0 )); then set -- check prepare_sft train_sft sample_onpolicy merge_dpo train_dpo eval; fi
job=$(mktemp -d "${TMPDIR:-/tmp}/veriagent-v2-env.XXXXXXXX")
if ! uv=$(command -v uv); then
  python3 -m pip install --disable-pip-version-check --target "$job/bootstrap" 'uv>=0.9,<1'
  uv="$job/bootstrap/bin/uv"
fi
export UV_PYTHON_INSTALL_DIR="$job/python" UV_CACHE_DIR="$job/cache"
"$uv" python install 3.11
"$uv" venv --managed-python --python 3.11 "$job/.venv"
export VERIAGENT_PYTHON="$job/.venv/bin/python"
"$uv" pip install --python "$VERIAGENT_PYTHON" -r requirements.txt \
  -c results/post_training/a100_handoff_v2/runtime-constraints.txt 'tokenizers==0.20.1' 'Jinja2==3.1.4'

gpu_cli() {
  local var=$1 cli=$2 package=$3 path
  if [[ -n ${!var:-} ]]; then path=$(command -v -- "${!var}")
  elif path=$(command -v -- "$cli"); then :
  else
    "$uv" venv --managed-python --python 3.11 "$job/$cli"
    "$uv" pip install --python "$job/$cli/bin/python" --torch-backend "${UV_TORCH_BACKEND:-auto}" "$package"
    path="$job/$cli/bin/$cli"
  fi
  test -x "$path"
  export "$var=$path"
}
case " $* " in
  *" check "*|*" sample_onpolicy "*|*" eval "*) gpu_cli VLLM_BIN vllm 'vllm==0.14.1' ;;
esac
case " $* " in
  *" check "*|*" train_sft "*|*" train_dpo "*) gpu_cli LLAMAFACTORY_CLI llamafactory-cli 'llamafactory==0.9.5' ;;
esac
exec bash scripts/data_agent/run_post_training_v2.sh "$@"
