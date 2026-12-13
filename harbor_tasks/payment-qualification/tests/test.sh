#!/usr/bin/env bash
set -uo pipefail

mkdir -p /logs/verifier
rm -f /logs/verifier/details.json

SCRIPT_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"

# Hard wall-clock cap inside verifier; guarantees reward.txt is ALWAYS written
# even when candidate SQL hangs, crashes, or fails assertions.
if timeout --signal=TERM --kill-after=5 45 python3 "${SCRIPT_DIR}/verify.py"; then
    echo 1 > /logs/verifier/reward.txt
    echo "[verifier] PASS -> reward=1"
else
    rc=$?
    if [[ ! -f /logs/verifier/details.json ]]; then
        printf '{"status": "fail", "error": "verifier exited without writing details.json", "exit_code": %d}\n' "${rc}" > /logs/verifier/details.json
    fi
    echo 0 > /logs/verifier/reward.txt
    echo "[verifier] FAIL (exit_code=${rc}) -> reward=0" >&2
fi

exit 0
