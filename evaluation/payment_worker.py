"""Isolated offline verifier worker; the assessor/answers are not imported here."""

from contextlib import contextmanager
from hashlib import sha256
import importlib
import json
from pathlib import Path
import socket
import sys
from time import monotonic

IMPLEMENTATIONS = {
    "baseline": ("sql_semantic_verifier_v2", "olist_semantics_v2_candidate"),
    "candidate": ("payment_contract", "olist_payment_qualification_v1_1"),
}


def execute(source, arm, expected_sha, jobs):
    module, version = IMPLEMENTATIONS[arm]  # Never fall back to v1.
    expected_path = source / "data_agent" / "tools" / f"{module}.py"
    if sha256(expected_path.read_bytes()).hexdigest() != expected_sha:
        raise ValueError("Verifier module differs from frozen identity")
    sys.path.insert(0, str(source.parent))

    def offline(*args, **kwargs):
        raise RuntimeError("Network prohibited in payment evaluation")

    socket.create_connection = socket.socket.connect = socket.socket.connect_ex = offline

    from veriagent.data_agent import db
    from veriagent.data_agent.tools import join_checker, sql_semantic_verifier as v1

    impl = importlib.import_module("veriagent.data_agent.tools." + module)
    if Path(impl.__file__).resolve() != expected_path or impl.VERSION != version:
        raise ValueError("Wrong imported module or verifier version")
    original = db.read_only_connection
    active_sql = None
    current_db = None
    queries = 0

    class Metadata:
        def __init__(self, connection):
            self.connection = connection

        def execute(self, sql, *args):
            nonlocal queries
            norm = " ".join(sql.lower().split())
            catalog_read = (
                "from information_schema.columns" in norm or "from duckdb_constraints()" in norm
            )
            cardinality = norm.startswith(("select count(", "with right_match_counts as"))
            if norm == " ".join(active_sql.lower().split()) or not (catalog_read or cardinality):
                raise RuntimeError("Only schema/constraint and key-cardinality checks allowed")
            queries += 1
            return self.connection.execute(sql, *args)

    @contextmanager
    def measured(path=None):
        if Path(path).resolve() != current_db:
            raise ValueError("Verifier requested another database")
        with original(path) as con:
            yield Metadata(con)

    db.read_only_connection = v1.read_only_connection = join_checker.read_only_connection = measured
    if arm == "candidate":
        impl.read_only_connection = measured
    rows = []
    for j in jobs:
        if set(j) != {"id", "sql", "question", "database", "metrics"}:
            raise ValueError("Non-public job fields")
        active_sql = j["sql"].strip()
        current_db = Path(j["database"]).resolve()
        v1._cardinality.cache_clear()
        observations = []
        timing = {}
        for mode in ("cold", "warm"):
            queries = 0
            started = monotonic()
            result = impl.verify_sql_semantics(
                j["question"], j["sql"], j["metrics"], [], current_db
            ).to_dict()
            if result["verifier_version"] != version or result["status"] not in {
                "PASS",
                "FAIL",
                "UNKNOWN",
            }:
                raise RuntimeError("Invalid per-record verifier identity or status")
            observations.append(result)
            timing[mode] = {"ms": round(1000 * (monotonic() - started), 3), "metadata_queries": queries}
        if observations[0] != observations[1]:
            raise ValueError("Cold/warm result mismatch: " + j["id"])
        rows.append(
            {"id": j["id"], "result": observations[0], "timing": timing, "cache_consistent": True}
        )
    return dict(
        arm=arm,
        source=str(source),
        module=impl.__name__,
        file=str(expected_path),
        module_sha256=expected_sha,
        version=version,
        network_disabled=True,
        api_requests=0,
        rows=rows,
    )


if __name__ == "__main__":
    source_arg, arm_arg, sha_arg = sys.argv[1:]
    json.dump(execute(Path(source_arg).resolve(), arm_arg, sha_arg, json.load(sys.stdin)), sys.stdout)
