import json
import time
from itertools import combinations

import duckdb
import pytest

from veriagent.data_agent.harness.audit_receipt import build_receipt, render_markdown
from veriagent.data_agent.harness.database import EvidenceDB
from veriagent.data_agent.harness.evaluation import evaluate
from veriagent.data_agent.harness.routing import GREEN, RED, YELLOW, decide
from veriagent.data_agent.harness.runner import run_tasks
from veriagent.data_agent.harness.runtime import (
    BudgetClient, SampleRunner, V3Analysis, completion_budget, conservative_tokens, final_prompt,
)
from veriagent.data_agent.llm.client import LLMConfig


@pytest.fixture
def db(tmp_path):
    path = tmp_path / "fixture.duckdb"
    with duckdb.connect(str(path)) as con:
        con.execute("CREATE TABLE orders AS SELECT 1 AS id, TIMESTAMP '2020-01-02' AS ts")
        con.execute("CREATE TABLE order_payments AS SELECT 1 AS id, 5 AS amount")
        con.execute("CREATE TABLE order_items AS SELECT 1 AS id, 6 AS amount")
    return EvidenceDB(path)


def candidate(i, value, sql=None):
    return {"sample": i, "status": "verified", "repairs": 0, "metric_ids": ["order_count"],
            "result": {"columns": ["order_count"], "rows": [[value]], "returned_rows": 1, "truncated": False},
            "answer": {"order_count": value}, "sql": sql or f"SELECT {value} AS order_count"}


def test_scoped_receipt_and_grain(db):
    query = """WITH unused AS (SELECT * FROM ignored), p(id, n) AS
      (SELECT id, SUM(amount) FROM order_payments GROUP BY id),
      i AS (SELECT id, SUM(amount) AS n FROM order_items GROUP BY id)
      SELECT SUM(CASE WHEN o.ts BETWEEN '2020-01-01' AND '2020-02-01' THEN p.n END) AS a,
      SUM(i.n) FILTER (WHERE '2020-01-01' < o.ts) AS b,
      (SELECT sum(n) FROM p WHERE n > 1) AS c
      FROM orders o JOIN p ON p.id=o.id JOIN i ON i.id=o.id WHERE o.ts < '2021-01-01'"""
    c = {**candidate(1, 0), "sql": query, "result": db.execute(query)}
    receipt = build_receipt(c, db, decision=GREEN, votes=4, total=5)
    scope = receipt["scope"]
    assert set(scope["tables"]) == {"order_payments", "order_items", "orders"}
    conditions = scope["conditions"]
    assert any(v["kind"] == "全局 WHERE" and v["scope"] == "主查询" for v in conditions)
    assert any("指标 c" in v["scope"] and v["kind"] == "查询块 WHERE" for v in conditions)
    assert {(r["kind"], r["scope"], tuple(i["op"] for i in r["time_bounds"]["o.ts"]))
            for r in conditions if r["time_bounds"]} == {
                ("CASE/IF", "主查询 / 指标 a", (">=", "<=")),
                ("FILTER", "主查询 / 指标 b", (">",)), ("全局 WHERE", "主查询", ("<",))}
    assert scope["join_grain"][-1]["assessment"] == "全部明细输入已按关联键预聚合"
    assert receipt["cardinality"]["main_rows"] == 1
    assert all(p.get("rows") == 1 for p in receipt["cardinality"]["probes"])
    assert receipt["reproduce"]["coverage"]["orders.ts"][0].startswith("2020-01-02")
    assert "一致票 4/5" in render_markdown(receipt)


