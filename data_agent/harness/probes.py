"""Run COUNT probes in a disposable process with a parent-enforced wall deadline."""
import json
import subprocess
import sys
import threading
from pathlib import Path

import duckdb


def connection(path):
    return duckdb.connect(str(path), read_only=True, config={
        "enable_external_access": "false", "threads": "1", "memory_limit": "256MB",
        "max_temp_directory_size": "0B",
    })


def count_probes(path, queries, timeout):
    if not queries:
        return []
    try:
        result = subprocess.run([sys.executable, str(Path(__file__).resolve()), str(path), str(timeout)],
                                input=json.dumps(queries).encode(), capture_output=True,
                                timeout=2 * timeout, check=False)
        output = result.stdout
        error = "Probe worker stopped: " + result.stderr.decode(errors="replace")[-500:]
    except subprocess.TimeoutExpired as exc:
        output = exc.stdout or b""
        error = "Receipt probe deadline expired"
    counts = []
    for line in output.splitlines():
        try:
            counts.append(json.loads(line))
        except ValueError:  # A timeout may interrupt the final line.
            break
    return counts + [{"error": error} for _ in queries[len(counts):]]


def main():
    queries = json.load(sys.stdin)
    with connection(sys.argv[1]) as con:
        for query in queries:
            timer = threading.Timer(float(sys.argv[2]), con.interrupt)
            timer.start()
            try:
                count = con.execute("SELECT count(*) FROM (" + query + ") AS _rows").fetchone()[0]
                value = {"rows": count}
            except duckdb.Error as exc:
                value = {"error": str(exc)}
            finally:
                timer.cancel()
                timer.join()
            print(json.dumps(value), flush=True)


if __name__ == "__main__":
    main()
