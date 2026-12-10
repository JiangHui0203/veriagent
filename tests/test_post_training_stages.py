"""Exercise the HTTP payload, benchmark trace and stage exporter together, offline."""

import json
from copy import deepcopy

import pytest
import yaml

from veriagent.data_agent.db import PROJECT_DIR
from veriagent.data_agent.demo import build_fixture, scripted_client
from veriagent.data_agent.runner.minimal_runner import DataAgentRunner
from veriagent.data_agent.tools.registry import create_registry
from veriagent.evaluation.benchmark_report import TraceWriter
from veriagent.post_training.contamination import ContaminationFilter
from veriagent.post_training.synthesis import write_catalog
from veriagent.post_training.traces import format_traces
from veriagent.scripts.data_agent.benchmark_runner import run_single_task


TASK = {"task_id": "train-approval", "question": "盘点所有订单状态中登记了审批时间的有几笔？", "is_answerable": True}
REFERENCE = {"gold_result": {"order_count": "4"}}
ANALYSIS = {"analysis": "登记笔数。", "metrics": ["order_count"], "needed_tables": ["orders"]}
REFUSAL = {"analysis": "缺少审批时间。", "metrics": ["UNSUPPORTED: missing approval time"], "needed_tables": []}
SQL = {"sql": "SELECT COUNT(DISTINCT order_id) AS order_count FROM orders WHERE order_approved_at IS NOT NULL",
       "reason": "只数登记记录。"}
WRONG = {"sql": "SELECT 3 AS order_count", "reason": "只取三个。"}
FINAL = {"answer": "库中共有 4 笔。", "key_values": {"order_count": 4}, "limitations": []}


@pytest.fixture
def run(tmp_path):
    database = build_fixture(tmp_path / "test.duckdb")
    log_path = tmp_path / "score.jsonl"

    def collect(name, replies, task=TASK, reference=REFERENCE):
        requests = []
        runner = DataAgentRunner(llm_client=scripted_client(replies, calls=requests),
                                 tool_registry=create_registry(database), trace_root=tmp_path / "events",
                                 optimization_profile="v2", recovery_policy="off")
        with TraceWriter(log_path) as writer:
            record = run_single_task(runner=runner, task=task, reference=reference, model_name=name,
                                     run_id=name, trace_writer=writer, request_interval=0)
        assert record["stage_calls"] == [
            {"stage": evt["data"]["stage"], **call}
            for line in (tmp_path / "events" / name / "trace.jsonl").read_text().splitlines()
            if (evt := json.loads(line))["event_type"] == "llm_request_completed"
            for call in evt["data"]["exchanges"]
        ]
        assert [c["messages"] for c in record["stage_calls"]] == [req["messages"] for req in requests]
        assert all(set(c) == {"stage", "attempt", "messages", "accepted", "raw_reply"} for c in record["stage_calls"])
        return record

    return database, log_path, collect


def share_prefix(call):
    roles = {"user": "human", "assistant": "gpt", "system": "system"}
    return [{"from": roles[m["role"]], "value": m["content"]} for m in call["messages"]]


