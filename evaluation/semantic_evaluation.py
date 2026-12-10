"""Snapshot, freeze, isolated comparison, and scenario-cluster reporting."""

from collections import Counter, defaultdict
from datetime import datetime, timezone
import importlib.metadata
import json
from pathlib import Path
import random
import shutil
import subprocess
import sys

from .semantic_catalog import digest, file_hash, load_catalog, write_json


ROOT = Path(__file__).resolve().parents[1]
PACKAGES = ("data_agent", "evaluation", "scripts", "knowledge")


def source_hashes(source):
    files = []
    for directory in PACKAGES:
        files += [p for p in (source / directory).rglob("*") if p.is_file() and p.suffix in {".py", ".md"}]
    files += [source / n for n in ("__init__.py", "schemas.py", "pyproject.toml", "requirements.txt", "requirements-dev.txt") if (source / n).is_file()]
    return {str(p.relative_to(source)): file_hash(p) for p in sorted(files)}


def snapshot(source: Path, output: Path):
    output.mkdir(parents=True, exist_ok=False)
    target = output / "source" / "veriagent"
    # Copy all importable source, package data, installation metadata and repo tests.
    for item in source.iterdir():
        if item.is_dir() and item.name not in {"results", "datasets", "data", "memory", "build", "dist", "__pycache__"} and not item.name.startswith("."):
            for path in item.rglob("*"):
                if path.is_file() and not path.is_symlink() and "__pycache__" not in path.parts and path.suffix in {".py", ".md", ".json"}:
                    destination = target / path.relative_to(source)
                    destination.parent.mkdir(parents=True, exist_ok=True)
                    shutil.copy2(path, destination)
        elif item.is_file() and item.suffix in {".py", ".md", ".toml", ".txt", ".ini"} and not item.name.startswith("."):
            target.mkdir(parents=True, exist_ok=True)
            shutil.copy2(item, target / item.name)
    files = source_hashes(target)
    info = {"created_at": datetime.now(timezone.utc).isoformat(), "source": str(target.resolve()),
            "files": files, "source_sha256": digest(files),
            "dependencies": dependencies()}
    write_json(output / "snapshot.json", info)
    return info


def dependencies():
    return {name: importlib.metadata.version(name) for name in ("duckdb", "sqlglot", "python-dotenv")}


def verify_snapshot(source):
    directory = source.resolve().parent.parent
    manifest = next((directory / n for n in ("baseline.json", "snapshot.json") if (directory / n).is_file()), None)
    if manifest is None:
        raise ValueError("Baseline must be an auditable source snapshot")
    info = json.loads(manifest.read_text())
    if Path(info["source"]).resolve() != source.resolve() or not info["files"]:
        raise ValueError("Invalid baseline source manifest")
    if any(file_hash(source / name) != expected for name, expected in info["files"].items()):
        raise ValueError("Baseline snapshot changed")
    return file_hash(manifest)


def freeze(catalog: Path, baseline: Path, output: Path, candidate=ROOT):
    manifest, cases = load_catalog(catalog)
    baseline_manifest_hash = verify_snapshot(baseline)
    output.mkdir(parents=True, exist_ok=False)
    frozen_candidate = snapshot(candidate, output / "candidate")
    protocol = {"status": "FROZEN_BEFORE_HELD_OUT_VERIFICATION", "created_at": datetime.now(timezone.utc).isoformat(),
        "catalog": str(catalog.resolve()), "catalog_manifest_sha256": file_hash(catalog / "manifest.json"),
        "catalog_id": manifest["catalog_id"], "dependencies": dependencies(), "api_requests": 0,
        "baseline_manifest_sha256": baseline_manifest_hash,
        "driver_files": source_hashes(ROOT), "python": sys.version,
        "sources": {"v1": {"source": str(baseline.resolve()), "files": source_hashes(baseline)},
                    "v2": {"source": frozen_candidate["source"], "files": frozen_candidate["files"]}},
        "worker_sha256": file_hash(ROOT / "evaluation/semantic_worker.py"),
        "statistics": {"iterations": 10000, "seed": 20261107, "confidence": .95,
                       "unit": "generator_family", "primary": "correct_sql_false_positive_rate_v2_minus_v1"},
        "planned_ids": [job["id"] for job in public_jobs(catalog, cases, "test")],
        "scope": {"v1": "Existing aggregation, identity, time/status, parent-grain and fanout checks; other business qualifiers may be unchecked.",
                  "v2": "Bounded order-key equivalence; explicit coverage warnings; see development record for supported changes."}}
    write_json(output / "protocol.json", protocol)
    return protocol


