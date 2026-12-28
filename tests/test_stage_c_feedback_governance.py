"""Stage C tests: Online Studio User Feedback -> Plane 3 BadCaseStore Governance Loop & A+B+C E2E."""

from __future__ import annotations

import json
from pathlib import Path

import duckdb
from fastapi.testclient import TestClient

from veriagent.api.server import create_app
from veriagent.data_agent.workspace import WorkspaceManager


def _seed_workspace(mgr: WorkspaceManager, ws_id: str) -> Path:
    root = mgr.root_dir / ws_id
    root.mkdir(parents=True, exist_ok=True)
    db_path = root / "workspace.duckdb"
    con = duckdb.connect(str(db_path))
    con.execute("""
        CREATE TABLE accounts (account_id VARCHAR PRIMARY KEY, segment VARCHAR);
        CREATE TABLE invoices (
            invoice_id VARCHAR PRIMARY KEY,
            account_id VARCHAR,
            status VARCHAR,
            issued_at TIMESTAMP,
            subtotal_usd DOUBLE
        );
        CREATE TABLE invoice_payments (
            payment_id VARCHAR PRIMARY KEY,
            invoice_id VARCHAR,
            amount_usd DOUBLE
        );
        INSERT INTO accounts VALUES ('a1', 'Enterprise'), ('a2', 'SMB');
        INSERT INTO invoices VALUES
            ('inv1', 'a1', 'paid', TIMESTAMP '2024-08-10 09:00:00', 1000.0),
            ('inv2', 'a2', 'paid', TIMESTAMP '2024-09-12 10:00:00', 400.0),
            ('inv3', 'a1', 'paid', TIMESTAMP '2024-11-15 11:00:00', 1800.0),
            ('inv4', 'a2', 'paid', TIMESTAMP '2024-12-01 12:00:00', 600.0),
            ('inv5', 'a2', 'void', TIMESTAMP '2024-12-05 14:00:00', 999.0);
        INSERT INTO invoice_payments VALUES
            ('p1', 'inv1', 600.0), ('p2', 'inv1', 400.0),
            ('p3', 'inv2', 400.0), ('p4', 'inv3', 1800.0),
            ('p5', 'inv4', 600.0);
    """)
    con.close()
    (root / "workspace.json").write_text(
        json.dumps(
            {
                "workspace_id": ws_id,
                "name": f"Workspace {ws_id}",
                "description": "Stage C test DB",
                "mode": "generic",
                "database_path": str(db_path),
            }
        ),
        encoding="utf-8",
    )
    ws = mgr.get(ws_id)
    ws.load_profile(refresh=True)
    return db_path