def test_multisource_repaired_initial_sql_and_policy_precedence(run, tmp_path):
    database, _, collect = run
    teacher = collect("teacher", [ANALYSIS, SQL, FINAL])
    failing = {"sql": "SELECT missing_column FROM orders", "reason": "Initial failed query"}
    base = collect("base", [ANALYSIS, failing, SQL, FINAL])
    onpolicy = collect("onpolicy", [ANALYSIS, WRONG, {**FINAL, "key_values": {"order_count": 3}}])
    sources = []
    for source, row in (("teacher", teacher), ("base", base), ("onpolicy", onpolicy)):
        path = tmp_path / (source + ".jsonl")
        path.write_text(json.dumps(row) + "\n")
        sources.append((source, path))
    def export(selected, cap=1):
        return format_traces([], database, ContaminationFilter([]), trace_format="agent_stage",
                             source_paths=selected, sft_sources={"teacher"}, max_negatives=cap)
    sft, pairs, stats = export(sources[:2])
    assert len(sft) == 3 and stats["initial_failed_sql"] == 1 and len(pairs) == 1
    assert json.loads(pairs[0]["rejected"]["value"]) == failing
    assert pairs[0]["conversations"] == share_prefix(teacher["stage_calls"][1])
    assert stats["dpo_matches"]["literal"] == 1
    interrupted = {**base, "e2e_pass": False, "agent_status": "FAILED", "agent_error_type": "LLM_API_ERROR"}
    sources[1][1].write_text(json.dumps(interrupted))
    assert len(export(sources[:2])[1]) == 1
    sources[1][1].write_text(json.dumps(base))
    for selected in (sources, sources[::-1]):
        same_sft, pairs, stats = export(selected)
        assert same_sft == sft and len(pairs) == 1 and json.loads(pairs[0]["rejected"]["value"]) == WRONG
        assert stats["dpo_by_negative_source"] == {"onpolicy": 1}
    assert len(export(sources, 2)[1]) == 2
    # A later repair mentioning a different, successful query is no evidence against this input.
    repair = next(c for c in base["stage_calls"] if c["stage"] == "sql_repair")
    payload = json.loads(repair["messages"][1]["content"])
    payload["previous_sql"] = SQL["sql"]
    repair["messages"][1]["content"] = json.dumps(payload)
    sources[1][1].write_text(json.dumps(base) + "\n")
    assert not export(sources[:2])[1]


def test_order_only_pairs_preserve_teacher_prompt_and_reject_context_changes(run, tmp_path):
    database, _, collect = run
    teacher = collect("t", [ANALYSIS, SQL, FINAL])
    student = collect("s", [ANALYSIS, WRONG, {**FINAL, "key_values": {"order_count": 3}}])
    def modify(row, field, values):
        msg = row["stage_calls"][1]["messages"][1]
        payload = json.loads(msg["content"])
        payload[field] = values
        msg["content"] = json.dumps(payload, ensure_ascii=False)
    schemas = [{"name": "orders", "columns": ["x", "y"]}, {"name": "customers", "columns": ["z"]}]
    modify(teacher, "relevant_schemas", schemas)
    modify(student, "relevant_schemas", schemas[::-1])
    t, s = tmp_path / "t.jsonl", tmp_path / "s.jsonl"
    t.write_text(json.dumps(teacher))
    def export():
        s.write_text(json.dumps(student))
        return format_traces([], database, ContaminationFilter([]), source_paths=[("base", s), ("teacher", t)])
    _, pairs, stats = export()
    assert len(pairs) == stats["dpo_matches"]["order_normalized"] == 1
    assert pairs[0]["conversations"] == share_prefix(teacher["stage_calls"][1])
    modify(student, "relevant_schemas", [schemas[1], {"name": "orders", "columns": ["y", "x"]}])
    assert not export()[1]


def test_verified_derived_sql_is_the_only_target_from_an_alias_failure(run, tmp_path):
    database, path, collect = run
    task = {**TASK, "question": TASK["question"] + " 返回列 order_count_delta。"}
    query = {**SQL, "sql": SQL["sql"].replace(" AS order_count ", " AS order_count_delta ")}
    reference = {"template_family": "period_comparison", "gold_result": {"order_count_delta": "4"},
                 "gold_sql": query["sql"]}
    row = collect("derived", [ANALYSIS, query, FINAL], task, reference)
    assert row["e2e_pass"] and row["agent_error_type"] == "FINAL_ANSWER_MISMATCH"
    catalog = tmp_path / "catalog"
    catalog.mkdir()
    write_catalog(catalog, database, [task], {task["task_id"]: reference})
    sft, dpo, stats = format_traces([], database, ContaminationFilter([]), catalog,
                                    source_paths=[("teacher", path)])
    assert stats["independently_verified_period_sql"] == 1 and len(sft) == 1 and not dpo
    assert sft[0]["conversations"] == share_prefix(row["stage_calls"][1]) + [
        {"from": "gpt", "value": row["stage_calls"][1]["raw_reply"]}]
    assert not format_traces([], database, ContaminationFilter([]), catalog, source_paths=[("base", path)])[0]