def test_gap_error_probe_and_wrong_group_key(db):
    sql = """WITH p AS (SELECT id, amount, COUNT(*) n FROM order_payments GROUP BY id, amount)
             SELECT COUNT(*) AS order_count FROM p JOIN order_items i ON p.id=i.id"""
    c = {**candidate(1, 1), "sql": sql}
    receipt = build_receipt(c, db, decision=GREEN, votes=1, total=1)
    shape, = receipt["scope"]["join_grain"]
    assert shape["joins"][0]["grouped_on_join_key"] == []
    assert "未证明" in shape["assessment"]
    for query in ("DELETE FROM orders", "select 1; select 2", "select * from read_csv('/tmp/nonexistent')"):
        with pytest.raises((ValueError, duckdb.Error)):
            db.execute(query)
    slow = EvidenceDB(db.path, timeout=0.10)
    start = time.monotonic()
    with pytest.raises(TimeoutError):
        slow.execute("select sum(sin(i)) from range(10000000000) t(i)")
    assert time.monotonic() - start < 2
    # A cancelled query cannot poison the next connection.
    assert db.execute("select count(*) from orders")["rows"] == [[1]]


def test_dynamic_budget_and_bounded_preview():
    request = [{"role": "user", "content": "订单"}]
    assert completion_budget(request, lambda _: 8000) == 160
    assert completion_budget(request, lambda _: 20) == 2048
    with pytest.raises(ValueError):
        completion_budget(request, lambda _: 8192)
    result = {"columns": ["x"], "rows": [["订单" * 5000]] * 200, "returned_rows": 200}
    prompt = final_prompt("q", [], result, ["x"], conservative_tokens)
    preview = json.loads(prompt[-1]["content"])["sql_result"]
    assert preview["returned_rows"] == 200 and preview["truncated"] and not preview["rows"]
    assert len(result["rows"]) == 200 and completion_budget(prompt, conservative_tokens) > 0
    with pytest.raises(ValueError):
        V3Analysis.from_dict(dict(analysis="q", metrics=["order_count"], needed_tables=[], target_columns=["x", "X"]))


def test_binder_repair_twice_and_derived_final_contract(db):
    bodies = []
    schema = {"analysis": "two periods", "metrics": ["order_count"], "needed_tables": ["orders"],
              "target_columns": ["count_before", "count_change"]}
    prefix = "WITH t(valid) AS (SELECT id FROM orders) SELECT "
    responses = [schema, {"sql": prefix + "missing FROM t", "reason": ""},
                 {"sql": prefix + "second_missing FROM t", "reason": ""},
                 {"sql": prefix + "valid AS count_before, 0 AS count_change FROM t", "reason": ""},
                 {"answer": "OK", "key_values": {"count_before": 1, "count_change": 0}}]

    def transport(url, payload, headers, timeout):
        bodies.append(json.loads(payload["messages"][-1]["content"]))
        assert payload["temperature"] == 0.6 and 0 < payload["max_tokens"] <= 2048
        return {"choices": [{"message": {"content": json.dumps(responses.pop(0))}}]}

    client = BudgetClient(LLMConfig("http://localhost/v1", "", "test", temperature=0.6), transport=transport)
    result = SampleRunner(db, client).sample("compare periods", 1)
    assert result["status"] == "verified" and result["repairs"] == 2 and len(result["attempts"]) == 3
    assert result["answer"] == {"count_before": 1, "count_change": 0}
    for prompt in bodies[1:]:
        assert prompt["target_columns"] == schema["target_columns"]
    for i in (2, 3):
        assert bodies[i]["legal_columns"]["ctes"] == {"t": ["valid"]}
        assert "id" in bodies[i]["legal_columns"]["tables"]["orders"]
        assert "Binder Error" in bodies[i]["diagnostic"]
    assert "second_missing" in bodies[3]["previous_sql"] and not responses


def test_sample_runner_gracefully_sanitizes_malformed_sft_target_columns(db):
    """SFT models not trained on target_columns may emit SQL formulas; SampleRunner must fall back cleanly."""
    responses = [
        {
            "analysis": "count orders",
            "metrics": ["order_count"],
            "needed_tables": ["orders"],
            "target_columns": ["period AS 2017_order_count", "(SELECT COUNT(*) FROM orders)"],
        },
        {"sql": "SELECT COUNT(*) AS order_count FROM orders", "reason": "count"},
        {"answer": "1 order", "key_values": {"order_count": 1}},
    ]

    def transport(url, payload, headers, timeout):
        return {"choices": [{"message": {"content": json.dumps(responses.pop(0))}}]}

    client = BudgetClient(LLMConfig("http://localhost/v1", "", "sft-stub", temperature=0.6), transport=transport)
    result = SampleRunner(db, client).sample("How many orders?", 1)
    assert result["status"] == "verified"
    assert result["analysis"]["sanitized_target_columns"] is True
    assert result["target_columns"] == ["order_count"]
    assert result["answer"] == {"order_count": 1}


