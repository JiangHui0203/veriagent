"""End-to-end Phase 01 tests: heterogeneous Workspace ingestion, profiling, MCP, and generic Harness."""

from __future__ import annotations

import asyncio
import json
import zipfile
from pathlib import Path
from typing import Any

import pytest

from veriagent.data_agent.db import available_table_catalog, list_physical_tables
from veriagent.data_agent.harness.generic_runtime import analyze_question
from veriagent.data_agent.harness.routing import GREEN, RED, YELLOW
from veriagent.data_agent.llm.schemas import LLMGenerationResult
from veriagent.data_agent.runner.answer_validation import verify_structured_answer
from veriagent.data_agent.tools.join_checker import check_join_cardinality
from veriagent.data_agent.tools.schema_inspector import inspect_schema
from veriagent.data_agent.workspace import WorkspaceManager
from veriagent.mcp_server.server import create_server


def _write_minimal_xlsx(path: Path, sheet_name: str, rows: list[list[Any]]) -> None:
    """Create a valid minimal .xlsx workbook using only stdlib zipfile + XML."""
    shared: list[str] = []
    shared_idx: dict[str, int] = {}

    def intern(text: str) -> int:
        if text not in shared_idx:
            shared_idx[text] = len(shared)
            shared.append(text)
        return shared_idx[text]

    def col_letter(idx: int) -> str:
        res = ""
        n = idx + 1
        while n > 0:
            n, rem = divmod(n - 1, 26)
            res = chr(65 + rem) + res
        return res

    row_xml_parts = []
    for r_idx, row in enumerate(rows, start=1):
        cells = []
        for c_idx, val in enumerate(row):
            ref = f"{col_letter(c_idx)}{r_idx}"
            if isinstance(val, (int, float)) and not isinstance(val, bool):
                cells.append(f'<c r="{ref}"><v>{val}</v></c>')
            else:
                s_id = intern(str(val))
                cells.append(f'<c r="{ref}" t="s"><v>{s_id}</v></c>')
        row_xml_parts.append(f'<row r="{r_idx}">{"".join(cells)}</row>')

    sheet_xml = (
        '<?xml version="1.0" encoding="UTF-8" standalone="yes"?>'
        '<worksheet xmlns="http://schemas.openxmlformats.org/spreadsheetml/2006/main">'
        f'<sheetData>{"".join(row_xml_parts)}</sheetData>'
        "</worksheet>"
    )
    ss_items = "".join(f"<si><t>{s}</t></si>" for s in shared)
    ss_xml = (
        '<?xml version="1.0" encoding="UTF-8" standalone="yes"?>'
        f'<sst xmlns="http://schemas.openxmlformats.org/spreadsheetml/2006/main" count="{len(shared)}" uniqueCount="{len(shared)}">'
        f"{ss_items}</sst>"
    )
    wb_xml = (
        '<?xml version="1.0" encoding="UTF-8" standalone="yes"?>'
        '<workbook xmlns="http://schemas.openxmlformats.org/spreadsheetml/2006/main" '
        'xmlns:r="http://schemas.openxmlformats.org/officeDocument/2006/relationships">'
        f'<sheets><sheet name="{sheet_name}" sheetId="1" r:id="rId1"/></sheets>'
        "</workbook>"
    )
    rels_xml = (
        '<?xml version="1.0" encoding="UTF-8" standalone="yes"?>'
        '<Relationships xmlns="http://schemas.openxmlformats.org/package/2006/relationships">'
        '<Relationship Id="rId1" Type="http://schemas.openxmlformats.org/officeDocument/2006/relationships/worksheet" Target="worksheets/sheet1.xml"/>'
        "</Relationships>"
    )
    with zipfile.ZipFile(path, "w") as zf:
        zf.writestr("xl/workbook.xml", wb_xml)
        zf.writestr("xl/_rels/workbook.xml.rels", rels_xml)
        zf.writestr("xl/sharedStrings.xml", ss_xml)
        zf.writestr("xl/worksheets/sheet1.xml", sheet_xml)