def test_wire_retry_and_original_reply_are_preserved(run):
    database, path, collect = run
    raw = json.dumps(ANALYSIS, ensure_ascii=False, indent=2)
    malformed = "unclosed {"
    row = collect("retry", [malformed, raw, SQL, FINAL])
    first, repair, sql, final = row["stage_calls"]
    assert row["e2e_pass"] and first["raw_reply"] == malformed and not first["accepted"]
    assert repair["attempt"] == 2 and repair["raw_reply"] == raw and repair["accepted"]
    assert repair["messages"] == first["messages"] + [
        {"role": "assistant", "content": malformed},
        {"role": "user", "content": "Return the same answer as one valid JSON object only."},
    ]
    sft, dpo, stats = format_traces([path], database, ContaminationFilter([]))
    assert stats["unaccepted_call"] == 1 and not dpo
    for sample, call in zip(sft, (repair, sql, final), strict=True):
        assert sample["conversations"] == share_prefix(call) + [{"from": "gpt", "value": call["raw_reply"]}]
    assert json.loads(final["raw_reply"])["answer"] != row["final_answer_text"]
    assert json.loads(final["messages"][1]["content"])["sql_result"] == row["exec_result"]
    assert "relevant_schemas" in json.loads(sql["messages"][1]["content"])


def test_malformed_retry_is_never_a_training_target_or_preferred_answer(run):
    database, path, collect = run
    raw = '{"analysis": "unterminated'
    retry = collect("retry", [raw, ANALYSIS, SQL, FINAL])
    sft, pairs, _ = format_traces([path], database, ContaminationFilter([]))
    assert not pairs  # The successful repair was answering a different prompt.
    retry_sample = sft[0]["conversations"]
    assert retry_sample[-3] == {"from": "gpt", "value": raw}  # masked input history
    assert json.loads(retry_sample[-1]["value"]) == ANALYSIS
    correct = collect("first-try", [ANALYSIS, SQL, FINAL])
    sft, pairs, _ = format_traces([path], database, ContaminationFilter([]))
    assert all(isinstance(json.loads(sample["conversations"][-1]["value"]), dict) for sample in sft)
    assert len(pairs) == 1
    pair = pairs[0]
    assert pair["conversations"] == share_prefix(retry["stage_calls"][0]) == share_prefix(correct["stage_calls"][0])
    assert pair["rejected"] == {"from": "gpt", "value": raw} and json.loads(pair["chosen"]["value"]) == ANALYSIS
    for suffix in ("", "_a100"):
        config = yaml.safe_load((PROJECT_DIR / "configs/post_training" / f"qwen3_8b_lora_sft{suffix}.yaml").read_text())
        assert config["mask_history"] is True and not config.get("train_on_prompt", False)


