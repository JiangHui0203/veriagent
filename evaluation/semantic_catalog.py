"""Frozen, synthetic semantic cases with explicit provenance and data witnesses."""

from dataclasses import asdict
from datetime import datetime, timezone
import hashlib
from itertools import product
import json
from pathlib import Path

from ..data_agent.db import read_only_connection
from .challenge_tasks import Scenario
from .challenge_reference import query_values, reference_sql
from .semantic_fixtures import build_fixture
from .semantic_history import HISTORICAL_PREDICATES
from .semantic_reference import equivalent_values, reference_values, variants


VERSION = "semantic_independent_v2_1"
FAMILIES = {
    "key_equivalence": ("order_count",),
    "join_grain": ("payment_value", "item_revenue", "freight_value"),
    "payment_qualification": ("payment_value",),
    "consumer_scope": ("unique_customers",),
    "child_count": ("order_count", "payment_value"),
    "time_scope": ("order_count", "payment_value"),
    "order_average": ("avg_order_payment", "payment_value"),
    "empty_relation": ("order_count", "payment_value"),
}


def digest(value):
    return hashlib.sha256(json.dumps(value, sort_keys=True, ensure_ascii=False, default=str).encode()).hexdigest()


def file_hash(path):
    return hashlib.sha256(Path(path).read_bytes()).hexdigest()


def write_json(path, value):
    Path(path).write_text(json.dumps(value, ensure_ascii=False, indent=2, default=str) + "\n")


def predicate_shape(s):
    # Metric choice, dates, state/kind values and thresholds do not create new questions.
    return (s.scope, bool(s.state), bool(s.payments_min), bool(s.items_min),
            bool(s.payment_type), bool(s.installments_min), s.repeat_customer, bool(s.delivered_start))


def select_scenarios():
    used = set(HISTORICAL_PREDICATES)
    selected = []
    for family, metrics in FAMILIES.items():
        candidates = []
        for scope, state, payments, items, payment, repeat, delivery in product(
            ("all", "delivered"), (None, "SP"), (0, 2), (0, 2),
            ((None, 0), ("voucher", 0), ("credit_card", 3)), (False, True), (False, True)
        ):
            s = Scenario("candidate", "dev", family, metrics, "2020-01-01", "2020-02-01",
                         scope, state, payments, items, payment[0], payment[1], repeat,
                         "2020-02-01" if delivery else None, "2020-03-01" if delivery else None)
            if predicate_shape(s) in used:
                continue
            if family == "key_equivalence" and not (payments or payment[0]):
                continue
            if family == "payment_qualification" and not payment[0]:
                continue
            if family == "consumer_scope" and not repeat:
                continue
            if family == "child_count" and not (payments or items):
                continue
            if family == "time_scope" and not delivery:
                continue
            candidates.append(s)
        candidates.sort(key=lambda s: (sum(bool(v) for v in predicate_shape(s)[1:]), digest([family, predicate_shape(s)])))
        for index, s in enumerate(candidates[:3]):
            spec = asdict(s)
            spec.update(task_id=f"SV_{family}_{index + 1:02}", split="dev" if index == 0 else "test")
            selected.append(Scenario(**spec))
            used.add(predicate_shape(s))
        if len(candidates) < 3:
            raise ValueError(f"Not enough unseen predicate shapes for {family}")
    validate_scenarios(selected)
    return tuple(selected)


def validate_scenarios(scenarios):
    shapes, ids = {}, set()
    for s in scenarios:
        shape = predicate_shape(s)
        if s.task_id in ids or shape in shapes or shape in HISTORICAL_PREDICATES:
            raise ValueError("Duplicate, historical, or cross-split predicate template")
        if s.split not in {"dev", "test"}:
            raise ValueError("Unknown split")
        ids.add(s.task_id)
        shapes[shape] = s.split


