"""End-to-end 7-turn verifiable dialogue tests on an independent miniature DuckDB fixture + FastAPI SSE."""

from __future__ import annotations

import json
from pathlib import Path
from typing import Any

from fastapi.testclient import TestClient

from veriagent.api.server import create_app
from veriagent.data_agent.harness.routing import GREEN, RED
from veriagent.data_agent.llm.schemas import LLMGenerationResult
from veriagent.data_agent.workspace import WorkspaceManager


def _create_mini_ecommerce_workspace(tmp_path: Path):
    """Build a self-contained miniature relational DuckDB workspace covering 2017 & 2018 orders."""
    raw = tmp_path / "mini_raw"
    raw.mkdir()

    (raw / "customers.csv").write_text(
        "customer_id,customer_state\n"
        "c1,SP\n"
        "c2,RJ\n"
        "c3,MG\n"
        "c4,RJ\n"
        "c5,MG\n"
        "c6,SP\n"
        "c7,RJ\n"
        "c8,MG\n"
        "c9,SP\n",
        encoding="utf-8",
    )
    (raw / "orders.csv").write_text(
        "order_id,customer_id,order_status,order_purchase_timestamp\n"
        "o1,c1,delivered,2017-02-10 10:00:00\n"
        "o2,c2,delivered,2017-05-15 11:00:00\n"
        "o3,c3,delivered,2017-08-20 12:00:00\n"
        "o4,c4,delivered,2017-10-05 13:00:00\n"
        "o5,c5,delivered,2017-11-12 14:00:00\n"
        "o6,c2,delivered,2017-12-03 15:00:00\n"
        "o7,c3,delivered,2017-12-18 16:00:00\n"
        "o8,c6,canceled,2017-12-20 17:00:00\n"
        "o9,c7,delivered,2018-01-10 09:00:00\n"
        "o10,c8,canceled,2018-02-14 09:30:00\n"
        "o11,c9,delivered,2018-03-01 10:00:00\n",
        encoding="utf-8",
    )
    (raw / "order_payments.csv").write_text(
        "order_id,payment_sequential,payment_value\n"
        "o1,1,150.0\n"
        "o2,1,200.0\n"
        "o3,1,300.0\n"
        "o4,1,250.0\n"
        "o5,1,350.0\n"
        "o6,1,500.0\n"
        "o7,1,400.0\n"
        "o7,2,100.0\n"
        "o8,1,999.0\n"
        "o9,1,120.0\n"
        "o10,1,80.0\n"
        "o11,1,220.0\n",
        encoding="utf-8",
    )

    manager = WorkspaceManager(root_dir=tmp_path / "workspaces")
    ws, _ = manager.create_from_files(
        "mini_ecom",
        [raw / "customers.csv", raw / "orders.csv", raw / "order_payments.csv"],
        name="Mini E-Commerce Fixture",
    )
    return manager, ws


class _QueuedScriptedClient:
    """Deterministic scripted LLM client popping pre-programmed responses across router & harness."""

    def __init__(self, responses: list[dict[str, Any]]) -> None:
        self._responses = responses

    def generate_json(self, messages, schema, max_attempts=1) -> LLMGenerationResult:
        if not self._responses:
            return LLMGenerationResult(ok=False, error=f"No scripted response for {schema.__name__}")
        raw = self._responses.pop(0)
        try:
            validated = schema.from_dict(raw).to_dict()
            return LLMGenerationResult(ok=True, data=validated, prompt_tokens=120, completion_tokens=45)
        except ValueError as exc:
            return LLMGenerationResult(ok=False, error=str(exc))


def _post_sse_turn(client: TestClient, ws_id: str, conv_id: str, payload: dict[str, Any]):
    with client.stream("POST", f"/api/workspaces/{ws_id}/conversations/{conv_id}/turns/stream", json=payload) as stream:
        assert stream.status_code == 200
        events = []
        current_event = None
        for line in stream.iter_lines():
            if line.startswith("event: "):
                current_event = line.removeprefix("event: ").strip()
            elif line.startswith("data: "):
                events.append((current_event, json.loads(line.removeprefix("data: "))))
    result_payload = next(p for name, p in events if name == "result")
    return [e[0] for e in events], result_payload["turn"], result_payload["conversation"]


