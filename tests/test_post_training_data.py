"""Frozen holdout, live DuckDB replay and ShareGPT export regression tests."""

import json
import re
import shutil
from datetime import date, timedelta

import pytest
from sqlglot import exp, parse_one

from veriagent.data_agent import DataAgentRunner
from veriagent.data_agent.db import ALLOWED_TABLES, DEFAULT_DATABASE_PATH, read_only_connection
from veriagent.data_agent.demo import build_fixture, scripted_client
from veriagent.data_agent.tools.registry import create_registry
from veriagent.data_agent.tools.sql_executor import execute_sql
from veriagent.evaluation.benchmark_report import TraceWriter
from veriagent.evaluation.extended_catalog import load_extended_references, load_extended_tasks
from veriagent.post_training.build_dataset import main
from veriagent.post_training.contamination import FROZEN_CATALOG, ContaminationFilter, is_contaminated, load_test_tasks
from veriagent.post_training.synthesis import write_catalog
from veriagent.scripts.data_agent.benchmark_runner import run_single_task

pytestmark = pytest.mark.skipif(
    not FROZEN_CATALOG.exists(),
    reason="Requires local frozen catalog (results/extended_catalog_v1)",
)


@pytest.fixture(scope="module")
def frozen():
    return load_test_tasks()


@pytest.fixture(scope="module")
def database(tmp_path_factory):
    return build_fixture(tmp_path_factory.mktemp("post-training") / "small.duckdb")


def read(path):
    return json.loads(path.read_text(encoding="utf-8"))


def test_all_88_questions_and_rewrites_blocked_without_sql(frozen):
    assert len(frozen) == len({t["task_id"] for t in frozen}) == 88
    for task in frozen:
        question = task["question"]
        variant = (question.replace("统计", "核算").replace("计算", "求出").replace("2017", "2024")
                   .replace("客户支付金额", "顾客实付金额").replace("已签收", "已送达")
                   .replace("订单数量", "订单数目").replace("（", "(").replace("）", ")"))
        assert is_contaminated(question, None, frozen), task["task_id"]
        assert is_contaminated("劳烦：" + variant + " 请告诉我结果。", None, frozen), task["task_id"]
    for paraphrase in ("请问在 Olist 数据库内，2014 年巴西电商市场的订单总量是多少？",
                       "我想知道 2014 年巴西电商市场一共有多少订单，数据来源限定为 Olist。",
                       "2017年全年已签收订单的评价得分（review_score）均值是多少？"):
        assert is_contaminated(paraphrase, None, frozen)
    assert not is_contaminated("库存盘点时包装箱的平均高度是多少？", None, frozen)


def test_reference_templates_blocked_without_question_overlap(frozen):
    guard = ContaminationFilter(frozen)
    prompt = "仓库在核对最新记录。"
    sqls = [t["gold_sql"] for t in frozen if t["gold_sql"]]
    assert len(sqls) == 70
    for sql in sqls:
        assert guard.rejects(prompt, re.sub(r"'[^']*'", "'changed'", sql))
    # TW20 with renamed source/derived/output aliases, dates and predicate order.
    renamed = """with basket as (
        select order_id, sum(price) as goods, sum(freight_value) as shipping
        from order_items group by order_id)
        select sum(b.goods) as sales, sum(b.shipping) as fees
        from orders ord join basket b using (order_id)
        where ord.order_purchase_timestamp <= date '2022-11-01'
          and ord.order_status = 'shipped' /* another cohort */
          and ord.order_purchase_timestamp >= timestamp '2022-10-01';"""
    assert guard.rejects(prompt, renamed)
    raw_tasks = [json.loads(line) for line in (FROZEN_CATALOG / "tasks.jsonl").read_text().splitlines()]
    assert is_contaminated(prompt, renamed, raw_tasks)
    assert not guard.rejects(prompt, "SELECT MAX(product_height_cm) FROM products")
    assert guard.statistics()["by_reason"] == {"sql_template": 71}