def build_catalog(output: Path, scenarios=None):
    scenarios = select_scenarios() if scenarios is None else tuple(scenarios)
    validate_scenarios(scenarios)
    output.mkdir(parents=True, exist_ok=False)
    manifest = {"version": VERSION, "status": "BUILDING", "created_at": datetime.now(timezone.utc).isoformat(),
                "source_kind": "constructed", "api_requests": 0, "verifier_used_for_selection": False,
                "excluded_historical_shapes": len(HISTORICAL_PREDICATES),
                "split_policy": "Different predicate-composition templates; dates, literal values and metrics never establish independence.",
                "cluster_policy": "Conservative generator-family clusters; two held-out compositions per family share general construction patterns.",
                "null_policy": "COUNT(empty)=0; SUM/AVG(empty)=NULL; average excludes orders without payment rows.",
                "comparison": {"counts_and_sums_absolute_tolerance": "0", "mean_absolute_tolerance": "0.000000001"}}
    write_json(output / "manifest.json", manifest)
    cases = []
    try:
        for s in scenarios:
            row = {"task_id": s.task_id, "split": s.split, "family": s.family,
                   "cluster_id": s.family, "template_id": digest(predicate_shape(s)),
                   "predicate_shape": predicate_shape(s), "specification": asdict(s),
                   "question": s.question + "无合格记录时计数为0，金额和均值为NULL；每单均值仅包含有支付记录的订单。",
                   "metrics": s.metrics, "source_kind": "constructed", "parent_scenario": None,
                   "coverage_group": "extended_predicates" if (s.state or s.payment_type or s.repeat_customer) else "core_scope",
                   "variants": variants(s), "instances": []}
            for index in range(4):
                relative = f"databases/{s.task_id}/d{index}.duckdb"
                database = output / relative
                counts = build_fixture(database, s, index)
                expected = reference_values(database, s)
                canonical = reference_sql(s)
                with read_only_connection(database) as connection:
                    sql_expected = query_values(connection, canonical)
                    if not equivalent_values(sql_expected, expected):
                        raise ValueError(f"Python/SQL reference disagreement: {s.task_id}/d{index}")
                    outcomes = {}
                    for variant in row["variants"]:
                        actual = query_values(connection, variant["sql"])
                        matches = equivalent_values(actual, expected)
                        if variant["label"] == "correct" and not matches:
                            raise ValueError(f"Incorrect equivalence label: {s.task_id}/{variant['variant_id']}/d{index}")
                        outcomes[variant["variant_id"]] = {"actual": actual, "matches_reference": matches}
                row["instances"].append({"instance_id": f"d{index}", "database": relative,
                    "database_sha256": file_hash(database), "rows": counts, "expected": expected,
                    "reference_sql": canonical, "sql_reference": sql_expected, "outcomes": outcomes})
            for variant in row["variants"]:
                variant["sql_sha256"] = digest(variant["sql"])
                variant["witness_instances"] = [i["instance_id"] for i in row["instances"]
                    if not i["outcomes"][variant["variant_id"]]["matches_reference"]]
                if variant["label"] == "incorrect" and not variant["witness_instances"]:
                    raise ValueError(f"Mutation lacks legal counterexample: {s.task_id}/{variant['variant_id']}")
            row["question_sha256"] = digest(row["question"])
            cases.append(row)
        write_json(output / "cases.json", cases)
        manifest.update(status="VALIDATED", scenario_count=len(cases),
                        split_counts={split: sum(c["split"] == split for c in cases) for split in ("dev", "test")},
                        files={"cases.json": file_hash(output / "cases.json")},
                        database_hashes={i["database"]: i["database_sha256"] for c in cases for i in c["instances"]})
        manifest["catalog_id"] = digest({k: manifest[k] for k in ("version", "files", "database_hashes", "split_policy", "null_policy", "comparison")})
        write_json(output / "manifest.json", manifest)
    except Exception as error:
        manifest.update(status="INVALID_BUILD", error=str(error))
        write_json(output / "manifest.json", manifest)
        raise
    return manifest


def load_catalog(path: Path):
    manifest = json.loads((path / "manifest.json").read_text())
    if manifest["status"] != "VALIDATED":
        raise ValueError("Catalog is not validated")
    identity = {k: manifest[k] for k in ("version", "files", "database_hashes", "split_policy", "null_policy", "comparison")}
    if digest(identity) != manifest["catalog_id"]:
        raise ValueError("Catalog identity changed")
    if manifest["files"]["cases.json"] != file_hash(path / "cases.json"):
        raise ValueError("Frozen case file changed")
    for relative, expected in manifest["database_hashes"].items():
        if file_hash(path / relative) != expected:
            raise ValueError("Frozen database changed")
    cases = json.loads((path / "cases.json").read_text())
    validate_scenarios([Scenario(**c["specification"]) for c in cases])
    if len(cases) != manifest["scenario_count"]:
        raise ValueError("Scenario count changed")
    for c in cases:
        ids = [v["variant_id"] for v in c["variants"]]
        instances = [i["instance_id"] for i in c["instances"]]
        if len(set(ids)) != len(ids) or len(set(instances)) != len(instances):
            raise ValueError("Duplicate SQL variant or database instance")
        if digest(c["question"]) != c["question_sha256"] or any(digest(v["sql"]) != v["sql_sha256"] for v in c["variants"]):
            raise ValueError("Question or SQL identity mismatch")
        for v in c["variants"]:
            witnesses = [i["instance_id"] for i in c["instances"] if not i["outcomes"][v["variant_id"]]["matches_reference"]]
            if witnesses != v["witness_instances"] or (v["label"] == "correct" and witnesses) or (v["label"] == "incorrect" and not witnesses):
                raise ValueError("Invalid correctness label or witnesses")
    return manifest, cases
