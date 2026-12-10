import json
from pathlib import Path
import urllib.error

import pytest

from veriagent.data_agent.demo import build_fixture
from veriagent.data_agent.llm import LLMClient, LLMConfig
from veriagent.evaluation.challenge_catalog import build_catalog, write_json
from veriagent.evaluation.challenge_tasks import Scenario
from veriagent.evaluation.recovery_catalog import scenario_cluster
from veriagent.evaluation.recovery_evaluation import run_evaluation, score_evaluation, snapshots_from_run
from veriagent.evaluation.recovery_statistics import paired_difference


@pytest.fixture
def source(tmp_path):
    db = build_fixture(tmp_path / "data.duckdb")
    catalog = tmp_path / "catalog"
    scenarios = (
        Scenario("D", "dev", "payment_grain", ("avg_order_payment",), "2018-01-01", "2018-02-01", payments_min=2),
        Scenario("T", "test", "payment_grain", ("avg_order_payment",), "2018-01-01", "2018-02-01", items_min=2),
    )
    build_catalog(db, catalog, scenarios)
    return db, catalog


def model(*, wrong_sql=False, fail=False, calls=None):
    def transport(url, payload, headers, timeout):
        if calls is not None:
            calls.append(payload)
        if fail:
            raise urllib.error.URLError("scripted network interruption")
        data = json.loads(payload["messages"][-1]["content"])
        output = data["output_schema"]
        if "metrics" in output:
            answer = {"analysis": "Count payment at order grain.", "metrics": ["avg_order_payment"], "needed_tables": ["payments"]}
        elif "needed_tables" in output:
            answer = {"needed_tables": ["orders", "order_payments", "order_items"], "reason": "Keep the condition."}
        elif "sql" in output:
            answer = {"sql": f"SELECT {999 if wrong_sql else 30} AS avg_order_payment", "reason": "Test result."}
        else:
            answer = {"answer": "Result", "key_values": {"avg_order_payment": 999 if wrong_sql else 30}, "limitations": []}
        return {"model": "test-model", "usage": {"prompt_tokens": 10, "completion_tokens": 5},
                "choices": [{"message": {"content": json.dumps(answer)}}]}
    return LLMClient(LLMConfig("http://localhost:1", "EMPTY", "test-model"), transport)


def test_three_conditions_references_only_after_runtime_and_replay(source, tmp_path, monkeypatch):
    db, catalog = source
    output = tmp_path / "eval"
    original = Path.read_text
    def guarded(path, *args, **kwargs):
        if path.name == "references.json":
            assert json.loads(original(output / "evaluation_manifest.json"))["status"] == "COMPLETED"
        return original(path, *args, **kwargs)
    monkeypatch.setattr(Path, "read_text", guarded)
    report = run_evaluation(client=model(), catalog=catalog, database=db, output=output, repeats=2)
    assert report["groups"]["off"]["passed"] == 0
    assert report["groups"]["diagnostic_repair"]["passed"] == 2
    assert report["groups"]["generic_retry"]["llm_requests"] == 8
    assert report["diagnostic_minus_generic"]["difference"] == 0
    catalog2, split, snapshots = snapshots_from_run(output, db, model(), kind="natural")
    assert len(snapshots) == 2
    assert all(set(s["snapshot"]["analysis"]) == {"analysis", "metrics", "needed_tables"} for s in snapshots)
    replay = run_evaluation(client=model(), catalog=catalog2, database=db, output=tmp_path / "replay", split=split, snapshots=snapshots)
    assert replay["groups"]["off"]["llm_requests"] == 0
    assert replay["groups"]["diagnostic_repair"]["llm_requests"] == 6
    assert replay["groups"]["diagnostic_repair"]["virtual_full_requests"] == 8


def test_offline_scorer_detects_runtime_false_accept(source, tmp_path):
    db, catalog = source
    report = run_evaluation(client=model(wrong_sql=True), catalog=catalog, database=db, output=tmp_path / "eval", repeats=1)
    assert report["groups"]["diagnostic_repair"]["false_accepts"] == 1
    assert report["groups"]["diagnostic_repair"]["schema_recovered"] == 1
    assert report["groups"]["diagnostic_repair"]["completed_after_recovery"] == 0


def test_api_abort_preserves_trace_and_never_scores_partial(source, tmp_path):
    db, catalog = source
    output = tmp_path / "aborted"
    with pytest.raises(OSError):
        run_evaluation(client=model(fail=True), catalog=catalog, database=db, output=output, repeats=1)
    manifest = json.loads((output / "evaluation_manifest.json").read_text())
    assert manifest["status"] == "ABORTED" and manifest["actual_requests"] == 1
    assert len(manifest["runs"]) == 1
    assert not (output / "recovery_score.json").exists()
    with pytest.raises(ValueError, match="complete"):
        score_evaluation(output, db)


def test_experiment_budget_bounds_real_transport_calls(source, tmp_path):
    db, catalog = source
    calls = []
    with pytest.raises(ValueError, match="budget exhausted"):
        run_evaluation(client=model(calls=calls), catalog=catalog, database=db,
            output=tmp_path / "budget", repeats=1, max_requests=2)
    assert len(calls) == 2


def test_duplicate_pairs_trace_changes_and_snapshot_changes_rejected(source, tmp_path):
    db, catalog = source
    output = tmp_path / "eval"
    run_evaluation(client=model(), catalog=catalog, database=db, output=output, repeats=1)
    manifest_path = output / "evaluation_manifest.json"
    original = manifest_path.read_text()
    manifest = json.loads(original)
    manifest["runs"].append(manifest["runs"][0])
    write_json(manifest_path, manifest)
    with pytest.raises(ValueError, match="duplicate"):
        score_evaluation(output, db)
    manifest_path.write_text(original)
    trace = output / "off" / "D_r01" / "trace.jsonl"
    trace.write_text(trace.read_text() + "\n")
    with pytest.raises(ValueError, match="changed"):
        score_evaluation(output, db)


def test_empty_natural_replay_is_not_success_evidence(source, tmp_path):
    db, catalog = source
    report = run_evaluation(client=model(), catalog=catalog, database=db, output=tmp_path / "empty", snapshots=[])
    assert report["diagnostic_minus_generic"]["difference"] is None
    assert report["groups"]["off"]["total"] == 0
    assert "not identifiable" in report["opportunity_note"]


def test_bootstrap_pairs_by_task_and_keeps_repeats_in_clusters():
    before = [{"task_id": t, "repeat": r, "passed": False} for t in ("a", "b") for r in range(3)]
    after = [{**row, "passed": row["task_id"] == "a"} for row in before]
    result = paired_difference(before, after, {"a": "one", "b": "two"}, iterations=1000)
    assert result["difference"] == .5 and result["task_count"] == 2 and result["pairs"] == 6
    assert result["ci95"] == [0, 1]
    single = paired_difference(before, after, {"a": "one", "b": "one"}, iterations=1000)
    assert single["ci95"] is None
    with pytest.raises(ValueError, match="Missing"):
        paired_difference(before, after[:-1], {"a": "one", "b": "two"})


def test_cluster_ignores_dates_values_metrics_and_family():
    from dataclasses import replace
    s = Scenario("a", "dev", "payment_grain", ("avg_order_payment",), "2018-01-01", "2018-02-01", state="SP")
    variant = replace(s, task_id="b", family="customer_identity", metrics=("unique_customers",), start="2017-01-01", state="MG")
    assert scenario_cluster(s) == scenario_cluster(variant)
