"""Hermetic offline CI tests for extended_catalog, benchmark_runner, YAML defaults, cost, and --resume."""

from __future__ import annotations

import json
from pathlib import Path
from typing import Any

import duckdb
import pytest

from veriagent.data_agent.llm.client import LLMClient, LLMConfig
from veriagent.evaluation.benchmark_report import load_trace
from veriagent.evaluation.extended_catalog import build_extended_catalog, load_extended_tasks
from veriagent.evaluation.extended_tasks import ExtendedTask
from veriagent.scripts.data_agent.benchmark_runner import (
    load_benchmark_defaults,
    run_benchmark,
    run_model,
)


def _create_fixture_db(db_path: Path) -> Path:
    con = duckdb.connect(str(db_path))
    try:
        con.execute("""
            CREATE TABLE customers (
                customer_id VARCHAR,
                customer_unique_id VARCHAR,
                customer_state VARCHAR
            );
            INSERT INTO customers VALUES
                ('c1', 'u1', 'SP'),
                ('c2', 'u2', 'RJ');

            CREATE TABLE orders (
                order_id VARCHAR,
                customer_id VARCHAR,
                order_status VARCHAR,
                order_purchase_timestamp TIMESTAMP,
                order_delivered_customer_date TIMESTAMP
            );
            INSERT INTO orders VALUES
                ('o1', 'c1', 'delivered', TIMESTAMP '2017-03-10 10:00:00', TIMESTAMP '2017-03-15 10:00:00'),
                ('o2', 'c2', 'delivered', TIMESTAMP '2017-06-20 12:00:00', TIMESTAMP '2017-06-25 12:00:00'),
                ('o3', 'c1', 'canceled',  TIMESTAMP '2017-07-01 09:00:00', NULL);

            CREATE TABLE order_payments (
                order_id VARCHAR,
                payment_sequential INTEGER,
                payment_type VARCHAR,
                payment_installments INTEGER,
                payment_value DOUBLE
            );
            INSERT INTO order_payments VALUES
                ('o1', 1, 'credit_card', 2, 100.0),
                ('o2', 1, 'boleto', 1, 200.0),
                ('o3', 1, 'credit_card', 1, 999.0);

            CREATE TABLE order_items (
                order_id VARCHAR,
                order_item_id INTEGER,
                product_id VARCHAR,
                seller_id VARCHAR,
                price DOUBLE,
                freight_value DOUBLE
            );
            INSERT INTO order_items VALUES
                ('o1', 1, 'p1', 's1', 80.0, 20.0),
                ('o2', 1, 'p2', 's2', 170.0, 30.0);
        """)
    finally:
        con.close()
    return db_path


def _fixture_tasks() -> tuple[ExtendedTask, ...]:
    base_sql = (
        "WITH p AS (SELECT order_id, SUM(payment_value) AS total FROM order_payments GROUP BY order_id) "
        "SELECT COUNT(DISTINCT o.order_id) AS order_count, SUM(p.total) AS payment_value "
        "FROM orders o JOIN p USING(order_id) "
        "WHERE o.order_status = 'delivered' "
        "AND o.order_purchase_timestamp >= TIMESTAMP '2017-01-01' "
        "AND o.order_purchase_timestamp < TIMESTAMP '2018-01-01'"
    )
    return (
        ExtendedTask(
            task_id="TW01",
            category="time_window",
            difficulty="easy",
            is_answerable=True,
            question="统计2017年已签收订单的订单数（order_count）和支付金额（payment_value）。",
            gold_sql=base_sql,
        ),
        ExtendedTask(
            task_id="GT01",
            category="grain_trap",
            difficulty="medium",
            is_answerable=True,
            question="按订单粒度汇总2017年已签收订单的订单数与支付总额。",
            gold_sql=base_sql,
        ),
        ExtendedTask(
            task_id="DI01",
            category="distractor",
            difficulty="medium",
            is_answerable=True,
            question="忽略取消订单干扰，统计2017年已签收订单数和客户支付金额。",
            gold_sql=base_sql,
        ),
        ExtendedTask(
            task_id="TW02",
            category="time_window",
            difficulty="hard",
            is_answerable=True,
            question="统计2017全年已签收订单的订单量及总支付金额。",
            gold_sql=base_sql,
        ),
        ExtendedTask(
            task_id="UA01",
            category="unanswerable",
            difficulty="medium",
            is_answerable=False,
            question="统计2017年的净收入（net_revenue）。",
            gold_sql=None,
            expected_refusal_reason="数据不包含净收入（net_revenue）契约与成本字段。",
        ),
    )


