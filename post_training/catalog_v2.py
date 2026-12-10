"""Extend the preserved 300-task catalog and validate the 120-task sampling subset."""

import argparse
import json
import random
import re
from collections import Counter
from datetime import date, timedelta
from decimal import Decimal
from pathlib import Path

from veriagent.data_agent.db import DEFAULT_DATABASE_PATH, PROJECT_DIR, read_only_connection
from veriagent.evaluation.extended_catalog import (
    _sha256_str, _write_json, load_extended_references, load_extended_tasks,
)
from veriagent.post_training.build_dataset import _output_directory
from veriagent.post_training.contamination import ContaminationFilter, load_test_tasks
from veriagent.post_training.synthesis import _gold, write_catalog


PT = PROJECT_DIR / "results/post_training"
QUOTAS = {"detail_preaggregation": 50, "period_comparison": 40, "buyer_order_cte": 30}


def cohort(state, start, end):
    return f"""FROM orders o JOIN customers c ON c.customer_id = o.customer_id
        WHERE c.customer_state = '{state}' AND o.order_status = 'delivered'
          AND o.order_purchase_timestamp >= DATE '{start}' AND o.order_purchase_timestamp < DATE '{end}'"""


def detail(index, state, start, middle, end):
    condition, qualifier = (
        ("i.lines >= 2", "商品明细至少两行"),
        ("p.payments >= 2", "付款记录至少两笔"),
        ("i.products >= 2", "买过至少两种不同商品"),
        ("p.credit > 0 AND i.lines >= 2", "至少一笔信用卡付款且商品明细至少两行"),
        ("p.payments >= 2 AND i.lines >= 2", "付款记录与商品明细均至少两行"),
    )[index % 5]
    measures = [("p.paid", "p.payment_value", "payment_value", "全部实付金额")]
    if index % 3 != 1:
        measures.append(("i.goods", "i.price", "item_revenue", "商品货价"))
    if index % 3 != 0:
        measures.append(("i.freight", "i.freight_value", "freight_value", "运费"))
    desc = "、".join(f"{name}（{alias}）" for _, _, alias, name in measures)
    question = f"核算{state}州买家已签收订单的对账合计。按下单时间取 [{start}, {end})，只纳入{qualifier}的订单。" \
               f"请返回一行，列为{desc}。每笔付款和每行商品各贡献一次，同单多笔付款或多行商品均不得重复累加。"
    prefix = f"""WITH pay AS (SELECT order_id, SUM(payment_value) AS paid, COUNT(*) AS payments,
        COUNT(*) FILTER (WHERE payment_type = 'credit_card') AS credit FROM order_payments GROUP BY order_id),
        items AS (SELECT order_id, SUM(price) AS goods, SUM(freight_value) AS freight, COUNT(*) AS lines,
        COUNT(DISTINCT product_id) AS products FROM order_items GROUP BY order_id),
        cohort AS (SELECT o.order_id {cohort(state, start, end)}),
        eligible AS (SELECT c.order_id FROM cohort c JOIN pay p USING(order_id)
                     JOIN items i USING(order_id) WHERE {condition}) """
    def query(index, left, right):
        sums = ", ".join(f"SUM({m[index]}) AS {m[2]}" for m in measures)
        return prefix + f"SELECT {sums} FROM eligible e JOIN {left} p USING(order_id) JOIN {right} i USING(order_id)"
    return question, query(0, "pay", "items"), query(1, "order_payments", "order_items")


