"""Tests for VeriAgent Studio FastAPI + SSE backend."""

from __future__ import annotations

import json
from pathlib import Path
from typing import Any

from fastapi.testclient import TestClient

from veriagent.api.server import create_app
from veriagent.data_agent.llm.schemas import LLMGenerationResult


class _FakeClient:
    def __init__(self, responses: list[dict[str, Any]]) -> None:
        self._responses = list(responses)

    def generate_json(self, messages, schema, max_attempts=1) -> LLMGenerationResult:
        if not self._responses:
            return LLMGenerationResult(ok=False, error="No response")
        raw = self._responses.pop(0)
        return LLMGenerationResult(ok=True, data=schema.from_dict(raw).to_dict(), prompt_tokens=80, completion_tokens=40)


def test_studio_api_upload_profile_preview_metrics_and_sse(tmp_path: Path):
    scripted = [
        {
            "status": "answerable",
            "analysis": "Quarterly revenue trend",
            "needed_tables": ["sales"],
            "result_shape": "series",
            "target_columns": ["quarter", "revenue"],
            "metric_ids": [],
            "refusal_reason": "",
        },
        {
            "sql": "SELECT quarter, SUM(amount) AS revenue FROM sales GROUP BY quarter ORDER BY quarter",
            "reason": "Aggregate sales by quarter",
        },
        {
            "answer": "Q1 revenue is 300.0 and Q2 revenue is 450.0.",
            "key_values": {"row_count": 2, "q1": 300.0, "q2": 450.0},
            "limitations": [],
        },
    ]

    def factory(_temp: float):
        return _FakeClient(scripted * 3)

    app = create_app(workspaces_dir=tmp_path / "ws", llm_client_factory=factory)
    client = TestClient(app)

    # Health check
    res = client.get("/api/health")
    assert res.status_code == 200
    assert res.json()["status"] == "ok"

    # Upload CSV
    csv_bytes = b"quarter,region,amount\n2026-Q1,North,100\n2026-Q1,South,200\n2026-Q2,North,250\n2026-Q2,South,200\n"
    up = client.post(
        "/api/workspaces/upload",
        data={"workspace_id": "demo_sales", "name": "Demo Sales"},
        files=[("files", ("sales.csv", csv_bytes, "text/csv"))],
    )
    assert up.status_code == 200, up.text
    assert up.json()["workspace"]["workspace_id"] == "demo_sales"

    # Profile + Preview
    prof = client.get("/api/workspaces/demo_sales/profile")
    assert prof.status_code == 200
    assert prof.json()["profile"]["tables"][0]["table"] == "sales"

    prev = client.get("/api/workspaces/demo_sales/tables/sales/preview?limit=2")
    assert prev.status_code == 200
    assert prev.json()["returned_rows"] == 2
    assert prev.json()["total_rows"] == 4

    # Metrics CRUD
    m_post = client.post(
        "/api/workspaces/demo_sales/metrics",
        json={"metric_id": "quarterly_revenue", "display_name": "Quarterly Revenue", "definition": "SUM(amount)"},
    )
    assert m_post.status_code == 200
    m_list = client.get("/api/workspaces/demo_sales/metrics")
    assert len(m_list.json()["metrics"]) == 1

    # SSE streaming analysis
    with client.stream(
        "POST",
        "/api/workspaces/demo_sales/analyze/stream",
        json={"question": "按季度统计销售额变化", "n_samples": 3},
    ) as stream:
        assert stream.status_code == 200
        events = []
        current_event = None
        for line in stream.iter_lines():
            if line.startswith("event: "):
                current_event = line.removeprefix("event: ").strip()
            elif line.startswith("data: "):
                events.append((current_event, json.loads(line.removeprefix("data: "))))

    ev_names = [e[0] for e in events]
    assert "progress" in ev_names
    assert "result" in ev_names
    final_payload = next(p for name, p in events if name == "result")
    assert final_payload["delivery"]["decision"] == "AUTO_DELIVER"
    assert final_payload["answer"]["chart_hint"]["type"] == "line"

    # History persisted
    hist = client.get("/api/workspaces/demo_sales/history")
    assert hist.status_code == 200
    assert len(hist.json()["history"]) == 1
