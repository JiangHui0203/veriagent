"""Isolated verifier process. Input contains no references, labels or mutations."""

import json
from pathlib import Path
import socket
import sys
import time
from contextlib import contextmanager


def main():
    source = Path(sys.argv[1]).resolve()
    sys.path.insert(0, str(source.parent))

    def deny_network(*args, **kwargs):
        raise RuntimeError("Network is disabled in offline semantic evaluation")

    socket.create_connection = deny_network
    socket.socket.connect = deny_network
    from veriagent.data_agent import db
    from veriagent.data_agent.tools import sql_semantic_verifier as verifier
    from veriagent.data_agent.tools import join_checker
    implementation = verifier
    if len(sys.argv) > 2 and sys.argv[2] == "v2":
        from veriagent.data_agent.tools import sql_semantic_verifier_v2 as implementation
    if Path(verifier.__file__).resolve() != source / "data_agent/tools/sql_semantic_verifier.py":
        raise RuntimeError("Verifier imported from an unexpected source")

    original = db.read_only_connection
    counters = {"queries": 0, "connections": 0}
    active_sql = None

    class Connection:
        def __init__(self, raw):
            self.raw = raw

        def execute(self, sql, *args, **kwargs):
            if sql.strip() == active_sql.strip():
                raise RuntimeError("Verifier attempted to execute the candidate SQL")
            counters["queries"] += 1
            return self.raw.execute(sql, *args, **kwargs)

    @contextmanager
    def measured_connection(*args, **kwargs):
        counters["connections"] += 1
        with original(*args, **kwargs) as raw:
            yield Connection(raw)

    db.read_only_connection = measured_connection
    verifier.read_only_connection = measured_connection
    join_checker.read_only_connection = measured_connection
    jobs = json.load(sys.stdin)
    results = []
    for job in jobs:
        if set(job) != {"id", "question", "sql", "metrics", "database"}:
            raise ValueError("Worker input contains fields outside the public interface")
        active_sql = job["sql"]
        timings = {}
        outputs = []
        verifier._cardinality.cache_clear()
        for mode in ("cold", "warm"):
            counters.update(queries=0, connections=0)
            started = time.perf_counter()
            try:
                result = implementation.verify_sql_semantics(job["question"], job["sql"], job["metrics"], [], Path(job["database"])).to_dict()
            except Exception as error:
                result = {"status": "EXCEPTION", "passed": False, "violations": [], "warnings": [],
                          "exception": type(error).__name__, "message": str(error)}
            elapsed = (time.perf_counter() - started) * 1000
            timings[mode] = {"milliseconds": elapsed, "metadata_queries": counters["queries"], "connections": counters["connections"]}
            outputs.append(result)
        results.append({"id": job["id"], "verification": outputs[0], "timing": timings,
                        "cache_consistent": outputs[0] == outputs[1]})
    json.dump({"source": str(source), "implementation_module": implementation.__name__, "api_requests": 0,
               "network_disabled": True, "results": results}, sys.stdout)


if __name__ == "__main__":
    main()
