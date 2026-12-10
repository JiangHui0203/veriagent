import copy
import json
import subprocess
import sys
from pathlib import Path

import pytest

from veriagent.evaluation import payment_catalog as catalog, payment_materials as source
from veriagent.evaluation import payment_evaluation as evaluation, payment_scoring
from veriagent.data_agent.tools.payment_contract import verify_sql_semantics


@pytest.fixture(scope="module")
def dev(tmp_path_factory):
    path = tmp_path_factory.mktemp("payment-grading") / "mixed.duckdb"
    catalog._populate(path, source.rows("dev", "mixed"))
    return path


def test_same_error_code_in_wrong_scope_does_not_pass(dev):
    start, end, sql = source.examples("dev")
    expected = catalog._expectations("F1", sql["F1"], "dev")
    result = verify_sql_semantics(
        source.question(start, end, "F1"), sql["F1"], ["payment_value"], [], dev
    ).to_dict()
    assert all(payment_scoring.grade({"expected": expected}, result).values())
    other_scope = result["observed_semantics"]["payment_contract"]["proof"]["qualifier"]
    result["violations"][0]["observed"] = {"locations": [other_scope]}
    checks = payment_scoring.grade({"expected": expected}, result)
    assert checks["code"] and not checks["evidence"]


def test_outside_route_is_not_a_fourth_verdict(dev):
    start, end, sql = source.examples("dev")
    c = {
        "role": "N",
        "expected": catalog._expectations("N", sql["N"], "dev"),
        "instances": {"mixed": {"matches_reference": True}},
    }
    result = verify_sql_semantics(
        source.question(start, end, "N"), sql["N"], ["payment_value"], [], dev
    ).to_dict()
    summary = payment_scoring.score({"n": (c, "mixed")}, {"candidate": {"n": result}})["groups"][
        "candidate"
    ]
    assert summary["routing_only"]["n"] == 1 and summary["contract_three_state"]["n"] == 0
    assert summary["gates_met"] == 1


def test_seal_rejects_changed_sql_or_extra_files(tmp_path):
    files = tmp_path / "set"
    files.mkdir()
    material = files / "cases.json"
    material.write_text("original")
    (files / "seal.json").write_text(json.dumps({"files": {"cases.json": catalog.file_hash(material)}}))
    pinned = catalog.file_hash(files / "seal.json")
    catalog.inspect_seal(files, pinned)
    material.write_text("edited")
    with pytest.raises(ValueError, match="material changed"):
        catalog.inspect_seal(files, pinned)
    (files / "seal.json").write_text(json.dumps({"files": {"cases.json": catalog.file_hash(material)}}))
    with pytest.raises(ValueError, match="seal changed"):
        catalog.inspect_seal(files, pinned)


def test_worker_refuses_unknown_arm_before_import_or_execution(tmp_path):
    proc = subprocess.run(
        [
            sys.executable,
            "-I",
            "-B",
            str(evaluation.ROOT / "evaluation/payment_worker.py"),
            str(tmp_path),
            "mistyped-candidate",
            "0" * 64,
        ],
        input="[]",
        text=True,
        capture_output=True,
    )
    assert proc.returncode != 0 and not proc.stdout


def test_duplicate_or_wrong_version_cannot_be_scored(tmp_path):
    identity = {
        "source": str(tmp_path),
        "module": "veriagent.data_agent.tools.payment_contract",
        "version": "test",
        "module_sha256": "123",
    }
    record = {
        "id": "x",
        "cache_consistent": True,
        "result": {"status": "PASS", "verifier_version": "test"},
    }
    data = {
        "arm": "candidate",
        **identity,
        "file": str(tmp_path / "data_agent/tools/payment_contract.py"),
        "api_requests": 0,
        "network_disabled": True,
        "rows": [record],
    }
    evaluation._checked_output(data, "candidate", identity, [{"id": "x"}])
    for broken in (
        [record, record],
        [{**record, "cache_consistent": False}],
        [{**record, "result": {"status": "PASS", "verifier_version": "another"}}],
        [],
    ):
        with pytest.raises(ValueError):
            evaluation._checked_output({**data, "rows": broken}, "candidate", identity, [{"id": "x"}])