def test_vote_routing_and_handoff(db):
    a, b = "select 1 as order_count where 1=1", "select 2 as order_count where 1=2 or 1=1"
    samples = [candidate(i + 1, x, a if x == 1 else b) for i, x in enumerate([1, 1.0, 2, 2, 1])]
    route = decide(samples, 4)
    assert route["decision"] == YELLOW and route["top2"] == [1, 3]
    receipt = build_receipt(samples[0], db, decision=YELLOW, votes=3, total=5,
                            alternatives=[samples[0], samples[2]])
    branches = receipt["confidence"]["branches"]
    assert [v["result"]["rows"] for v in branches] == [[[1]], [[2]]]
    assert all(any("WHERE" in x for x in v["distinct_terms"]) for v in branches)
    assert "候选 1 | 候选 3" in render_markdown(receipt)
    assert decide(samples, 3)["decision"] == GREEN
    assert decide(samples[:4], 2)["decision"] == YELLOW
    assert decide(samples[:1], 1)["decision"] == GREEN
    gaps = [{**c, "sql": None, "status": "gap", "result": None, "gap": {"missing": "sales"}} for c in samples]
    assert decide(gaps, 4)["decision"] == RED
    assert decide([gaps[0], samples[1]], 1)["decision"] == YELLOW
    errors = [{**c, "status": "failed", "error": "timeout", "result": None} for c in samples]
    assert decide(errors, 1)["decision"] == YELLOW and decide(errors, 1)["votes"] == 0


def test_offline_thresholds_and_paired_routing():
    records = {key: {"candidates": [candidate(i + 1, x) for i, x in enumerate(values)]}
               for key, values in {"A": [0, 0, 0, 0, 0], "B": [2, 2, 2, 1, 1], "C": [2, 2, 2, 2, 1]}.items()}
    refs = {k: {"is_answerable": True, "gold_result": {"order_count": "0" if k == "A" else "1"}} for k in records}
    baseline = dict.fromkeys(records, False)
    expert = dict.fromkeys(records, True)
    report = evaluate(records, refs, [5, 4, 3], baseline, expert)
    all5, four, three = report["thresholds"]
    assert [r["green"] for r in (all5, four, three)] == [1, 2, 3]
    assert four["selective_accuracy"] == .5 and four["auto_delivery_coverage"] == 2/3
    assert four["silent_failure_rate"] == 1/3 and four["handoff_top2_hit_rate"] == 1
    assert three["handoff_top2_hit_rate"] is None and four["mcnemar_vs_sft_v2"]["fixed"] == 1
    assert report["sampling"][5] == {"pass_at_k": 1, "exec_maj_at_k": 1/3}
    assert report["routing_pareto"][0]["accuracy"] == 1 and report["routing_pareto"][0]["escalations"] == 2
    for k in range(1, 6):
        outcomes = [sum(c["result"]["rows"][0][0] == int(refs[key]["gold_result"]["order_count"]) for c in subset)
                    for key, row in records.items() for subset in combinations(row["candidates"], k)]
        assert report["sampling"][k]["exec_maj_at_k"] == sum(v > k/2 for v in outcomes) / len(outcomes)


