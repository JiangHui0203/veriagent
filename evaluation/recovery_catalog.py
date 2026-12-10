"""New predicate clusters, selected using data validity only, before model inference."""

from dataclasses import replace
from itertools import product
from pathlib import Path

from ..data_agent.db import read_only_connection
from ..data_agent.memory.store import digest
from .challenge_catalog import build_catalog, file_sha256, write_json
from .challenge_reference import PythonReference, equal_values, mutation_for, query_values, reference_sql
from .challenge_tasks import SCENARIOS, Scenario


VERSION = "olist_schema_recovery_v0"


def scenario_cluster(s):
    # Deliberately stricter than old group_key: metric/family changes alone do
    # not make predicate-equivalent questions independent scenarios.
    return (s.scope, bool(s.state), bool(s.payments_min), bool(s.items_min),
            s.payment_type, bool(s.installments_min), s.repeat_customer, bool(s.delivered_start))


def select_scenarios(database):
    used = {scenario_cluster(s) for s in SCENARIOS}
    reference = PythonReference(database)
    families = {
        "payment_grain": ("avg_order_payment", "payment_value"),
        "customer_identity": ("unique_customers", "order_count"),
        "join_fanout": ("payment_value", "item_revenue", "freight_value"),
        "time_scope": ("order_count", "payment_value"),
    }
    chosen = []
    with read_only_connection(database) as con:
        for family, metrics in families.items():
            candidates = []
            for scope, state, payments, items, kind, repeat, delivered in product(
                ("delivered", "all"), (None, "SP"), (0, 2), (0, 2),
                ((None, 0), ("credit_card", 0), ("credit_card", 3), ("voucher", 0)),
                (False, True), (False, True),
            ):
                s = Scenario("candidate", "dev", family, metrics, "2017-01-01", "2018-01-01",
                    scope=scope, state=state, payments_min=payments, items_min=items,
                    payment_type=kind[0], installments_min=kind[1], repeat_customer=repeat,
                    delivered_start="2017-04-01" if delivered else None,
                    delivered_end="2018-01-15" if delivered else None,
                    time_mutation="ignore_delivery" if delivered else "approval_time")
                if scenario_cluster(s) not in used:
                    candidates.append(s)
            candidates.sort(key=lambda s: (sum(bool(x) for x in scenario_cluster(s)[1:]), digest(scenario_cluster(s))))
            count = 0
            for s in candidates:
                expected, evidence = reference.evaluate(s)
                if not evidence["eligible_orders"] or any(v is None for v in expected.values()):
                    continue
                sql_values = query_values(con, reference_sql(s))
                if not equal_values(expected, sql_values):
                    raise ValueError("Independent reference disagreement")
                wrong = query_values(con, reference_sql(s, mutation_for(s)))
                if equal_values(wrong, expected):
                    continue
                count += 1
                split = "dev" if count in (1, 4, 7) else "test"
                chosen.append(replace(s, task_id=f"SR_{family[:2].upper()}{count:02d}", split=split))
                used.add(scenario_cluster(s))
                if count == 9:
                    break
            if count != 9:
                raise ValueError(f"Insufficient distinct validated scenarios for {family}")
    return tuple(chosen)


def build_recovery_catalog(database: Path, output: Path):
    scenarios = select_scenarios(database)
    manifest = build_catalog(database, output, scenarios, version=VERSION)
    clusters = {s.task_id: digest(scenario_cluster(s)) for s in scenarios}
    write_json(output / "clusters.json", clusters)
    manifest["files"]["clusters.json"] = file_sha256(output / "clusters.json")
    identity = {k: manifest[k] for k in ("version", "files", "database_sha256", "metric_contract_sha256")}
    manifest.update(catalog_id=digest(identity),
        split_policy="Unique predicate clusters excluding all historical challenge clusters; dates/state values/metrics/family alone never define a new cluster",
        model_used_for_selection=False, historical_clusters_excluded=len({scenario_cluster(s) for s in SCENARIOS}))
    write_json(output / "manifest.json", manifest)
    # Refresh the human-readable ID after adding the frozen clustering file.
    report = output / "catalog.md"
    content = report.read_text()
    first_id = content.split("编号：`")[1].split("`")[0]
    report.write_text(content.replace(first_id, manifest["catalog_id"]))
    return manifest