def test_modified_frozen_catalog_is_not_used(tmp_path):
    catalog = tmp_path / "copy"
    shutil.copytree(FROZEN_CATALOG, catalog)
    with (catalog / "tasks.jsonl").open("a") as handle:
        handle.write("\n")
    with pytest.raises(ValueError, match="changed"):
        load_test_tasks(catalog)


@pytest.mark.skipif(
    not DEFAULT_DATABASE_PATH.exists(),
    reason="Requires local Olist DuckDB (datasets/olistbr/ecommerce.duckdb)",
)
def test_30_training_tasks_use_all_six_tables_and_real_dates(tmp_path, frozen):
    catalog = tmp_path / "catalog"
    stats = main(["--mode", "template_synth", "--num-samples", "30", "--output-dir", str(catalog)])
    assert stats["by_category"] == {"time_window": 8, "grain_trap": 8, "distractor": 8, "unanswerable": 6}
    assert stats["gap_types"] == {"out_of_range": 3, "missing_field": 3}
    assert read(catalog / "filter_stats.json") == stats
    with read_only_connection(DEFAULT_DATABASE_PATH) as con:
        first, last = con.execute("SELECT MIN(order_purchase_timestamp)::DATE, MAX(order_purchase_timestamp)::DATE FROM orders").fetchone()
    assert stats["purchase_dates"] == [str(first), str(last)]
    _, tasks = load_extended_tasks(catalog, DEFAULT_DATABASE_PATH)
    references = load_extended_references(catalog)
    assert len(tasks) == len(references) == len({t["question"] for t in tasks}) == 30
    guard, tables = ContaminationFilter(frozen), set()
    for task in tasks:
        ref = references[task["task_id"]]
        sql = ref["gold_sql"]
        assert "gold_sql" not in task and "gold_result" not in task
        assert not guard.rejects(task["question"], sql, task_id=task["task_id"])
        start, end = map(date.fromisoformat, re.findall(r"\d{4}-\d{2}-\d{2}", task["question"]))
        if ref.get("gap_type") == "out_of_range":
            assert end <= first or start > last
        else:
            assert first <= start < end <= last + timedelta(days=1)
        if not task["is_answerable"]:
            assert sql is None and ref["gold_result"] is None and ref["expected_refusal_reason"]
            continue
        tables.update(t.name for t in parse_one(sql, read="duckdb").find_all(exp.Table))
        result = execute_sql(sql, database_path=DEFAULT_DATABASE_PATH)
        assert result.ok and len(result.result["rows"]) == 1 and None not in result.result["rows"][0]
        assert dict(zip(result.result["columns"], map(str, result.result["rows"][0]))) == ref["gold_result"]
    assert ALLOWED_TABLES <= tables


def test_dry_run_uses_the_selected_database_without_writing(tmp_path, database):
    out = tmp_path / "dry"
    args = ["--mode", "template_synth", "--database", str(database), "--output-dir", str(out),
            "--num-samples", "1", "--dry-run"]
    stats = main(args)
    assert stats["purchase_dates"] == ["2018-01-02", "2018-02-01"]
    assert stats["answerable"] == 1 and stats["unanswerable"] == 0 and not out.exists()


