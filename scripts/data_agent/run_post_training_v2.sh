#!/usr/bin/env bash
set -euo pipefail
root=$(cd -- "$(dirname -- "${BASH_SOURCE[0]}")/../.." && pwd)
cd "$root"
export PYTHONPATH="$root/..${PYTHONPATH:+:$PYTHONPATH}"
visible=${CUDA_VISIBLE_DEVICES:-0}
export CUDA_VISIBLE_DEVICES="${visible%%,*}"
exec "${VERIAGENT_PYTHON:-$root/.venv/bin/python}" -m post_training.pipeline_v2 "$@"
