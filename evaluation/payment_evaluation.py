"""Two-stage frozen comparison and per-ID historical regression for payment scope."""

from __future__ import annotations

from collections import Counter
import json
import os
from pathlib import Path
import subprocess
import sys

from . import payment_catalog, payment_scoring
from .payment_worker import IMPLEMENTATIONS
from .semantic_catalog import digest, file_hash, load_catalog, write_json
from .semantic_evaluation import ROOT, dependencies, public_jobs, snapshot, source_hashes

OLD_PROTOCOL = "semantic_v2_protocol_20261107T040303_898458Z"
OLD_CATALOG = "semantic_v2_catalog_20261107T034450_929564Z"
OLD_TEST = "semantic_v2_test_20261107"
PROTOCOL_HASH = "88dadd869256ab07dcf65d4edb898685d731042a5fe270cf9cb9da254e843261"
SCORE_HASH = "3b7518d45d9946ff7e6e1c6876805e1a7558590387e7296d67084398b4124d94"
BASE_HASH = "8b702057f08df1af8c2fcf42fbd378e1261ec947b6fef7b8aaf59910d0b32662"


def read(path):
    return json.loads(Path(path).read_text())


def check_file(path, expected):
    if file_hash(path) != expected:
        raise ValueError(f"Frozen file changed: {path}")


def _baseline(archive):
    folder = archive / OLD_PROTOCOL
    check_file(folder / "protocol.json", PROTOCOL_HASH)
    old = read(folder / "protocol.json")
    source = folder / "candidate/source/veriagent"
    files = source_hashes(source)
    if (
        files != old["sources"]["v2"]["files"]
        or digest(files) != read(folder / "candidate/snapshot.json")["source_sha256"]
    ):
        raise ValueError("Historical v2 snapshot differs from its protocol")
    check_file(source / "data_agent/tools/sql_semantic_verifier_v2.py", BASE_HASH)
    check_file(archive / OLD_TEST / "score.json", SCORE_HASH)
    check_file(archive / OLD_CATALOG / "manifest.json", old["catalog_manifest_sha256"])
    return source, old


def freeze(materials, archive, output, material_sha):
    seal = payment_catalog.inspect_seal(materials, material_sha)
    # The actual material compiler, rubric and grading code must still be the
    # copies sealed before candidate development. The plan copy is historical.
    for name, source in (
        ("payment_catalog.py", payment_catalog.__file__),
        ("payment_materials.py", payment_catalog.materials.__file__),
        ("payment_scoring.py", payment_scoring.__file__),
        ("semantic_fixtures.py", ROOT / "evaluation/semantic_fixtures.py"),
    ):
        check_file(Path(source), seal["files"]["material_source/" + name])
    base, old = _baseline(archive)
    output.mkdir(parents=True, exist_ok=False)
    candidate = Path(snapshot(ROOT, output / "candidate")["source"])
    sources = {}
    for arm, source in (("baseline", base), ("candidate", candidate)):
        module, version = IMPLEMENTATIONS[arm]
        files = source_hashes(source)
        sources[arm] = {
            "source": str(source.resolve()),
            "source_sha256": digest(files),
            "module": "veriagent.data_agent.tools." + module,
            "version": version,
            "module_sha256": files["data_agent/tools/" + module + ".py"],
        }
    protocol = {
        "version": "payment_protocol_v1",
        "frozen_at": payment_catalog.utc(),
        "materials": str(materials.resolve()),
        "material_sha256": material_sha,
        "material_frozen_at": seal["frozen_at"],
        "archive": str(archive.resolve()),
        "legacy_protocol_sha256": PROTOCOL_HASH,
        "legacy_score_sha256": SCORE_HASH,
        "sources": sources,
        "driver_sha256": digest(source_hashes(ROOT)),
        "dependencies": dependencies(),
        "python": sys.version,
        "planned_ids": seal["planned_ids"],
        "legacy_ids": old["planned_ids"],
        "api_budget": 0,
        "runtime": "default v1 shadow; offline candidate only",
    }
    if not seal["frozen_at"] < protocol["frozen_at"]:
        raise ValueError("Material freeze must precede program freeze")
    write_json(output / "protocol.json", protocol)
    return file_hash(output / "protocol.json")


def _validate(protocol, material_only=False):
    if protocol["dependencies"] != dependencies() or protocol["python"] != sys.version:
        raise ValueError("Execution environment changed")
    if protocol["driver_sha256"] != digest(source_hashes(ROOT)):
        raise ValueError("Driver/source changed after freeze")
    seal = payment_catalog.inspect_seal(Path(protocol["materials"]), protocol["material_sha256"])
    if seal["planned_ids"] != protocol["planned_ids"]:
        raise ValueError("Planned cases differ from first seal")
    if not material_only:
        base, _ = _baseline(Path(protocol["archive"]))
        for arm, identity in protocol["sources"].items():
            source = Path(identity["source"])
            module, version = IMPLEMENTATIONS[arm]
            if (
                identity["module"] != "veriagent.data_agent.tools." + module
                or identity["version"] != version
                or (arm == "baseline" and source != base)
                or digest(source_hashes(source)) != identity["source_sha256"]
            ):
                raise ValueError("Changed or invalid isolated source: " + arm)
            check_file(source / ("data_agent/tools/" + module + ".py"), identity["module_sha256"])