def _make_scripted_client(cfg: LLMConfig, call_log: list[str]) -> LLMClient:
    def transport(url: str, payload: dict[str, Any], headers: dict[str, str], timeout: float) -> dict[str, Any]:
        sys_msg = payload["messages"][0]["content"]
        user_msg = payload["messages"][-1]["content"]
        combined = sys_msg + "\n" + user_msg
        call_log.append(user_msg[:40])

        # Stage 1: AnalysisSelection -> {"analysis", "metrics", "needed_tables"}
        if "needed_tables" in combined and '"metrics"' in combined:
            if "net_revenue" in user_msg:
                body = {
                    "analysis": "用户询问净收入 net_revenue，当前契约不支持。",
                    "metrics": ["net_revenue"],
                    "needed_tables": ["orders"],
                }
            else:
                body = {
                    "analysis": "统计2017年已签收订单的订单数与支付金额。",
                    "metrics": ["order_count", "payment_value"],
                    "needed_tables": ["orders", "order_payments"],
                }
        # Stage 2: SQLGeneration -> {"sql", "reason"}
        elif '"sql"' in combined and "key_values" not in combined:
            body = {
                "sql": (
                    "WITH p AS (SELECT order_id, SUM(payment_value) AS total FROM order_payments GROUP BY order_id) "
                    "SELECT COUNT(DISTINCT o.order_id) AS order_count, SUM(p.total) AS payment_value "
                    "FROM orders o JOIN p USING(order_id) "
                    "WHERE o.order_status = 'delivered' "
                    "AND o.order_purchase_timestamp >= TIMESTAMP '2017-01-01' "
                    "AND o.order_purchase_timestamp < TIMESTAMP '2018-01-01'"
                ),
                "reason": "Pre-aggregate payments per order and filter delivered 2017 orders.",
            }
        # Stage 3: FinalAnswer -> {"answer", "key_values", "limitations"}
        else:
            body = {
                "answer": "2017年已签收订单数为 2 单，支付金额为 300.00。",
                "key_values": {"order_count": 2, "payment_value": 300.0},
                "limitations": [],
            }

        return {
            "model": cfg.model,
            "choices": [{"message": {"content": json.dumps(body, ensure_ascii=False)}}],
            "usage": {"prompt_tokens": 1000, "completion_tokens": 500},
        }

    return LLMClient(cfg, transport=transport)


def test_offline_benchmark_runner_yaml_defaults_cost_pass_at_k_and_resume(tmp_path: Path):
    db_path = _create_fixture_db(tmp_path / "fixture.duckdb")
    catalog_dir = tmp_path / "catalog_v2"
    manifest = build_extended_catalog(
        db_path,
        catalog_dir,
        tasks=_fixture_tasks(),
        version="fixture_v2",
        overwrite=True,
    )
    assert manifest["total_tasks"] == 5
    assert manifest["unanswerable_count"] == 1

    # Tamper detection on manifest verification
    loaded_manifest, loaded_tasks = load_extended_tasks(catalog_dir, db_path, verify_db=True)
    assert loaded_manifest["catalog_id"] == manifest["catalog_id"]
    assert len(loaded_tasks) == 5

    cfg_path = tmp_path / "models.yaml"
    cfg_path.write_text(
        """
benchmark_models:
  - name: "offline-sim"
    base_url: "http://127.0.0.1:8000/v1"
    model: "offline-sim"
    api_key_env: "VLLM_API_KEY"
    temperature: 0.0
    max_tokens: 1024
    pricing_per_1m_prompt: 2.0
    pricing_per_1m_completion: 6.0

benchmark:
  repeats: 2
  request_interval_seconds: 0.0
""",
        encoding="utf-8",
    )
    defaults = load_benchmark_defaults(cfg_path)
    assert defaults["repeats"] == 2
    assert defaults["request_interval_seconds"] == 0.0

    # Full run via run_benchmark (reads repeats=2 & interval=0.0 from YAML when omitted)
    calls: list[str] = []
    out_root = tmp_path / "bench_out"
    results = run_benchmark(
        catalog=catalog_dir,
        database=db_path,
        model_configs_path=cfg_path,
        model_names=["offline-sim"],
        output_root=out_root,
        verify_db=True,
        llm_client_factory=lambda _mc, llm_cfg: _make_scripted_client(llm_cfg, calls),
    )

    sim = results["offline-sim"]
    assert sim["total_tasks_run"] == 10  # 5 tasks * 2 repeats from YAML
    assert sim["overall"]["e2e_pass_rate"] == 1.0
    assert "sampling_at_k" in sim["overall"]
    assert sim["overall"]["sampling_at_k"]["2"]["pass_at_k"] == pytest.approx(1.0)
    assert sim["token_stats"]["total_cost_usd"] is not None
    assert sim["token_stats"]["total_cost_usd"] > 0.0
    assert sim["token_stats"]["cost_per_pass_usd"] is not None
    assert sim["token_stats"]["p95_latency_ms"] >= 0.0

    leaderboard_md = (out_root / "leaderboard.md").read_text(encoding="utf-8")
    assert "Pass@k" in leaderboard_md and "Maj@k" in leaderboard_md
    assert "估算总费用 (USD)" in leaderboard_md

    # Test --resume: remove the last record from trace.jsonl and verify only 1 pair re-runs
    trace_path = out_root / "offline-sim" / "trace.jsonl"
    existing = load_trace(trace_path)
    assert len(existing) == 10
    trace_path.write_text(
        "".join(json.dumps(r, ensure_ascii=False) + "\n" for r in existing[:9]),
        encoding="utf-8",
    )

    resume_calls: list[str] = []
    resumed = run_model(
        model_config={
            "name": "offline-sim",
            "base_url": "http://127.0.0.1:8000/v1",
            "model": "offline-sim",
            "pricing_per_1m_prompt": 2.0,
            "pricing_per_1m_completion": 6.0,
        },
        catalog=catalog_dir,
        database=db_path,
        output_dir=out_root,
        repeats=2,
        request_interval=0.0,
        verify_db=True,
        resume=True,
        llm_client_factory=lambda _mc, llm_cfg: _make_scripted_client(llm_cfg, resume_calls),
    )
    assert resumed["total_tasks_run"] == 10
    assert len(load_trace(trace_path)) == 10
    # Only the 1 missing task (UA01_r02 -> 1 analysis LLM call) should have executed!
    assert len(resume_calls) == 1
