from dataclasses import replace
import json
from pathlib import Path

import duckdb
import pytest

from veriagent.evaluation.challenge_tasks import Scenario
from veriagent.evaluation.semantic_catalog import (
    build_catalog, digest, file_hash, load_catalog, predicate_shape, select_scenarios,
    validate_scenarios, write_json,
)
from veriagent.evaluation.semantic_evaluation import (
    _index_results, evaluate, freeze, public_jobs, score_results, snapshot, verify_snapshot,
)
from veriagent.evaluation.semantic_fixtures import DDL, build_fixture
from veriagent.evaluation.semantic_reference import (
    candidate_sql, equivalent_values, reference_values,
)


@pytest.fixture(scope="module")
def catalog(tmp_path_factory):
    directory = tmp_path_factory.mktemp("semantic-catalog") / "cases"
    # A development composition only: tests never run a verifier on held-out cases.
    scenario = next(s for s in select_scenarios() if s.family == "payment_qualification" and s.split == "dev")
    build_catalog(directory, [scenario])
    return directory


def test_shapes_exclude_history_and_literal_changes_do_not_create_new_scenarios():
    scenarios = select_scenarios()
    assert sum(s.split == "dev" for s in scenarios) == 8
    assert sum(s.split == "test" for s in scenarios) == 16
    assert len({predicate_shape(s) for s in scenarios}) == 24
    first = scenarios[0]
    clone = replace(first, task_id="different", split="test", start="2030-01-01", end="2030-02-01")
    with pytest.raises(ValueError, match="predicate template"):
        validate_scenarios([first, clone])


def test_hand_calculated_payment_qualification_and_empty_semantics(tmp_path):
    path = tmp_path / "tiny.duckdb"
    with duckdb.connect(str(path)) as con:
        for sql in DDL:
            con.execute(sql)
        con.execute("INSERT INTO customers VALUES ('c1','u1','SP'),('c2','u2','SP')")
        con.execute("INSERT INTO orders VALUES ('a','c1','delivered','2020-01-10','2020-01-10','2020-02-10'),('b','c2','delivered','2020-01-11','2020-01-11','2020-02-11')")
        con.execute("INSERT INTO order_payments VALUES ('a',1,20,'voucher',1),('a',2,80,'credit_card',3),('b',1,900,'credit_card',3)")
    s = Scenario("hand", "dev", "payment_qualification", ("payment_value", "avg_order_payment"),
                 "2020-01-01", "2020-02-01", payment_type="voucher")
    values = reference_values(path, s)
    assert values == {"payment_value": 100, "avg_order_payment": 100}
    with duckdb.connect(str(path), read_only=True, config={"enable_external_access": False}) as con:
        for style in range(4):
            assert con.execute(candidate_sql(s, style)).fetchone() == (100, 100)
        assert con.execute(candidate_sql(s, mutation="only_matching_payments")).fetchone() == (20, 20)
    empty = reference_values(path, replace(s, start="2021-01-01", end="2021-02-01"))
    assert empty == {"payment_value": None, "avg_order_payment": None}
    assert not equivalent_values(empty, {"payment_value": 0, "avg_order_payment": 0})
    assert not equivalent_values({"order_count": 1.01}, {"order_count": 1})


def test_labels_have_witnesses_even_when_other_instances_coincide(catalog):
    manifest, cases = load_catalog(catalog)
    assert manifest["api_requests"] == 0 and not manifest["verifier_used_for_selection"]
    case = cases[0]
    for v in case["variants"]:
        if v["label"] == "incorrect":
            assert v["witness_instances"]
            assert case["instances"][3]["outcomes"][v["variant_id"]]["matches_reference"]
        else:
            assert not v["witness_instances"]


def test_fixture_refuses_overwrite_and_database_enforces_keys(tmp_path):
    scenario = select_scenarios()[0]
    path = tmp_path / "db.duckdb"
    build_fixture(path, scenario, 0)
    with pytest.raises(FileExistsError):
        build_fixture(path, scenario, 0)
    with duckdb.connect(str(path)) as con:
        with pytest.raises(duckdb.ConstraintException):
            con.execute("INSERT INTO customers SELECT * FROM customers LIMIT 1")