def public_jobs(catalog, cases, split):
    return [{"id": f"{c['task_id']}/{v['variant_id']}/{i['instance_id']}", "question": c["question"],
             "sql": v["sql"], "metrics": c["metrics"], "database": str((catalog / i["database"]).resolve())}
            for c in cases if c["split"] == split for v in c["variants"] for i in c["instances"]]


def _index_results(rows, expected):
    if len(expected) != len(set(expected)):
        raise ValueError("Duplicate planned verifier records")
    indexed = {r["id"]: r for r in rows}
    if len(indexed) != len(rows) or set(indexed) != set(expected):
        raise ValueError("Missing, duplicate, or unexpected verifier records")
    if not all(r["cache_consistent"] for r in rows):
        raise ValueError("Cold/warm verification results differ")
    return indexed


def _rates(rows):
    good = [r for r in rows if r["label"] == "correct"]
    bad = [r for r in rows if r["label"] == "incorrect"]
    def rate(selected, predicate):
        return sum(predicate(r) for r in selected) / len(selected) if selected else None
    return {"false_positive_rate": rate(good, lambda r: r["status"] == "FAIL"),
            "correct_pass_rate": rate(good, lambda r: r["status"] == "PASS"),
            "wrong_pass_rate": rate(bad, lambda r: r["status"] == "PASS"),
            "detection_rate": rate(bad, lambda r: r["status"] == "FAIL"),
            "relevant_diagnostic_rate": rate(bad, lambda r: r["relevant_diagnostic"]),
            "unknown_rate": rate(rows, lambda r: r["status"] in {"UNKNOWN", "EXCEPTION"})}


def paired_statistics(groups, cases):
    grouping = {c["task_id"]: c["cluster_id"] for c in cases}
    by_task = {version: {task: _rates([r for r in rows if r["task_id"] == task])
                        for task in sorted({r["task_id"] for r in rows})} for version, rows in groups.items()}
    if set(by_task["v1"]) != set(by_task["v2"]):
        raise ValueError("Missing paired scenarios")
    output = {}
    for metric in next(iter(by_task["v1"].values())):
        differences = {t: by_task["v2"][t][metric] - v[metric] for t, v in by_task["v1"].items()}
        clusters = defaultdict(list)
        for task, difference in differences.items():
            clusters[grouping[task]].append(difference)
        values = list(clusters.values())
        samples = []
        rng = random.Random(20261107)
        if len(values) >= 2:
            for _ in range(10000):
                draw = [d for _ in values for d in rng.choice(values)]
                samples.append(sum(draw) / len(draw))
            samples.sort()
        output[metric] = {"difference": sum(differences.values()) / len(differences),
                          "ci95": [samples[249], samples[9749]] if samples else None,
                          "scenario_count": len(differences), "cluster_count": len(values),
                          "scenario_differences": differences}
    return output


