from pathlib import Path

import duckdb
import pytest

from veriagent.data_agent.tools import payment_contract as candidate
from veriagent.evaluation import payment_catalog, payment_materials as materials


START, END, DEV = materials.examples("dev")
Q = materials.question(START, END, "G1")


@pytest.fixture(scope="module")
def database(tmp_path_factory):
    path = tmp_path_factory.mktemp("payment-contract") / "orders.duckdb"
    payment_catalog._populate(path, materials.rows("dev", "mixed"))
    return path


def check(sql, path, question=Q):
    return candidate.verify_sql_semantics(question, sql, ["payment_value"], [], path)


@pytest.mark.parametrize("role", materials.CODES)
def test_defect_points_to_actual_branch(database, role):
    r = check(DEV[role], database)
    assert r.status == "FAIL"
    assert [v["code"] for v in r.violations] == [materials.CODES[role]]
    expected = payment_catalog._expectations(role, DEV[role], "dev")
    assert r.violations[0]["observed"]["locations"] == expected["locations"]


@pytest.mark.parametrize(
    ("alias", "expected"),
    [('"payment_value"', "PASS"), ("Payment_Value", "UNKNOWN"), ('"PAYMENT_VALUE"', "UNKNOWN")],
)
def test_output_alias_matches_duckdb_result_column_exactly(database, alias, expected):
    sql = DEV["G1"].replace(" AS payment_value FROM", f" AS {alias} FROM")
    with duckdb.connect(str(database), read_only=True) as db:
        column = db.execute(sql).description[0][0]
    result = check(sql, database)
    assert result.status == expected
    assert result.observed_semantics["payment_contract"]["complete"] == (column == "payment_value")


@pytest.mark.parametrize(
    "sql",
    [
        DEV["G1"].replace("v.order_id=o.order_id AND ", ""),
        DEV["G1"].replace("v.order_id=o.order_id", "v.order_id=v.order_id"),
        DEV["G1"].replace("order_payments v", "order_payments o").replace("v.", "o."),
        DEV["G1"].replace("SUM(p.payment_value)", "SUM(DISTINCT p.payment_value)"),
        DEV["G1"].replace("p.order_id=o.order_id", "p.order_id=o.customer_id"),
        DEV["G1"].replace(
            "o.order_status = 'delivered'", "(o.order_status='delivered' OR o.order_status='shipped')"
        ),
        DEV["G1"] + " AND p.payment_sequential = 1",
        DEV["G1"] + " HAVING COUNT(*) > 0",
        DEV["G1"] + " LIMIT 0",
        DEV["G1"].replace("JOIN order_payments p", "LEFT JOIN order_payments p"),
        DEV["G2"].replace("DISTINCT order_id", "DISTINCT order_id,payment_sequential"),
        DEV["G1"].replace("SUM(p.payment_value)", "SUM(COALESCE(p.payment_value,0))"),
        "WITH unused AS (SELECT DISTINCT order_id FROM order_payments WHERE payment_type='voucher') "
        + DEV["F2"],
        DEV["G1"].replace("2020-02-01", "2020-03-01"),
        DEV["G1"].replace("o.order_purchase_timestamp", "o.order_approved_at"),
        DEV["G1"].replace("o.order_purchase_timestamp <", "o.order_purchase_timestamp <="),
        DEV["G1"].replace(" AS payment_value FROM", " AS payment_value, COUNT(*) AS n FROM"),
        DEV["G1"] + "; SELECT 10;",
    ],
)
def test_unproved_path_never_certifies_or_invents_a_contract_diagnosis(database, sql):
    r = check(sql, database)
    assert r.status == "UNKNOWN" and not r.violations
    assert not r.observed_semantics["payment_contract"]["complete"]


def test_preconditions_cannot_be_inferred_from_coincident_rows(tmp_path):
    path = tmp_path / "loose.duckdb"
    with duckdb.connect(str(path)) as con:
        con.execute(
            "CREATE TABLE orders(order_id VARCHAR, order_status VARCHAR, order_purchase_timestamp TIMESTAMP)"
        )
        con.execute(
            "CREATE TABLE order_payments(order_id VARCHAR,payment_value DECIMAL(18,2),payment_type VARCHAR)"
        )
    assert check(DEV["G1"], path).status == "UNKNOWN"
    assert check(DEV["G2"], None).status == "UNKNOWN"


def test_question_routing_is_independent_of_candidate_sql(database):
    for role in ("G1", "F1", "F2"):
        ambiguous = check(DEV[role], database, "用券金额？")
        assert ambiguous.status == "UNKNOWN"
        assert ambiguous.observed_semantics["payment_contract"]["applicability"] == "undetermined"
    only_voucher = check(DEV["F1"], database, materials.question(START, END, "N"))
    assert only_voucher.observed_semantics["payment_contract"]["applicability"] == "not_applicable"
    assert not any(v["code"] in materials.CODES.values() for v in only_voucher.violations)
    more = check(DEV["U"], database, materials.question(START, END, "U"))
    assert more.status == "UNKNOWN"
    assert "payment_installments" in more.observed_semantics["payment_contract"]["unverified"]
    assert "status" in more.observed_semantics["payment_contract"]["proof"]


def test_question_with_unparsed_requirement_is_not_fully_certified(database):
    extra = Q.replace("合计多少", "合计多少，仅统计里约州")
    assert check(DEV["G1"], database, extra).status == "UNKNOWN"


def test_no_call_to_candidate_sql(database, monkeypatch):
    from contextlib import contextmanager

    connect = candidate.read_only_connection
    calls = []

    @contextmanager
    def measured(path):
        with connect(path) as db:

            class Observed:
                def execute(self, sql):
                    calls.append(sql)
                    assert "FROM duckdb_constraints()" in sql or "FROM information_schema.columns" in sql
                    return db.execute(sql)

            yield Observed()

    monkeypatch.setattr(candidate, "read_only_connection", measured)
    assert check(DEV["G1"], database).status == "PASS"
    assert len(calls) == 2


def test_default_runner_stays_on_v1():
    import inspect
    from veriagent.data_agent.runner.minimal_runner import DataAgentRunner
    from veriagent.data_agent.tools.sql_semantic_verifier import verify_sql_semantics

    assert (
        inspect.signature(DataAgentRunner).parameters["semantic_verifier"].default is verify_sql_semantics
    )
