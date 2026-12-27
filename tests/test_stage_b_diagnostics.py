"""Unit & integration tests for Stage B: 4-Step Verifiable What -> Why DiagnosticWorkflow."""

from __future__ import annotations

from dataclasses import dataclass
from pathlib import Path
from typing import Any

import duckdb
from fastapi.testclient import TestClient
import pytest

from veriagent.api.server import create_app
from veriagent.data_agent.conversation import ConversationEngine, ConversationStore
from veriagent.data_agent.diagnostics import (
    DiagnosticWorkflow,
    PeriodSpec,
    decompose_average_rate_vs_mix,
    decompose_volume_times_avg,
    parse_comparison_periods,
    rank_dimension_slices,
)
from veriagent.data_agent.harness.routing import GREEN, RED, YELLOW
from veriagent.data_agent.runner.answer_validation import check_prose_numeric_grounding
from veriagent.data_agent.workspace import Workspace, WorkspaceManager


@dataclass
class _StubReply:
    ok: bool
    text: str


class _StubTextClient:
    def __init__(self, text: str) -> None:
        self._text = text
        self.model = "stub-diagnostic"

    def generate_text(self, messages: list[dict[str, str]], **kwargs: Any) -> _StubReply:
        return _StubReply(ok=True, text=self._text)


class _ScriptedRouterClient:
    def __init__(self, responses: list[dict[str, Any]]) -> None:
        self._queue = list(responses)
        self.model = "stub-router"

    def generate_json(self, messages: list[dict[str, str]], schema: Any, max_attempts: int = 1) -> Any:
        from veriagent.data_agent.llm.schemas import LLMGenerationResult

        if not self._queue:
            raise AssertionError(f"Unexpected extra LLM call for {schema.__name__}")
        payload = self._queue.pop(0)
        validated = schema.from_dict(payload).to_dict()
        return LLMGenerationResult(ok=True, data=validated, raw_text="{}", prompt_tokens=10, completion_tokens=10)


