"""Offline verification tests for the independent SaaS RevOps cross-domain benchmark."""

from __future__ import annotations

import json
from pathlib import Path

import pytest

from veriagent.data_agent.harness.database import EvidenceDB
from veriagent.data_agent.verification import VerificationPipeline, run_l2_structural_checks
from veriagent.data_agent.workspace import WorkspaceManager, WorkspaceMetricStore
from veriagent.evaluation.registry import get_default_registry
from veriagent.post_training.contamination import build_full_contamination_guard

_REPO_ROOT = Path(__file__).resolve().parents[1]
_SAAS_DIR = _REPO_ROOT / "datasets/saas_revops"


@pytest.mark.skipif(not (_SAAS_DIR / "saas_revops.duckdb").is_file(), reason="Requires built saas_revops dataset")
def test_saas_revops_workspace_contracts_fanout_and_registry(tmp_path: Path):
    # 1. Registered in BenchmarkRegistry & ContaminationGuard
    reg = get_default_registry()
    spec = reg.get("saas_revops_v1")
    assert spec.task_count == 24
    assert spec.protected_from_training is True

    guard = build_full_contamination_guard()
    assert "saas_revops_v1" in guard.suite_names
    assert guard.rejects("统计 2024 年全年（2024-01-01 含 至 2024-12-31 含）已支付（paid）发票的已支付发票数（paid_invoice_count）和确认账单收入（recognized_revenue_usd）。")

    # 2. Load CSVs + metrics.json into a clean WorkspaceManager without any Olist code
    csvs = sorted((_SAAS_DIR / "raw_csv").glob("*.csv"))
    assert len(csvs) == 5
    mgr = WorkspaceManager(root_dir=tmp_path / "ws")
    ws, _ = mgr.create_from_files("saas_revops", csvs)
    ws.metrics_path.write_text((_SAAS_DIR / "metrics.json").read_text(encoding="utf-8"), encoding="utf-8")
    store = WorkspaceMetricStore.from_file(ws.metrics_path)
    assert len(store.list_metrics()) == 6
    res = store.search_knowledge("单均净回款", top_k=3)
    assert any(h["metric_id"] == "avg_invoice_collection_usd" for h in res["hits"])

    # 3. VerificationPipeline L2 catches naive invoice_payments x invoice_line_items fanout and passes gold SQL!
    db = EvidenceDB(_SAAS_DIR / "saas_revops.duckdb")
    naive_fanout_sql = (
        "SELECT SUM(p.amount_usd - p.refund_amount_usd) AS net_collected_cash_usd, "
        "SUM(CASE WHEN l.item_type = 'addon' THEN l.amount_usd ELSE 0 END) AS addon_revenue_usd "
        "FROM invoices i JOIN invoice_payments p ON i.invoice_id = p.invoice_id "
        "JOIN invoice_line_items l ON i.invoice_id = l.invoice_id "
        "WHERE i.status = 'paid'"
    )
    bad_checks = {
        c.check_id: c
        for c in run_l2_structural_checks(
            naive_fanout_sql,
            db,
            detail_tables=["invoice_payments", "invoice_line_items"],
            unique_parent_tables={"invoices": {"invoice_id"}, "accounts": {"account_id"}},
        )
    }
    assert bad_checks["multi_detail_join_fanout"].status == "FAIL"

    # All 18 answerable gold SQLs pass VerificationPipeline L1+L2 with zero false alarms
    refs = json.loads((_SAAS_DIR / "references_v1.json").read_text(encoding="utf-8"))
    assert len(refs) == 24
    vp = VerificationPipeline(
        db,
        mode="generic",
        detail_tables=["invoice_payments", "invoice_line_items"],
        unique_parent_tables={"invoices": {"invoice_id"}, "accounts": {"account_id"}, "subscriptions": {"subscription_id"}},
    )
    for tid, ref in refs.items():
        if not ref["is_answerable"]:
            continue
        res = db.execute(ref["gold_sql"])
        checks = vp.verify_sql_candidate(ref["gold_sql"], res)
        fails = [c.check_id for c in checks if c.status == "FAIL"]
        assert not fails, f"{tid} gold SQL unexpectedly failed L1/L2 checks: {fails}"