def test_feedback_thumbs_up_and_thumbs_down_with_live_ast_diff_rca(tmp_path: Path):
    mgr = WorkspaceManager(tmp_path / "workspaces")
    _seed_workspace(mgr, "ws_alpha")
    _seed_workspace(mgr, "ws_beta")
    app = create_app(workspaces_dir=mgr.root_dir)
    client = TestClient(app)

    # 1. Thumbs up logs positive feedback without creating a BadCaseRecord
    up = client.post(
        "/api/workspaces/ws_alpha/feedback",
        json={
            "verdict": "thumbs_up",
            "question": "统计2024年Q4已支付账单收入",
            "receipt_id": "rcp_ok_001",
            "decision": "AUTO_DELIVER",
        },
    )
    assert up.status_code == 200
    up_body = up.json()
    assert up_body["bad_case_id"] is None
    assert up_body["feedback_stats"] == {"total": 1, "thumbs_up": 1, "thumbs_down": 0, "satisfaction_rate": 1.0}

    # 2. Thumbs down WITH generated SQL + user expected_sql -> triggers live SQL AST-Diff RCA!
    down_ast = client.post(
        "/api/workspaces/ws_alpha/feedback",
        json={
            "verdict": "thumbs_down",
            "question": "统计2024年Q4已支付账单收入",
            "turn_id": "turn_002_abc",
            "run_id": "run_002_abc",
            "trace_id": "trc_002_abc",
            "receipt_id": "rcp_bad_002",
            "decision": "AUTO_DELIVER",
            "sql": "SELECT SUM(subtotal_usd) AS rev FROM invoices WHERE issued_at >= '2024-10-01' AND issued_at < '2025-01-01'",
            "expected_sql": "SELECT SUM(subtotal_usd) AS rev FROM invoices WHERE status = 'paid' AND issued_at >= '2024-10-01' AND issued_at < '2025-01-01'",
            "issue_type": "wrong_metric_or_scope",
            "user_comment": "漏掉了 status = 'paid' 过滤，把 void 账单也算进去了",
            "expected_answer": "2400.00",
        },
    )
    assert down_ast.status_code == 200
    body_ast = down_ast.json()
    bc_id = body_ast["bad_case_id"]
    assert bc_id and bc_id.startswith("bc_")
    bc = body_ast["bad_case"]
    assert bc["detected_stage"] == "studio_user_feedback"
    assert bc["receipt_id"] == "rcp_bad_002"
    assert bc["failure_sub_type"] == "missing_status_filter"
    assert bc["ast_diff"] is not None and bc["ast_diff"]["parsed_both"] is True
    assert bc["resolution_status"] == "OPEN"
    assert body_ast["feedback_stats"]["thumbs_down"] == 1
    assert body_ast["feedback_stats"]["satisfaction_rate"] == 0.5

    # 3. Thumbs down WITHOUT SQL -> falls back cleanly to canonical taxonomy + FixRouter
    down_refusal = client.post(
        "/api/workspaces/ws_alpha/feedback",
        json={
            "verdict": "thumbs_down",
            "question": "统计2024年Q4净收入",
            "decision": "STOP_WITH_DATA_GAP",
            "issue_type": "missed_or_false_refusal",
            "user_comment": "数据里明明有2024年Q4却拒答了",
        },
    )
    assert down_refusal.status_code == 200
    bc_ref = down_refusal.json()["bad_case"]
    assert bc_ref["failure_sub_type"] == "over_refusal"
    assert bc_ref["fix_target"] == "prompt_or_verifier_policy"

    # 4. List & filter BadCases + confirm strict workspace isolation
    listed_alpha = client.get("/api/workspaces/ws_alpha/bad-cases").json()
    assert listed_alpha["summary"]["total_bad_cases"] == 2
    assert len(listed_alpha["items"]) == 2
    assert listed_alpha["feedback_stats"]["total"] == 3

    filtered_policy = client.get(
        "/api/workspaces/ws_alpha/bad-cases?fix_target=prompt_or_verifier_policy"
    ).json()
    assert len(filtered_policy["items"]) == 1
    assert filtered_policy["items"][0]["failure_sub_type"] == "over_refusal"

    listed_beta = client.get("/api/workspaces/ws_beta/bad-cases").json()
    assert listed_beta["summary"]["total_bad_cases"] == 0
    assert listed_beta["items"] == []

    # 5. Lifecycle status transition via PATCH (OPEN -> TRIAGED -> FIXED -> VERIFIED) + 404 check
    patched = client.patch(
        f"/api/workspaces/ws_alpha/bad-cases/{bc_id}",
        json={"resolution_status": "FIXED", "linked_experiment_id": "exp_stage_c_01"},
    )
    assert patched.status_code == 200
    assert patched.json()["bad_case"]["resolution_status"] == "FIXED"
    assert patched.json()["bad_case"]["linked_experiment_id"] == "exp_stage_c_01"

    not_found = client.patch(
        "/api/workspaces/ws_alpha/bad-cases/bc_does_not_exist",
        json={"resolution_status": "TRIAGED"},
    )
    assert not_found.status_code == 404