def _create_mini_diag_workspace(tmp_path: Path) -> tuple[WorkspaceManager, Workspace]:
    """Create a mini multi-table DuckDB workspace with orders (1:N payments) + customers (N:1)."""
    ws_dir = tmp_path / "workspaces"
    mgr = WorkspaceManager(root_dir=ws_dir)
    root = ws_dir / "mini_diag"
    root.mkdir(parents=True, exist_ok=True)
    db_path = root / "workspace.duckdb"

    con = duckdb.connect(str(db_path))
    con.execute("""
        CREATE TABLE customers (
            customer_id VARCHAR PRIMARY KEY,
            customer_state VARCHAR
        );
        CREATE TABLE orders (
            order_id VARCHAR PRIMARY KEY,
            customer_id VARCHAR,
            order_status VARCHAR,
            order_purchase_timestamp TIMESTAMP
        );
        CREATE TABLE order_payments (
            order_id VARCHAR,
            payment_sequential INTEGER,
            payment_type VARCHAR,
            payment_value DOUBLE
        );

        INSERT INTO customers VALUES
            ('c1', 'SP'), ('c2', 'SP'), ('c3', 'RJ'), ('c4', 'MG'),
            ('c5', 'SP'), ('c6', 'SP'), ('c7', 'RJ'), ('c8', 'MG');

        -- Q3 (2024-07..09): 3 delivered orders (SP=2: 100+200=300; RJ=1: 150) + 1 canceled (MG: 500) -> total=450, vol=3, avg=150
        -- Q4 (2024-10..12): 5 delivered orders (SP=3: 200+250+350=800; RJ=1: 100; MG=1: 200) -> total=1100, vol=5, avg=220
        -- Multi-installment payment rows on o1 & o5 to verify zero fanout!
        INSERT INTO orders VALUES
            ('o1', 'c1', 'delivered', TIMESTAMP '2024-07-15 10:00:00'),
            ('o2', 'c2', 'delivered', TIMESTAMP '2024-08-10 12:00:00'),
            ('o3', 'c3', 'delivered', TIMESTAMP '2024-09-05 14:00:00'),
            ('o4', 'c4', 'canceled',  TIMESTAMP '2024-09-20 16:00:00'),
            ('o5', 'c5', 'delivered', TIMESTAMP '2024-10-12 09:00:00'),
            ('o6', 'c6', 'delivered', TIMESTAMP '2024-10-25 11:00:00'),
            ('o7', 'c1', 'delivered', TIMESTAMP '2024-11-18 15:00:00'),
            ('o8', 'c7', 'delivered', TIMESTAMP '2024-11-28 18:00:00'),
            ('o9', 'c8', 'delivered', TIMESTAMP '2024-12-10 20:00:00');

        INSERT INTO order_payments VALUES
            ('o1', 1, 'credit_card', 60.0),
            ('o1', 2, 'voucher',     40.0),
            ('o2', 1, 'credit_card', 200.0),
            ('o3', 1, 'boleto',      150.0),
            ('o4', 1, 'credit_card', 500.0),
            ('o5', 1, 'credit_card', 120.0),
            ('o5', 2, 'credit_card', 80.0),
            ('o6', 1, 'credit_card', 250.0),
            ('o7', 1, 'credit_card', 350.0),
            ('o8', 1, 'boleto',      100.0),
            ('o9', 1, 'credit_card', 200.0);
    """)
    con.close()

    import json

    (root / "workspace.json").write_text(
        json.dumps(
            {
                "workspace_id": "mini_diag",
                "name": "Mini Diag",
                "description": "Test DB",
                "mode": "generic",
                "database_path": str(db_path),
            }
        ),
        encoding="utf-8",
    )
    ws = mgr.get("mini_diag")
    store = ws.metric_store()
    store.upsert_metric(
        "payment_value",
        {
            "metric_id": "payment_value",
            "display_name": "支付总额",
            "definition": "已签收订单的客户支付总金额",
            "grain": "order",
            "time_field": "orders.order_purchase_timestamp",
            "default_scope": "orders.order_status = 'delivered'",
            "required_tables": ["orders", "order_payments"],
            "formula_hint": "SUM(order_payments.payment_value)",
            "aliases": ["支付总额", "支付金额", "payment_value"],
        },
    )
    store.upsert_metric(
        "avg_order_payment",
        {
            "metric_id": "avg_order_payment",
            "display_name": "客单价",
            "definition": "已签收订单平均每单支付金额",
            "grain": "order",
            "time_field": "orders.order_purchase_timestamp",
            "default_scope": "orders.order_status = 'delivered'",
            "required_tables": ["orders", "order_payments"],
            "formula_hint": "AVG(order_level_payment_value)",
            "aliases": ["客单价", "单均支付", "avg_order_payment"],
        },
    )
    store.upsert_metric(
        "order_count",
        {
            "metric_id": "order_count",
            "display_name": "订单量",
            "definition": "全部下单订单总数",
            "grain": "order",
            "time_field": "orders.order_purchase_timestamp",
            "default_scope": "all placed orders",
            "required_tables": ["orders"],
            "formula_hint": "COUNT(DISTINCT orders.order_id)",
            "aliases": ["订单量", "订单数", "order_count"],
            "is_count": True,
        },
    )
    ws.load_profile(refresh=True)
    return mgr, ws


# ---------------------------------------------------------------------------
# 1. Deterministic Zero-Residual Math Tests
# ---------------------------------------------------------------------------


def test_lmdi_and_shapley_zero_residual():
    fd = decompose_volume_times_avg(100, 150, 10000.0, 16500.0)
    assert fd.method == "LMDI-I"
    assert abs(fd.residual) < 1e-6
    assert abs(sum(f.contribution_value for f in fd.factors) - 6500.0) <= 0.02
    assert fd.dominant_factor == "volume"

    # Zero-volume fallback switches cleanly to exact Shapley midpoint with zero residual
    fd0 = decompose_volume_times_avg(0, 10, 0.0, 500.0)
    assert fd0.method == "Shapley-Exact"
    assert abs(fd0.residual) < 1e-6
    assert abs(sum(f.contribution_value for f in fd0.factors) - 500.0) <= 0.02


