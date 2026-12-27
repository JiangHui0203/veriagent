"""Unit tests for VeriAgent multi-turn conversation models, store, router, resolver, and memory."""

from __future__ import annotations

import threading
from pathlib import Path
from typing import Any

import pytest

from veriagent.data_agent.conversation import (
    AnalysisContext,
    ConversationEngine,
    ConversationStore,
    IntentRoute,
    TurnRecord,
    build_tiered_memory,
    enforce_execution_policy,
    resolve_context,
    select_base_context,
)
from veriagent.data_agent.harness.routing import GREEN, RED, YELLOW
from veriagent.data_agent.llm.schemas import LLMGenerationResult
from veriagent.data_agent.workspace import WorkspaceManager


def _make_workspace(tmp_path: Path, ws_id: str, csv_body: str):
    raw = tmp_path / f"{ws_id}.csv"
    raw.write_text(csv_body, encoding="utf-8")
    manager = WorkspaceManager(root_dir=tmp_path / "workspaces")
    ws, _ = manager.create_from_files(ws_id, [raw], name=ws_id)
    return manager, ws


def test_context_inheritance_update_removal_and_new_task_reset():
    base = AnalysisContext(
        original_question="统计2017年各季度已签收订单的支付金额",
        standalone_question="统计2017年各季度已签收订单的支付金额",
        topic="2017季度支付金额",
        metric_ids=["payment_value"],
        time_range="2017",
        filters=["order_status = 'delivered'"],
        granularity="quarter",
        confirmed_constraints=["2017年", "已签收订单", "按季度"],
    )

    # REFINE: add exclusion filter
    refine_route = IntentRoute(
        intent="REFINE",
        referenced_turn_ids=["turn_001"],
        standalone_question="统计2017年非SP州已签收订单的各季度支付金额",
        inherited_constraints=["2017年", "已签收订单", "按季度"],
        added_constraints=["排除SP州"],
        requires_execution=True,
    )
    ctx2, diff2, q2 = resolve_context(base, refine_route, "排除SP州", data_fingerprint="d1", metric_fingerprint="m1")
    assert "排除SP州" in ctx2.filters
    assert "order_status = 'delivered'" in ctx2.filters
    assert ctx2.time_range == "2017"
    assert ctx2.granularity == "quarter"
    assert diff2["added"] == ["排除SP州"]
    assert "非SP州" in q2

    # REFINE: remove exclusion filter
    remove_route = IntentRoute(
        intent="REFINE",
        referenced_turn_ids=["turn_002"],
        standalone_question="统计2017年全部州已签收订单的各季度支付金额",
        removed_constraints=["排除SP州"],
        requires_execution=True,
    )
    ctx3, diff3, _ = resolve_context(ctx2, remove_route, "去掉排除SP州", data_fingerprint="d1", metric_fingerprint="m1")
    assert "排除SP州" not in ctx3.filters
    assert diff3["removed"] == ["排除SP州"]

    # NEW_TASK: must reset old time_range, filters, granularity
    new_route = IntentRoute(
        intent="NEW_TASK",
        standalone_question="统计2018年全部订单数",
        time_range="2018",
        added_constraints=["2018年"],
        requires_execution=True,
    )
    ctx4, diff4, _ = resolve_context(ctx2, new_route, "分析2018年全部订单", data_fingerprint="d1", metric_fingerprint="m1")
    assert ctx4.time_range == "2018"
    assert "order_status = 'delivered'" not in ctx4.filters
    assert "排除SP州" not in ctx4.filters
    assert ctx4.granularity == ""
    assert diff4["inherited"] == []