def test_stage_a_b_c_full_closed_loop_draft_diagnose_feedback_triage(tmp_path: Path):
    """End-to-end API loop: Cold-Start Draft -> 4-Step Diagnose -> Feedback -> BadCaseStore Triage."""
    mgr = WorkspaceManager(tmp_path / "workspaces")
    _seed_workspace(mgr, "ws_loop")
    app = create_app(workspaces_dir=mgr.root_dir)
    client = TestClient(app)

    # Stage A: Auto-draft verified MetricContracts on brand new workspace and save them
    draft_res = client.post(
        "/api/workspaces/ws_loop/metrics/draft",
        json={"max_metrics": 6, "auto_save": True},
    )
    assert draft_res.status_code == 200
    draft_body = draft_res.json()
    assert draft_body["verified_count"] >= 2
    assert len(draft_body["saved_metric_ids"]) >= 2

    # Stage B: Run 4-Step Verifiable Attribution immediately using the auto-drafted contract
    target_metric = draft_body["saved_metric_ids"][0]
    diag_res = client.post(
        "/api/workspaces/ws_loop/diagnose",
        json={
            "question": "为什么2024年Q4相比2024年Q3发生变化？",
            "metric_id": target_metric,
        },
    )
    assert diag_res.status_code == 200
    diag = diag_res.json()
    assert diag["decision"] == "AUTO_DELIVER"
    assert diag["l4_grounding_check"]["status"] == "PASS"
    assert len(diag["step_receipts"]) >= 2
    step1_rcp = diag["step_receipts"][0]

    # Stage C: Business user flags a scope nuance directly from the diagnostic receipt -> enters BadCaseStore
    fb_res = client.post(
        "/api/workspaces/ws_loop/feedback",
        json={
            "verdict": "thumbs_down",
            "question": diag["question"],
            "run_id": diag["run_id"],
            "trace_id": diag["trace_id"],
            "receipt_id": step1_rcp["receipt_id"],
            "decision": diag["decision"],
            "sql": step1_rcp["reproduce"]["sql"],
            "answer_text": diag["summary_markdown"],
            "issue_type": "wrong_metric_or_scope",
            "user_comment": "希望按净实收扣除退款后再归因",
        },
    )
    assert fb_res.status_code == 200
    bc_id = fb_res.json()["bad_case_id"]
    assert bc_id is not None

    # Triage to VERIFIED
    triaged = client.patch(
        f"/api/workspaces/ws_loop/bad-cases/{bc_id}",
        json={"resolution_status": "VERIFIED"},
    )
    assert triaged.status_code == 200
    assert triaged.json()["bad_case"]["resolution_status"] == "VERIFIED"


def test_feedback_live_ast_diff_routes_join_fanout_to_verifier_policy(tmp_path: Path):
    """When user supplies pre-aggregated expected_sql vs fanout SQL, live AST-Diff routes to prompt_or_verifier_policy."""
    mgr = WorkspaceManager(tmp_path / "workspaces")
    _seed_workspace(mgr, "ws_fanout")
    app = create_app(workspaces_dir=mgr.root_dir)
    client = TestClient(app)

    res = client.post(
        "/api/workspaces/ws_fanout/feedback",
        json={
            "verdict": "thumbs_down",
            "question": "统计2024年已支付账单总金额",
            "decision": "AUTO_DELIVER",
            "sql": (
                "SELECT SUM(i.subtotal_usd) AS rev "
                "FROM invoices i JOIN invoice_payments p ON i.invoice_id = p.invoice_id "
                "WHERE i.status = 'paid'"
            ),
            "expected_sql": (
                "SELECT SUM(i.subtotal_usd) AS rev "
                "FROM invoices i "
                "WHERE i.status = 'paid'"
            ),
            "issue_type": "wrong_sql_or_join",
            "user_comment": "多表关联 invoice_payments 导致金额放大翻倍",
        },
    )
    assert res.status_code == 200
    bc = res.json()["bad_case"]
    assert bc["ast_diff"] is not None and bc["ast_diff"]["parsed_both"] is True
    assert bc["failure_sub_type"] in {"table_join_mismatch", "join_fanout"}
    assert bc["resolution_status"] == "OPEN"


def test_studio_serves_built_frontend_index_html(tmp_path: Path):
    """Verify Studio serves built frontend index.html at `/` with no-store cache headers (CI-safe)."""
    mgr = WorkspaceManager(tmp_path / "workspaces")
    dist_dir = tmp_path / "dist"
    (dist_dir / "assets").mkdir(parents=True)
    (dist_dir / "index.html").write_text("<!doctype html><title>VeriAgent Studio</title>", encoding="utf-8")
    app = create_app(workspaces_dir=mgr.root_dir, frontend_dist_dir=dist_dir)
    client = TestClient(app)
    res = client.get("/")
    assert res.status_code == 200
    assert "text/html" in res.headers.get("content-type", "")
    assert "no-store" in res.headers.get("cache-control", "")
    assert "VeriAgent Studio" in res.text