def test_resume_and_optional_escalation(tmp_path, db):
    class Sampler:
        def __init__(self):
            self.db = db
            self.calls = []
            self.interrupt = True

        def sample(self, question, i, handoff=None):
            self.calls.append((i, handoff))
            if i == 3 and self.interrupt:
                self.interrupt = False
                raise KeyboardInterrupt
            return candidate(i, i % 2)

    sampler = Sampler()
    run = tmp_path / "run"
    settings = {"n_samples": 5, "threshold": 4, "escalate_model": "expert"}
    tasks = [{"task_id": "one", "question": "q"}]
    with pytest.raises(KeyboardInterrupt):
        run_tasks(run, settings, tasks, sampler)
    run_tasks(run, settings, tasks, sampler, escalate=sampler, resume=True)
    assert [i for i, _ in sampler.calls] == [1, 2, 3, 3, 4, 5, 1]
    assert len(sampler.calls[-1][1]) == 2
    saved = json.loads((run / "tasks/one.json").read_text())
    assert len(saved["candidates"]) == 5 and saved["escalation"]["model"] == "expert"
    assert saved["route"]["decision"] == YELLOW
    assert "候选" in (run / "receipts/one.md").read_text()
    run_tasks(run, settings, tasks, sampler, resume=True)
    assert len(sampler.calls) == 7
    with pytest.raises(ValueError, match="different"):
        run_tasks(run, {**settings, "threshold": 5}, tasks, sampler, resume=True)


def test_analysis_cli_uses_saved_draws_and_legacy_mcnemar(tmp_path):
    from veriagent.evaluation.extended_catalog import _sha256_file
    from veriagent.evaluation.regression_report import compare_runs
    from veriagent.scripts.data_agent.harness_v3 import main

    catalog = tmp_path / "catalog"
    catalog.mkdir()
    q = {"task_id": "one", "question": "count?", "is_answerable": True}
    (catalog / "tasks.jsonl").write_text(json.dumps(q) + "\n")
    ref = {"is_answerable": True, "gold_result": {"order_count": "1"}, "category": "test"}
    (catalog / "references.json").write_text(json.dumps({"one": ref}))
    (catalog / "manifest.json").write_text(json.dumps({"catalog_id": "f", "status": "VALIDATED",
        "tasks_sha256": _sha256_file(catalog / "tasks.jsonl"),
        "references_sha256": _sha256_file(catalog / "references.json")}))
    baseline, expert = tmp_path / "sft", tmp_path / "expert"
    for path, correct in ((baseline, False), (expert, True)):
        path.mkdir()
        (path / "trace.jsonl").write_text(json.dumps({**q, "e2e_pass": correct, "refusal_triggered": False,
            "failure_mode": "correct" if correct else "scope_error", "model": path.name}) + "\n")
    run = tmp_path / "run"
    (run / "tasks").mkdir(parents=True)
    (run / "run.json").write_text(json.dumps({"catalog_id": "f", "n_samples": 5, "model": "v3"}))
    cs = [candidate(i + 1, x) for i, x in enumerate([1, 1, 1, 1, 2])]
    (run / "tasks/one.json").write_text(json.dumps({**q, "candidates": cs}))
    main(["analyze", "--run-dir", str(run), "--catalog", str(catalog), "--sft-trace", str(baseline / "trace.jsonl"),
          "--deepseek-trace", str(expert / "trace.jsonl"), "--thresholds", "5", "4", "3"])
    report = json.loads((run / "evaluation.json").read_text())
    assert "Exec-Maj@k" in (run / "evaluation.md").read_text()
    for summary in report["thresholds"]:
        paired = compare_runs(baseline, run / "thresholds" / f"{summary['threshold']}of5").mcnemar
        for key in ("fixed", "regressed", "p_value", "paired_count"):
            assert paired[key] == summary["mcnemar_vs_sft_v2"][key]