def _inputs(protocol, split):
    if split == "history":
        archive = Path(protocol["archive"])
        path = archive / OLD_CATALOG
        _, cases = load_catalog(path)
        jobs = public_jobs(path, cases, "test")
        labels = read(archive / OLD_TEST / "score.json")["records"]
        planned = protocol["legacy_ids"]
    else:
        if split not in payment_catalog.SPLITS:
            raise ValueError("Unknown payment split")
        path = Path(protocol["materials"])
        labels = payment_catalog.records(path, split)
        planned = protocol["planned_ids"][split]
        jobs = [
            dict(
                id=k,
                question=c["question"],
                sql=c["sql"],
                metrics=["payment_value"],
                database=str(path / split / (i + ".duckdb")),
            )
            for k, (c, i) in labels.items()
        ]
    given = [j["id"] for j in jobs]
    if len(set(planned)) != len(planned) or len(given) != len(planned) or set(given) != set(planned):
        raise ValueError("Invalid input coverage")
    return jobs, labels


def _checked_output(data, arm, identity, jobs):
    source = Path(identity["source"])
    if (
        data["arm"] != arm
        or data["module"] != identity["module"]
        or data["version"] != identity["version"]
        or data["module_sha256"] != identity["module_sha256"]
        or data["source"] != str(source)
        or Path(data["file"]) != source / ("data_agent/tools/" + IMPLEMENTATIONS[arm][0] + ".py")
        or data["network_disabled"] is not True
        or data["api_requests"] != 0
    ):
        raise ValueError("Worker identity or offline attestation mismatch")
    rows = data["rows"]
    result = {r["id"]: r["result"] for r in rows}
    if (
        len(result) != len(rows)
        or set(result) != {j["id"] for j in jobs}
        or any(
            r["cache_consistent"] is not True
            or r["result"]["verifier_version"] != identity["version"]
            or r["result"]["status"] not in {"PASS", "FAIL", "UNKNOWN"}
            for r in rows
        )
    ):
        raise ValueError("Missing, duplicate, unstable, or wrong-version observation")
    return result


def _history(labels, candidate):
    old = {k: {r["id"]: r for r in labels[k]} for k in ("v1", "v2")}
    if set(old["v1"]) != set(old["v2"]) or set(candidate) != set(old["v2"]) or len(candidate) != 384:
        raise ValueError("Historical identity mismatch")
    rows = {}
    counts = Counter()
    for k, new in candidate.items():
        prev = old["v2"][k]
        codes = {v["code"] for v in new["violations"]}
        local = new["observed_semantics"].get("coverage", {}).get("supported_checks_status")
        checks = {}
        if prev["label"] == "correct":
            checks["no_new_false_positive"] = new["status"] != "FAIL"
            if old["v1"][k]["status"] == "FAIL":
                checks["order_key_fix"] = local == "PASS" and "GRAIN_MISMATCH" not in codes
        elif prev["relevant_diagnostic"]:
            original = set(prev["codes"]) & set(prev["expected_codes"])
            checks["retain_target_diagnosis"] = new["status"] == "FAIL" and bool(original & codes)
        else:
            checks["no_wrong_pass"] = new["status"] != "PASS"
        counts.update(checks.keys())
        rows[k] = dict(
            previous=prev["status"],
            status=new["status"],
            checks=checks,
            codes=sorted(codes),
            prior_codes=prev["codes"],
            supported=local,
        )
    if counts != {
        "no_new_false_positive": 256,
        "order_key_fix": 48,
        "retain_target_diagnosis": 72,
        "no_wrong_pass": 56,
    }:
        raise ValueError("Unexpected historical eligibility groups")
    return {
        "assigned": len(rows),
        "gates": {
            c: {"passed": sum(r["checks"].get(c, False) for r in rows.values()), "total": n}
            for c, n in counts.items()
        },
        "records": rows,
        "status_changes": [k for k, r in rows.items() if r["previous"] != r["status"]],
        "candidate_met_all": all(all(r["checks"].values()) for r in rows.values()),
    }