def score_results(cases, outputs, split):
    metadata = {}
    for case in cases:
        if case["split"] != split:
            continue
        for variant in case["variants"]:
            for instance in case["instances"]:
                key = f"{case['task_id']}/{variant['variant_id']}/{instance['instance_id']}"
                metadata[key] = {"task_id": case["task_id"], "family": case["family"],
                    "coverage_group": case["coverage_group"], "variant_id": variant["variant_id"],
                    "instance_id": instance["instance_id"], "label": variant["label"],
                    "matches_reference": instance["outcomes"][variant["variant_id"]]["matches_reference"],
                    "expected_codes": variant["expected_diagnostic_codes"]}
    groups, summaries = {}, {}
    for version, output in outputs.items():
        indexed = _index_results(output["results"], metadata)
        rows = []
        for key, meta in metadata.items():
            result = indexed[key]["verification"]
            codes = {v["code"] for v in result["violations"]}
            rows.append({**meta, "id": key, "status": result["status"], "codes": sorted(codes),
                         "warnings": [w["code"] for w in result["warnings"]],
                         "supported_checks_status": result.get("observed_semantics", {}).get("coverage", {}).get("supported_checks_status", result["status"]),
                         "relevant_diagnostic": bool(codes.intersection(meta["expected_codes"])),
                         "timing": indexed[key]["timing"]})
        groups[version] = rows
        good, bad = [r for r in rows if r["label"] == "correct"], [r for r in rows if r["label"] == "incorrect"]
        timing = {}
        for mode in ("cold", "warm"):
            elapsed = sorted(r["timing"][mode]["milliseconds"] for r in rows)
            timing[mode] = {"mean_ms": sum(elapsed) / len(elapsed), "p50_ms": elapsed[(len(elapsed) - 1) // 2],
                            "p95_ms": elapsed[max(0, (95 * len(elapsed) + 99) // 100 - 1)],
                            "metadata_queries": sum(r["timing"][mode]["metadata_queries"] for r in rows)}
        summaries[version] = {"total": len(rows), "correct": dict(Counter(r["status"] for r in good)),
            "incorrect": dict(Counter(r["status"] for r in bad)), "rates": _rates(rows),
            "supported_checks_correct": dict(Counter(r["supported_checks_status"] for r in good)),
            "supported_checks_incorrect": dict(Counter(r["supported_checks_status"] for r in bad)),
            "effective_diagnostics": sum(r["relevant_diagnostic"] for r in bad),
            "wrong_pass_on_counterexample": sum(r["status"] == "PASS" and not r["matches_reference"] for r in bad),
            "wrong_pass_on_coincidence": sum(r["status"] == "PASS" and r["matches_reference"] for r in bad),
            "counterexample_combinations": sum(not r["matches_reference"] for r in bad),
            "coincident_combinations": sum(r["matches_reference"] for r in bad), "timing": timing,
            "families": {family: _rates([r for r in rows if r["family"] == family]) for family in sorted({r["family"] for r in rows})},
            "coverage_groups": {g: _rates([r for r in rows if r["coverage_group"] == g]) for g in sorted({r["coverage_group"] for r in rows})}}
    return {"split": split, "groups": summaries, "comparison": paired_statistics(groups, cases), "records": groups,
            "limitations": ["Constructed SQL, not natural model failures.", "Shared construction families reduce independent units.",
                            "Finite database witnesses are not a proof of universal equivalence.",
                            "No runtime enforcement or end-to-end model effect was measured."]}


def evaluate(catalog: Path, baseline: Path, output: Path, *, split="dev", protocol_path=None, candidate=ROOT):
    manifest, cases = load_catalog(catalog)
    baseline_manifest_hash = verify_snapshot(baseline)
    sources = {"v1": baseline.resolve(), "v2": candidate.resolve()}
    jobs = public_jobs(catalog, cases, split)
    if not jobs:
        raise ValueError("No evaluation cases")
    if split == "test":
        if protocol_path is None:
            raise ValueError("Held-out evaluation requires a pre-frozen protocol")
        protocol = json.loads(protocol_path.read_text())
        if source_hashes(ROOT) != protocol["driver_files"] or baseline_manifest_hash != protocol["baseline_manifest_sha256"]:
            raise ValueError("Evaluation driver or baseline record changed after freeze")
        if file_hash(catalog / "manifest.json") != protocol["catalog_manifest_sha256"] or manifest["catalog_id"] != protocol["catalog_id"]:
            raise ValueError("Catalog differs from protocol")
        if dependencies() != protocol["dependencies"] or file_hash(ROOT / "evaluation/semantic_worker.py") != protocol["worker_sha256"]:
            raise ValueError("Dependencies or worker changed after freeze")
        if [j["id"] for j in jobs] != protocol["planned_ids"]:
            raise ValueError("Planned held-out combinations changed")
        sources = {v: Path(data["source"]) for v, data in protocol["sources"].items()}
        if any(source_hashes(sources[v]) != data["files"] for v, data in protocol["sources"].items()):
            raise ValueError("Frozen source changed")
    elif split != "dev":
        raise ValueError("Unknown split")
    output.mkdir(parents=True, exist_ok=False)
    record = {"status": "RUNNING", "created_at": datetime.now(timezone.utc).isoformat(), "split": split,
              "catalog": str(catalog.resolve()), "catalog_id": manifest["catalog_id"],
              "protocol_sha256": file_hash(protocol_path) if protocol_path else None,
              "sources": {v: {"source": str(s), "files": source_hashes(s)} for v, s in sources.items()},
              "dependencies": dependencies(), "planned_ids": [j["id"] for j in jobs],
              "api_requests": 0, "semantic_mode": "shadow", "jobs_sha256": digest(jobs)}
    write_json(output / "evaluation_manifest.json", record)
    write_json(output / "worker_inputs.json", jobs)
    outputs = {}
    try:
        for version, source in sources.items():
            print(f"{version}: {len(jobs)} combinations (cold + warm)", flush=True)
            process = subprocess.run([sys.executable, "-I", "-B", str(ROOT / "evaluation/semantic_worker.py"), str(source), version],
                input=json.dumps(jobs), text=True, capture_output=True, cwd=output, timeout=1800)
            if process.returncode:
                (output / f"{version}_stderr.log").write_text(process.stderr)
                raise RuntimeError(f"{version} worker exited {process.returncode}: {process.stderr[-1500:]}")
            data = json.loads(process.stdout)
            if data["source"] != str(source) or not data["network_disabled"] or data["api_requests"] != 0:
                raise ValueError("Worker did not use the specified isolated source")
            _index_results(data["results"], [j["id"] for j in jobs])
            write_json(output / f"{version}_results.json", data)
            outputs[version] = data
        # Detect mutation during a run, not only before it.
        load_catalog(catalog)
        if split == "test" and source_hashes(ROOT) != protocol["driver_files"]:
            raise ValueError("Evaluation driver changed during held-out evaluation")
        if any(source_hashes(sources[v]) != data["files"] for v, data in record["sources"].items()):
            raise ValueError("Source changed during evaluation")
        score = score_results(cases, outputs, split)
        record.update(status="COMPLETED", finished_at=datetime.now(timezone.utc).isoformat(),
                      result_sha256={v: file_hash(output / f"{v}_results.json") for v in outputs})
        write_json(output / "evaluation_manifest.json", record)
        score["manifest_sha256"] = file_hash(output / "evaluation_manifest.json")
        write_json(output / "score.json", score)
        lines = ["# Semantic verifier offline comparison", "", f"Split: {split}; API requests: 0; runtime mode: shadow.", "",
                 "| Version | Correct PASS / FAIL / UNKNOWN | Incorrect PASS / FAIL / UNKNOWN | Relevant diagnostics |",
                 "|---|---:|---:|---:|"]
        for version, summary in score["groups"].items():
            counts = [" / ".join(str(summary[k].get(status, 0)) for status in ("PASS", "FAIL", "UNKNOWN")) for k in ("correct", "incorrect")]
            lines.append(f"| {version} | {counts[0]} | {counts[1]} | {summary['effective_diagnostics']} |")
        lines += ["", "Primary v2-v1 false-positive rate comparison: " + json.dumps(score["comparison"]["false_positive_rate"]), "",
                  "Variants and database instances are clustered observations, not independent questions.",
                  "Wrong SQL may coincide with the reference on one instance; its counterexample elsewhere retains the incorrect label."]
        (output / "score.md").write_text("\n".join(lines) + "\n")
        return score
    except Exception as error:
        record.update(status="ABORTED", error=str(error))
        write_json(output / "evaluation_manifest.json", record)
        raise