def test_sample_runner_l3_verifier_in_the_loop_self_repair(tmp_path):
    """L3 unfiltered_status_scope_conflict FAIL triggers bounded SQL repair and converges to verified PASS."""
    db_path = tmp_path / "olist_mini.duckdb"
    with duckdb.connect(str(db_path)) as con:
        con.execute("CREATE TABLE orders (order_id VARCHAR, order_status VARCHAR, order_purchase_timestamp TIMESTAMP)")
        con.execute("CREATE TABLE order_payments (order_id VARCHAR, payment_value DOUBLE)")
        con.execute(
            "INSERT INTO orders VALUES "
            "('o1', 'delivered', TIMESTAMP '2017-03-01 10:00:00'), "
            "('o2', 'canceled', TIMESTAMP '2017-03-02 10:00:00')"
        )
        con.execute("INSERT INTO order_payments VALUES ('o1', 100.0), ('o2', 50.0)")
    mini_db = EvidenceDB(db_path)

    bad_sql = (
        "WITH p AS (SELECT order_id, SUM(payment_value) AS pv FROM order_payments GROUP BY order_id) "
        "SELECT COUNT(DISTINCT o.order_id) AS order_count, SUM(p.pv) AS payment_value "
        "FROM orders o LEFT JOIN p ON o.order_id = p.order_id "
        "WHERE o.order_status = 'delivered'"
    )
    fixed_sql = (
        "WITH p AS (SELECT order_id, SUM(payment_value) AS pv FROM order_payments GROUP BY order_id) "
        "SELECT COUNT(DISTINCT o.order_id) AS order_count, "
        "SUM(CASE WHEN o.order_status = 'delivered' THEN p.pv END) AS payment_value "
        "FROM orders o LEFT JOIN p ON o.order_id = p.order_id"
    )
    responses = [
        {"analysis": "mixed scope", "metrics": ["order_count", "payment_value"], "needed_tables": ["orders", "order_payments"]},
        {"sql": bad_sql, "reason": "initial"},
        {"sql": fixed_sql, "reason": "repaired conditional aggregation"},
        {"answer": "2 orders, delivered payment 100.0", "key_values": {"order_count": 2, "payment_value": 100.0}},
    ]
    seen_payloads = []

    def transport(url, payload, headers, timeout):
        seen_payloads.append(json.loads(payload["messages"][-1]["content"]))
        return {"choices": [{"message": {"content": json.dumps(responses.pop(0))}}]}

    client = BudgetClient(LLMConfig("http://localhost/v1", "", "test", temperature=0.0), transport=transport)
    q = "统计 2017 年全部状态订单数以及已签收订单的客户支付金额。"
    out = SampleRunner(mini_db, client, include_target_columns=False, enable_verifier_repair=True).sample(q, 1)
    assert out["status"] == "verified"
    assert out["repairs"] == 1
    assert out["verifier_repair_triggers"] == 1
    assert out["answer"] == {"order_count": 2, "payment_value": 100.0}
    assert "unfiltered_status_scope_conflict" in seen_payloads[2]["diagnostic"]
    assert all(chk["status"] != "FAIL" for chk in out["verification_checks"])


def test_refusal_evidence_contextual_tables_and_bilingual_parens_zero_fp(db):
    from veriagent.data_agent.harness.runtime import refusal_evidence

    # Lowercase explicit table named in question & analysis_text (UA07 / UA11 pattern)
    g1 = refusal_evidence(
        "统计 2017 年在平台注册的卖家数量（使用 sellers 表）。",
        "UNSUPPORTED: count of sellers",
        db,
        analysis_text="This requires the sellers table which does not exist.",
    )
    assert g1 is not None and g1["kind"] == "missing_identifier" and "sellers" in g1["requested"]

    g2 = refusal_evidence(
        "统计 2017 年退款最高的订单（使用 refunds 表或 order_refunds 表）。",
        "UNSUPPORTED: refund amount",
        db,
        analysis_text="Neither refunds nor order_refunds exists in schema.",
    )
    assert g2 is not None and set(g2["requested"]) == {"order_refunds", "refunds"}

    # Bilingual refusal with verbatim Chinese term inside parentheses (UA18 pattern)
    g3 = refusal_evidence(
        "统计 2017 年已签收订单的平均客户评分。",
        "UNSUPPORTED: average customer rating (评分)",
        db,
    )
    assert g3 is not None and g3["kind"] == "missing_metric_contract" and g3["requested"] == "评分"

    # Zero-FP guard: existing table 'orders' or known metric '订单数' MUST NOT produce gap evidence
    assert refusal_evidence("统计 2017 年订单（使用 orders 表）。", "UNSUPPORTED: orders", db, analysis_text="orders table") is None
    assert refusal_evidence("统计 2017 年订单数。", "UNSUPPORTED: count (订单数)", db) is None