def _worker(arm, identity, jobs, output):
    proc = subprocess.run(
        [
            sys.executable,
            "-I",
            "-B",
            str(ROOT / "evaluation/payment_worker.py"),
            identity["source"],
            arm,
            identity["module_sha256"],
        ],
        input=json.dumps(jobs),
        text=True,
        capture_output=True,
        cwd=output,
        env={
            k: v
            for k, v in os.environ.items()
            if k in ("PATH", "LANG", "LC_ALL", "TZ", "LD_LIBRARY_PATH")
        },
        timeout=1800,
    )
    if proc.returncode:
        (output / (arm + ".stderr")).write_text(proc.stderr)
        raise RuntimeError(arm + " failed: " + proc.stderr[-1200:])
    data = json.loads(proc.stdout)
    write_json(output / (arm + ".json"), data)
    return _checked_output(data, arm, identity, jobs)


def develop(materials, material_sha, output):
    """An inspectable dev-only smoke; never opens reserved labels for scoring."""
    seal = payment_catalog.inspect_seal(materials, material_sha)
    jobs, labels = _inputs(
        {"materials": str(materials.resolve()), "planned_ids": seal["planned_ids"]}, "dev"
    )
    module, version = IMPLEMENTATIONS["candidate"]
    identity = {
        "source": str(ROOT),
        "module": "veriagent.data_agent.tools." + module,
        "version": version,
        "module_sha256": file_hash(ROOT / ("data_agent/tools/" + module + ".py")),
    }
    output.mkdir(parents=True, exist_ok=False)
    results = _worker("candidate", identity, jobs, output)
    scored = payment_scoring.score(labels, {"candidate": results})
    write_json(output / "dev_score.json", scored)
    return scored["groups"]["candidate"]


def run(protocol_file, protocol_sha, split, output):
    check_file(protocol_file, protocol_sha)
    protocol = read(protocol_file)
    _validate(protocol)
    jobs, labels = _inputs(protocol, split)
    output.mkdir(parents=True, exist_ok=False)
    started = payment_catalog.utc()
    record = {
        "status": "RUNNING",
        "split": split,
        "protocol_sha256": protocol_sha,
        "started_at": started,
        "ids": [j["id"] for j in jobs],
        "jobs_sha256": digest(jobs),
        "outputs": {},
        "api_requests": 0,
    }
    write_json(output / "run.json", record)
    try:
        outputs = {}
        for arm in ("candidate",) if split == "history" else ("baseline", "candidate"):
            identity = protocol["sources"][arm]
            print(f"{split} {arm}: {len(jobs)} combinations, cold and warm", flush=True)
            outputs[arm] = _worker(arm, identity, jobs, output)
            record["outputs"][arm] = file_hash(output / (arm + ".json"))
        result = (
            _history(labels, outputs["candidate"])
            if split == "history"
            else payment_scoring.score(labels, outputs)
        )
        check_file(protocol_file, protocol_sha)
        _validate(protocol)
        if split == "history":
            _inputs(protocol, split)  # Catch mutations to historical databases during execution.
        write_json(output / "score.json", result)
        record.update(
            status="COMPLETED",
            finished_at=payment_catalog.utc(),
            score_sha256=file_hash(output / "score.json"),
            candidate_met_all=result["candidate_met_all"],
        )
        write_json(output / "run.json", record)
        return record
    except Exception as error:
        record.update(status="ABORTED", error=str(error), finished_at=payment_catalog.utc())
        write_json(output / "run.json", record)
        raise


def audit(protocol_file, protocol_sha, split, output):
    check_file(protocol_file, protocol_sha)
    protocol = read(protocol_file)
    _validate(protocol)
    record = read(output / "run.json")
    jobs, labels = _inputs(protocol, split)
    if (
        record["status"] != "COMPLETED"
        or record["protocol_sha256"] != protocol_sha
        or record["split"] != split
        or record["jobs_sha256"] != digest(jobs)
        or record["ids"] != [j["id"] for j in jobs]
        or record["api_requests"] != 0
        or not protocol["material_frozen_at"]
        < protocol["frozen_at"]
        <= record["started_at"]
        <= record["finished_at"]
    ):
        raise ValueError("Invalid run identity, state or freeze order")
    expected = {"candidate"} if split == "history" else {"baseline", "candidate"}
    if set(record["outputs"]) != expected:
        raise ValueError("Missing arm")
    results = {}
    for arm, sha in record["outputs"].items():
        path = output / (arm + ".json")
        check_file(path, sha)
        results[arm] = _checked_output(read(path), arm, protocol["sources"][arm], jobs)
    check_file(output / "score.json", record["score_sha256"])
    recomputed = (
        _history(labels, results["candidate"])
        if split == "history"
        else payment_scoring.score(labels, results)
    )
    if (
        recomputed != read(output / "score.json")
        or recomputed["candidate_met_all"] != record["candidate_met_all"]
    ):
        raise ValueError("Score recomputation mismatch")
    return {
        "audit": "PASS",
        "split": split,
        "assigned": len(jobs),
        "cold_warm_consistent": True,
        "score_sha256": record["score_sha256"],
        "candidate_met_all": recomputed["candidate_met_all"],
    }
