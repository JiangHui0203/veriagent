"""Stage A acceptance tests: Harness v4 API/Conversation wiring, AmbiguityDetector, and MetricContract cold-start drafter."""

from __future__ import annotations

import json
from pathlib import Path
from types import SimpleNamespace

import duckdb
from fastapi.testclient import TestClient
import pytest

from veriagent.api.server import create_app
from veriagent.data_agent.conversation import (
    AnalysisContext,
    ConversationEngine,
    ConversationStore,
    detect_ambiguities,
)
from veriagent.data_agent.workspace import Workspace, WorkspaceManager, draft_metric_contracts


@pytest.fixture()
def mini_saas_workspace(tmp_path: Path) -> tuple[WorkspaceManager, Workspace]:
    """Self-contained B2B SaaS snowflake schema (accounts -> invoices -> payments & line_items)."""
    db_path = tmp_path / "mini_saas.duckdb"
    con = duckdb.connect(str(db_path))
    con.execute("CREATE TABLE accounts (account_id VARCHAR, plan_tier VARCHAR, signup_date DATE)")
    con.execute(
        "CREATE TABLE invoices ("
        "invoice_id VARCHAR, account_id VARCHAR, status VARCHAR, issued_at TIMESTAMP, subtotal_usd DOUBLE, tax_usd DOUBLE)"
    )
    con.execute(
        "CREATE TABLE invoice_payments ("
        "payment_id VARCHAR, invoice_id VARCHAR, payment_type VARCHAR, amount_usd DOUBLE)"
    )
    con.execute(
        "CREATE TABLE invoice_line_items ("
        "line_id VARCHAR, invoice_id VARCHAR, item_type VARCHAR, unit_price_usd DOUBLE, amount_usd DOUBLE)"
    )
    con.execute(
        "INSERT INTO accounts VALUES "
        "('a1', 'enterprise', DATE '2023-01-10'), "
        "('a2', 'pro', DATE '2023-03-15')"
    )
    con.execute(
        "INSERT INTO invoices VALUES "
        "('inv1', 'a1', 'paid', TIMESTAMP '2024-01-15 10:00:00', 1000.0, 80.0), "
        "('inv2', 'a2', 'paid', TIMESTAMP '2024-06-20 12:00:00', 500.0, 40.0), "
        "('inv3', 'a2', 'void', TIMESTAMP '2024-07-01 09:00:00', 300.0, 24.0)"
    )
    con.execute(
        "INSERT INTO invoice_payments VALUES "
        "('p1', 'inv1', 'charge', 600.0), ('p2', 'inv1', 'charge', 480.0), "
        "('p3', 'inv2', 'charge', 540.0), ('p4', 'inv2', 'refund', -40.0)"
    )
    con.execute(
        "INSERT INTO invoice_line_items VALUES "
        "('l1', 'inv1', 'base_seat', 400.0, 800.0), ('l2', 'inv1', 'addon', 200.0, 200.0), "
        "('l3', 'inv2', 'base_seat', 250.0, 500.0)"
    )
    con.close()

    ws_root = tmp_path / "workspaces"
    mgr = WorkspaceManager(ws_root)
    ws_dir = ws_root / "mini_saas"
    ws_dir.mkdir(parents=True, exist_ok=True)
    # Persist workspace metadata so WorkspaceManager.get("mini_saas") resolves it cleanly.
    meta = {
        "workspace_id": "mini_saas",
        "name": "Mini SaaS",
        "database_path": str(db_path),
        "mode": "contracted",
        "description": "Test SaaS workspace",
    }
    (ws_dir / "workspace.json").write_text(json.dumps(meta), encoding="utf-8")
    ws = mgr.get("mini_saas")
    # Seed 2 overlapping monetary contracts to test metric ambiguity detection.
    store = ws.metric_store()
    store.upsert_metric(
        "recognized_revenue_usd",
        {
            "display_name": "确认收入",
            "definition": "已支付账单的小计收入 SUM(invoices.subtotal_usd)",
            "default_scope": "invoices.status = 'paid'",
            "required_tables": ["invoices"],
            "time_field": "issued_at",
            "aliases": ["确认收入", "recognized revenue"],
            "is_count": False,
        },
    )
    store.upsert_metric(
        "net_collected_cash_usd",
        {
            "display_name": "净实收现金",
            "definition": "账单实收扣除退款后的净收款金额 SUM(invoice_payments.amount_usd)",
            "default_scope": "invoices.status = 'paid'",
            "required_tables": ["invoices", "invoice_payments"],
            "time_field": "issued_at",
            "aliases": ["实收现金", "净实收"],
            "is_count": False,
        },
    )
    return mgr, ws