def test_kitagawa_mix_rate_vs_mix_zero_residual():
    # Pure mix shift: segment A rate=100 (w: 0.8->0.2), segment B rate=300 (w: 0.2->0.8)
    # base_avg = 140, comp_avg = 260, delta = +120, rate_effect = 0, mix_effect = +120
    slices = [
        {"value": "A", "base_volume": 80, "base_value": 100.0, "comp_volume": 20, "comp_value": 100.0},
        {"value": "B", "base_volume": 20, "base_value": 300.0, "comp_volume": 80, "comp_value": 300.0},
    ]
    fd = decompose_average_rate_vs_mix(slices, 140.0, 260.0)
    assert fd.method == "Kitagawa-Mix"
    assert abs(fd.residual) < 1e-6
    assert fd.dominant_factor == "mix_effect"
    by_name = {f.factor: f for f in fd.factors}
    assert abs(by_name["rate_effect"].contribution_value) < 1e-6
    assert abs(by_name["mix_effect"].contribution_value - 120.0) < 1e-6

    # Weighted dimension breakdown reconciles exactly
    bd = rank_dimension_slices(
        slices,
        dimension="accounts.segment",
        table="accounts",
        column="segment",
        metric_kind="average",
        baseline_total=140.0,
        comparison_total=260.0,
    )
    assert bd.reconciled is True
    assert abs(sum(s.delta for s in [*bd.top_positive_drivers, *bd.top_negative_drags]) - 120.0) <= 0.02
    assert bd.primary_driver is not None and bd.primary_driver.value == "B"


def test_parse_comparison_periods_bilingual():
    p1, p2 = parse_comparison_periods("为什么2017年Q4的支付总额相比2017年Q3大幅增长？") or (None, None)
    assert (p1, p2) == (
        PeriodSpec("2017-Q3", "2017-07-01", "2017-10-01"),
        PeriodSpec("2017-Q4", "2017-10-01", "2018-01-01"),
    )

    h1, h2 = parse_comparison_periods("分析2025年上半年相比2024年下半年的变化") or (None, None)
    assert (h1.label, h2.label) == ("2024-H2", "2025-H1")

    m1, m2 = parse_comparison_periods("2017年11月相比10月为什么激增？") or (None, None)
    assert (m1.label, m2.label) == ("2017-10", "2017-11")

    y1, y2 = parse_comparison_periods("Why did 2025 revenue grow vs 2024?") or (None, None)
    assert (y1.label, y2.label) == ("2024", "2025")

    i1, i2 = parse_comparison_periods("Compare 2024-01-01 to 2024-03-31 vs 2024-04-01 to 2024-06-30") or (None, None)
    assert (i1.start, i1.end, i2.start, i2.end) == ("2024-01-01", "2024-04-01", "2024-04-01", "2024-07-01")

    assert parse_comparison_periods("为什么12月份的金额比较高？") is None


def test_l4_prose_grounding_handles_signed_commas_and_catches_sign_flips():
    sql_res = {"columns": ["k", "v"], "rows": [["delta", -53218.34], ["small", -1044.09], ["total", 834292.96]]}
    # Grounded negative comma-separated values & date ranges pass cleanly
    assert check_prose_numeric_grounding("2017年Q4相比2017年Q3：净增 +834,292.96，反向对冲 -53,218.34 与 -1,044.09。", sql_res) == []
    # Explicit sign flip is caught!
    assert "+53,218.34" in check_prose_numeric_grounding("净贡献 +53,218.34。", sql_res)
    # Unformatted 6-digit fabricated integer is caught!
    assert "999999" in check_prose_numeric_grounding("总额达到 999999。", sql_res)


# ---------------------------------------------------------------------------
# 2. 4-Step DiagnosticWorkflow E2E + Adversarial L4 Guardrail Tests
# ---------------------------------------------------------------------------


