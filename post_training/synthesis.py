"""Generate a separate, benchmark_runner-compatible training catalog."""

from __future__ import annotations

import random
import re
from collections import Counter
from datetime import date, timedelta
from typing import NamedTuple

from veriagent.data_agent.db import ALLOWED_TABLES, read_only_connection
from veriagent.data_agent.tools.sql_executor import execute_sql
from veriagent.evaluation.extended_catalog import (
    _sha256_file, _sha256_obj, _sha256_str, _write_json, _write_jsonl, load_extended_references, load_extended_tasks,
)


class Template(NamedTuple):
    category: str
    question: str
    sql: str
    family: str = ""


_DURATION_CONDITION = "o.order_delivered_customer_date {op} o.order_purchase_timestamp + INTERVAL '{limit_days} days'"
_CALENDAR_CONDITION = "CAST(o.order_delivered_customer_date AS DATE) > CAST(o.order_estimated_delivery_date AS DATE)"
_TIMESTAMP_CONDITION = "o.order_delivered_customer_date > o.order_estimated_delivery_date"


# All windows refer to purchase time and are half-open. Each query returns
# one numeric aggregate row, which is the benchmark scorer's result contract.
_WINDOW = "o.order_purchase_timestamp >= DATE '{start}' AND o.order_purchase_timestamp < DATE '{end}'"
_TEMPLATES = (
    Template("time_window",
             "在买家位于{state}州的已签收（delivered）订单中，从下单时刻到实际送达买家的时刻，"
             "经过的时间{op_text}{limit_days}天的有多少单？每一天按连续24小时计算。",
             """SELECT COUNT(*) AS order_count
                FROM orders o JOIN customers c USING (customer_id)
                WHERE {window} AND o.order_status = 'delivered' AND c.customer_state = {state_sql}
                  AND o.order_delivered_customer_date >= o.order_purchase_timestamp{temporal_clause}
                HAVING COUNT(*) > 0""", "delivery_duration"),
    Template("grain_trap",
             "已签收（delivered）且一单中买过至少两种不同商品的订单，合计实付多少？同种商品的多件明细只算一种，每笔付款都要计入。",
             """SELECT SUM(p.payment_value) AS payment_value
                FROM orders o JOIN order_payments p USING (order_id)
                JOIN (SELECT order_id FROM order_items GROUP BY order_id
                      HAVING COUNT(DISTINCT product_id) >= 2) basket USING (order_id)
                WHERE {window} AND o.order_status = 'delivered'"""),
    Template("distractor",
             "财务附表还列了分期数。本次只看已签收（delivered）订单中英文类目为「{category}」的商品行，货价小计和运费小计各是多少？",
             """SELECT SUM(i.price) AS item_revenue, SUM(i.freight_value) AS freight_value
                FROM orders o JOIN order_items i USING (order_id)
                JOIN products pr USING (product_id) JOIN category_translation t USING (product_category_name)
                WHERE {window} AND o.order_status = 'delivered' AND t.product_category_name_english = {category_sql}"""),
    Template("time_window",
             "筛出从下单到实际送达耗时不足{days}个整天的已签收（delivered）订单，给出订单笔数。",
             """SELECT COUNT(*) AS order_count FROM orders o
                WHERE {window} AND o.order_status = 'delivered'
                  AND o.order_delivered_customer_date >= o.order_purchase_timestamp
                  AND o.order_delivered_customer_date < o.order_purchase_timestamp + INTERVAL '{days} days'
                HAVING COUNT(*) > 0"""),
    Template("grain_trap",
             "有多少位不同买家至少有一笔已签收（delivered）的混合付款订单？混合付款指同一单实际用了两种或更多付款方式。",
             """SELECT COUNT(DISTINCT c.customer_unique_id) AS unique_customers
                FROM orders o JOIN customers c USING (customer_id)
                JOIN (SELECT order_id FROM order_payments GROUP BY order_id
                      HAVING COUNT(DISTINCT payment_type) >= 2) mixed USING (order_id)
                WHERE {window} AND o.order_status = 'delivered' HAVING COUNT(*) > 0"""),
    Template("distractor",
             "运营看板另列了商品运费。只统计{state}州买家中，至少有一笔已签收（delivered）订单的实际送达日期"
             "严格晚于预计送达日期的人数。按自然日比较，同日不计入，同一买家只计一次。",
             """SELECT COUNT(DISTINCT c.customer_unique_id) AS unique_customers
                FROM orders o JOIN customers c USING (customer_id)
                WHERE {window} AND o.order_status = 'delivered' AND c.customer_state = {state_sql}
                  AND o.order_delivered_customer_date IS NOT NULL AND o.order_estimated_delivery_date IS NOT NULL{temporal_clause}
                HAVING COUNT(*) > 0""", "delivery_calendar"),
)

_GAP_FIELDS = {
    "warehouse_pick_minutes": "仓库实测的每单拣货分钟数",
    "packaging_material_cost": "每单实际消耗的包装材料成本",
    "parcel_insurance_premium": "每单包裹投保时实付的保费",
}


