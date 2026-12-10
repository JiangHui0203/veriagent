"""Native tool decisions through a scripted chat transport and a real MCP subprocess."""

import copy
import json

import pytest

from veriagent.data_agent.demo import build_fixture
from veriagent.data_agent.llm.client import LLMClient, LLMConfig
from veriagent.data_agent.runner.tool_calling import ToolCallingRunner
from veriagent.data_agent.trace import load_trace
from veriagent.evaluation.benchmark_report import TraceWriter
from veriagent.evaluation.benchmark_scoring import aggregate_scores, tool_use_metrics
from veriagent.scripts.data_agent.benchmark_runner import run_single_task


def call(identifier, name, arguments):
    return {"id": identifier, "type": "function", "function": {
        "name": name, "arguments": arguments if isinstance(arguments, str) else json.dumps(arguments),
    }}


def batch(*calls):
    return {"role": "assistant", "tool_calls": list(calls), "content": None}


def run(tmp_path, messages, *, answerable=True, max_turns=6, enable_rag=False):
    requests = []
    replies = iter(messages)

    def transport(url, payload, headers, timeout):
        requests.append(copy.deepcopy(payload))
        return {"model": "scripted", "choices": [{"message": next(replies)}],
                "usage": {"prompt_tokens": 12, "completion_tokens": 4}}

    llm = LLMClient(LLMConfig("http://localhost", "EMPTY", "scripted"), transport)
    runner = ToolCallingRunner(llm, build_fixture(tmp_path / "db"), tmp_path, max_turns, enable_rag=enable_rag)
    with TraceWriter(tmp_path / "samples.jsonl") as writer:
        sample = run_single_task(
            runner=runner, run_id="task", task={"task_id": "test", "question": "订单数？", "is_answerable": answerable},
            reference={"gold_result": {"order_count": "4"}, "is_answerable": answerable}, model_name="scripted",
            trace_writer=writer, request_interval=0,
        )
    assert sample["tool_calls"] == [
        event.data for event in load_trace(tmp_path / "task/trace.jsonl") if event.event_type == "tool_call_completed"
    ]
    return requests, sample


def test_rag_followup_and_wrong_conclusion(tmp_path):
    requests, sample = run(tmp_path, [
        batch(call("retrieve", "search_metric_knowledge", {"query": "客户支付金额", "top_k": 1})),
        batch(call("sql", "execute_readonly_sql", {"sql": "SELECT COUNT(*) AS order_count FROM orders"})),
        {"role": "assistant", "content": '{"key_values":{"order_count":3}}'},
    ], enable_rag=True)
    first_input = json.loads(requests[0]["messages"][1]["content"])
    assert "gold_metric_id" not in json.dumps(requests[0])
    assert [d["metric_id"] for d in first_input["metric_knowledge"]] == sample["retrieved_metric_ids"]
    assert sample["gold_metric_id"] == "order_count" and sample["recall_at_5"] == 1
    assert sample["followup_retrieved_metric_ids"] == [["payment_value"]]
    assert sample["result_matched"] and not sample["e2e_pass"]
    assert sample["agent_error_type"] == "FINAL_ANSWER_MISMATCH"
    assert sample["rag_attribution"] == "generation_failure"


def test_native_batch_and_repair(tmp_path):
    sql = {"sql": "SELECT COUNT(*) AS order_count FROM orders"}
    requests, sample = run(tmp_path, [
        batch(call("t", "inspect_schema", {"table_name": "missing"}),
              call("f", "execute_readonly_sql", {"sql": "SELECT nonexistent FROM orders"}),
              call("m", "lookup_metric", {"metric_id": "bad_metric"}),
              call("a", "inspect_schema", {"fake": 4}),
              call("j", "get_time_coverage", "{bad"),
              call("u", "invented_tool", {}),
              call("w", "execute_readonly_sql", {"sql": "DELETE FROM orders"}),
              call("s", "execute_readonly_sql", {"sql": "SELECT CAST('a' AS INTEGER)"}),
              call("p", "inspect_schema", {"table_name": 3})),
        batch(call("r", "execute_readonly_sql", sql)),
        {"role": "assistant", "content": "4 个订单"},
    ])
    tools = {t["function"]["name"]: t["function"]["parameters"] for t in requests[0]["tools"]}
    assert set(tools) == {"inspect_schema", "get_time_coverage", "lookup_metric", "execute_readonly_sql",
                          "stop_with_data_gap"}
    assert tools["lookup_metric"]["required"] == ["metric_id"]
    assert "response_format" not in requests[0] and requests[0]["tool_choice"] == "auto"
    assert requests[1]["messages"][2]["tool_calls"][0]["id"] == "t"
    responses = requests[1]["messages"][3:]
    assert [r["tool_call_id"] for r in responses] == list("tfmajuwsp")
    assert all(r["role"] == "tool" and not json.loads(r["content"])["ok"] for r in responses)
    assert sample["e2e_pass"] and sample["prompt_tokens"] == 36
    calls = sample["tool_calls"]
    assert [c["tool_call_id"] for c in calls if c["param_hallucination"]] == ["t", "f", "m"]
    assert [c["tool_call_id"] for c in calls if c["is_valid"]] == ["s", "r"]
    assert calls[4]["arguments"] == "{bad"
    assert calls[-1]["arguments"] == sql and calls[-1]["tool_output"]["result"]["rows"] == [[4]]
    assert tool_use_metrics([sample]) == {
        "tool_call_success_rate": 0.1, "param_hallucination_rate": 0.3, "avg_tool_turns": 2,
    }


def test_explicit_refusal(tmp_path):
    requests, sample = run(tmp_path, [
        batch(call("blank", "stop_with_data_gap", {"reason": "  "})),
        batch(call("stop", "stop_with_data_gap", {"reason": "缺少评分字段"})),
    ], answerable=False)
    assert len(requests) == 2 and sample["agent_status"] == "STOP_WITH_DATA_GAP"
    assert sample["e2e_pass"] and sample["final_answer_text"] == "缺少评分字段"
    assert tool_use_metrics([sample])["tool_call_success_rate"] == 0.5


def test_max_turns_after_matching_sql_is_failure(tmp_path):
    requests, sample = run(tmp_path, [
        batch(call("sql", "execute_readonly_sql", {"sql": "SELECT count(*) AS order_count FROM orders"}))
    ], max_turns=1)
    assert len(requests) == 1 and sample["agent_error_type"] == "MAX_TURNS"
    assert sample["result_matched"] and not sample["e2e_pass"]


def test_no_tool_answer_and_legacy_denominators(tmp_path):
    _, sample = run(tmp_path, [{"role": "assistant", "content": "无法回答"}], answerable=False)
    assert not sample["refusal_triggered"] and not sample["e2e_pass"]
    assert sample["tool_calls"] == []
    legacy = {k: v for k, v in sample.items() if k != "tool_calls"}
    assert all(aggregate_scores([legacy])[k] is None for k in tool_use_metrics([]))
    assert tool_use_metrics([sample])["avg_tool_turns"] == 0
    mixed = [{"tool_calls": [{"turn": turn, "tool_output": {"ok": True}, "is_valid": True,
                              "param_hallucination": False} for turn in (1, 1, 2)]}, sample, legacy]
    assert tool_use_metrics(mixed)["avg_tool_turns"] == 1
    with pytest.raises(ValueError, match="positive"):
        ToolCallingRunner(None, tmp_path, tmp_path, 0)