def test_diagnostic_workflow_additive_average_count_and_red_guard(tmp_path: Path):
    _, ws = _create_mini_diag_workspace(tmp_path)
    wf = DiagnosticWorkflow()

    # 1) Additive: Q3=450 -> Q4=1100 (+650, +144.44%), SP (+500) is primary driver, credit_card (+690) on payment_type
    rep = wf.run(ws, "为什么2024年Q4的支付总额相比2024年Q3大幅增长？")
    assert rep.decision == GREEN
    assert rep.metric_id == "payment_value"
    assert rep.baseline_value == 450.0
    assert rep.comparison_value == 1100.0
    assert rep.absolute_delta == 650.0
    assert rep.factor_decomposition is not None
    assert rep.factor_decomposition.method == "LMDI-I"
    assert abs(rep.factor_decomposition.residual) < 1e-6
    assert len(rep.step_receipts) >= 2
    assert all(
        c["status"] != "FAIL"
        for r in rep.step_receipts
        for c in r.get("checks", [])
    )
    assert rep.l4_grounding_check.get("status") == "PASS"
    state_bd = next(bd for bd in rep.dimension_breakdowns if bd.column == "customer_state")
    assert state_bd.reconciled is True
    assert state_bd.primary_driver is not None and state_bd.primary_driver.value == "SP"
    assert state_bd.primary_driver.delta == 500.0

    # 2) Average: Q3 avg=150 -> Q4 avg=220 (+70), Kitagawa-Mix zero residual
    rep_avg = wf.run(ws, "为什么2024年Q4的客单价相比2024年Q3上升？")
    assert rep_avg.decision == GREEN
    assert rep_avg.metric_id == "avg_order_payment"
    assert rep_avg.baseline_value == 150.0
    assert rep_avg.comparison_value == 220.0
    assert rep_avg.factor_decomposition is not None
    assert rep_avg.factor_decomposition.method == "Kitagawa-Mix"
    assert abs(rep_avg.factor_decomposition.residual) < 1e-6
    assert rep_avg.l4_grounding_check.get("status") == "PASS"

    # 3) Count: Q3=4 (includes canceled o4 because order_count scope = all placed orders) -> Q4=5
    rep_cnt = wf.run(ws, "为什么2024年Q4的订单量相比2024年Q3上升？")
    assert rep_cnt.decision == GREEN
    assert rep_cnt.metric_id == "order_count"
    assert rep_cnt.baseline_value == 4.0 and rep_cnt.comparison_value == 5.0
    assert rep_cnt.l4_grounding_check.get("status") == "PASS"

    # 4) Out-of-coverage RED guard
    rep_red = wf.run(ws, "分析2020年Q4相比2020年Q3的支付总额下降原因")
    assert rep_red.decision == RED
    assert rep_red.gap is not None and rep_red.gap["kind"] == "outside_coverage"

    # 5) Missing comparison periods -> YELLOW
    rep_yel = wf.run(ws, "为什么2024年支付总额高？")
    assert rep_yel.decision == YELLOW


def test_diagnostic_workflow_l4_catches_adversarial_llm_and_accepts_grounded_llm(tmp_path: Path):
    _, ws = _create_mini_diag_workspace(tmp_path)
    wf = DiagnosticWorkflow()

    # Adversarial LLM fabricates wrong figures -> L4 catches and falls back to deterministic summary
    bad_llm = _StubTextClient("2024年Q4支付总额飙升至 9,999.99（+88.88%），主要因 SP 增长 777777。")
    rep_bad = wf.run(ws, "为什么2024年Q4的支付总额相比2024年Q3大幅增长？", client=bad_llm)
    assert rep_bad.narrative_source == "deterministic_fallback_after_l4_catch"
    assert rep_bad.l4_grounding_check.get("fallback_applied") is True
    assert "9,999.99" not in rep_bad.summary_markdown
    assert "1,100.00" in rep_bad.summary_markdown

    # Grounded LLM uses only SQL-backed numbers -> accepted as llm_verified
    good_llm = _StubTextClient("2024年Q4支付总额由 450.00 增长至 1,100.00（+650.00），核心驱动州为 SP（+500.00）。")
    rep_good = wf.run(ws, "为什么2024年Q4的支付总额相比2024年Q3大幅增长？", client=good_llm)
    assert rep_good.narrative_source == "llm_verified"
    assert rep_good.l4_grounding_check.get("status") == "PASS"
    assert "450.00" in rep_good.summary_markdown


# ---------------------------------------------------------------------------
# 3. FastAPI /diagnose Endpoint & ConversationEngine explain_verified Hook
# ---------------------------------------------------------------------------


def test_api_diagnose_endpoint_and_validation(tmp_path: Path):
    mgr, _ = _create_mini_diag_workspace(tmp_path)
    app = create_app(workspaces_dir=mgr.root_dir)
    client = TestClient(app)

    res = client.post(
        "/api/workspaces/mini_diag/diagnose",
        json={"question": "为什么2024年Q4的支付总额相比2024年Q3大幅增长？"},
    )
    assert res.status_code == 200
    body = res.json()
    assert body["decision"] == GREEN
    assert body["baseline_value"] == 450.0
    assert body["comparison_value"] == 1100.0
    assert body["l4_grounding_check"]["status"] == "PASS"
    assert len(body["step_receipts"]) >= 2

    # Explicit date bounds
    res_exp = client.post(
        "/api/workspaces/mini_diag/diagnose",
        json={
            "question": "分析客单价变化",
            "metric_id": "avg_order_payment",
            "base_start": "2024-07-01",
            "base_end": "2024-10-01",
            "comp_start": "2024-10-01",
            "comp_end": "2025-01-01",
        },
    )
    assert res_exp.status_code == 200
    assert res_exp.json()["metric_id"] == "avg_order_payment"
    assert res_exp.json()["comparison_value"] == 220.0

    # Partial bounds -> 400
    res_bad = client.post(
        "/api/workspaces/mini_diag/diagnose",
        json={"question": "分析变化", "base_start": "2024-07-01"},
    )
    assert res_bad.status_code == 400