def test_execution_policy_guards_bypass_yellow_red_stale_and_ambiguity():
    ctx = AnalysisContext(
        standalone_question="2017年已签收非SP州季度支付金额",
        metric_ids=["payment_value"],
        filters=["order_status = 'delivered'", "customer_state != 'SP'"],
        confirmed_constraints=["2017年", "已签收", "排除SP州"],
    )
    green_turn = TurnRecord(
        turn_id="turn_001",
        parent_turn_id=None,
        conversation_id="c1",
        workspace_id="w1",
        created_at="",
        raw_question="q1",
        standalone_question="q1",
        referenced_turn_ids=[],
        intent_route={"intent": "NEW_TASK"},
        context_before={},
        context_after=ctx.to_dict(),
        context_diff={},
        execution_path="recompute",
        run_id="r1",
        decision=GREEN,
        answer={"answer": "ok"},
        result={"columns": ["quarter", "payment"], "rows": [["Q1", 100], ["Q2", 200]], "truncated": False},
        receipt={"reproduce": {"sql": "SELECT 1"}},
    )

    # 1. Model cannot bypass SQL on REFINE by setting requires_execution=False
    bad_refine = IntentRoute(intent="REFINE", standalone_question="排除RJ州", requires_execution=False)
    enforced, path = enforce_execution_policy("排除RJ州", bad_refine, ctx, green_turn)
    assert enforced.requires_execution is True
    assert path == "recompute"

    # 2. Yellow candidate cannot be reused as confirmed fact for "哪个季度最高？"
    yellow_turn = TurnRecord(**{**green_turn.to_dict(), "decision": YELLOW})
    lookup_route = IntentRoute(intent="EXPLAIN", standalone_question="哪个季度最高？", requires_execution=False)
    enforced_y, path_y = enforce_execution_policy("哪个季度最高？", lookup_route, ctx, yellow_turn)
    assert enforced_y.requires_execution is True
    assert path_y == "explain_verified"

    # 3. Stale data fingerprint forces recompute even on a previously GREEN turn
    enforced_s, path_s = enforce_execution_policy("哪个季度最高？", lookup_route, ctx, green_turn, is_stale=True)
    assert enforced_s.requires_execution is True
    assert path_s == "explain_verified"

    # 4. Truncated result cannot be used for deterministic lookup
    trunc_turn = TurnRecord(
        **{
            **green_turn.to_dict(),
            "result": {"columns": ["quarter", "payment"], "rows": [["Q1", 100]], "truncated": True},
        }
    )
    enforced_t, _ = enforce_execution_policy("哪个季度最高？", lookup_route, ctx, trunc_turn)
    assert enforced_t.requires_execution is True

    # 5. Bare ambiguous removal triggers CLARIFY
    ambig_route = IntentRoute(intent="REFINE", standalone_question="把这个去掉", requires_execution=True)
    enforced_a, path_a = enforce_execution_policy("把这个去掉", ambig_route, ctx, green_turn)
    assert enforced_a.intent == "CLARIFY"
    assert path_a == "clarify"
    assert enforced_a.clarification_question


def test_store_persistence_workspace_isolation_and_tiered_memory_budget(tmp_path: Path):
    manager, ws_a = _make_workspace(tmp_path, "ws_a", "id,val\n1,10\n2,20\n")
    _, ws_b = _make_workspace(tmp_path, "ws_b", "id,val\n1,99\n")

    store = ConversationStore(manager)
    conv = store.create(ws_a, title="Workspace A Analysis")
    assert conv.workspace_id == "ws_a"

    # Cross-workspace isolation: ws_b cannot access ws_a's conversation
    with pytest.raises(KeyError):
        store.get(ws_b, conv.conversation_id)

    # Reload via a brand new store instance (simulates server restart)
    reloaded_store = ConversationStore(manager)
    reloaded = reloaded_store.get(ws_a, conv.conversation_id)
    assert reloaded.conversation_id == conv.conversation_id
    assert reloaded.title == "Workspace A Analysis"

    # Add 10 turns and verify token budget trims oldest turns cleanly
    for i in range(1, 11):
        reloaded.turns.append(
            TurnRecord(
                turn_id=f"turn_{i:03d}",
                parent_turn_id=f"turn_{i-1:03d}" if i > 1 else None,
                conversation_id=reloaded.conversation_id,
                workspace_id="ws_a",
                created_at="",
                raw_question=f"Question {i} " + ("x" * 120),
                standalone_question=f"Standalone {i} " + ("y" * 120),
                referenced_turn_ids=[],
                intent_route={"intent": "REFINE"},
                context_before={},
                context_after=AnalysisContext(topic=f"topic_{i}", filters=[f"f_{i}"]).to_dict(),
                context_diff={},
                execution_path="recompute",
                run_id=f"run_{i}",
                decision=GREEN,
                answer={"answer": f"ans {i}"},
                result={"columns": ["v"], "rows": [[i]], "truncated": False},
                receipt=None,
            )
        )
    mem = build_tiered_memory(reloaded, max_recent_turns=8, max_context_tokens=900)
    assert len(mem["recent_turns"]) < 8
    assert mem["trimmed_turn_count"] > 0

    # Explicit historical turn selection picks turn_003 instead of latest turn_010
    ctx_ref, ref_t = select_base_context(reloaded, [], explicit_reference_turn_id="turn_003")
    assert ref_t is not None and ref_t.turn_id == "turn_003"
    assert ctx_ref.topic == "topic_3"