def test_ambiguity_detector_high_recall_and_zero_false_clarifications(mini_saas_workspace):
    _, ws = mini_saas_workspace

    # Underspecified business questions MUST trigger structured clickable clarification options.
    ambiguous = [
        "去年收入怎么样？",
        "最近营收多少？",
        "2024年总收入是多少？",
        "What was our revenue last year?",
        "今年业绩表现如何？",
    ]
    for q in ambiguous:
        rep = detect_ambiguities(q, ws)
        assert rep.is_ambiguous, f"Expected ambiguity for: {q}"
        assert len(rep.options) >= 2
        assert rep.clarification_question

    # Clear / contracted / unsupported / meta questions MUST NOT trigger false clarifications.
    clear_or_refusal = [
        "统计 2024 年已支付账单的确认收入（recognized_revenue_usd）。",
        "统计 2024 年净实收现金是多少？",
        "统计 2020 年确认收入是多少？",  # out-of-coverage year -> defer to RED refusal
        "计算 2024 年客户 NRR 与 CAC Payback。",  # unsupported metrics -> defer to RED refusal
        "刚才那轮 SQL 用了哪些表和过滤条件？",  # VERIFY meta question
    ]
    for q in clear_or_refusal:
        rep = detect_ambiguities(q, ws)
        assert not rep.is_ambiguous, f"False clarification on clear/RED question: {q} -> {rep.to_dict()}"

    # Inherited metric & time_range in active_context suppresses redundant clarification on follow-up.
    ctx = AnalysisContext(metric_ids=["recognized_revenue_usd"], time_range="2024-01-01 to 2024-12-31", filters=["invoices.status = 'paid'"])
    assert not detect_ambiguities("最近收入按套餐拆一下", ws, active_context=ctx).is_ambiguous


def test_conversation_engine_clarify_then_one_click_option_resolution(mini_saas_workspace):
    mgr, ws = mini_saas_workspace
    store = ConversationStore(mgr)
    engine = ConversationEngine(mgr, store)
    conv = store.create(ws, title="Revenue Check")

    # Turn 1: ambiguous business question short-circuits to NEEDS_CLARIFICATION with 0 SQL/LLM calls!
    call_count = {"n": 0}
    replies = [
        {
            "status": "answerable",
            "analysis": "recognized revenue for paid invoices in 2024",
            "needed_tables": ["invoices"],
            "result_shape": "scalar",
            "target_columns": ["recognized_revenue_usd"],
            "metric_ids": ["recognized_revenue_usd"],
        },
        {
            "sql": "SELECT ROUND(SUM(subtotal_usd), 2) AS recognized_revenue_usd FROM invoices WHERE status = 'paid' AND issued_at >= '2024-01-01' AND issued_at < '2025-01-01'",
            "reason": "sum paid invoice subtotal",
        },
        {
            "answer": "2024年已支付账单确认收入为 1500.00 美元。",
            "key_values": {"recognized_revenue_usd": 1500.0},
        },
    ]

    class StubClient:
        model = "stub-8b"

        def generate_json(self, messages, schema, max_attempts=1):
            call_count["n"] += 1
            return SimpleNamespace(ok=True, data=replies.pop(0), prompt_tokens=50, completion_tokens=30, error=None)

    turn1 = engine.submit_turn(
        ws,
        conv.conversation_id,
        "2024年收入是多少？",
        lambda _t: StubClient(),
        n_samples=1,
        enable_ambiguity_check=True,
    )
    assert turn1.decision == "NEEDS_CLARIFICATION"
    assert turn1.execution_path == "clarify"
    assert call_count["n"] == 0  # Zero LLM calls wasted before user confirms metric!
    assert len(turn1.clarification_options) >= 2
    rec_opt = next(o for o in turn1.clarification_options if "recognized_revenue_usd" in o.get("metric_ids", []))

    # Turn 2: user clicks the clarification option pill -> deterministically resolves & executes to AUTO_DELIVER!
    turn2 = engine.submit_turn(
        ws,
        conv.conversation_id,
        rec_opt["label"],
        lambda _t: StubClient(),
        n_samples=1,
        enable_ambiguity_check=True,
        selected_option_id=rec_opt["option_id"],
    )
    assert turn2.decision == "AUTO_DELIVER"
    assert "recognized_revenue_usd" in turn2.standalone_question
    assert turn2.result is not None and turn2.result["rows"] == [[1500.0]]
    assert call_count["n"] == 3