def test_conversation_engine_explain_verified_runs_diagnostic_workflow_and_supports_verify(tmp_path: Path):
    mgr, ws = _create_mini_diag_workspace(tmp_path)
    store = ConversationStore(mgr)
    engine = ConversationEngine(mgr, store)
    conv = store.create(ws, title="Diagnostic Turn Test")

    # Turn 1: EXPLAIN two-period question -> DiagnosticWorkflow executes directly (0 SQL LLM calls!)
    # Turn 2: VERIFY follow-up -> reuses Step 1 diagnostic receipt via evidence_reuse (0 SQL LLM calls!)
    scripted = _ScriptedRouterClient(
        [
            # Turn 1 skips router on first turn? Wait: first turn only skips router for NEW_TASK; let's check!
            # Actually let's do Turn 1 via router (or test Turn 1 NEW_TASK? No, Turn 1 skips router so send Turn 1 as a baseline or test Turn 2!)
            {
                "intent": "EXPLAIN",
                "referenced_turn_ids": [],
                "standalone_question": "为什么2024年Q4的支付总额相比2024年Q3大幅增长？",
                "metric_ids": ["payment_value"],
                "requires_execution": True,
            },
            {
                "intent": "VERIFY",
                "referenced_turn_ids": [],
                "standalone_question": "说明上一轮的SQL和计算口径",
                "requires_execution": False,
            },
        ]
    )
    # Seed a minimal prior turn so router runs on our attribution question
    from veriagent.data_agent.conversation.models import AnalysisContext, TurnRecord

    conv.turns.append(
        TurnRecord(
            turn_id="turn_001_seed",
            parent_turn_id=None,
            conversation_id=conv.conversation_id,
            workspace_id=ws.workspace_id,
            created_at="2024-12-31T00:00:00Z",
            raw_question="查看2024年支付总额趋势",
            standalone_question="查看2024年支付总额趋势",
            referenced_turn_ids=[],
            intent_route={"intent": "NEW_TASK", "requires_execution": True},
            context_before={},
            context_after=AnalysisContext(metric_ids=["payment_value"], decision=GREEN).to_dict(),
            context_diff={},
            execution_path="recompute",
            run_id="run_seed",
            decision=GREEN,
            answer={"answer": "Q3=450, Q4=1100", "key_values": {}, "limitations": []},
            result={"columns": ["q", "v"], "rows": [["Q3", 450.0], ["Q4", 1100.0]], "returned_rows": 2, "truncated": False},
            receipt={"receipt_id": "rcp_seed", "scope": {"tables": ["orders", "order_payments"]}, "reproduce": {"metric_ids": ["payment_value"]}},
            receipt_markdown="",
        )
    )
    conv.active_context = AnalysisContext(metric_ids=["payment_value"], decision=GREEN)
    store.save(ws, conv)

    t2 = engine.submit_turn(
        ws,
        conv.conversation_id,
        "为什么2024年Q4的支付总额相比2024年Q3大幅增长？",
        lambda _t: scripted,
        n_samples=1,
    )
    assert t2.execution_path == "explain_verified"
    assert t2.decision == GREEN
    assert t2.trace["result_source"] == "diagnostic_workflow"
    assert t2.answer is not None
    assert "diagnostic_report" in t2.answer
    assert t2.answer["key_values"]["baseline_value"] == 450.0
    assert t2.answer["key_values"]["comparison_value"] == 1100.0
    assert t2.answer["key_values"]["primary_driver"] == "SP"
    assert any("不构成因果关系证明" in lim for lim in t2.answer["limitations"])
    assert t2.receipt_id is not None

    # Turn 3: VERIFY reuses the Step 1 diagnostic receipt deterministically with zero SQL re-execution
    t3 = engine.submit_turn(
        ws,
        conv.conversation_id,
        "你这个数字是怎么计算的？",
        lambda _t: scripted,
        n_samples=1,
    )
    assert t3.execution_path == "evidence_reuse"
    assert t3.run_id is None
    assert t3.decision == GREEN
    assert t3.answer is not None and "orders" in t3.answer["answer"]
