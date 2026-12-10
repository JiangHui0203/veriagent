from contextlib import nullcontext

import pytest

from veriagent.data_agent.db import DEFAULT_DATABASE_PATH
from veriagent.data_agent.demo import build_fixture
from veriagent.post_training.catalog_v2 import buyer, comparison, detail, same_numbers
from veriagent.post_training.pipeline_v2 import BASE, SFT, check_cards, training_config, validate_checkpoint
from veriagent.post_training.preferences import ordered_payload
from veriagent.post_training.synthesis import _gold
from veriagent.post_training.traces import _verified_period_sql
from veriagent.post_training import pipeline_v2


def test_order_key_preserves_other_bytes_history_multiplicity_and_nested_order():
    first = ' { "relevant_schemas" : [ {"a":1}, {"b":2} ], "requirements":["x","y"] } '
    reverse = first.replace('{"a":1}, {"b":2}', '{"b":2}, {"a":1}')
    assert ordered_payload(first) == ordered_payload(reverse)
    for changed in (reverse.replace('["x","y"]', '["y","x"]'), reverse.replace('{"a":1}', '{"a":2}'),
                    reverse.replace('{"b":2}', '{"b":2}, {"b":2}'), reverse.replace(' : ', ':')):
        assert ordered_payload(first) != ordered_payload(changed)


def test_only_derived_teacher_sql_with_independently_matching_oracle(tmp_path):
    db = build_fixture(tmp_path / "db.duckdb")
    sql = "SELECT COUNT(*) AS order_count_a FROM orders"
    row = dict(question="返回 order_count_a", generated_sql=sql, e2e_pass=True, failure_mode="correct",
               is_answerable=True, refusal_triggered=False, exec_ok=True, result_matched=True, agent_status="FAILED",
               agent_error_type="FINAL_ANSWER_MISMATCH", semantic_violations=["METRIC_OUTPUT_MISMATCH"],
               agent_error="SQL columns must use the selected metric IDs as aliases",
               exec_result={"columns": ["order_count_a"], "rows": [[4]]})
    ref = dict(template_family="period_comparison", gold_sql=sql, gold_result={"order_count_a": "4"})
    assert _verified_period_sql(row, ref, db)
    assert not _verified_period_sql(dict(row, generated_sql="SELECT 3 AS order_count_a"), ref, db)
    assert not _verified_period_sql(row, dict(ref, gold_sql="SELECT 3 AS order_count_a"), db)
    assert not _verified_period_sql(dict(row, question="另一列"), ref, db)
    assert not _verified_period_sql(dict(row, semantic_violations=["JOIN_FANOUT_RISK"]), ref, db)


def test_v2_training_and_serving_contracts(tmp_path):
    for stage, rate, epochs in (("sft", 3e-5, 3), ("dpo", 5e-6, 2)):
        cfg = training_config(stage, tmp_path)
        assert cfg["learning_rate"] == rate and cfg["num_train_epochs"] == epochs
        assert cfg["val_size"] == 0.1 and cfg["eval_strategy"] == cfg["save_strategy"] == "epoch"
        assert cfg["bf16"] and cfg["cutoff_len"] == 4096 and cfg["greater_is_better"] is False
        if stage == "dpo":
            assert cfg["ref_model_adapters"] == cfg["adapter_name_or_path"]
    (tmp_path / "config.json").write_text('{"max_position_embeddings":4096}')
    with pytest.raises(ValueError, match="8192"):
        validate_checkpoint(tmp_path)
    assert check_cards([{"id": BASE, "max_model_len": 8192}, {"id": SFT}], [BASE, SFT])
    assert not check_cards([{"id": BASE, "max_model_len": 8192}], [BASE, SFT])
    for length in (None, 4096, 16384):
        with pytest.raises(RuntimeError, match="8192"):
            check_cards([{"id": BASE, "max_model_len": length}], [BASE])


@pytest.mark.skipif(
    not DEFAULT_DATABASE_PATH.exists(),
    reason="Requires local Olist DuckDB (datasets/olistbr/ecommerce.duckdb)",
)
def test_targeted_templates_execute_and_direct_detail_join_is_distinguishable():
    window = ("SP", "2017-05-01", "2017-06-01", "2017-07-01")
    for i in range(5):
        _, gold, naive = detail(i, *window)
        assert not same_numbers(_gold(gold, DEFAULT_DATABASE_PATH), _gold(naive, DEFAULT_DATABASE_PATH))
    for i in range(8):
        question, sql, _ = comparison(i, *window)
        assert all(col in question for col in _gold(sql, DEFAULT_DATABASE_PATH))
    for i in range(6):
        _, sql, _ = buyer(i, *window)
        assert _gold(sql, DEFAULT_DATABASE_PATH)


def test_evaluation_uses_one_8192_engine_and_three_report_destinations(tmp_path, monkeypatch):
    calls, reports, samples = [], [], []
    monkeypatch.setattr(pipeline_v2, "RUN", tmp_path)
    monkeypatch.setattr(pipeline_v2, "validate_checkpoint", lambda _: None)
    monkeypatch.setattr(pipeline_v2, "check_port", lambda _: None)
    monkeypatch.setattr(pipeline_v2, "executable", lambda var, default: default)
    monkeypatch.setattr(pipeline_v2, "trained", lambda stage: tmp_path / (stage + "_adapter"))
    def capture_server(command, env, url, timeout, log, *, ready):
        calls.append(command)
        return nullcontext()
    monkeypatch.setattr(pipeline_v2, "serve", capture_server)
    def sample(name, cat, bench, *args):
        bench.mkdir(exist_ok=True)
        samples.append((name, cat))
        return {"model": name}
    monkeypatch.setattr(pipeline_v2, "sample", sample)
    monkeypatch.setattr(pipeline_v2, "build_markdown_report", lambda *args, **kwargs: None)
    monkeypatch.setattr(pipeline_v2.subprocess, "run", lambda cmd, **kwargs: reports.append(cmd))
    monkeypatch.setattr(pipeline_v2, "load_extended_tasks", lambda *args: (
        {"version": "frozen"}, [{"task_id": str(i)} for i in range(88)]))
    pipeline_v2.run("eval", tmp_path, 8800)
    command, = calls
    assert command[command.index("--max-model-len") + 1] == "8192"
    assert command.count("--adapter") == 2
    assert samples == [(name, pipeline_v2.FROZEN) for name in (BASE, SFT, pipeline_v2.DPO)]
    assert len({cmd[cmd.index("--output") + 1] for cmd in reports}) == 3