def test_synthetic_catalog_through_real_benchmark_repeats(tmp_path, database):
    catalog, model_dir, output = tmp_path / "catalog", tmp_path / "benchmark" / "offline", tmp_path / "export"
    main(["--mode", "template_synth", "--database", str(database), "--num-samples", "1",
          "--output-dir", str(catalog)])
    _, (task,) = load_extended_tasks(catalog, database)
    ref = load_extended_references(catalog)[task["task_id"]]
    count = int(ref["gold_result"]["order_count"])
    attempts = [(ref["gold_sql"], count), ("SELECT COUNT(*) AS order_count FROM orders", 4),
                ("SELECT missing_column AS order_count FROM orders", 0)]
    with TraceWriter(model_dir / "trace.jsonl") as writer:
        for i, (sql, value) in enumerate(attempts):
            llm = scripted_client([
                {"analysis": "读取订单与客户。", "metrics": ["order_count"], "needed_tables": ["orders", "customers"]},
                {"sql": sql, "reason": "统计相应范围的订单。"},
                {"answer": f"{value} 单", "key_values": {"order_count": value}, "limitations": []},
            ])
            runner = DataAgentRunner(llm_client=llm, tool_registry=create_registry(database),
                                     trace_root=model_dir / "traces", recovery_policy="off")
            record = run_single_task(runner=runner, task=task, reference=ref, model_name="offline",
                                     run_id=f"train_r{i}", trace_writer=writer, request_interval=0)
            assert record["failure_mode"] == ("correct", "scope_error", "field_hallucination")[i]
    stats = main(["--mode", "format_from_traces", "--database", str(database), "--catalog", str(catalog),
                  "--traces", str(model_dir.parent), "--num-samples", "1", "--output-dir", str(output)])
    assert (stats["traces_read"], stats["sft"], stats["dpo"]) == (3, 1, 2)
    (sft,), dpo = read(output / "sft_train.json"), read(output / "dpo_train.json")
    info = read(output / "dataset_info.json")
    for name in ("sft_train", "dpo_train"):
        assert info[name]["formatting"] == "sharegpt" and info[name]["file_name"] == name + ".json"
        assert info[name]["columns"]["messages"] == "conversations"
    assert info["dpo_train"]["ranking"] is True
    assert info["dpo_train"]["columns"] == {"messages": "conversations", "chosen": "chosen", "rejected": "rejected"}
    human, chosen = sft["conversations"]
    assert human == {"from": "human", "value": task["question"]}
    assert chosen["from"] == "gpt" and ref["gold_sql"] in chosen["value"]
    assert len(dpo) == 2
    for pair in dpo:
        assert pair["conversations"] == [human] and pair["chosen"] == chosen
        assert pair["rejected"]["from"] == "gpt" and pair["rejected"] != chosen
    assert all(any(sql in p["rejected"]["value"] for p in dpo) for sql, _ in attempts[1:])


def test_refusal_pairing_and_screening_across_files(tmp_path, database, frozen):
    question = "请核对包装工序中每单消耗的胶带长度。"
    refusal = dict(task_id="package", question=question, is_answerable=False, e2e_pass=True,
                   refusal_triggered=True, failure_mode="correct", agent_status="STOP_WITH_DATA_GAP",
                   generated_sql=None, exec_ok=None, result_matched=None, final_answer_text="缺少胶带用量字段。")
    missed = dict(refusal, e2e_pass=False, refusal_triggered=False, failure_mode="missed_refusal",
                  agent_status="SUCCESS", generated_sql="SELECT 9 AS tape_length", final_answer_text="9 米")
    sql = next(t["gold_sql"] for t in frozen if t["gold_sql"])
    a, b = tmp_path / "a.jsonl", tmp_path / "b.jsonl"
    with TraceWriter(a) as writer:
        writer.write(refusal)
        writer.write(dict(refusal, task_id=frozen[0]["task_id"]))
        writer.write(dict(refusal, question="请帮我" + frozen[-1]["question"]))
    with TraceWriter(b) as writer:
        writer.write(missed)
        writer.write(missed)
        writer.write(dict(missed, task_id="different"))
        writer.write(dict(missed, question="不同题面，即使任务编号相同。"))
        writer.write(dict(missed, generated_sql=sql))
        writer.write(dict(missed, final_answer_text=f"```sql\n{sql}\n```"))
        writer.write(dict(missed, final_answer_text=sql.strip()))
        writer.write(dict(missed, final_answer_text="以下是另一个问题：" + frozen[-1]["question"]))
    output = tmp_path / "export"
    stats = main(["--mode", "format_from_traces", "--traces", str(a), str(b), "--output-dir", str(output),
                  "--database", str(database)])
    assert stats["contamination"]["by_reason"] == {"frozen_id": 1, "question_ngram": 2, "sql_template": 3}
    assert (stats["tasks"], stats["duplicate_response"], stats["sft"], stats["dpo"]) == (3, 1, 1, 1)
    (pair,) = read(output / "dpo_train.json")
    assert pair["chosen"] == {"from": "gpt", "value": refusal["final_answer_text"]}
    assert pair["conversations"] == [{"from": "human", "value": question}]
    assert missed["generated_sql"] in pair["rejected"]["value"]


