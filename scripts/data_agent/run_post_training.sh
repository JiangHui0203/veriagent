#!/usr/bin/env bash
# Select the training templates with --profile 4090 (default) or --profile a100.
set -euo pipefail
root=$(cd -- "$(dirname -- "${BASH_SOURCE[0]}")/../.." && pwd)
exec "$root/.venv/bin/python" "$root/post_training/pipeline.py" "$@"
