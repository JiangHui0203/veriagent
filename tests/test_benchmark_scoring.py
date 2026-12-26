"""Unit tests for benchmark scoring fixes, TraceWriter overwrite semantics, and v2 catalog."""

from __future__ import annotations

import json
from pathlib import Path

import duckdb
import pytest

from veriagent.evaluation.benchmark_report import TraceWriter, load_trace
from veriagent.evaluation.benchmark_scoring import (
    is_count_column,
    result_matches_gold,
    score_sample,
)
from veriagent.evaluation.extended_catalog import build_extended_catalog, load_extended_tasks
from veriagent.evaluation.extended_tasks import EXTENDED_TASKS, ExtendedTask
from veriagent.evaluation.extended_tasks_v2 import (
    EXTENDED_TASKS_V2,
    V2_FIXED_TASK_IDS,
    VERSION_V2,
    fix_inclusive_date_upper_bounds,
)


def test_result_matches_gold_handles_zero_and_case_folding():
    assert result_matches_gold({"ORDER_COUNT": 0}, {"order_count": "0"})
    assert result_matches_gold({"PAYMENT_VALUE": 0.0}, {"payment_value": "0.00"})
    assert result_matches_gold(
        {"columns": ["ORDER_COUNT", "PAYMENT_VALUE"], "rows": [[0, 12.34]]},
        {"order_count": "0", "payment_value": "12.35"},
    )
    # Count columns require exact match (0 tolerance), including derived count columns.
    assert not result_matches_gold({"unique_customers_change": 100.01}, {"unique_customers_change": "100"})
    assert not result_matches_gold({"order_count_2018h1": 40150.01}, {"order_count_2018h1": "40150"})
    # Ratio columns keep float tolerance even if prefixed.
    assert is_count_column("unique_customers_h1")
    assert is_count_column("order_count_2018h1")
    assert not is_count_column("payment_value_ratio")
    assert not is_count_column("order_count_ratio")
    # Booleans and NaN must never match numeric gold.
    assert not result_matches_gold({"order_count": True}, {"order_count": "1"})
    assert not result_matches_gold({"payment_value": float("nan")}, {"payment_value": "0"})


def test_score_sample_splits_sql_pass_and_strict_e2e_pass():
    strict = score_sample(
        task_id="TW04",
        is_answerable=True,
        gold_result={"payment_value_q1": "100.00"},
        refusal_triggered=False,
        exec_ok=True,
        exec_error=None,
        exec_result={"columns": ["payment_value_q1"], "rows": [[100.00]]},
        agent_status="FAILED",
        require_completion=True,
    )
    assert strict["sql_pass"] is True
    assert strict["result_matched"] is True
    assert strict["strict_e2e_pass"] is False
    assert strict["e2e_pass"] is False
    assert strict["failure_mode"] == "other_error"

    legacy = score_sample(
        task_id="TW04",
        is_answerable=True,
        gold_result={"payment_value_q1": "100.00"},
        refusal_triggered=False,
        exec_ok=True,
        exec_error=None,
        exec_result={"columns": ["payment_value_q1"], "rows": [[100.00]]},
        agent_status="FAILED",
        require_completion=False,
    )
    assert legacy["sql_pass"] is True
    assert legacy["strict_e2e_pass"] is False
    assert legacy["e2e_pass"] is True


def test_benchmark_trace_writer_supports_overwrite_and_append(tmp_path: Path):
    path = tmp_path / "trace.jsonl"
    with TraceWriter(path, append=False) as tw:
        tw.write({"run_id": "t1_r01", "v": 1})
    with TraceWriter(path, append=False) as tw:
        tw.write({"run_id": "t1_r01", "v": 2})
    assert load_trace(path) == [{"run_id": "t1_r01", "v": 2}]

    with TraceWriter(path) as tw:
        tw.write({"run_id": "t2_r01", "v": 3})
    assert len(load_trace(path)) == 2


def test_extended_catalog_verifies_catalog_id_integrity(tmp_path: Path):
    db_path = tmp_path / "tiny.duckdb"
    con = duckdb.connect(str(db_path))
    con.execute("CREATE TABLE orders (order_id VARCHAR)")
    con.execute("INSERT INTO orders VALUES ('o1'), ('o2')")
    con.close()

    tasks = (
        ExtendedTask("T1", "time_window", "easy", True, "q1", gold_sql="SELECT COUNT(*) AS order_count FROM orders"),
        ExtendedTask("T2", "time_window", "easy", True, "q2", gold_sql="SELECT COUNT(*) AS order_count FROM orders"),
        ExtendedTask("T3", "time_window", "easy", True, "q3", gold_sql="SELECT COUNT(*) AS order_count FROM orders"),
        ExtendedTask("T4", "time_window", "easy", True, "q4", gold_sql="SELECT COUNT(*) AS order_count FROM orders"),
        ExtendedTask("T5", "time_window", "easy", True, "q5", gold_sql="SELECT COUNT(*) AS order_count FROM orders"),
        ExtendedTask("U1", "unanswerable", "easy", False, "u1", expected_refusal_reason="gap"),
    )
    out = tmp_path / "cat"
    manifest = build_extended_catalog(db_path, out, tasks=tasks, version="test_v1")
    loaded_manifest, loaded_tasks = load_extended_tasks(out, db_path)
    assert loaded_manifest["catalog_id"] == manifest["catalog_id"]
    assert len(loaded_tasks) == 6

    # Tamper with catalog_id and verify loader rejects it.
    mpath = out / "manifest.json"
    tampered = json.loads(mpath.read_text(encoding="utf-8"))
    tampered["catalog_id"] = "0" * 64
    mpath.write_text(json.dumps(tampered), encoding="utf-8")
    with pytest.raises(ValueError, match="catalog_id"):
        load_extended_tasks(out, db_path)


def test_extended_tasks_v2_fixes_exact_11_tw_tasks_without_mutating_v1():
    assert VERSION_V2 == "olist_extended_v2"
    assert len(EXTENDED_TASKS_V2) == len(EXTENDED_TASKS) == 88
    assert len(V2_FIXED_TASK_IDS) == 11

    v1_map = {t.task_id: t for t in EXTENDED_TASKS}
    v2_map = {t.task_id: t for t in EXTENDED_TASKS_V2}

    # V1 must remain untouched (preserving historical baseline hashes).
    assert "<= TIMESTAMP '2018-03-31'" in v1_map["TW15"].gold_sql
    # V2 fixes inclusive midnight bounds to half-open next-day bounds.
    assert "< TIMESTAMP '2018-04-01'" in v2_map["TW15"].gold_sql
    assert fix_inclusive_date_upper_bounds("x <= TIMESTAMP '2018-02-28'") == "x < TIMESTAMP '2018-03-01'"

    for tid, t2 in v2_map.items():
        t1 = v1_map[tid]
        assert t2.question == t1.question
        assert t2.category == t1.category
        assert t2.difficulty == t1.difficulty
        if tid in V2_FIXED_TASK_IDS:
            assert t2.gold_sql != t1.gold_sql
            assert "<= TIMESTAMP" not in (t2.gold_sql or "")
        else:
            assert t2.gold_sql == t1.gold_sql