def comparison(index, state, start, middle, end):
    payment = index % 2 == 0
    metric, label = ("payment_value", "所有付款记录的实付金额") if payment else ("order_count", "不同订单数")
    op = (index // 2) % 4
    expressions = (f"b-a AS {metric}_delta", f"b/NULLIF(a,0) AS {metric}_ratio",
                   f"(b-a)/NULLIF(a,0) AS {metric}_growth_rate", f"a AS {metric}_a, b AS {metric}_b")
    wording = (f"B减A的差，列名 {metric}_delta", f"B除以A的比值，列名 {metric}_ratio",
               f"(B减A)除以A的小数增长率，列名 {metric}_growth_rate", f"两期各自的总量，列名 {metric}_a 和 {metric}_b")
    question = f"对{state}州已签收订单按下单时刻分两期，A 为 [{start}, {middle})，B 为 [{middle}, {end})。" \
               f"两期分别计算{label}，最终用一行给出{wording[op]}，保留原始精度。"
    source = f"SELECT o.order_id, o.order_purchase_timestamp AS placed {cohort(state, start, end)}"
    measure = "SUM(p.payment_value)" if payment else "COUNT(*)"
    relation = "orders_in_window w JOIN order_payments p USING(order_id)" if payment else "orders_in_window w"
    sql = f"""WITH orders_in_window AS ({source}), periods AS (
        SELECT {measure} FILTER (WHERE placed < DATE '{middle}') AS a,
        {measure} FILTER (WHERE placed >= DATE '{middle}') AS b FROM {relation})
        SELECT {expressions[op]} FROM periods WHERE a > 0 AND b > 0 AND a <> b"""
    return question, sql, None


def buyer(index, state, start, middle, end):
    qualifier, cte = (
        ("至少两张不同订单", "COUNT(DISTINCT order_id) >= 2"),
        ("至少一张分多笔支付的订单", "MAX(pay_count) >= 2"),
        ("至少一张使用 voucher 的订单", "MAX(used_voucher) = 1"),
    )[index % 3]
    extra, names = (("COUNT(*) AS order_count", "订单数 order_count"),
                    ("COUNT(DISTINCT buyer) AS unique_customers", "真实买家数 unique_customers"))[index % 2]
    question = f"购买窗口为 [{start}, {end})，仅纳入{state}州买家的已签收订单。以 customer_unique_id 识别真实买家，" \
               f"先筛出在这些订单中有{qualifier}的买家，再汇总他们在同一窗口的全部合格状态订单。" \
               f"每单计一次，返回{names}和全部支付金额 payment_value，包括入选买家的其他订单。"
    sql = f"""WITH selected_orders AS (SELECT o.order_id, c.customer_unique_id AS buyer {cohort(state, start, end)}),
        order_totals AS (SELECT s.order_id, s.buyer, SUM(p.payment_value) AS paid, COUNT(*) AS pay_count,
        MAX(CASE WHEN p.payment_type = 'voucher' THEN 1 ELSE 0 END) AS used_voucher
        FROM selected_orders s JOIN order_payments p ON p.order_id = s.order_id GROUP BY s.order_id, s.buyer),
        buyers AS (SELECT buyer FROM order_totals GROUP BY buyer HAVING {cte})
        SELECT {extra}, SUM(paid) AS payment_value FROM order_totals JOIN buyers USING(buyer)"""
    return question, sql, None


def same_numbers(left, right):
    return left and right and left.keys() == right.keys() and all(
        abs(Decimal(left[k]) - Decimal(right[k])) <= Decimal("1e-9") for k in left)


def validate(tasks, refs, original, original_refs, database):
    if (len(tasks) != 420 or len(refs) != 420 or tasks[:300] != original
            or any(refs[k] != v for k, v in original_refs.items())
            or {t["task_id"] for t in tasks} != refs.keys()):
        raise ValueError("Catalog IDs, original tasks or references changed")
    frozen = load_test_tasks()
    if len(frozen) != 88:
        raise ValueError("Expected the frozen 88-task benchmark")
    guard = ContaminationFilter(frozen)
    with read_only_connection(database) as con:
        lo, hi = con.execute("SELECT MIN(order_purchase_timestamp)::DATE, MAX(order_purchase_timestamp)::DATE FROM orders").fetchone()
        fields = {x[0] for x in con.execute("SELECT column_name FROM information_schema.columns WHERE table_schema='main'").fetchall()}
    counts = Counter()
    for t in tasks:
        tid = t["task_id"]
        r = refs[tid]
        controls = r.get("contrast_checks", {})
        if (r["question_sha256"] != _sha256_str(t["question"]) or t["is_answerable"] != r["is_answerable"]
                or guard.rejects(t["question"], r["gold_sql"], *(d["sql"] for d in controls.values()), task_id=tid)):
            raise ValueError(f"Invalid reference or holdout contamination: {tid}")
        if t["is_answerable"]:
            gold = _gold(r["gold_sql"], database)
            if not same_numbers(gold, r["gold_result"]):
                raise ValueError(f"Gold replay mismatch: {tid}")
            counts["answerable_replayed"] += 1
            for name, control in controls.items():
                observed = _gold(control["sql"], database)
                if not same_numbers(observed, control["result"]) or same_numbers(observed, gold):
                    raise ValueError(f"Contrast failed: {tid} {name}")
                counts[name] += 1
        elif r["gap_type"] == "out_of_range":
            start, end = map(date.fromisoformat, re.findall(r"\d{4}-\d\d-\d\d", t["question"]))
            if not (end <= lo or start > hi):
                raise ValueError(f"In-range refusal: {tid}")
            counts["out_of_range"] += 1
        else:
            missing = re.search(r"（([a-z_]+)）", r["expected_refusal_reason"])
            if r["gap_type"] != "missing_field" or not missing or missing[1] in fields:
                raise ValueError(f"Unsupported field gap: {tid}")
            counts["missing_field"] += 1
    families = Counter(refs[t["task_id"]]["template_family"] for t in tasks[300:])
    if families != QUOTAS or counts["raw_detail_join"] != 50 or counts["answerable_replayed"] != 360:
        raise ValueError(f"Invalid v2 quotas: {counts}, {families}")
    return {"total": len(tasks), "retained": 300, "new": dict(families), "frozen_tasks": 88,
            "contamination": guard.statistics(), "duckdb": dict(counts)}


def build(source, destination, database, seed=20261206):
    manifest, originals = load_extended_tasks(source, database)
    original_refs = load_extended_references(source)
    if len(originals) != 300:
        raise ValueError("Expected the preserved 300-task catalog")
    refs, tasks = dict(original_refs), list(originals)
    rng = random.Random(seed)
    guard = ContaminationFilter(load_test_tasks())
    for (family, quota), make in zip(QUOTAS.items(), (detail, comparison, buyer)):
        for n in range(quota):
            for _ in range(200):
                start = date(2017, 1, 1) + timedelta(days=rng.randrange(470))
                span = timedelta(days=rng.choice((28, 42, 56, 63)))
                state = rng.choice(("SP", "RJ", "MG", "RS", "PR"))
                q, sql, control = make(n, state, start, start + span, start + 2 * span)
                tid = "PT_" + _sha256_str(q)[:16]
                if tid in refs or guard.rejects(q, sql, control, task_id=tid):
                    continue
                gold = _gold(sql, database)
                if not gold:
                    continue
                wrong = _gold(control, database) if control else None
                if control and (not wrong or same_numbers(wrong, gold)):
                    continue
                t = {"task_id": tid, "question": q, "is_answerable": True}
                tasks.append(t)
                refs[tid] = {"task_id": tid, "question_sha256": _sha256_str(q), "is_answerable": True,
                             "category": "time_window" if make is comparison else "grain_trap",
                             "difficulty": "hard", "template_family": family, "gold_sql": sql, "gold_result": gold}
                if control:
                    refs[tid]["contrast_checks"] = {"raw_detail_join": {"sql": control, "result": wrong}}
                break
            else:
                raise RuntimeError(f"No discriminating candidate for {family} slot {n}")
    stats = validate(tasks, refs, originals, original_refs, database)
    with _output_directory(destination) as out:
        write_catalog(out, database, tasks, refs, version="olist_post_training_v2")
        inc = out / "increment"
        inc.mkdir()
        write_catalog(inc, database, tasks[300:], {t["task_id"]: refs[t["task_id"]] for t in tasks[300:]},
                      version="olist_post_training_v2_increment")
        _write_json(out / "validation.json", {**stats, "original_catalog_id": manifest["catalog_id"], "seed": seed})
    return stats


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--source", type=Path, default=PT / "catalog_300")
    parser.add_argument("--output-dir", type=Path, default=PT / "catalog_v2")
    parser.add_argument("--database", type=Path, default=DEFAULT_DATABASE_PATH)
    args = parser.parse_args()
    print(json.dumps(build(args.source, args.output_dir, args.database), ensure_ascii=False))