def test_idempotent_duplicate_submit_and_concurrency(tmp_path: Path):
    manager, ws = _make_workspace(tmp_path, "ws_conc", "id,amount\n1,100\n2,200\n")
    store = ConversationStore(manager)
    engine = ConversationEngine(manager, store)
    conv = store.create(ws, title="Concurrency Test")

    class _FakeClient:
        def generate_json(self, messages, schema, max_attempts=1):
            name = schema.__name__
            if name == "GenericAnalysis":
                data = {
                    "status": "answerable",
                    "analysis": "Sum amount",
                    "needed_tables": ["ws_conc"],
                    "result_shape": "scalar",
                    "target_columns": ["total_amount"],
                    "metric_ids": [],
                    "refusal_reason": "",
                }
            elif name == "SQLGeneration":
                data = {"sql": "SELECT SUM(amount) AS total_amount FROM ws_conc", "reason": "sum"}
            else:
                data = {"answer": "Total is 300.", "key_values": {"total_amount": 300}, "limitations": []}
            return LLMGenerationResult(ok=True, data=schema.from_dict(data).to_dict(), prompt_tokens=50, completion_tokens=20)

    results: list[TurnRecord] = []

    def worker():
        t = engine.submit_turn(
            ws,
            conv.conversation_id,
            "统计总金额",
            lambda _t: _FakeClient(),
            n_samples=1,
            client_turn_id="dedup-key-001",
        )
        results.append(t)

    threads = [threading.Thread(target=worker) for _ in range(3)]
    for th in threads:
        th.start()
    for th in threads:
        th.join()

    assert len(results) == 3
    assert len({r.turn_id for r in results}) == 1
    assert len(store.get(ws, conv.conversation_id).turns) == 1


def test_multi_turn_benchmark_catalog_and_scorer():
    from veriagent.evaluation.multi_turn_benchmark import score_multi_turn_runs
    from veriagent.evaluation.multi_turn_tasks import MULTI_TURN_BENCHMARK

    assert len(MULTI_TURN_BENCHMARK) == 12
    for dialog in MULTI_TURN_BENCHMARK:
        assert 3 <= len(dialog["turns"]) <= 5

    # Verify scorer math against a synthetic perfect run of MT01.
    mt01 = MULTI_TURN_BENCHMARK[0]
    perfect = {
        "dialog_id": "MT01",
        "turns": [
            {
                "intent_route": {"intent": t["expected_intent"]},
                "context_diff": {
                    "inherited": t["expected_inherited"],
                    "added": t["expected_added"],
                    "updated": t["expected_updated"],
                    "removed": t["expected_removed"],
                },
                "decision": t["expected_outcome"],
                "run_id": "run_1" if t["expected_requires_execution"] else None,
                "execution_path": "recompute" if t["expected_requires_execution"] else "evidence_reuse",
                "receipt": {"reproduce": {"sql": "SELECT 1"}},
                "trace": {"prompt_tokens": 100, "completion_tokens": 50, "elapsed_ms": 200.0},
            }
            for t in mt01["turns"]
        ],
    }
    metrics = score_multi_turn_runs([mt01], [perfect])
    assert metrics["intent_accuracy"] == 1.0
    assert metrics["turn_e2e_pass_rate"] == 1.0
    assert metrics["conversation_all_pass_rate"] == 1.0
    assert metrics["unnecessary_sql_execution_rate"] == 0.0
    assert metrics["ungrounded_history_reuse_rate"] == 0.0


def test_intent_route_coerces_structured_dict_and_nullable_llm_payloads():
    route = IntentRoute.from_dict(
        {
            "intent": "refine",
            "referenced_turn_ids": "turn_001",
            "standalone_question": "统计2017年RJ州已签收订单销售额",
            "inherited_constraints": {"time_range": "2017", "status": "delivered"},
            "added_constraints": [{"field": "customer_state", "value": "RJ"}],
            "updated_constraints": [{"from": "SP", "to": "RJ"}],
            "removed_constraints": None,
            "requires_execution": "true",
            "clarification_question": None,
            "top_k": "5",
        }
    )
    assert route.intent == "REFINE"
    assert route.referenced_turn_ids == ["turn_001"]
    assert "time_range: 2017" in route.inherited_constraints
    assert "customer_state = RJ" in route.added_constraints
    assert "SP -> RJ" in route.updated_constraints
    assert route.requires_execution is True
    assert route.clarification_question == ""
    assert route.top_k == 5