@pytest.mark.parametrize("record_root", [True, False], ids=["new-metadata", "historical-contract-path"])
def test_dpo_pairs_across_checkout_roots_preserving_sft_and_other_context(run, tmp_path, record_root):
    database, _, collect = run
    good = collect("teacher", [ANALYSIS, SQL, FINAL])
    bad = collect("base", [ANALYSIS, WRONG, {**FINAL, "answer": "3 笔", "key_values": {"order_count": 3}}])
    def relocate(row, root):
        record = deepcopy(row)
        assert record.pop("project_root") == str(PROJECT_DIR)
        if record_root:
            record["project_root"] = root
        for call in record["stage_calls"]:
            for msg in call["messages"]:
                msg["content"] = msg["content"].replace(str(PROJECT_DIR), root)
            if call["stage"] == "sql_generation":
                call["messages"][0]["content"] += f"\nMetric file {root}/knowledge/metric_definitions.md"
        return record

    teacher = relocate(good, "/home/worker/teacher clone")
    student = relocate(bad, "/mnt/a100/renamed")
    other_good = relocate(good, "/mnt/a100/renamed")
    scored = tmp_path / "merged.jsonl"
    with TraceWriter(scored) as writer:
        writer.write(teacher)
        writer.write(student)
        # Both original SFT prompts survive. Checkouts do not duplicate DPO targets.
        writer.write(other_good)
    sft, pairs, _ = format_traces([scored], database, ContaminationFilter([]))
    sql_prefixes = [s["conversations"][:-1] for s in sft if json.loads(s["conversations"][-1]["value"]) == SQL]
    assert sql_prefixes == [share_prefix(r["stage_calls"][1]) for r in (teacher, other_good)]
    assert len(pairs) == 1
    shared = pairs[0]["conversations"]
    assert shared[0]["value"].endswith("Metric file knowledge/metric_definitions.md")
    definition, = json.loads(shared[1]["value"])["resolved_metric_definitions"]
    assert definition["contract_path"] == "knowledge/metric_definitions.md"
    assert json.loads(pairs[0]["chosen"]["value"]) == SQL and json.loads(pairs[0]["rejected"]["value"]) == WRONG
    # An actual context difference still prevents a preference.
    teacher["stage_calls"][1]["messages"][0]["content"] += " /external/one/contract"
    student["stage_calls"][1]["messages"][0]["content"] += " /external/two/contract"
    mismatch = tmp_path / "mismatch.jsonl"
    with TraceWriter(mismatch) as writer:
        writer.write(teacher)
        writer.write(student)
    assert format_traces([mismatch], database, ContaminationFilter([]))[1] == []


def test_preferences_require_same_stage_task_and_exact_prompt(run, tmp_path):
    database, path, collect = run
    good = collect("teacher", [ANALYSIS, SQL, FINAL])
    over = collect("student-refusal", [REFUSAL])
    bad = collect("student-sql", [ANALYSIS, WRONG, {**FINAL, "answer": "3 笔", "key_values": {"order_count": 3}}])
    collect("network", [OSError("connection reset")])
    assert (over["failure_mode"], bad["failure_mode"]) == ("over_refusal", "scope_error")
    sft, pairs, stats = format_traces([path], database, ContaminationFilter([]), trace_format="agent_stage")
    assert len(sft) == 3 and len(pairs) == 2 and stats["unscored_failure"] == 1
    for pair, positive, negative in zip(pairs, good["stage_calls"], (over["stage_calls"][0], bad["stage_calls"][1])):
        assert pair["conversations"] == share_prefix(positive) == share_prefix(negative)
        assert pair["chosen"] == {"from": "gpt", "value": positive["raw_reply"]}
        assert pair["rejected"] == {"from": "gpt", "value": negative["raw_reply"]}
    # A changed system prompt, JSON whitespace, schema, stage or task breaks pairing.
    variants = [deepcopy(bad) for _ in range(5)]
    variants[0]["stage_calls"][1]["messages"][0]["content"] += " "
    variants[1]["stage_calls"][1]["messages"][1]["content"] += "\n"
    message = variants[2]["stage_calls"][1]["messages"][1]
    payload = json.loads(message["content"])
    payload["relevant_schemas"].reverse()
    payload["relevant_schemas"][0]["row_count"] += 1
    message["content"] = json.dumps(payload, ensure_ascii=False)
    variants[3]["stage_calls"][1]["stage"] = "sql_repair"
    variants[4]["task_id"] = "other-task"
    separate = tmp_path / "separate.jsonl"
    with TraceWriter(separate) as writer:
        for row in [good, *variants]:
            writer.write(row)
    _, pairs, _ = format_traces([separate], database, ContaminationFilter([]))
    assert pairs == []


def test_repaired_sql_and_failed_final_get_only_their_own_labels(run):
    database, path, collect = run
    unavailable = {"sql": "SELECT not_a_column AS order_count FROM orders", "reason": "错误列。"}
    fixed = collect("fixed", [ANALYSIS, unavailable, SQL, FINAL])
    assert fixed["e2e_pass"] and fixed["stage_calls"][2]["stage"] == "sql_repair"
    mismatch = collect("bad-final", [ANALYSIS, SQL, {**FINAL, "key_values": {"order_count": 99}}])
    assert mismatch["agent_error_type"] == "FINAL_ANSWER_MISMATCH"
    sft, pairs, stats = format_traces([path], database, ContaminationFilter([]))
    assert [json.loads(s["conversations"][-1]["value"]) for s in sft] == [ANALYSIS, SQL, FINAL]
    assert stats["by_stage"]["sql_repair"]["sft"] == 1 and "sql_generation" not in stats["by_stage"]
    assert len(pairs) == 1 and pairs[0]["conversations"] == share_prefix(fixed["stage_calls"][-1])
    assert json.loads(pairs[0]["rejected"]["value"])["key_values"] == {"order_count": 99}