def test_full_7_turn_analytical_dialogue_over_sse_api(tmp_path: Path):
    _, ws = _create_mini_ecommerce_workspace(tmp_path)

    # Scripted responses in exact execution order for all 7 turns (n_samples=1 for fast deterministic E2E):
    queue: list[dict[str, Any]] = [
        # --- Turn 1 (first turn skips router): 2017 quarterly delivered payment ---
        {
            "status": "answerable",
            "analysis": "Quarterly payment value for 2017 delivered orders.",
            "needed_tables": ["orders", "order_payments"],
            "result_shape": "series",
            "target_columns": ["quarter", "payment_value"],
            "metric_ids": [],
            "refusal_reason": "",
        },
        {
            "sql": (
                "WITH pay AS (SELECT order_id, SUM(payment_value) AS pv FROM order_payments GROUP BY order_id) "
                "SELECT '2017-Q' || CAST(EXTRACT(QUARTER FROM o.order_purchase_timestamp) AS VARCHAR) AS quarter, "
                "SUM(p.pv) AS payment_value "
                "FROM orders o JOIN pay p ON o.order_id = p.order_id "
                "WHERE o.order_status = 'delivered' AND EXTRACT(YEAR FROM o.order_purchase_timestamp) = 2017 "
                "GROUP BY quarter ORDER BY quarter ASC"
            ),
            "reason": "Pre-aggregate payments per order and sum by quarter in 2017.",
        },
        {
            "answer": "2017年各季度已签收订单支付金额：Q1=150，Q2=200，Q3=300，Q4=1600。",
            "key_values": {"row_count": 4, "q4": 1600.0},
            "limitations": [],
        },
        # --- Turn 2: "哪个季度最高？" -> Router returns EXPLAIN requires_execution=False -> deterministic evidence_reuse! ---
        {
            "intent": "EXPLAIN",
            "referenced_turn_ids": [],
            "standalone_question": "2017年各季度已签收订单支付金额中哪个季度最高？",
            "inherited_constraints": ["2017年", "已签收订单", "按季度"],
            "requires_execution": False,
        },
        # (No SQL LLM calls needed for Turn 2!)
        # --- Turn 3: "排除SP州之后重新计算" -> REFINE -> recompute ---
        {
            "intent": "REFINE",
            "referenced_turn_ids": [],
            "standalone_question": "统计2017年非SP州已签收订单的各季度支付金额",
            "inherited_constraints": ["2017年", "已签收订单", "按季度"],
            "added_constraints": ["排除SP州"],
            "requires_execution": True,
            "time_range": "2017",
            "granularity": "quarter",
        },
        {
            "status": "answerable",
            "analysis": "Exclude SP state and compute 2017 quarterly delivered payment.",
            "needed_tables": ["orders", "customers", "order_payments"],
            "result_shape": "series",
            "target_columns": ["quarter", "payment_value"],
            "metric_ids": [],
            "refusal_reason": "",
        },
        {
            "sql": (
                "WITH pay AS (SELECT order_id, SUM(payment_value) AS pv FROM order_payments GROUP BY order_id) "
                "SELECT '2017-Q' || CAST(EXTRACT(QUARTER FROM o.order_purchase_timestamp) AS VARCHAR) AS quarter, "
                "SUM(p.pv) AS payment_value "
                "FROM orders o JOIN customers c ON o.customer_id = c.customer_id "
                "JOIN pay p ON o.order_id = p.order_id "
                "WHERE o.order_status = 'delivered' AND c.customer_state <> 'SP' "
                "AND EXTRACT(YEAR FROM o.order_purchase_timestamp) = 2017 "
                "GROUP BY quarter ORDER BY quarter ASC"
            ),
            "reason": "Exclude SP customers and aggregate by quarter.",
        },
        {
            "answer": "排除SP州后，2017年Q2=200，Q3=300，Q4=1600（Q1无非SP州订单）。",
            "key_values": {"row_count": 3, "q4": 1600.0},
            "limitations": [],
        },
        # --- Turn 4: "把第四季度按照月份拆开" -> DRILL_DOWN -> recompute ---
        {
            "intent": "DRILL_DOWN",
            "referenced_turn_ids": [],
            "standalone_question": "统计2017年第四季度非SP州已签收订单各月份的支付金额",
            "inherited_constraints": ["已签收订单", "排除SP州"],
            "updated_constraints": ["2017 -> 2017-Q4", "quarter -> month"],
            "requires_execution": True,
            "time_range": "2017-Q4",
            "granularity": "month",
        },
        {
            "status": "answerable",
            "analysis": "Drill down 2017 Q4 non-SP delivered payments by month.",
            "needed_tables": ["orders", "customers", "order_payments"],
            "result_shape": "series",
            "target_columns": ["order_month", "payment_value"],
            "metric_ids": [],
            "refusal_reason": "",
        },
        {
            "sql": (
                "WITH pay AS (SELECT order_id, SUM(payment_value) AS pv FROM order_payments GROUP BY order_id) "
                "SELECT strftime(o.order_purchase_timestamp, '%Y-%m') AS order_month, SUM(p.pv) AS payment_value "
                "FROM orders o JOIN customers c ON o.customer_id = c.customer_id "
                "JOIN pay p ON o.order_id = p.order_id "
                "WHERE o.order_status = 'delivered' AND c.customer_state <> 'SP' "
                "AND o.order_purchase_timestamp >= TIMESTAMP '2017-10-01' AND o.order_purchase_timestamp < TIMESTAMP '2018-01-01' "
                "GROUP BY order_month ORDER BY order_month ASC"
            ),
            "reason": "Monthly breakdown for 2017 Q4 non-SP delivered orders.",
        },
        {
            "answer": "2017年Q4非SP州各月支付金额：10月=250，11月=350，12月=1000。",
            "key_values": {"row_count": 3, "dec": 1000.0},
            "limitations": [],
        },
        # --- Turn 5: "为什么12月份的金额比较高？" -> EXPLAIN -> explain_verified (queries DB factors) ---
        {
            "intent": "EXPLAIN",
            "referenced_turn_ids": [],
            "standalone_question": "分解2017年Q4非SP州各月订单量与平均每单支付金额，分析12月金额较高的统计因素",
            "inherited_constraints": ["2017-Q4", "已签收订单", "排除SP州"],
            "requires_execution": True,
        },
        {
            "status": "answerable",
            "analysis": "Decompose Q4 monthly payment into order_count and avg_order_payment.",
            "needed_tables": ["orders", "customers", "order_payments"],
            "result_shape": "table",
            "target_columns": ["order_month", "order_count", "avg_order_payment"],
            "metric_ids": [],
            "refusal_reason": "",
        },
        {
            "sql": (
                "WITH pay AS (SELECT order_id, SUM(payment_value) AS pv FROM order_payments GROUP BY order_id) "
                "SELECT strftime(o.order_purchase_timestamp, '%Y-%m') AS order_month, "
                "COUNT(DISTINCT o.order_id) AS order_count, AVG(p.pv) AS avg_order_payment "
                "FROM orders o JOIN customers c ON o.customer_id = c.customer_id "
                "JOIN pay p ON o.order_id = p.order_id "
                "WHERE o.order_status = 'delivered' AND c.customer_state <> 'SP' "
                "AND o.order_purchase_timestamp >= TIMESTAMP '2017-10-01' AND o.order_purchase_timestamp < TIMESTAMP '2018-01-01' "
                "GROUP BY order_month ORDER BY order_month ASC"
            ),
            "reason": "Compare order count and average order payment across Q4 months.",
        },
        {
            "answer": "12月非SP州已签收订单量增至2单（10月和11月各1单），且单均支付额达500（高于10月250和11月350）。",
            "key_values": {"row_count": 3, "dec_orders": 2, "dec_avg": 500.0},
            "limitations": [],
        },
        # --- Turn 6: "你这个数字是怎么计算的？" -> VERIFY -> evidence_reuse from receipt (0 SQL calls) ---
        {
            "intent": "VERIFY",
            "referenced_turn_ids": [],
            "standalone_question": "说明上一轮结果的SQL、数据表、筛选条件与审核回执",
            "requires_execution": False,
        },
        # --- Turn 7: "现在分析2018年的全部订单" -> NEW_TASK -> resets 2017/delivered/non-SP! ---
        {
            "intent": "NEW_TASK",
            "referenced_turn_ids": [],
            "standalone_question": "统计2018年的全部订单总数",
            "added_constraints": ["2018年", "全部状态订单"],
            "requires_execution": True,
            "time_range": "2018",
        },
        {
            "status": "answerable",
            "analysis": "Count all 2018 orders regardless of status or state.",
            "needed_tables": ["orders"],
            "result_shape": "scalar",
            "target_columns": ["order_count"],
            "metric_ids": [],
            "refusal_reason": "",
        },
        {
            "sql": "SELECT COUNT(DISTINCT order_id) AS order_count FROM orders WHERE EXTRACT(YEAR FROM order_purchase_timestamp) = 2018",
            "reason": "Count all 2018 orders without 2017/delivered/SP filters.",
        },
        {
            "answer": "2018年全部订单总数为 3 单。",
            "key_values": {"order_count": 3},
            "limitations": [],
        },
    ]

    app = create_app(workspaces_dir=tmp_path / "workspaces", llm_client_factory=lambda _t: _QueuedScriptedClient(queue))
    client = TestClient(app)

    # Create conversation
    c_res = client.post("/api/workspaces/mini_ecom/conversations", json={"title": "2017-2018 连续分析"})
    assert c_res.status_code == 200
    conv_id = c_res.json()["conversation"]["conversation_id"]

    # Turn 1: 2017 quarterly delivered payment (real DuckDB numbers: Q1=150, Q2=200, Q3=300, Q4=1600)
    ev1, t1, _ = _post_sse_turn(client, "mini_ecom", conv_id, {"question": "统计2017年各季度已签收订单的支付金额", "n_samples": 1})
    assert "progress" in ev1 and "result" in ev1
    assert t1["decision"] == GREEN
    assert t1["result"]["rows"] == [["2017-Q1", 150.0], ["2017-Q2", 200.0], ["2017-Q3", 300.0], ["2017-Q4", 1600.0]]

    # Turn 2: "哪个季度最高？" -> deterministic evidence_reuse without SQL re-execution!
    _, t2, _ = _post_sse_turn(client, "mini_ecom", conv_id, {"question": "哪个季度最高？", "n_samples": 1})
    assert t2["execution_path"] == "evidence_reuse"
    assert t2["run_id"] is None
    assert t2["decision"] == GREEN
    assert "2017-Q4" in t2["answer"]["answer"] and "1600" in t2["answer"]["answer"]

    # Turn 3: "排除SP州之后重新计算" -> Q1 (SP) disappears; Q2=200, Q3=300, Q4=1600
    _, t3, _ = _post_sse_turn(client, "mini_ecom", conv_id, {"question": "排除SP州之后重新计算", "n_samples": 1})
    assert t3["execution_path"] == "recompute"
    assert t3["decision"] == GREEN
    assert t3["result"]["rows"] == [["2017-Q2", 200.0], ["2017-Q3", 300.0], ["2017-Q4", 1600.0]]
    assert "排除SP州" in t3["context_diff"]["added"]

    # Turn 4: "把第四季度按照月份拆开" -> 2017-10=250, 2017-11=350, 2017-12=1000
    _, t4, _ = _post_sse_turn(client, "mini_ecom", conv_id, {"question": "把第四季度按照月份拆开", "n_samples": 1})
    assert t4["intent_route"]["intent"] == "DRILL_DOWN"
    assert t4["result"]["rows"] == [["2017-10", 250.0], ["2017-11", 350.0], ["2017-12", 1000.0]]

    # Turn 5: "为什么12月份的金额比较高？" -> explain_verified with non-causation statistical caveat
    _, t5, _ = _post_sse_turn(client, "mini_ecom", conv_id, {"question": "为什么12月份的金额比较高？", "n_samples": 1})
    assert t5["execution_path"] == "explain_verified"
    assert t5["decision"] == GREEN
    assert any("不构成因果关系证明" in lim for lim in t5["answer"]["limitations"])

    # Turn 6: "你这个数字是怎么计算的？" -> VERIFY from receipt, 0 SQL re-executions
    _, t6, _ = _post_sse_turn(client, "mini_ecom", conv_id, {"question": "你这个数字是怎么计算的？", "n_samples": 1})
    assert t6["execution_path"] == "evidence_reuse"
    assert t6["run_id"] is None
    assert "orders" in t6["answer"]["answer"]

    # Turn 7: "现在分析2018年的全部订单" -> NEW_TASK resets old filters -> exact 3 orders (including canceled + SP)
    _, t7, conv_final = _post_sse_turn(client, "mini_ecom", conv_id, {"question": "现在分析2018年的全部订单", "n_samples": 1})
    assert t7["intent_route"]["intent"] == "NEW_TASK"
    assert t7["decision"] == GREEN
    assert t7["answer"]["key_values"]["order_count"] == 3
    assert "排除SP州" not in t7["context_after"]["filters"]
    assert len(conv_final["turns"]) == 7

    # Verify conversation persists and reloads via GET
    got = client.get(f"/api/workspaces/mini_ecom/conversations/{conv_id}")
    assert got.status_code == 200
    assert len(got.json()["conversation"]["turns"]) == 7

    # Verify out-of-coverage refusal works cleanly inside a conversation (RED)
    queue.append(
        {
            "intent": "NEW_TASK",
            "standalone_question": "统计 2025-01-01 到 2025-12-31 的订单量",
            "requires_execution": True,
        }
    )
    _, t8, _ = _post_sse_turn(
        client, "mini_ecom", conv_id, {"question": "统计 2025-01-01 到 2025-12-31 的订单量", "n_samples": 1}
    )
    assert t8["decision"] == RED
    assert t8["receipt"]["confidence"]["gap_evidence"]["kind"] == "outside_coverage"