def _create_research_lab_workspace(tmp_path: Path):
    """Build a non-ecommerce multi-table workspace (experiments 1:N runs, experiments 1:N notes)."""
    raw_dir = tmp_path / "inputs"
    raw_dir.mkdir()

    exp_csv = raw_dir / "Experiments.csv"
    exp_csv.write_text(
        "experiment_id,model_family,created_date,budget_usd\n"
        "exp_1,Qwen3,2026-01-15,120.5\n"
        "exp_2,Llama4,2026-02-20,200.0\n"
        "exp_3,Qwen3,2026-03-10,150.0\n",
        encoding="utf-8",
    )

    runs_csv = raw_dir / "runs.csv"
    runs_csv.write_text(
        "run_id,experiment_id,run_date,accuracy,gpu_hours\n"
        "r1,exp_1,2026-01-16,0.82,4.0\n"
        "r2,exp_1,2026-01-17,0.85,5.0\n"
        "r3,exp_2,2026-02-21,0.79,8.0\n"
        "r4,exp_2,2026-02-22,0.81,6.0\n"
        "r5,exp_3,2026-03-12,0.88,5.5\n",
        encoding="utf-8",
    )

    evals_xlsx = raw_dir / "Benchmarks.xlsx"
    _write_minimal_xlsx(
        evals_xlsx,
        "EvalScores",
        [
            ["eval_id", "experiment_id", "benchmark", "score"],
            ["ev1", "exp_1", "GSM8K", 84.5],
            ["ev2", "exp_1", "MATH", 71.0],
            ["ev3", "exp_2", "GSM8K", 80.0],
            ["ev4", "exp_3", "GSM8K", 89.0],
        ],
    )

    manager = WorkspaceManager(root_dir=tmp_path / "workspaces")
    ws, info = manager.create_from_files(
        "research_lab",
        [exp_csv, runs_csv, evals_xlsx],
        name="Research Lab Experiments",
        description="Non-ecommerce multi-table dataset for cross-domain verification",
    )
    return manager, ws, info


class _ScriptedClient:
    """Deterministic fake LLM client returning scripted JSON payloads per call."""

    def __init__(self, responses: list[dict[str, Any]]) -> None:
        self._responses = list(responses)
        self.calls: list[dict[str, Any]] = []

    def generate_json(self, messages, schema, max_attempts=1) -> LLMGenerationResult:
        self.calls.append({"messages": messages, "schema": schema.__name__})
        if not self._responses:
            return LLMGenerationResult(ok=False, error="No scripted response left")
        raw = self._responses.pop(0)
        try:
            validated = schema.from_dict(raw).to_dict()
            return LLMGenerationResult(ok=True, data=validated, prompt_tokens=100, completion_tokens=50)
        except ValueError as exc:
            return LLMGenerationResult(ok=False, error=str(exc))


def test_workspace_ingestion_profiling_and_decoupled_tools(tmp_path: Path):
    manager, ws, info = _create_research_lab_workspace(tmp_path)
    profile = info["profile"]

    assert list_physical_tables(ws.database_path) == ["benchmarks", "experiments", "runs"]
    catalog = available_table_catalog(ws.database_path, allowed_tables=None)
    assert [c["table"] for c in catalog] == ["benchmarks", "experiments", "runs"]

    # Primary key and 1:N relationship inference.
    assert "experiment_id" in profile["primary_key_candidates"]["experiments"]
    assert "run_id" in profile["primary_key_candidates"]["runs"]
    assert "runs" in profile["detail_tables"]
    assert "benchmarks" in profile["detail_tables"]
    assert "experiments.created_date" in profile["temporal_coverage"]
    assert profile["temporal_coverage"]["experiments.created_date"] == ["2026-01-15", "2026-03-10"]

    # Decoupled schema_inspector and join_checker work on non-Olist tables.
    schema_res = inspect_schema("runs", ws.database_path, allowed_tables=None)
    assert schema_res.ok and schema_res.result["row_count"] == 5

    join_res = check_join_cardinality(
        "experiments", "runs", "experiment_id", database_path=ws.database_path, allowed_tables=None
    )
    assert join_res.ok
    assert join_res.result["relationship"] == "ONE_TO_MANY"

    # Workspace metric store upsert + search.
    store = ws.metric_store()
    store.upsert_metric(
        "mean_accuracy",
        {
            "display_name": "Mean Run Accuracy",
            "definition": "Average accuracy across all training runs",
            "required_tables": ["runs"],
            "aliases": ["avg accuracy", "平均准确率"],
        },
    )
    reloaded = manager.get("research_lab").metric_store()
    assert reloaded.lookup("平均准确率").ok
    rag = reloaded.search_knowledge("accuracy")
    assert rag["hits"] and rag["hits"][0]["metric_id"] == "mean_accuracy"


def test_dynamic_mcp_server_for_custom_workspace(tmp_path: Path):
    _, ws, _ = _create_research_lab_workspace(tmp_path)
    server = create_server(workspace=ws, enable_rag=True)

    async def _run():
        tools = {t.name for t in await server.list_tools()}
        assert {
            "inspect_schema",
            "get_workspace_profile",
            "get_time_coverage",
            "check_join_cardinality",
            "execute_readonly_sql",
            "lookup_metric",
            "search_workspace_metrics",
        }.issubset(tools)
        _, schema_out = await server.call_tool("inspect_schema", {})
        assert len(schema_out["tables"]) == 3
        _, cov_out = await server.call_tool("get_time_coverage", {})
        assert "experiments.created_date" in cov_out
        _, join_out = await server.call_tool(
            "check_join_cardinality",
            {"left_table": "experiments", "right_table": "runs", "left_key": "experiment_id"},
        )
        assert join_out["relationship"] == "ONE_TO_MANY"

    asyncio.run(_run())