def test_false_positive_labels_require_live_nonempty_matching_execution(tmp_path, database):
    good = dict(task_id="approval", question="有多少交易登记了审批时间？", is_answerable=True,
                e2e_pass=True, failure_mode="correct", agent_status="SUCCESS", refusal_triggered=False,
                generated_sql="SELECT COUNT(order_approved_at) AS n FROM orders", final_answer_text="4 笔",
                exec_ok=True, exec_result={"columns": ["n"], "rows": [[4]]}, result_matched=True)
    changes = [
        {"generated_sql": "SELECT nonexistent FROM orders"}, {"generated_sql": "SELECT 3 AS n"},
        {"generated_sql": "SELECT 4.01 AS n"}, {"generated_sql": "SELECT 100 AS n, 4 AS n"},
        {"generated_sql": "SELECT 4 AS n WHERE FALSE"}, {"generated_sql": "SELECT 4 AS n FROM orders"},
        {"generated_sql": "DELETE FROM orders"}, {"exec_ok": False}, {"result_matched": False},
        {"agent_status": "FAILED"}, {"semantic_violations": ["JOIN_FANOUT"]},
        {"is_answerable": False, "refusal_triggered": False},
    ]
    trace, out = tmp_path / "trace.jsonl", tmp_path / "export"
    with TraceWriter(trace) as writer:
        for change in changes:
            writer.write({**good, **change})
        writer.write(good)
        writer.write(dict(good, task_id="native-approval", agent_mode="tool_calling", final_answer_text="999 笔"))
    stats = main(["--mode", "format_from_traces", "--database", str(database), "--trace", str(trace),
                  "--output-dir", str(out)])
    assert stats["unverified_pass"] == len(changes) and stats["sft"] == 2 and stats["dpo"] == 0
    ordinary, native = [ex["conversations"][-1]["value"] for ex in read(out / "sft_train.json")]
    assert good["generated_sql"] in ordinary and "n = 4" in native and "999" not in native


def test_training_oracle_and_reference_sql_apply_to_each_repeat(tmp_path, database, frozen):
    catalog, trace = tmp_path / "catalog", tmp_path / "trace.jsonl"
    catalog.mkdir()
    question = "盘点全部有审批记录的交易笔数。"
    tasks = [{"task_id": name, "question": question, "is_answerable": True}
             for name in ("train", "copied-reference")]
    refs = {"train": {"gold_sql": "SELECT COUNT(order_approved_at) AS n FROM orders", "gold_result": {"n": "4"}},
            "copied-reference": {"gold_sql": frozen[0]["gold_sql"], "gold_result": {"n": "3"}}}
    write_catalog(catalog, database, tasks, refs)
    row = dict(task_id="train", question=question, is_answerable=True, agent_status="SUCCESS",
               e2e_pass=True, failure_mode="correct", refusal_triggered=False, exec_ok=True, result_matched=True,
               generated_sql="SELECT 3 AS n", exec_result={"n": 3}, final_answer_text="3 笔")
    with TraceWriter(trace) as writer:
        for changes in ({}, {"task_id": "copied-reference"}, {"task_id": "unknown"}, {"question": "另一道训练题"}):
            writer.write({**row, **changes})
    stats = main(["--mode", "format_from_traces", "--database", str(database), "--trace", str(trace),
                  "--catalog", str(catalog), "--dry-run"])
    assert stats["sft"] == stats["dpo"] == 0
    assert stats["unverified_pass"] == 1 and stats["catalog_mismatch"] == 2
    assert stats["contamination"]["by_reason"] == {"sql_template": 1}