def test_worker_input_contains_only_public_interface(catalog):
    _, cases = load_catalog(catalog)
    jobs = public_jobs(catalog, cases, "dev")
    assert len(jobs) == 24
    assert all(set(job) == {"id", "question", "sql", "metrics", "database"} for job in jobs)
    assert all("expected" not in job and "label" not in job and "reference_sql" not in job for job in jobs)


def test_score_counts_unknown_as_missed_and_irrelevant_fail_not_diagnosis(catalog):
    _, cases = load_catalog(catalog)
    jobs = public_jobs(catalog, cases, "dev")
    def output(status):
        return {"results": [{"id": j["id"], "cache_consistent": True,
            "verification": {"status": status, "violations": [{"code": "UNRELATED"}] if status == "FAIL" else [], "warnings": []},
            "timing": {mode: {"milliseconds": 1, "metadata_queries": 1} for mode in ("cold", "warm")}} for j in jobs]}
    score = score_results(cases, {"v1": output("UNKNOWN"), "v2": output("FAIL")}, "dev")
    assert score["groups"]["v1"]["rates"]["detection_rate"] == 0
    assert score["groups"]["v1"]["rates"]["unknown_rate"] == 1
    assert score["groups"]["v2"]["rates"]["false_positive_rate"] == 1
    assert score["groups"]["v2"]["effective_diagnostics"] == 0
    assert score["comparison"]["false_positive_rate"]["cluster_count"] == 1
    assert score["comparison"]["false_positive_rate"]["ci95"] is None


@pytest.mark.parametrize("rows,expected", [([{"id": "a"}], ["a", "b"]),
    ([{"id": "a"}, {"id": "a"}], ["a"]), ([{"id": "a"}], ["a", "a"])])
def test_missing_and_duplicate_pairs_are_rejected(rows, expected):
    with pytest.raises(ValueError):
        _index_results(rows, expected)


def test_catalog_mutation_detected(catalog, tmp_path):
    import shutil
    other = tmp_path / "changed"
    shutil.copytree(catalog, other)
    with (other / "cases.json").open("a") as handle:
        handle.write(" ")
    with pytest.raises(ValueError, match="case file"):
        load_catalog(other)
    shutil.copy2(catalog / "cases.json", other / "cases.json")
    manifest = json.loads((other / "manifest.json").read_text())
    manifest["comparison"]["counts_and_sums_absolute_tolerance"] = "100"
    write_json(other / "manifest.json", manifest)
    with pytest.raises(ValueError, match="identity"):
        load_catalog(other)


def test_frozen_database_change_detected(catalog, tmp_path):
    import shutil
    other = tmp_path / "changed"
    shutil.copytree(catalog, other)
    _, cases = load_catalog(other)
    db = other / cases[0]["instances"][0]["database"]
    with duckdb.connect(str(db)) as con:
        con.execute("UPDATE order_payments SET payment_value=0")
    with pytest.raises(ValueError, match="database"):
        load_catalog(other)


def test_unfrozen_test_rejected_before_worker(catalog, tmp_path, monkeypatch):
    # Route a development case to a synthetic test split solely to exercise the gate;
    # no held-out question or verifier prediction is used here.
    _, cases = load_catalog(catalog)
    cases[0]["split"] = "test"
    monkeypatch.setattr("veriagent.evaluation.semantic_evaluation.load_catalog", lambda p: ({}, cases))
    monkeypatch.setattr("veriagent.evaluation.semantic_evaluation.verify_snapshot", lambda p: "test")
    with pytest.raises(ValueError, match="pre-frozen"):
        evaluate(catalog, tmp_path, tmp_path / "run", split="test")


def test_snapshot_tampering_detected(tmp_path):
    source = tmp_path / "original"
    (source / "data_agent").mkdir(parents=True)
    (source / "data_agent/test.py").write_text("x = 1\n")
    info = snapshot(source, tmp_path / "captured")
    target = Path(info["source"])
    assert verify_snapshot(target)
    (target / "data_agent/test.py").write_text("x = 2\n")
    with pytest.raises(ValueError, match="snapshot changed"):
        verify_snapshot(target)
