#!/usr/bin/env bash
# Select the training templates with --profile 4090 (default) or --profile a100.
set -euo pipefail
root=$(cd -- "$(dirname -- "${BASH_SOURCE[0]}")/../.." && pwd)
python_bin=${VERIAGENT_PYTHON:-$root/.venv/bin/python}
if [[ ! -x "$python_bin" ]]; then python_bin=$(command -v python3 || command -v python); fi
exec "$python_bin" "$root/post_training/pipeline.py" "$@"
