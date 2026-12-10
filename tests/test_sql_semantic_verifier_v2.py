import pytest

from veriagent.data_agent.tools.sql_semantic_verifier import verify_sql_semantics as v1
from veriagent.data_agent.tools.sql_semantic_verifier_v2 import verify_sql_semantics as v2
from veriagent.evaluation.semantic_catalog import select_scenarios
from veriagent.evaluation.semantic_fixtures import build_fixture


@pytest.fixture(scope="module")
def database(tmp_path_factory):
    path = tmp_path_factory.mktemp("v2-keys") / "fixture.duckdb"
    # Development fixture, never a held-out verifier observation.
    build_fixture(path, select_scenarios()[0], 0)
    return path


def core(result):
    return result.observed_semantics["coverage"]["supported_checks_status"]


@pytest.mark.parametrize("sql", [
    "SELECT COUNT(DISTINCT p.order_id) AS order_count FROM order_payments p JOIN orders o ON p.order_id=o.order_id",
    "WITH paid AS (SELECT p.order_id FROM order_payments p JOIN orders o ON p.order_id=o.order_id GROUP BY p.order_id) SELECT COUNT(DISTINCT paid.order_id) AS order_count FROM paid",
    "WITH paid AS (SELECT p.order_id AS renamed FROM order_payments p JOIN orders o ON p.order_id=o.order_id GROUP BY p.order_id), layer AS (SELECT renamed AS renamed_again FROM paid) SELECT COUNT(DISTINCT renamed_again) AS order_count FROM layer",
    "SELECT COUNT(DISTINCT p.order_id) AS order_count FROM order_payments p, orders o WHERE p.order_id=o.order_id",
])
def test_mandatory_key_equality_fixes_v1_false_positive(database, sql):
    q = "全部订单状态。统计至少有 1 条支付记录的订单数。"
    assert v1(q, sql, ["order_count"], [], database).status == "FAIL"
    result = v2(q, sql, ["order_count"], [], database)
    assert core(result) == "PASS", result.to_dict()
    assert result.observed_semantics["order_key_equivalences"]
    assert result.status == "UNKNOWN"  # Exact row-qualification proof is not claimed.


@pytest.mark.parametrize("sql", [
    "SELECT COUNT(DISTINCT p.order_id) AS order_count FROM order_payments p JOIN orders o ON p.order_id=o.customer_id",
    "SELECT COUNT(DISTINCT p.order_id) AS order_count FROM order_payments p JOIN orders o ON p.order_id=o.order_id OR p.payment_value>0",
    "SELECT COUNT(DISTINCT p.order_id) AS order_count FROM orders o LEFT JOIN order_payments p ON o.order_id=p.order_id",
    "WITH paid AS (SELECT p.order_id FROM order_payments p JOIN orders x ON p.order_id=x.order_id) SELECT COUNT(DISTINCT paid.order_id) AS order_count FROM orders o LEFT JOIN paid ON o.order_id=paid.order_id",
    "WITH unused AS (SELECT p.order_id FROM order_payments p JOIN orders o ON p.order_id=o.order_id) SELECT COUNT(DISTINCT p.order_id) AS order_count FROM order_payments p",
    "WITH renamed AS (SELECT payment_type AS order_id FROM order_payments) SELECT COUNT(DISTINCT order_id) AS order_count FROM renamed",
    "WITH casted AS (SELECT CAST(order_id AS VARCHAR) AS key FROM order_payments) SELECT COUNT(DISTINCT key) AS order_count FROM casted",
])
def test_no_proof_from_wrong_optional_dead_or_transformed_keys(database, sql):
    result = v2("订单数？", sql, ["order_count"], [], database)
    assert core(result) == "FAIL", result.to_dict()
    assert "GRAIN_MISMATCH" in {v["code"] for v in result.violations}


def test_plain_supported_query_still_passes_and_default_entry_stays_v1(database):
    sql = "SELECT COUNT(DISTINCT o.order_id) AS order_count FROM orders o"
    assert v1("订单数？", sql, ["order_count"], [], database).verifier_version == "olist_semantics_v1"
    result = v2("订单数？", sql, ["order_count"], [], database)
    assert result.status == "PASS"
    assert result.verifier_version == "olist_semantics_v2_candidate"


def test_unverified_business_scope_is_unknown_not_wrong(database):
    sql = "SELECT SUM(p.payment_value) AS payment_value FROM order_payments p JOIN orders o ON p.order_id=o.order_id WHERE o.order_status='delivered'"
    q = "客户所在州为 SP。订单须有至少一条 voucher 类型的支付记录；客户支付金额？"
    result = v2(q, sql, ["payment_value"], [], database)
    assert result.status == "UNKNOWN"
    assert not result.violations
    assert result.warnings[0]["code"] == "UNVERIFIED_BUSINESS_CONSTRAINT"
    assert core(result) == "PASS"


def test_bad_alias_retains_fail_even_with_unverified_constraints(database):
    result = v2("客户所在州为 SP。订单数？", "SELECT COUNT(DISTINCT missing.order_id) AS order_count FROM orders o", ["order_count"], [], database)
    assert result.status == "FAIL"
    assert "INVALID_COLUMN_OR_ALIAS_REFERENCE" in {v["code"] for v in result.violations}
