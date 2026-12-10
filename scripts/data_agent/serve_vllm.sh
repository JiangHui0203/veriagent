#!/usr/bin/env bash
set -euo pipefail

usage() {
  cat <<'EOF'
Usage: serve_vllm.sh [--model PATH_OR_HF_ID] [--port PORT] [--served-model-name NAME]
                     [--max-model-len TOKENS]
                     [--adapter [NAME=]PATH]... [-- additional vllm serve options]
Defaults: Qwen/Qwen3-8B, qwen3-8b-base, 127.0.0.1:8000, first visible GPU.
A bare adapter path is served as qwen3-8b-sft. Set VLLM_BIN for a separate vLLM environment.
EOF
}

model=Qwen/Qwen3-8B
name=qwen3-8b-base
port=8000
length=8192
adapters=()
while (( $# )); do
  case "$1" in
    -h|--help) usage; exit 0 ;;
    --) shift; break ;;
    --model|--port|--served-model-name|--adapter|--max-model-len)
      if (( $# < 2 )) || [[ -z "$2" || "$2" == --* ]]; then
        echo "Missing value for $1" >&2; exit 2
      fi
      case "$1" in
        --model) model=$2 ;;
        --port) port=$2 ;;
        --served-model-name) name=$2 ;;
        --max-model-len) length=$2 ;;
        --adapter)
          adapter=$2
          [[ $adapter == *=* ]] || adapter="qwen3-8b-sft=$adapter"
          [[ $adapter != =* && $adapter != *= ]] || { echo "Expected NAME=PATH" >&2; exit 2; }
          adapters+=("$adapter") ;;
      esac
      shift 2 ;;
    *) usage >&2; exit 2 ;;
  esac
done
if ! [[ $length =~ ^[1-9][0-9]*$ ]]; then
  echo "Maximum model length must be a positive integer" >&2; exit 2
fi
if ! [[ $port =~ ^[0-9]{1,5}$ ]] || (( 10#$port < 1 || 10#$port > 65535 )); then
  echo "Port must be between 1 and 65535" >&2; exit 2
fi

root=$(cd -- "$(dirname -- "${BASH_SOURCE[0]}")/../.." && pwd)
export PATH="$PATH:$root/.venv/bin"
visible=${CUDA_VISIBLE_DEVICES-0}
export CUDA_VISIBLE_DEVICES="${visible%%,*}"
args=(serve "$model" --host 127.0.0.1 --port "$port" --served-model-name "$name"
      --tensor-parallel-size 1 --dtype bfloat16 --gpu-memory-utilization 0.85
      --max-model-len "$length" --max-num-seqs 1 --enforce-eager
      --default-chat-template-kwargs '{"enable_thinking":false}')
if (( ${#adapters[@]} )); then
  args+=(--enable-lora --max-lora-rank 16 --max-loras 1 --max-cpu-loras "${#adapters[@]}"
         --lora-modules "${adapters[@]}")
fi
exec "${VLLM_BIN:-vllm}" "${args[@]}" "$@"