def test_generic_harness_multi_row_series_and_scalar_voting(tmp_path: Path):
    _, ws, _ = _create_research_lab_workspace(tmp_path)

    # Multi-row grouped breakdown (table/series) with n=3 voting -> GREEN AUTO_DELIVER.
    analysis_resp = {
        "status": "answerable",
        "analysis": "Group total GPU hours by model_family.",
        "needed_tables": ["experiments", "runs"],
        "result_shape": "table",
        "target_columns": ["model_family", "total_gpu_hours"],
        "metric_ids": [],
        "refusal_reason": "",
    }
    sql_resp = {
        "sql": (
            "SELECT e.model_family, SUM(r.gpu_hours) AS total_gpu_hours "
            "FROM experiments e JOIN runs r ON e.experiment_id = r.experiment_id "
            "GROUP BY e.model_family ORDER BY total_gpu_hours DESC"
        ),
        "reason": "Join experiments to runs and aggregate gpu_hours per model_family.",
    }
    answer_resp = {
        "answer": "Qwen3 used 14.5 GPU hours and Llama4 used 14.0 GPU hours.",
        "key_values": {"row_count": 2, "qwen3_hours": 14.5, "llama4_hours": 14.0},
        "limitations": [],
    }
    client = _ScriptedClient([analysis_resp, sql_resp, answer_resp] * 3)
    events: list[str] = []
    out = analyze_question(
        ws,
        client,
        "各模型家族分别消耗了多少 GPU 小时？",
        n_samples=3,
        on_event=lambda ev: events.append(ev["type"]),
    )

    assert out["delivery"]["decision"] == GREEN
    assert out["route"]["votes"] == 3
    assert out["answer"]["shape"] == "table"
    assert out["answer"]["row_count"] == 2
    assert out["answer"]["chart_hint"]["type"] == "bar"
    assert "started" in events and "completed" in events


def test_generic_harness_dynamic_join_fanout_audit(tmp_path: Path):
    _, ws, _ = _create_research_lab_workspace(tmp_path)

    # Naive join of two detail tables (runs + benchmarks) WITHOUT pre-aggregation -> flagged in audit receipt!
    naive_client = _ScriptedClient(
        [
            {
                "status": "answerable",
                "analysis": "Compute total gpu hours and avg benchmark score.",
                "needed_tables": ["runs", "benchmarks"],
                "result_shape": "scalar",
                "target_columns": ["total_gpu_hours", "avg_score"],
                "metric_ids": [],
                "refusal_reason": "",
            },
            {
                "sql": (
                    "SELECT SUM(r.gpu_hours) AS total_gpu_hours, AVG(b.score) AS avg_score "
                    "FROM runs r JOIN benchmarks b ON r.experiment_id = b.experiment_id"
                ),
                "reason": "Direct join.",
            },
            {
                "answer": "Total GPU hours = 37.5, avg score = 80.17.",
                "key_values": {"total_gpu_hours": 37.5, "avg_score": 80.17},
                "limitations": [],
            },
        ]
    )
    naive_out = analyze_question(ws, naive_client, "统计总 GPU 小时和平均评测分", n_samples=1)
    join_grain = naive_out["receipt"]["scope"]["join_grain"]
    assert any(g["assessment"] == "存在未证明已按键预聚合的明细输入" for g in join_grain)

    # Pre-aggregated CTEs on both detail tables -> receipt confirms protected!
    safe_client = _ScriptedClient(
        [
            {
                "status": "answerable",
                "analysis": "Pre-aggregate runs and benchmarks by experiment_id before joining.",
                "needed_tables": ["runs", "benchmarks"],
                "result_shape": "scalar",
                "target_columns": ["total_gpu_hours", "avg_score"],
                "metric_ids": [],
                "refusal_reason": "",
            },
            {
                "sql": (
                    "WITH run_agg AS (SELECT experiment_id, SUM(gpu_hours) AS gpu_hours FROM runs GROUP BY experiment_id), "
                    "bench_agg AS (SELECT experiment_id, AVG(score) AS avg_s FROM benchmarks GROUP BY experiment_id) "
                    "SELECT SUM(r.gpu_hours) AS total_gpu_hours, AVG(b.avg_s) AS avg_score "
                    "FROM run_agg r JOIN bench_agg b ON r.experiment_id = b.experiment_id"
                ),
                "reason": "Pre-aggregate detail tables to experiment_id.",
            },
            {
                "answer": "Total GPU hours = 28.5, avg score = 82.25.",
                "key_values": {"total_gpu_hours": 28.5, "avg_score": 82.25},
                "limitations": [],
            },
        ]
    )
    safe_out = analyze_question(ws, safe_client, "统计总 GPU 小时和平均评测分", n_samples=1)
    safe_grain = safe_out["receipt"]["scope"]["join_grain"]
    assert any(g["assessment"] == "全部明细输入已按关联键预聚合" for g in safe_grain)