def test_metric_contract_cold_start_drafter_snowflake_verified(mini_saas_workspace):
    _, ws = mini_saas_workspace
    report = draft_metric_contracts(ws, max_metrics=8)
    assert report["draft_count"] >= 6
    assert report["verified_count"] == report["draft_count"]  # 100% live DuckDB + L1/L2 verified!

    by_id = {d["metric_id"]: d for d in report["drafts"]}
    assert "paid_invoice_count" in by_id and by_id["paid_invoice_count"]["sample_value"] == 2
    assert "invoice_subtotal_usd" in by_id and by_id["invoice_subtotal_usd"]["sample_value"] == 1500.0
    assert "unique_accounts" in by_id and by_id["unique_accounts"]["sample_value"] == 2
    assert "addon_amount_usd" in by_id and by_id["addon_amount_usd"]["sample_value"] == 200.0
    assert "invoice_payment_amount_usd" in by_id and by_id["invoice_payment_amount_usd"]["sample_value"] == 1580.0
    # Must emit explicit fanout & status lifecycle trap warnings!
    joined_traps = " ".join(report["trap_warnings"]).lower()
    assert "void" in joined_traps
    assert "invoice_payments" in joined_traps and "pre-aggregate" in joined_traps
    # Must NOT sum unit_price_usd!
    assert all("unit_price" not in mid for mid in by_id)


def test_api_clarify_and_metric_draft_endpoints(mini_saas_workspace):
    mgr, ws = mini_saas_workspace
    app = create_app(workspaces_dir=mgr.root_dir)
    client = TestClient(app)

    # 1. POST /clarify returns structured clickable options with 0 LLM calls
    r_clarify = client.post(f"/api/workspaces/{ws.workspace_id}/clarify", json={"question": "去年营收怎么样？"})
    assert r_clarify.status_code == 200
    body = r_clarify.json()
    assert body["is_ambiguous"] is True
    assert len(body["options"]) >= 2

    # 2. POST /metrics/draft preview (auto_save=False) does not mutate existing 2 metrics
    r_preview = client.post(f"/api/workspaces/{ws.workspace_id}/metrics/draft", json={"max_metrics": 8, "auto_save": False})
    assert r_preview.status_code == 200
    p_data = r_preview.json()
    assert p_data["verified_count"] >= 6 and p_data["saved_metric_ids"] == []
    assert len(ws.metric_store().list_metrics()) == 2

    # 3. POST /metrics/draft with auto_save=True persists all verified drafts cleanly
    r_save = client.post(f"/api/workspaces/{ws.workspace_id}/metrics/draft", json={"max_metrics": 8, "auto_save": True})
    assert r_save.status_code == 200
    s_data = r_save.json()
    assert len(s_data["saved_metric_ids"]) == s_data["verified_count"]
    assert len(ws.metric_store().list_metrics()) >= 6