def _profile(database):
    with read_only_connection(database) as con:
        columns = con.execute("""SELECT table_name, column_name FROM information_schema.columns
                                 WHERE table_schema = 'main'""").fetchall()
        if not ALLOWED_TABLES <= {table for table, _ in columns}:
            raise ValueError("Training synthesis requires all six Olist V0 tables")
        first, last = con.execute("""SELECT MIN(order_purchase_timestamp)::DATE,
                                     MAX(order_purchase_timestamp)::DATE FROM orders""").fetchone()
        states = con.execute("""SELECT customer_state FROM customers WHERE customer_state IS NOT NULL
                                GROUP BY 1 ORDER BY COUNT(*) DESC, 1 LIMIT 6""").fetchall()
        categories = con.execute("""SELECT product_category_name_english FROM category_translation
                                    JOIN products USING (product_category_name) JOIN order_items USING (product_id)
                                    WHERE product_category_name_english IS NOT NULL
                                    GROUP BY 1 ORDER BY COUNT(*) DESC, 1 LIMIT 8""").fetchall()
        n, quantiles = con.execute("""SELECT COUNT(*),
            QUANTILE_CONT(EPOCH(order_delivered_customer_date - order_purchase_timestamp) / 86400,
                          [0.25, 0.50, 0.75, 0.90])
            FROM orders WHERE order_status = 'delivered'
              AND order_delivered_customer_date >= order_purchase_timestamp""").fetchone()
    existing = {column for table, column in columns if table in ALLOWED_TABLES}
    absent = sorted(_GAP_FIELDS.keys() - existing)
    if first is None or not states or not categories or not absent or not n:
        raise ValueError("Missing Olist purchase dates, states, translated categories or field-gap examples")
    distribution = {"eligible_orders": n, "quantiles_days": dict(zip(("p25", "p50", "p75", "p90"), quantiles)),
                    "thresholds_days": sorted({max(1, round(q)) for q in quantiles})}
    return first, last, [s for s, in states], [c for c, in categories], absent, distribution


def _quote(value):
    return "'" + value.replace("'", "''") + "'"


def _candidate(kind, profile, rng, cohort=None):
    first, last, states, categories, absent, distribution = profile
    span = (last - first).days + 1
    width = min(span, rng.choice((7, 14, 21, 28, 45, 60)))
    start = first + timedelta(days=rng.randrange(span - width + 1))
    if kind == "out_of_range":
        offset = timedelta(days=rng.randint(1, 730))
        start = rng.choice((first - offset - timedelta(days=width), last + offset))
    end = start + timedelta(days=width)
    if cohort:
        start, end, _ = cohort
    period = f"下单日期自 {start} 起，至 {end} 前。"
    if kind == "out_of_range":
        return (period + "这个区间有多少天出现过同单购买多种商品的情况？", None,
                f"购买记录的日期范围为 {first} 至 {last}，无法回答该区间的问题。", {})
    if kind == "missing_field":
        field = rng.choice(absent)
        return (period + f"求已送达订单中{_GAP_FIELDS[field]}的平均值。", None,
                f"Olist V0 六张表缺少记录{_GAP_FIELDS[field]}的字段（{field}），无法计算。", {})
    state, category = rng.choice(states), rng.choice(categories)
    if cohort:
        state = cohort[2]
    params = dict(window=_WINDOW.format(start=start, end=end), state=state, category=category,
                  state_sql=_quote(state), category_sql=_quote(category),
                  days=rng.choice((5, 8, 12, 16)))
    checks = {}
    if kind.family:
        checks["without_time"] = kind.sql.format(**params, temporal_clause="").strip()
        if kind.family == "delivery_duration":
            op, wording = rng.choice((("<=", "不超过"), (">", "严格超过")))
            params.update(op=op, op_text=wording, limit_days=rng.choice(distribution["thresholds_days"]))
            condition = _DURATION_CONDITION.format(**params)
        else:
            condition = _CALENDAR_CONDITION
            checks["raw_timestamp"] = kind.sql.format(**params, temporal_clause=" AND " + _TIMESTAMP_CONDITION).strip()
        params["temporal_clause"] = " AND " + condition
    return period + kind.question.format(**params), kind.sql.format(**params).strip(), None, checks


def _gold(sql, database):
    execution = execute_sql(sql, max_rows=1, database_path=database)
    if not execution.ok:
        raise ValueError(f"Invalid training SQL: {execution.error}")
    result = execution.result
    if result["truncated"] or not result["rows"] or None in result["rows"][0]:
        return None
    return dict(zip(result["columns"], map(str, result["rows"][0])))


def _old_cohort(question, sql):
    dates = re.match(r"下单日期自 (\d{4}-\d{2}-\d{2}) 起，至 (\d{4}-\d{2}-\d{2}) 前。", question)
    state = re.search(r"c\.customer_state = '([A-Z]{2})'", sql)
    if not dates or not state:
        raise ValueError("Unrecognized purchase window or state in approval template")
    return date.fromisoformat(dates[1]), date.fromisoformat(dates[2]), state[1]