def test_generic_harness_refusal_repair_and_yellow_routing(tmp_path: Path):
    _, ws, _ = _create_research_lab_workspace(tmp_path)

    # 1. Deterministic coverage gap -> RED without any LLM calls!
    empty_client = _ScriptedClient([])
    gap_out = analyze_question(
        ws, empty_client, "统计 2020-01-01 到 2020-12-31 期间的实验数量", n_samples=3
    )
    assert gap_out["delivery"]["decision"] == RED
    assert len(empty_client.calls) == 0
    assert gap_out["receipt"]["confidence"]["gap_evidence"]["kind"] == "outside_coverage"

    # 2. Missing column identifier -> RED with missing_identifier evidence.
    missing_client = _ScriptedClient(
        [
            {
                "status": "unsupported",
                "analysis": "gpu_temperature_c does not exist in any table.",
                "needed_tables": [],
                "result_shape": "scalar",
                "target_columns": [],
                "metric_ids": [],
                "refusal_reason": "gpu_temperature_c",
            }
        ]
        * 2
    )
    refusal_out = analyze_question(ws, missing_client, "各实验平均 gpu_temperature_c 是多少？", n_samples=2)
    assert refusal_out["delivery"]["decision"] == RED
    assert refusal_out["receipt"]["confidence"]["gap_evidence"]["kind"] == "missing_identifier"

    # 3. SQL repair loop recovers from wrong column name.
    repair_client = _ScriptedClient(
        [
            {
                "status": "answerable",
                "analysis": "Count distinct experiments.",
                "needed_tables": ["experiments"],
                "result_shape": "scalar",
                "target_columns": ["exp_count"],
                "metric_ids": [],
                "refusal_reason": "",
            },
            {"sql": "SELECT COUNT(nonexistent_col) AS exp_count FROM experiments", "reason": "bad col"},
            {"sql": "SELECT COUNT(DISTINCT experiment_id) AS exp_count FROM experiments", "reason": "fixed"},
            {"answer": "3 experiments.", "key_values": {"exp_count": 3}, "limitations": []},
        ]
    )
    repair_out = analyze_question(ws, repair_client, "总共有多少个实验？", n_samples=1)
    assert repair_out["delivery"]["decision"] == GREEN
    assert repair_out["candidates"][0]["repairs"] == 1
    assert repair_out["answer"]["key_values"]["exp_count"] == 3

    # 4. Divergent candidates -> YELLOW NEEDS_HUMAN_REVIEW with 2 branches and AST diff.
    div_client = _ScriptedClient(
        [
            {
                "status": "answerable",
                "analysis": "Sum budget",
                "needed_tables": ["experiments"],
                "result_shape": "scalar",
                "target_columns": ["total_budget"],
                "metric_ids": [],
                "refusal_reason": "",
            },
            {"sql": "SELECT SUM(budget_usd) AS total_budget FROM experiments", "reason": "all"},
            {"answer": "470.5", "key_values": {"total_budget": 470.5}, "limitations": []},
            {
                "status": "answerable",
                "analysis": "Sum Qwen3 budget only",
                "needed_tables": ["experiments"],
                "result_shape": "scalar",
                "target_columns": ["total_budget"],
                "metric_ids": [],
                "refusal_reason": "",
            },
            {"sql": "SELECT SUM(budget_usd) AS total_budget FROM experiments WHERE model_family = 'Qwen3'", "reason": "qwen3"},
            {"answer": "270.5", "key_values": {"total_budget": 270.5}, "limitations": []},
        ]
    )
    yellow_out = analyze_question(ws, div_client, "总预算是多少？", n_samples=2, threshold=2)
    assert yellow_out["delivery"]["decision"] == YELLOW
    assert len(yellow_out["receipt"]["confidence"]["branches"]) == 2

    # 5. Tampered headline number in multi-row answer is rejected fail-closed.
    with pytest.raises(ValueError, match="not grounded"):
        verify_structured_answer(
            {"answer": "Fake", "key_values": {"row_count": 2, "hallucinated": 9999.0}},
            {"columns": ["model_family", "total_gpu_hours"], "rows": [["Qwen3", 14.5], ["Llama4", 14.0]]},
            ["model_family", "total_gpu_hours"],
            result_shape="table",
        )
