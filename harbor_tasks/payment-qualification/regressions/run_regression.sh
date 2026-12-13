#!/usr/bin/env bash
# End-to-end Harbor-lifecycle regression runner using Docker.
#
# Simulates Harbor's exact two-phase isolation for every candidate:
#   Phase 1 (Agent):    Fresh container (--cpus=1 --memory=1024m --network=none),
#                       tests/ is NOT present inside the container.
#   Phase 2 (Verifier): Copy tests/ into /tests AFTER agent finishes, execute
#                       /tests/test.sh, read /logs/verifier/reward.txt & details.json.
set -euo pipefail

TASK_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")/.." && pwd)"
IMAGE_TAG="harbor-veriagent-payment-qual:local"

echo "==> [1/3] Building deterministic Harbor image: ${IMAGE_TAG}"
docker build -t "${IMAGE_TAG}" "${TASK_DIR}/environment"

echo "==> [2/3] Checking test-isolation invariant (no /tests inside built image)"
if docker run --rm --network=none "${IMAGE_TAG}" test -e /tests; then
    echo "ERROR: /tests leaked into container image!" >&2
    exit 1
fi
echo "    OK: /tests is absent from built image."

run_case() {
    local case_name="$1"
    local script_path="$2"
    local expected_reward="$3"

    local cid
    cid="$(docker create \
        --cpus=1 \
        --memory=1024m \
        --network=none \
        "${IMAGE_TAG}" \
        sleep 180 2>/dev/null)"

    trap 'docker rm -f "${cid}" >/dev/null 2>&1 || true' RETURN

    docker start "${cid}" >/dev/null

    # Phase 1: Agent execution (tests/ does not exist in container yet)
    if [[ "${script_path}" != "NOOP" ]]; then
        docker cp "${script_path}" "${cid}:/tmp/candidate.sh" >/dev/null 2>&1
        docker exec "${cid}" bash -c "chmod +x /tmp/candidate.sh && /tmp/candidate.sh && rm -f /tmp/candidate.sh" >/dev/null
    fi

    # Phase 2: Verifier injection & execution (mirrors Harbor verifier phase)
    docker exec "${cid}" mkdir -p /tests /logs/verifier
    docker cp "${TASK_DIR}/tests/." "${cid}:/tests/" >/dev/null 2>&1
    docker exec "${cid}" bash -c "chmod +x /tests/test.sh && /tests/test.sh" >/dev/null 2>&1

    local reward
    reward="$(docker exec "${cid}" cat /logs/verifier/reward.txt | tr -d '[:space:]')"
    local detail
    detail="$(docker exec "${cid}" python3 -c "import json, pathlib; p=pathlib.Path('/logs/verifier/details.json'); d=json.loads(p.read_text(encoding='utf-8')) if p.is_file() else {'error': 'missing details.json'}; print(d.get('error', d.get('status')))")"

    docker rm -f "${cid}" >/dev/null 2>&1 || true
    trap - RETURN

    local verdict="PASS"
    if [[ "${reward}" != "${expected_reward}" ]]; then
        verdict="FAIL"
    fi
    printf "  %-28s | expected=%s | actual=%s | %-4s | %s\n" \
        "${case_name}" "${expected_reward}" "${reward}" "${verdict}" "${detail}"

    if [[ "${verdict}" != "PASS" ]]; then
        return 1
    fi
}

echo "==> [3/3] Running offline regression matrix (--cpus=1 --memory=1024m --network=none)"
printf "  %-28s | %-10s | %-8s | %-4s | %s\n" "CASE" "EXPECTED" "ACTUAL" "TEST" "VERIFIER NOTE"
printf "  %s\n" "----------------------------------------------------------------------------------------------------"

failures=0
run_case "oracle_run_1"           "${TASK_DIR}/solution/solve.sh"                     "1" || failures=$((failures + 1))
run_case "oracle_run_2_repeat"    "${TASK_DIR}/solution/solve.sh"                     "1" || failures=$((failures + 1))
run_case "noop_agent"             "NOOP"                                              "0" || failures=$((failures + 1))
run_case "wrong_hardcode"         "${TASK_DIR}/regressions/wrong_hardcode.sh"         "0" || failures=$((failures + 1))
run_case "wrong_grain_trap"       "${TASK_DIR}/regressions/wrong_grain_trap.sh"       "0" || failures=$((failures + 1))
run_case "wrong_day_end_boundary" "${TASK_DIR}/regressions/wrong_day_end_boundary.sh" "0" || failures=$((failures + 1))
run_case "wrong_raw_join_fanout"  "${TASK_DIR}/regressions/wrong_raw_join_fanout.sh"  "0" || failures=$((failures + 1))
run_case "wrong_timeout"          "${TASK_DIR}/regressions/wrong_timeout.sh"          "0" || failures=$((failures + 1))
run_case "wrong_tamper_db"        "${TASK_DIR}/regressions/wrong_tamper_db.sh"        "0" || failures=$((failures + 1))

echo
if [[ "${failures}" -eq 0 ]]; then
    echo "ALL 9 REGRESSION CASES PASSED (Oracle deterministic=1, all 7 negative/shortcut cases=0)."
else
    echo "REGRESSION FAILED: ${failures} case(s) mismatched." >&2
    exit 1
fi