def test_model_refusal_and_deterministic_gap_and_network_miss(run):
    database, path, collect = run
    task = dict(TASK, question="每张订单的平均包装成本是多少？", is_answerable=False)
    missing_cost = {"analysis": "缺少包装成本。", "metrics": ["UNSUPPORTED: missing packaging cost"], "needed_tables": []}
    collect("refuse", [missing_cost], task, {})
    collect("miss", [ANALYSIS, SQL, FINAL], task, {})
    collect("interrupted", [ANALYSIS, OSError("reset")], task, {})
    gap = dict(task, task_id="coverage", question="下单日期自 2099-01-01 起，至 2099-02-01 前。已签收的订单有多少单？")
    assert collect("range", [], gap, {})["stage_calls"] == []
    sft, pairs, stats = format_traces([path], database, ContaminationFilter([]))
    assert stats["no_model_calls"] == stats["unscored_failure"] == 1
    assert len(sft) == len(pairs) == 1
    assert json.loads(pairs[0]["chosen"]["value"]) == missing_cost and json.loads(pairs[0]["rejected"]["value"]) == ANALYSIS


def test_strict_json_context_screening_and_historical_traces(run, tmp_path):
    database, path, collect = run
    good = collect("ok", [ANALYSIS, SQL, FINAL])
    old = {k: v for k, v in good.items() if k not in {"stage_calls", "optimization_profile"}}
    older = tmp_path / "old.jsonl"
    with TraceWriter(older) as writer:
        writer.write(old)
    for inputs, mode in [([older], "agent_stage"), ([path, older], "auto"), ([older, path], "auto")]:
        with pytest.raises(ValueError, match="fresh minimal/v2"):
            format_traces(inputs, database, ContaminationFilter([]), trace_format=mode)
    sft, _, _ = format_traces([older], database, ContaminationFilter([]))
    assert sft[0]["conversations"][0] == {"from": "human", "value": TASK["question"]}
    archive = tmp_path / "archive"
    archive.mkdir()
    (archive / "trace.jsonl").write_bytes(older.read_bytes())
    (archive / "summary.json").write_text(json.dumps({"agent_mode": "minimal", "profile": "v2"}))
    with pytest.raises(ValueError, match="fresh minimal/v2"):
        format_traces([archive], database, ContaminationFilter([]))
    assert format_traces([archive], database, ContaminationFilter([]), trace_format="legacy")[0] == sft
    frozen_sql = "SELECT SUM(freight_value) FROM order_items"
    modified = tmp_path / "contaminated.jsonl"
    with TraceWriter(modified) as writer:
        bad = deepcopy(good)
        msg = bad["stage_calls"][0]["messages"][1]
        payload = json.loads(msg["content"])
        payload["relevant_experiences"] = [{"previous_sql": "-- old example\n" + frozen_sql}]
        msg["content"] = json.dumps(payload, ensure_ascii=False)
        call = bad["stage_calls"][1]
        call["raw_reply"] = "```json\n" + call["raw_reply"] + "\n```"
        bad["stage_calls"][2]["raw_reply"] = '{"answer":"4","key_values":{"order_count":4}}'
        writer.write(bad)
    guard = ContaminationFilter([{"question": "物流运费整体加总", "gold_sql": frozen_sql}])
    sft, dpo, stats = format_traces([modified], database, guard)
    assert not sft and not dpo
    assert stats["invalid_stage"] == 2 and stats["contaminated_stage"] == 1
    assert guard.statistics()["by_reason"] == {"sql_template": 1}