def synthesize(database, count, seed, guard, source_catalog=None):
    if count < 1:
        raise ValueError("num_samples must be positive")
    profile = _profile(database)
    rng = random.Random(seed)
    n_gaps = (count + 2) // 5  # nearest integer to 20% for small runs
    schedule = [_TEMPLATES[i % len(_TEMPLATES)] for i in range(count - n_gaps)]
    schedule.extend(("out_of_range", "missing_field")[i % 2] for i in range(n_gaps))
    rng.shuffle(schedule)
    originals = []
    source_refs = {}
    if source_catalog:
        _, originals = load_extended_tasks(source_catalog, database)
        source_refs = load_extended_references(source_catalog)
        if len(originals) != count:
            raise ValueError("Source catalog size must match --num-samples")
        # Keep all other tasks, their independent oracles and their exact slots.
        replacement = {t.category: t for t in _TEMPLATES if t.family}
        schedule = []
        for task in originals:
            ref = source_refs[task["task_id"]]
            replaces_approval = "order_approved_at" in (ref["gold_sql"] or "")
            schedule.append(replacement[ref["category"]] if replaces_approval else None)
    tasks, references = [], {}
    discarded, categories, gaps, validated = Counter(), Counter(), Counter(), Counter()
    retained = 0
    for slot, kind in enumerate(schedule):
        original = originals[slot] if originals else None
        old_ref = source_refs[original["task_id"]] if original else None
        if kind is None:
            sql = old_ref["gold_sql"]
            if (guard.rejects(original["question"], sql, task_id=original["task_id"])
                    or (sql and _gold(sql, database) != old_ref["gold_result"])):
                raise ValueError(f"Source task failed replay or holdout check: {original['task_id']}")
            tasks.append(original)
            references[original["task_id"]] = old_ref
            categories[old_ref["category"]] += 1
            if "gap_type" in old_ref:
                gaps[old_ref["gap_type"]] += 1
            retained += 1
            continue
        category = kind.category if isinstance(kind, Template) else "unanswerable"
        cohort = _old_cohort(original["question"], old_ref["gold_sql"]) if original else None
        for attempt in range(100):
            question, sql, reason, controls = _candidate(kind, profile, rng, cohort if attempt == 0 else None)
            task_id = "PT_" + _sha256_str(question)[:16]
            if guard.rejects(question, sql):
                continue
            if task_id in references or task_id in source_refs:
                discarded["duplicate_question"] += 1
                continue
            gold = None
            contrasts = {}
            if sql:
                gold = _gold(sql, database)
                if not gold:
                    discarded["empty_result"] += 1
                    continue
                for name, control in controls.items():
                    observed = _gold(control, database)
                    if not observed or observed == gold:
                        discarded["indistinguishable_" + name] += 1
                        break
                    contrasts[name] = {"sql": control, "result": observed}
                if len(contrasts) != len(controls):
                    continue
            tasks.append({"task_id": task_id, "question": question, "is_answerable": sql is not None})
            references[task_id] = {
                "task_id": task_id, "category": category, "difficulty": "medium",
                "question_sha256": _sha256_str(question), "is_answerable": sql is not None,
                "gold_sql": sql, "gold_result": gold,
            }
            if reason:
                references[task_id].update(gap_type=kind, expected_refusal_reason=reason)
                gaps[kind] += 1
            if contrasts:
                references[task_id].update(template_family=kind.family, contrast_checks=contrasts)
                validated[kind.family] += 1
                if original:
                    references[task_id]["replaces_task_id"] = original["task_id"]
            categories[category] += 1
            break
        else:
            raise ValueError(f"Unable to fill {category} quota after 100 candidates: {discarded}, {guard.statistics()}")
    n_gaps = sum(gaps.values())
    stats = {"tasks": count, "answerable": count - n_gaps, "unanswerable": n_gaps, "retained": retained,
             "contrast_validated": dict(validated), "delivery_distribution": profile[-1],
             "by_category": dict(categories), "gap_types": dict(gaps), "discarded": dict(discarded),
             "purchase_dates": [str(date) for date in profile[:2]], "seed": seed}
    return tasks, references, stats


def write_catalog(directory, database, tasks, references, *, version="olist_post_training_v1"):
    # Same integrity fields consumed by load_extended_tasks. The benchmark's
    # catalog builder enforces a test-set class ratio that excludes tiny runs.
    _write_jsonl(directory / "tasks.jsonl", tasks)
    _write_json(directory / "references.json", references)
    identity = {"version": version, "database_sha256": _sha256_file(database),
                "tasks_sha256": _sha256_file(directory / "tasks.jsonl"),
                "references_sha256": _sha256_file(directory / "references.json")}
    _write_json(directory / "manifest.json", {**identity, "catalog_id": _sha256_obj(identity),
                "status": "VALIDATED", "total_tasks": len(tasks)})
