"""Portable fixture and offline schema recovery demonstration (no model claims)."""

from __future__ import annotations

import argparse
import json
from pathlib import Path

import duckdb

from .llm import LLMClient, LLMConfig
from .runner.minimal_runner import DataAgentRunner
from .tools.registry import create_registry
from .trace import load_trace


def build_fixture(path: Path) -> Path:
    path = Path(path)
    if path.exists():
        raise FileExistsError(path)
    path.parent.mkdir(parents=True, exist_ok=True)
    with duckdb.connect(str(path)) as con:
        con.execute("CREATE TABLE customers(customer_id VARCHAR, customer_unique_id VARCHAR, customer_state VARCHAR)")
        con.execute("INSERT INTO customers VALUES ('c1','u1','SP'),('c2','u1','SP'),('c3','u2','MG'),('c4','u3','RJ')")
        con.execute("CREATE TABLE orders(order_id VARCHAR, customer_id VARCHAR, order_status VARCHAR, order_purchase_timestamp TIMESTAMP, order_approved_at TIMESTAMP, order_delivered_customer_date TIMESTAMP)")
        con.execute("INSERT INTO orders VALUES ('o1','c1','delivered','2018-01-02','2018-01-03','2018-02-02'),('o2','c2','delivered','2018-01-20','2018-01-21','2018-01-25'),('o3','c3','canceled','2018-01-30','2018-02-01',NULL),('o4','c4','delivered','2018-02-01','2018-02-02','2018-02-08')")
        con.execute("CREATE TABLE order_payments(order_id VARCHAR, payment_value DECIMAL(18,2), payment_type VARCHAR, payment_installments INTEGER)")
        con.execute("INSERT INTO order_payments VALUES ('o1',10,'voucher',1),('o1',20,'credit_card',3),('o2',40,'credit_card',6),('o3',50,'boleto',1),('o4',60,'credit_card',2)")
        con.execute("CREATE TABLE order_items(order_id VARCHAR, order_item_id INTEGER, product_id VARCHAR, price DECIMAL(18,2), freight_value DECIMAL(18,2))")
        con.execute("INSERT INTO order_items VALUES ('o1',1,'p1',10,2),('o1',2,'p2',15,3),('o2',1,'p1',35,5),('o3',1,'p2',45,5),('o4',1,'p1',55,5)")
        con.execute("CREATE TABLE products(product_id VARCHAR, product_category_name VARCHAR)")
        con.execute("INSERT INTO products VALUES ('p1','a'),('p2','b')")
        con.execute("CREATE TABLE category_translation(product_category_name VARCHAR, product_category_name_english VARCHAR)")
        con.execute("INSERT INTO category_translation VALUES ('a','A'),('b','B')")
    return path


def scripted_client(responses, *, model="offline-scripted", calls=None):
    queue = iter(responses)
    def transport(url, payload, headers, timeout):
        if calls is not None:
            calls.append(payload)
        value = next(queue)
        if isinstance(value, Exception):
            raise value
        return {"model": model, "choices": [{"message": {"content": value if isinstance(value, str) else json.dumps(value)}}]}
    return LLMClient(LLMConfig("http://localhost:1/v1", "EMPTY", model), transport)


def run_demo(output: Path) -> dict:
    output.mkdir(parents=True, exist_ok=False)
    database = build_fixture(output / "fixture.duckdb")
    results = []
    for name, policy, initial, repaired, expected in (
        ("normal", "off", "orders", None, "SUCCESS"),
        ("generic", "generic_retry", "payments", "orders", "SUCCESS"),
        ("diagnostic", "diagnostic_repair", "payments", "orders", "SUCCESS"),
        ("exhausted", "diagnostic_repair", "payments", "payments", "FAILED"),
        ("data_gap", "diagnostic_repair", "payments", None, "STOP_WITH_DATA_GAP"),
    ):
        question = "统计所有订单状态的订单数。" if name != "data_gap" else "净收入是多少？"
        replies = [{"analysis": "Select the metric.", "metrics": ["order_count"], "needed_tables": [initial]}]
        if repaired is not None:
            replies.append({"needed_tables": [repaired], "reason": "Select a physical table."})
        if expected == "SUCCESS":
            replies.extend([{"sql": "SELECT COUNT(DISTINCT order_id) AS order_count FROM orders", "reason": "Count orders."},
                            {"answer": "4 orders", "key_values": {"order_count": 4}, "limitations": []}])
        result = DataAgentRunner(llm_client=scripted_client(replies), tool_registry=create_registry(database),
            trace_root=output / "traces", recovery_policy=policy).run(run_id=name, task_id=name, question=question)
        events = load_trace(result.trace_path)
        assert result.status == expected, (name, result.status)
        results.append({"case": name, "status": result.status, "expected": expected,
            "model_requests": sum(e.data["attempts"] for e in events if e.event_type == "llm_request_completed"),
            "trace": str(result.trace_path)})
    report = {"kind": "scripted_implementation_demo", "real_model_evidence": False, "cases": results}
    (output / "demo_report.json").write_text(json.dumps(report, indent=2) + "\n")
    return report


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--output", type=Path, required=True)
    args = parser.parse_args()
    print(json.dumps(run_demo(args.output), indent=2))


if __name__ == "__main__":
    main()
