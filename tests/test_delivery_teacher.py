"""Delivery contrasts and the single network retry on the normal benchmark path."""

import json
import ssl
from urllib.error import URLError

import pytest

from veriagent.data_agent.db import DEFAULT_DATABASE_PATH
from veriagent.data_agent.demo import build_fixture
from veriagent.data_agent.llm.client import LLMConfig
from veriagent.data_agent.tools.sql_executor import execute_sql
from veriagent.evaluation.extended_catalog import load_extended_references, load_extended_tasks
from veriagent.post_training import sample_teacher
from veriagent.post_training.build_dataset import main
from veriagent.post_training.contamination import FROZEN_CATALOG
from veriagent.post_training.synthesis import write_catalog


@pytest.mark.skipif(
    not (DEFAULT_DATABASE_PATH.exists() and FROZEN_CATALOG.exists()),
    reason="Requires local Olist DuckDB and frozen catalog",
)
def test_revision_keeps_other_slots_and_separates_both_controls(tmp_path):
    old = tmp_path / "old"
    old.mkdir()
    start = "下单日期自 2017-04-14 起，至 2017-05-05 前。"
    tasks = [{"task_id": tid, "question": start + suffix, "is_answerable": tid != "gap"}
             for tid, suffix in [("hours", "旧审批小时题"), ("gap", "缺少包装费"), ("date", "旧审批日题")]]
    approval = "SELECT COUNT(o.order_approved_at) AS n FROM orders o JOIN customers c USING (customer_id) WHERE c.customer_state = 'SP'"
    refs = {t["task_id"]: {"category": cat, "gold_sql": approval, "gold_result": {"n": "1"}}
            for t, cat in zip(tasks, ["time_window", "unanswerable", "distractor"])}
    refs["gap"].update(gold_sql=None, gold_result=None, gap_type="missing_field", expected_refusal_reason="缺少包装费")
    write_catalog(old, DEFAULT_DATABASE_PATH, tasks, refs)
    new = tmp_path / "new"
    stats = main(["--mode", "template_synth", "--num-samples", "3", "--revise-catalog", str(old), "--output-dir", str(new)])
    _, revised = load_extended_tasks(new, DEFAULT_DATABASE_PATH)
    new_refs = load_extended_references(new)
    assert stats["retained"] == 1 and stats["contrast_validated"] == {"delivery_duration": 1, "delivery_calendar": 1}
    assert revised[1] == tasks[1] and new_refs["gap"] == refs["gap"]
    for index in (0, 2):
        ref = new_refs[revised[index]["task_id"]]
        assert ref["replaces_task_id"] == tasks[index]["task_id"] and "order_approved_at" not in ref["gold_sql"]
        value = int(next(iter(ref["gold_result"].values())))
        for control in ref["contrast_checks"].values():
            replay = execute_sql(control["sql"], database_path=DEFAULT_DATABASE_PATH)
            assert replay.ok and value < replay.result["rows"][0][0] == int(next(iter(control["result"].values())))
    assert "raw_timestamp" in new_refs[revised[2]["task_id"]]["contrast_checks"]
    assert "按自然日比较，同日不计入" in revised[2]["question"]


@pytest.mark.parametrize(("failure", "persistent", "expected"),
                         [(URLError(ssl.SSLEOFError("EOF")), False, 2), (ConnectionResetError(), True, 2),
                          (URLError("API HTTP 403"), True, 1)])
def test_teacher_retries_only_one_network_interruption(tmp_path, monkeypatch, failure, persistent, expected):
    database = build_fixture(tmp_path / "test.duckdb")
    calls = []
    def transport(url, payload, headers, timeout):
        calls.append(1)
        if len(calls) == 1 or persistent:
            raise failure
        answer = {"analysis": "缺少包装费。", "metrics": ["UNSUPPORTED: packaging cost"], "needed_tables": []}
        return {"choices": [{"message": {"content": json.dumps(answer)}}], "usage": {"prompt_tokens": 7, "completion_tokens": 5}}
    monkeypatch.setattr(sample_teacher, "_http_transport", transport)
    cfg = LLMConfig("http://127.0.0.1:1", "fake", "offline")
    task = {"task_id": "pack", "is_answerable": False, "question": "包装成本是多少？"}
    first, attempt = sample_teacher.sample(task, {}, cfg, database, tmp_path)
    assert len(calls) == attempt == expected
    assert first["e2e_pass"] == (not persistent)
    assert sample_teacher.sample(task, {}, cfg, database, tmp_path) == (first, attempt)
    assert len(calls) == expected
